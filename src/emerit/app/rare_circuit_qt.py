# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""One native, independently admitted owner for automatic rare loops."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Event
from time import monotonic
from typing import Any

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QPushButton,
    QScrollArea,
    QStackedLayout,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import i18n, rare_circuit_present, rare_circuits, terms
from emerit.app import theme
from emerit.app.engine import RareReadCancelled, RareReadVersionChanged
from emerit.app.fit import FlowLayout, WrapLabel, WrappingWidget
from emerit.app.ship_role_view import MODE_LABELS, ROLE_LABELS
from emerit.combat_present import _stamp
from emerit.i18n import N_, ntr, tr

CACHE_LIMIT = 8
DELAY_SECONDS = 15.0
FAILURE_RETRY_SECONDS = 15.0
SHORT_MODES = {
    "automatic": N_("ancien calcul"),
    "follow_latest": N_("dernier équipement reçu"),
    "pinned": N_("équipement épinglé"),
    "custom": N_("déclarée"),
}


def _label(text: str = "") -> WrapLabel:
    label = WrapLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class RareCircuitPanel(WrappingWidget):
    """Render five facts and a counted native fold; receive never navigates."""

    def __init__(
        self,
        activate: Any,
        parent: QWidget | None = None,
        *,
        change_source: Any = None,
        configure: Any = None,
        change_order: Any = None,
        discard_history: Any = None,
    ) -> None:
        super().__init__(parent)
        self._activate = activate
        self._history_mode = False
        self._history_revision = 0
        self._on_hidden: Any = None
        self._change_order = change_order
        self._order_epoch = 0
        self._order_generation = 0
        self._order_holder: QWidget | None = None
        self._order_common: tuple[Any, ...] | None = None
        self.order_buttons: list[QPushButton] = []
        self._order_keys: dict[tuple[Any, ...], rare_circuit_present.OrderKey] = {}
        self._raw_proposals: tuple[Mapping[str, Any], ...] = ()
        self._pending_order_epoch: int | None = None
        self.activation = 0
        self._actions_enabled = False
        self.proposals: tuple[rare_circuit_present.Proposal, ...] = ()
        self._proposal_index = 0
        self._render_key: Any = None
        self._details_built = False
        self._coverage: tuple[str, ...] = ()
        self._detail_content: QWidget | None = None
        self._actions_holder: QWidget | None = None
        self.choice_buttons: list[QPushButton] = []
        self._pending_scroll: tuple[int, Any, int, int] | None = None
        self._restoring = False
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 4, 0, 6)
        column.setSpacing(4)
        self.title = _label(tr("Circuit rare détaillé"))
        theme.set_font(self.title, "body", bold=True)
        header = WrappingWidget()
        flow = FlowLayout(header, spacing=6)
        flow.addWidget(self.title, stretch=1)
        self.source_label = _label(tr("Source"))
        self.source_box = QComboBox()
        self.source_box.addItem(tr("Choix de session"), "session")
        self.source_box.addItem(tr("Configuration future"), "role")
        self.source_box.setAccessibleName(tr("Source du calcul"))
        self.source_label.setBuddy(self.source_box)
        flow.addWidget(self.source_label)
        flow.addWidget(self.source_box)
        self.configure_button = QPushButton(tr("Configurer"))
        flow.addWidget(self.configure_button)
        self.source_box.currentIndexChanged.connect(
            lambda _index: change_source(self.source_box.currentData()) if callable(change_source) else None
        )
        self.configure_button.clicked.connect(
            lambda _checked=False: configure(self.configure_button) if callable(configure) else None
        )
        column.addWidget(header)
        self.history_return = QPushButton(tr("Revenir aux propositions automatiques"))
        self.history_return.clicked.connect(
            lambda _checked=False: discard_history(self._history_revision) if callable(discard_history) else None
        )
        column.addWidget(self.history_return, 0, Qt.AlignmentFlag.AlignLeft)
        self.history_return.hide()
        self.notice = _label()
        notice_holder = WrappingWidget()
        notice_stack = QStackedLayout(notice_holder)
        notice_stack.setContentsMargins(0, 0, 0, 0)
        notice_stack.addWidget(self.notice)
        self._notice_reserves = tuple(_label() for _ in range(7))
        for label in self._notice_reserves:
            notice_stack.addWidget(label)
        notice_stack.setCurrentWidget(self.notice)
        column.addWidget(notice_holder)
        self.groups = tuple(_label() for _ in range(5))
        for label in self.groups:
            column.addWidget(label)
        self.fold = QToolButton()
        self.fold.setCheckable(True)
        self.fold.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.fold.setArrowType(Qt.ArrowType.RightArrow)
        self.fold.toggled.connect(self._toggle)
        self.fold.pressed.connect(self._cancel_scroll_restore)
        column.addWidget(self.fold, 0, Qt.AlignmentFlag.AlignLeft)
        self.details_scroll = QScrollArea()
        self.details_scroll.setWidgetResizable(True)
        self.details_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.details_scroll.setMaximumHeight(240)
        self.details_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.details_body = WrappingWidget()
        self.details_column = QVBoxLayout(self.details_body)
        self.details_column.setContentsMargins(0, 0, 4, 4)
        self.details_column.setSpacing(5)
        self.details_scroll.setWidget(self.details_body)
        self.details_scroll.verticalScrollBar().rangeChanged.connect(self._restore_scroll)
        self.details_scroll.verticalScrollBar().actionTriggered.connect(self._cancel_scroll_restore)
        self.details_scroll.verticalScrollBar().sliderPressed.connect(self._cancel_scroll_restore)
        for watched in (self.details_scroll, self.details_scroll.viewport(), self.details_scroll.verticalScrollBar()):
            watched.installEventFilter(self)
        column.addWidget(self.details_scroll)
        self.details_scroll.hide()
        self.buttons: list[QPushButton] = []
        self.render(None, activation=0, state="waiting")

    def receive_source(self, mode: str) -> None:
        """The requested source never rewrites the provenance of a retained packet."""
        blocked = self.source_box.blockSignals(True)
        try:
            self.source_box.setCurrentIndex(self.source_box.findData(mode))
        finally:
            self.source_box.blockSignals(blocked)

    def reading(self) -> tuple[bool, int]:
        return self.fold.isChecked(), self.details_scroll.verticalScrollBar().value()

    def _reading_to_remember(self) -> tuple[bool, int]:
        opened, physical = self.reading()
        pending = self._pending_scroll
        if (
            pending is not None
            and pending[:3] == (self.activation, self._render_key, self._proposal_index)
            and (self._pending_order_epoch is None or self._pending_order_epoch == self._order_epoch)
        ):
            return opened, max(physical, pending[3])
        return opened, physical

    def restore(self, reading: tuple[bool, int]) -> None:
        self._pending_order_epoch = (
            self._order_epoch
            if self.proposals and self.proposals[self._proposal_index].common_identity is not None
            else None
        )
        self.fold.setChecked(reading[0])
        self._pending_scroll = (self.activation, self._render_key, self._proposal_index, reading[1])
        self._restore_scroll()

    def _cancel_scroll_restore(self, *_args: Any) -> None:
        if not self._restoring:
            self._pending_scroll = None
            self._pending_order_epoch = None

    def _restore_scroll(self, *_args: Any) -> None:
        pending = self._pending_scroll
        if pending is None or pending[:3] != (self.activation, self._render_key, self._proposal_index):
            return
        if self._pending_order_epoch is not None and self._pending_order_epoch != self._order_epoch:
            return
        bar = self.details_scroll.verticalScrollBar()
        self._restoring = True
        try:
            bar.setValue(pending[3])
        finally:
            self._restoring = False

    def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - Qt API
        if (
            event.type() == QEvent.Type.FocusIn
            and any(watched is button for button in (*self.buttons, *self.choice_buttons, *self.order_buttons))
            and event.reason()
            in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.MouseFocusReason)
        ):
            self._cancel_scroll_restore()
        scroll_input = any(
            watched is target
            for target in (self.details_scroll, self.details_scroll.viewport(), self.details_scroll.verticalScrollBar())
        )
        if scroll_input and (
            event.type() == QEvent.Type.Wheel
            or (
                event.type() == QEvent.Type.KeyPress
                and event.key()
                in (
                    Qt.Key.Key_Up,
                    Qt.Key.Key_Down,
                    Qt.Key.Key_Left,
                    Qt.Key.Key_Right,
                    Qt.Key.Key_PageUp,
                    Qt.Key.Key_PageDown,
                    Qt.Key.Key_Home,
                    Qt.Key.Key_End,
                    Qt.Key.Key_Space,
                )
            )
        ):
            self._cancel_scroll_restore()
        return super().eventFilter(watched, event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if callable(self._on_hidden):
            self._on_hidden()
        super().hideEvent(event)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._cancel_scroll_restore()
        super().closeEvent(event)

    def _toggle(self, opened: bool) -> None:
        if opened and not self._details_built:
            self._build_details()
        self.fold.setArrowType(Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow)
        self.details_scroll.setVisible(opened and bool(self.proposals or self._coverage))

    def _keep_focus_in_details(self, action_had_focus: bool, *, replacing: bool) -> None:
        """Keep keyboard reading available when a previous result loses admission."""
        if action_had_focus and (not self._actions_enabled or replacing) and self.details_scroll.isVisible():
            self.details_scroll.setFocus(Qt.FocusReason.OtherFocusReason)

    def _notice_text(self, packet: Mapping[str, Any] | None, state: str) -> str:
        moment = _stamp(packet.get("computed_at")) if packet else None
        text = (
            tr("Résultat du {0}.").format(moment)
            + "\n"
            + tr("La vérification des données se prolonge · résultat conservé · actions indisponibles.")
            if state == "checking_delayed" and packet
            else tr("La vérification des données se prolonge…")
            if state == "checking_delayed"
            else tr("Résultat du {0}.").format(moment)
            + "\n"
            + tr("Vérification des données · résultat conservé · actions indisponibles.")
            if state == "checking" and packet
            else tr("Vérification des données en cours…")
            if state == "checking"
            else tr("Aucune nouvelle proposition disponible pour le moment.")
            + (" " + tr("Résultat précédent du {0}, non actualisé.").format(moment) if packet else "")
            if state == "delayed"
            else tr("Ancien résultat du {0} · non actualisé ; vaisseau et prix d'origine.").format(moment)
            if state == "pending" and packet
            else tr("Ancien résultat du {0} · actualisation impossible ; il garde son vaisseau et ses prix.").format(
                moment
            )
            if state == "error" and packet
            else tr("Calcul du {0} · prix datés, non garantis.").format(moment)
            if packet
            else tr("Configuration rare en attente de réception…")
            if state == "pending" and self.source_box.currentData() == "role"
            else tr("En attente d'une proposition de boucle rare…")
            if state == "pending"
            else tr(
                "Lecture locale impossible. Une modification pertinente des sources signalée à l'application "
                "permettra une nouvelle évaluation."
            )
            if state == "error"
            else tr("Choisis un système pour évaluer une boucle rare.")
        )
        if (
            packet
            and isinstance(packet.get("plan"), Mapping)
            and isinstance(packet["plan"].get("coverage"), Mapping)
            and ("buyers" in packet["plan"]["coverage"] or "origins" in packet["plan"]["coverage"])
        ):
            reasons = packet["plan"].get("reasons") or ()
            partial = packet["plan"]["coverage"].get("complete") is False
            if state == "received":
                if partial and "buyer_rarity_budget_exhausted" in reasons:
                    text = tr(
                        "Calcul {0} · couverture locale partielle · prix datés, non garantis · vente :"
                        " contrôle de rareté limité."
                    ).format(moment)
                elif partial:
                    text = tr("Calcul du {0} · prix datés non garantis · couverture locale partielle.").format(moment)
                else:
                    text = tr("Calcul du {0} · prix datés non garantis · données locales.").format(moment)
            elif partial:
                text = text + " " + tr("Sa couverture locale est partielle.")
            if "buyer_rarity_budget_exhausted" in reasons and (state != "received" or not partial):
                text = text + " " + tr("Vente : contrôle de rareté incomplet (limite de lecture).")
        return text

    def render(self, packet: Mapping[str, Any] | None, *, activation: int, state: str) -> None:
        """A previous packet keeps its own source, dates, ports and ship."""
        action_had_focus = any(button.hasFocus() for button in (*self.buttons, *self.order_buttons))
        self._actions_enabled = state == "received"
        key = (id(packet), i18n.current(), terms.current())
        self._keep_focus_in_details(action_had_focus, replacing=key != self._render_key)
        self._history_mode = False
        self.title.setText(tr("Circuit rare détaillé"))
        self.history_return.hide()
        remembered = self._reading_to_remember()
        rebind = self.activation != activation
        self.activation = activation
        self.notice.setText(self._notice_text(packet, state))
        # QStackedLayout reserves the largest notice at the current font/width.
        # Transient admissions can disable actions without moving the sheet.
        for label, reserve_state in zip(
            self._notice_reserves,
            ("received", "pending", "checking", "checking_delayed", "delayed", "error", "waiting"),
            strict=True,
        ):
            label.setText(self._notice_text(packet, reserve_state))
        if key != self._render_key:
            self._pending_scroll = None
            self._render_key = key
            plan = (packet or {}).get("plan") or {}
            self._raw_proposals = tuple(
                item
                for item in (plan.get("proposals") or ())[:5]
                if isinstance(item, Mapping) and rare_circuit_present.proposal_payload(item) is not None
            )
            self.proposals = tuple(self._present_item(item) for item in self._raw_proposals)
            self._order_keys = {
                proposal.common_identity: self._order_keys[proposal.common_identity]
                for proposal in self.proposals
                if proposal.common_identity in self._order_keys
                and any(choice[1] == self._order_keys[proposal.common_identity] for choice in proposal.order_choices)
            }
            self._proposal_index = 0
            self._coverage = (
                rare_circuit_present.coverage_lines(plan, returned=len(self.proposals), **_source_words(plan))
                if packet
                else ()
            )
            self._details_built = False
            self._clear_details()
            self._set_fold_text()
            self.fold.setVisible(bool(self.proposals or self._coverage))
            if not self.proposals and packet:
                self.layout().setSpacing(4)
                self.groups[0].setText(rare_circuit_present.empty_summary(plan))
                self.groups[0].show()
                for label in self.groups[1:]:
                    label.hide()
            else:
                self._show_groups()
            if self.fold.isChecked():
                self._toggle(True)
        elif rebind and self._details_built:
            self._refresh_order_choices(force=True)
            self._refresh_actions()
            self.restore(remembered)
        for button in (*self.buttons, *self.order_buttons):
            button.setEnabled(self._actions_enabled)
        self.details_scroll.setVisible(self.fold.isChecked() and bool(self.proposals or self._coverage))

    def render_history(
        self,
        seed: rare_circuits.HistoryRouteSeed | rare_circuits.HistoryTwoOriginRouteSeed,
        packet: Mapping[str, Any] | None,
        *,
        revision: int,
        activation: int,
        state: str,
    ) -> None:
        """Use the same five facts and native fold for one immutable itinerary."""
        action_had_focus = any(button.hasFocus() for button in (*self.buttons, *self.order_buttons))
        self._actions_enabled = state == "received"
        key = ("history_route", revision, id(packet), i18n.current(), terms.current())
        self._keep_focus_in_details(action_had_focus, replacing=key != self._render_key)
        rebind = self.activation != activation
        self._history_mode = True
        self._history_revision = revision
        self.activation = activation
        self.title.setText(
            tr("Trajet rare préparé · deux achats puis vente")
            if isinstance(seed, rare_circuits.HistoryTwoOriginRouteSeed)
            else tr("Trajet rare préparé · A → B")
        )
        self.history_return.show()
        self.notice.setText(
            tr("Ancien résultat du {0} · actualisation en cours ; il garde son vaisseau et ses prix.").format(
                _stamp(packet.get("computed_at"))
            )
            if packet and state == "pending"
            else tr("Ancien résultat du {0} · actualisation impossible ; il garde son vaisseau et ses prix.").format(
                _stamp(packet.get("computed_at"))
            )
            if packet and state == "error"
            else tr("Évaluation du {0} · relevés datés, non garantis.").format(_stamp(packet.get("computed_at")))
            if packet and state == "received"
            else tr("Évaluation de ce trajet avec la source sélectionnée en cours…")
            if state == "pending"
            else tr("Lecture de ce trajet impossible ; ses ports et marchandises sont conservés.")
            if state == "error"
            else tr("En attente de réception de la source sélectionnée pour ce trajet.")
        )
        if key != self._render_key:
            self._cancel_scroll_restore()
            self._render_key = key
            self._order_keys = {}
            self._raw_proposals = ()
            self.proposals = (rare_circuit_present.present_history_route(packet or {}, seed),)
            self._proposal_index = 0
            self._coverage = ()
            self._details_built = False
            self._clear_details()
            self._show_groups()
            self._set_fold_text()
            self.fold.show()
            if self.fold.isChecked():
                self._toggle(True)
        elif rebind and self._details_built:
            self._refresh_actions()
        for button in (*self.buttons, *self.order_buttons):
            button.setEnabled(self._actions_enabled)
        self.details_scroll.setVisible(self.fold.isChecked())

    def _set_fold_text(self) -> None:
        if self._history_mode:
            count = len(self.proposals[0].details) if self.proposals else 0
            self.fold.setText(
                ntr("Détails du trajet · {0} ligne", "Détails du trajet · {0} lignes", count).format(count)
            )
            self.details_scroll.setAccessibleName(self.fold.text())
            return
        ordered = self.proposals
        if self.proposals and self._proposal_index:
            index = self._proposal_index
            ordered = (self.proposals[index], *self.proposals[:index], *self.proposals[index + 1 :])
        self.fold.setText(rare_circuit_present.details_label(ordered, coverage_count=len(self._coverage)))
        self.details_scroll.setAccessibleName(self.fold.text())

    def _show_groups(self) -> None:
        proposal = self.proposals[self._proposal_index] if self.proposals else None
        self.layout().setSpacing(
            3
            if proposal is not None
            and (
                proposal.identity[0] == "basket"
                or (proposal.common_identity is not None and proposal.common_identity[0] == "tour")
            )
            else 4
        )
        for index, label in enumerate(self.groups):
            label.setText(proposal.groups[index] if proposal else "")
            label.setVisible(proposal is not None)

    def _clear_details(self) -> None:
        self.buttons = []
        self.choice_buttons = []
        self.order_buttons = []
        self._order_generation += 1
        self._order_holder = None
        self._order_common = None
        self._detail_content = None
        self._actions_holder = None
        while self.details_column.count():
            item = self.details_column.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()

    def _build_details(self) -> None:
        self._clear_details()
        self._details_built = True
        if len(self.proposals) > 1:
            holder = WrappingWidget()
            flow = FlowLayout(holder, spacing=5)
            for index, _alternative in enumerate(self.proposals):
                button = QPushButton(tr("Proposition {0}").format(index + 1))
                button.setCheckable(True)
                button.setChecked(index == self._proposal_index)
                button.installEventFilter(self)
                button.clicked.connect(lambda _checked=False, selected=index: self._choose(selected))
                self.choice_buttons.append(button)
                flow.addWidget(button)
            self.details_column.addWidget(holder)
        self._render_detail_content()

    def _remove_detail_widget(self, widget: QWidget | None) -> None:
        if widget is not None:
            self.details_column.removeWidget(widget)
            widget.hide()
            widget.deleteLater()

    def _render_detail_content(self) -> None:
        self._refresh_order_choices()
        self._remove_detail_widget(self._detail_content)
        holder = WrappingWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(5)
        proposal = self.proposals[self._proposal_index] if self.proposals else None
        for text in (*(proposal.details if proposal else ()), *self._coverage):
            column.addWidget(_label(text))
        self._detail_content = holder
        self.details_column.insertWidget(
            (1 if self.choice_buttons else 0) + (1 if self._order_holder is not None else 0), holder
        )
        holder.show()
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        focused = next((index for index, button in enumerate(self.buttons) if button.hasFocus()), None)
        self._remove_detail_widget(self._actions_holder)
        self.buttons = []
        holder = WrappingWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(5)
        proposal = self.proposals[self._proposal_index] if self.proposals else None
        epoch = None
        if proposal is not None and proposal.common_identity is not None:
            self._order_epoch += 1
            epoch = self._order_epoch
        history_seed = (
            proposal.identity[2]
            if proposal is not None and len(proposal.identity) == 3 and proposal.identity[:2] == ("history_route", 2)
            else None
        )
        for port in proposal.ports if proposal else ():
            buttons = WrappingWidget()
            flow = FlowLayout(buttons, spacing=5)
            title = tr("{0} · {1}").format(port.station_name, port.system_name)
            history_index = rare_circuit_present.history_route_port_index(port, history_seed)
            if history_index is not None:
                title = tr("{0} · {1}").format(rare_circuit_present.history_route_stop_label(history_index), title)
            elif port.reference is not None:
                title = (
                    tr("Achat {0} : {1} · {2}.").format(port.reference, port.station_name, port.system_name)
                    if port.side == "buy"
                    else tr("Vente B : {0} · {1}.").format(port.station_name, port.system_name)
                )
            column.addWidget(_label(title))
            for action in ("open", "copy"):
                word = (
                    (tr("Ouvrir le système d'achat") if port.side == "buy" else tr("Ouvrir le système de vente"))
                    if action == "open"
                    else (
                        tr("Copier le nom du système d'achat")
                        if port.side == "buy"
                        else tr("Copier le nom du système de vente")
                    )
                )
                if history_index is None and port.reference is not None and port.side == "buy":
                    word = (
                        tr("Ouvrir le système d'achat {0}")
                        if action == "open"
                        else tr("Copier le nom du système d'achat {0}")
                    ).format(port.reference)
                button = QPushButton(word)
                button.setEnabled(self._actions_enabled)
                if history_index is not None:
                    button.setAccessibleName(
                        tr("{0} · {1}").format(rare_circuit_present.history_route_stop_label(history_index), word)
                    )
                button.installEventFilter(self)
                activation = self.activation
                identity = proposal.identity
                button.clicked.connect(
                    lambda _checked=False, token=activation, identity=identity, port=port, action=action, epoch=epoch: (
                        self._activate_current(token, identity, port, action, epoch)
                    )
                )
                self.buttons.append(button)
                flow.addWidget(button)
            column.addWidget(buttons)
        self._actions_holder = holder
        self.details_column.addWidget(holder)
        holder.setVisible(bool(proposal and proposal.ports))
        if focused is not None and focused < len(self.buttons):
            self.buttons[focused].setFocus(Qt.FocusReason.OtherFocusReason)

    def bind_order_keys(self, keys: Mapping[tuple[Any, ...], rare_circuit_present.OrderKey]) -> None:
        """Bind only the RAM choices of the reading about to be shown."""
        self._order_keys = dict(keys)

    def _present_item(self, item: Mapping[str, Any]) -> rare_circuit_present.Proposal:
        proposal = rare_circuit_present.present(item, **_source_words(item))
        selected = self._order_keys.get(proposal.common_identity)
        for index, key, _label_text in proposal.order_choices:
            if selected == key and index:
                return rare_circuit_present.present(item, **_source_words(item), order_index=index)
        return proposal

    def _refresh_order_choices(self, *, force: bool = False) -> None:
        proposal = self.proposals[self._proposal_index] if self.proposals else None
        common = proposal.common_identity if proposal else None
        if not force and common == self._order_common:
            return
        focused = next((index for index, button in enumerate(self.order_buttons) if button.hasFocus()), None)
        self._remove_detail_widget(self._order_holder)
        self._order_holder = None
        self.order_buttons = []
        self._order_common = common
        self._order_generation += 1
        if proposal is None or not proposal.order_choices:
            return
        holder = WrappingWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(_label(tr("Ordre des achats")))
        buttons = WrappingWidget()
        flow = FlowLayout(buttons, spacing=5)
        activation, generation = self.activation, self._order_generation
        for _index, key, label in proposal.order_choices:
            button = QPushButton(label)
            button.setEnabled(self._actions_enabled)
            button.setCheckable(True)
            button.setChecked(key == proposal.selected_order_key)
            button.installEventFilter(self)
            button.clicked.connect(
                lambda _checked=False, token=activation, common=common, key=key, generation=generation: (
                    self._change_order(token, common, key, generation) if callable(self._change_order) else None
                )
            )
            self.order_buttons.append(button)
            flow.addWidget(button)
        column.addWidget(buttons)
        self._order_holder = holder
        self.details_column.insertWidget(1 if self.choice_buttons else 0, holder)
        if focused is not None and focused < len(self.order_buttons):
            self.order_buttons[focused].setFocus(Qt.FocusReason.OtherFocusReason)

    def choose_order(self, common: tuple[Any, ...], key: rare_circuit_present.OrderKey, generation: int) -> bool:
        proposal = self.proposals[self._proposal_index] if self.proposals else None
        if (
            generation != self._order_generation
            or proposal is None
            or proposal.common_identity != common
            or not any(choice[1] == key for choice in proposal.order_choices)
        ):
            return False
        if proposal.selected_order_key == key:
            for button, choice in zip(self.order_buttons, proposal.order_choices, strict=False):
                button.setChecked(choice[1] == key)
            return False
        remembered = self.reading()
        self._cancel_scroll_restore()
        self._order_epoch += 1
        self._order_keys[common] = key
        views = list(self.proposals)
        views[self._proposal_index] = self._present_item(self._raw_proposals[self._proposal_index])
        self.proposals = tuple(views)
        self._show_groups()
        if self._details_built:
            self._render_detail_content()
        for button, choice in zip(self.order_buttons, self.proposals[self._proposal_index].order_choices, strict=False):
            button.setChecked(choice[1] == key)
        self._set_fold_text()
        self.restore(remembered)
        return True

    def _activate_current(
        self,
        token: int,
        identity: tuple[Any, ...],
        port: rare_circuit_present.PortAction,
        action: str,
        epoch: int | None,
    ) -> None:
        if epoch is None or epoch == self._order_epoch:
            self._activate(token, identity, port, action)

    def _choose(self, index: int) -> None:
        if 0 <= index < len(self.proposals):
            self._cancel_scroll_restore()
            focused = next((button for button in self.choice_buttons if button.hasFocus()), None)
            self._proposal_index = index
            self._show_groups()
            if not self._details_built:
                self._build_details()
            else:
                self._render_detail_content()
            for choice, button in enumerate(self.choice_buttons):
                button.setChecked(choice == index)
            self._set_fold_text()
            if focused is not None:
                focused.setFocus(Qt.FocusReason.OtherFocusReason)


@dataclass(slots=True)
class _Reading:
    packet: dict[str, Any]
    fold: bool = False
    scroll: int = 0
    proposal_index: int = 0
    order_keys: dict[tuple[Any, ...], rare_circuit_present.OrderKey] = field(default_factory=dict)


def _source_words(proposal: Mapping[str, Any]) -> dict[str, str]:
    """Resolve P1's display labels at the window boundary, without importing Qt into the presenter."""
    payload = rare_circuit_present.proposal_payload(proposal)
    context = (
        payload[1].get("source_context") or {}
        if payload is not None
        else proposal.get("source_context") or {}
        if "circuit" not in proposal and "basket" not in proposal and "tour" not in proposal
        else {}
    )
    budget = context.get("future_budget")
    if not isinstance(budget, Mapping):
        return {}
    mode = budget.get("mode")
    return {
        "role_label": tr(ROLE_LABELS.get(budget.get("role_key"), "source inconnue")),
        "mode_label": tr("ancien calcul automatique")
        if mode == "automatic"
        else tr(MODE_LABELS.get(mode, "source inconnue")),
        "mode_short": tr(SHORT_MODES.get(mode, "source inconnue")),
    }


def remote_context_key(
    address: Any, navigation: tuple[Any, ...], stamp: Any, mode: str, market_selection_stamp: Any
) -> tuple[Any, ...] | None:
    """Match remote ownership without EDDN epochs or local market revisions."""
    if (
        type(address) is not int
        or address <= 0
        or type(stamp) is not tuple
        or type(navigation) is not tuple
        or not isinstance(market_selection_stamp, str)
        or not 0 < len(market_selection_stamp) <= 128
    ):
        return None
    if mode == "session" and len(stamp) == 9:
        role_revision = None
    elif mode == "role" and len(stamp) == 11:
        role_revision = stamp[8]
    else:
        return None
    return address, navigation, mode, stamp[:6], stamp[7], role_revision, market_selection_stamp


class RareCircuitController:
    """Admit only the current request; unrelated guide failures never own it."""

    def __init__(self, sheet: Any) -> None:
        self.sheet = sheet
        self.engine = sheet.engine
        self.main = sheet.main
        self.panel = RareCircuitPanel(
            self.activate,
            change_source=self._select_source,
            configure=self._configure,
            change_order=self.select_order,
            discard_history=self.discard_history,
        )
        self._cache: OrderedDict[tuple[Any, ...], _Reading] = OrderedDict()
        self._stopped = False
        self._automatic_cancel = Event()
        self._history_cancel = Event()
        self._shown: _Reading | None = None
        self._shown_address: int | None = None
        self._shown_key: tuple[Any, ...] | None = None
        self._capture: tuple[Any, ...] | None = None
        self._pending: tuple[Any, ...] | None = None
        self._failed: tuple[Any, ...] | None = None
        self._failed_key: tuple[Any, ...] | None = None
        self._attempt_key: tuple[Any, ...] | None = None
        self._failure_at: float | None = None
        self._failure_navigation: tuple[Any, ...] | None = None
        self._failure_timer = QTimer(self.panel)
        self._failure_timer.setSingleShot(True)
        self._failure_timer.timeout.connect(self.sync)
        self._automatic_received = False
        self._seq = 0
        self._activation = 0
        self._delay_key: tuple[Any, ...] | None = None
        self._delay_deadline = 0.0
        self._delay_elapsed = False
        self._delay_checking = False
        self._delay_timer = QTimer(self.panel)
        self._delay_timer.setSingleShot(True)
        self._delay_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._delay_timer.timeout.connect(self._delay_timeout)
        self.panel._on_hidden = self._reset_delay
        self._guard_retry_request: tuple[Any, ...] | None = None
        self._guard_retry: tuple[Any, ...] | None = None
        self._guard_retry_timer = QTimer(self.panel)
        self._guard_retry_timer.setSingleShot(True)
        self._guard_retry_timer.timeout.connect(self._retry_guard_refusal)
        self._version_retry_used = False
        self._version_retry_identity: tuple[int, int] | None = None
        self._version_retry_remote: bool | None = None
        self._version_retry_frame: tuple[Any, ...] | None = None
        self._version_retry_remote_revision: int | None = None
        self._remote_identity: tuple[Any, ...] | None = None
        self._remote_reading: dict[str, Any] | None = None
        self._remote_cache: OrderedDict[tuple[Any, ...], tuple[Any, int, bool, str | None]] = OrderedDict()
        self._remote_cache_current: tuple[Any, ...] | None = None
        self._remote_attempts = 0
        self._remote_failed = False
        self._remote_reason: str | None = None
        self._remote_revision = 0
        self._rarity_verification = None
        self._remote_retry_requested = False
        self._remote_user_retry = False
        self._remote_terminal_generation: Any = None
        self._remote_verify_inflight = False
        self._deferred_nearby_center: int | None = None
        self._history_seed: rare_circuits.HistoryRouteSeed | rare_circuits.HistoryTwoOriginRouteSeed | None = None
        self._history_revision = 0
        self._history_seq = 0
        self._history_activation = 0
        self._history_capture: tuple[Any, ...] | None = None
        self._history_pending: tuple[Any, ...] | None = None
        self._history_failed: tuple[Any, ...] | None = None
        self._history_shown: _Reading | None = None
        self._history_key: tuple[Any, ...] | None = None
        self._history_retry_identity: tuple[Any, ...] | None = None
        self._history_retry: tuple[Any, ...] | None = None
        self._history_retry_timer = QTimer(self.panel)
        self._history_retry_timer.setSingleShot(True)
        self._history_retry_timer.timeout.connect(self._retry_history_guard_refusal)
        self._history_version_retry_used = False
        self._history_version_retry_identity: tuple[int, int] | None = None
        self.panel.destroyed.connect(self.stop)

    def stop(self, *_args: Any) -> None:
        """Retire both RAM-only owners before their worker is joined."""
        if self._stopped:
            return
        self._stopped = True
        self._failure_timer.stop()
        self._automatic_cancel.set()
        self._remote_identity = None
        self._remote_reading = None
        self._remote_cache.clear()
        self._remote_cache_current = None
        self._history_cancel.set()
        sellers = getattr(self.sheet, "rare_sellers", None)
        if sellers is not None:
            sellers.stop()
        self._automatic_received = False
        self._activation += 1
        self._history_activation += 1
        release = getattr(self.main, "_release_nearby_owner", None)
        if callable(release):
            release(self.sheet.key)

    def nearby_retired(self, center: int) -> None:
        """Forget cached plans for an evicted nearby centre without starting work."""
        for key in tuple(self._cache):
            if key[0] == center:
                self._cache.pop(key, None)

    def verify_remote_rarity(self, key, window_id) -> None:
        """Keep the dated route while this capture window is checked by the ordinary worker."""
        if self._stopped or key != self._remote_identity or self._remote_reading is None:
            return
        request = key, window_id
        if self._rarity_verification == request or self._remote_verify_inflight or self._remote_retry_requested:
            return
        self._rarity_verification = request
        self._remote_verify_inflight = True
        self._remote_failed = False
        self._remote_attempts = 0
        self._remote_retry_requested = True
        self.sheet.set_remote_verification(key, "pending")
        QTimer.singleShot(0, self._sync_automatic)

    def retire_changed_remote(self, expected_key: tuple[Any, ...]) -> bool:
        """Revoke the current remote quote after an exact contradictory receipt."""
        if self._stopped or expected_key != self._remote_identity or self._remote_reading is None:
            return False
        stamp = getattr(self.engine, "rare_circuit_context_stamp", None)
        mode = getattr(self.engine, "rare_plan_source", "session")
        address, _name = self.sheet._physical_target()
        selection = getattr(self.main, "_market_selection_stamp", None)
        key = self._remote_key(address, stamp, mode, selection)
        if key is not None and key != expected_key:
            return False
        self._remote_revision += 1
        self._version_retry_identity = None
        self._version_retry_remote = None
        self._version_retry_frame = None
        self._version_retry_remote_revision = None
        self._remote_cache.clear()
        self._remote_reading = None
        self._remote_failed = True
        self._remote_reason = "remote_quote_changed"
        self._remote_attempts = 2
        self._remote_retry_requested = False
        self._remote_user_retry = False
        self._remote_verify_inflight = False
        receiver = getattr(self.sheet, "receive_remote_rare", None)
        visible_remote = getattr(self.sheet, "_remote_rare", None)
        owns_visible = visible_remote is None or (
            isinstance(visible_remote, tuple) and len(visible_remote) == 2 and visible_remote[0] == expected_key
        )
        if callable(receiver) and owns_visible:
            receiver(None, address, stamp)
        failed = getattr(self.sheet, "remote_rare_failed", None)
        if callable(failed) and key == expected_key:
            failed("remote_quote_changed", address, stamp)
        self._update_retry_button()
        return True

    def _update_retry_button(self) -> None:
        button = getattr(self.sheet, "rare_retry_button", None)
        if button is None:
            return
        empty = self._remote_reading is not None and self._remote_reading.get("status") == "empty"
        candidate = getattr(self.sheet, "_guide_candidate", None)
        chosen = candidate.get("chosen_activities") if isinstance(candidate, Mapping) else None
        selected = not chosen or "sell_rare_goods" in chosen
        personal_waiting = getattr(self.sheet, "_personal_remote_waiting", lambda: False)()
        available = (
            (selected or personal_waiting)
            and self._remote_identity is not None
            and (self._remote_failed or empty or self._remote_user_retry or personal_waiting)
        )
        button.setVisible(available)
        button.setEnabled(available and self._pending is None and not self._remote_user_retry)
        toggle = getattr(self.sheet, "rare_tools_toggle", None)
        if toggle is not None:
            toggle.setText(
                tr("Circuit détaillé et vendeurs (2) · recherche locale à relancer")
                if available and not toggle.isChecked()
                else tr("Circuit détaillé et vendeurs (2)")
            )

    def retry_remote(self, *_args: Any) -> None:
        """Request one explicit local retry without reviving revoked evidence."""
        if self._stopped or not self._visible() or self._history_active() or self._pending is not None:
            return
        empty = self._remote_reading is not None and self._remote_reading.get("status") == "empty"
        personal_waiting = getattr(self.sheet, "_personal_remote_waiting", lambda: False)()
        if not (self._remote_failed or empty or personal_waiting) or self._remote_user_retry:
            return
        source = self._source_context()
        address, _name = self.sheet._physical_target()
        if source is None or address is None:
            return
        stamp, semantic, mode = source
        selection = getattr(self.main, "_market_selection_stamp", None)
        if semantic is None or self._remote_key(address, stamp, mode, selection) != self._remote_identity:
            return
        if not self._eddn_action_admitted(stamp):
            return
        self._remote_revision += 1
        self._remote_failed = False
        self._remote_attempts = 0
        self._remote_retry_requested = True
        self._remote_user_retry = True
        if self._remote_reading is not None and self._remote_reading.get("status") != "empty":
            self._remote_verify_inflight = True
            verification = getattr(self.sheet, "set_remote_verification", None)
            if callable(verification):
                verification(self._remote_identity, "pending")
        navigation = (address, self.sheet._document_navigation, self._navigation())
        if self._failure_navigation == navigation:
            self._failure_navigation = self._failure_at = None
            self._failed = self._failed_key = None
            self._failure_timer.stop()
        self._sync_automatic()
        self._update_retry_button()

    def nearby_changed(self, center: int) -> None:
        """Admit one changed local menu only for its physical destination."""
        if self._stopped:
            return
        if self._history_seed is not None and self._history_seed.sale_key[0] == center:
            self._deferred_nearby_center = center
        if self.sheet._physical_target()[0] == center:
            self._sync_automatic()

    def _select_source(self, mode: str) -> None:
        if self._stopped:
            return
        self.engine.select_rare_plan_source(mode)
        self.sync()

    def _configure(self, anchor: QWidget) -> None:
        if self._stopped:
            return
        self.main.open_profile_editor(anchor=anchor, roles=True)

    def _source_context(self) -> tuple[Any, Any, str] | None:
        """Capture opaque RAM keys coherently, including the explicit pending None."""
        stamp = getattr(self.engine, "rare_circuit_context_stamp", None)
        semantic = getattr(self.engine, "rare_circuit_semantic_key", stamp)
        mode = getattr(self.engine, "rare_plan_source", "session")
        if stamp != getattr(self.engine, "rare_circuit_context_stamp", None):
            return None
        return stamp, semantic, mode

    def _remote_key(self, address: Any, stamp: Any, mode: str, selection: Any) -> tuple[Any, ...] | None:
        """Keep user inputs and source generation, but not EDDN batch revisions."""
        return remote_context_key(
            address, (self.sheet._document_navigation, self._navigation()), stamp, mode, selection
        )

    def _eddn_action_admitted(self, stamp: tuple[Any, ...]) -> bool:
        """Order the final action admission against an incoming Powerplay batch."""
        guard = getattr(self.engine, "rare_eddn_action_admitted", None)
        return bool(guard(stamp)) if callable(guard) else True

    def _visible(self) -> bool:
        return (
            not getattr(getattr(self.sheet, "main", None), "_market_strict_verification_required", False)
            and getattr(self.sheet, "_history_guide_preview", None) is None
            and self.sheet.isVisible()
            and self.sheet.facet() == "todo"
        )

    def _navigation(self) -> tuple[Any, ...]:
        """Guard the captured physical target with native RAM only at admission."""
        return (
            self.sheet.follow_current,
            self.sheet.followed,
            self.engine.activity_snapshot().context.address if self.sheet.follow_current else None,
        )

    def _save(self) -> None:
        if self._shown is not None and not self.panel._history_mode:
            self._shown.fold, self._shown.scroll = self.panel._reading_to_remember()
            self._shown.proposal_index = self.panel._proposal_index
            self._shown.order_keys = dict(self.panel._order_keys)

    def _nearby_view_state(self, address: int) -> tuple[bool, int, Any, bool, dict[Any, Any]] | None:
        """Capture the current reading before a nearby update replaces its data."""
        if self._history_active() or self._shown is None or self._shown_address != address:
            return None
        self._save()
        focus = QApplication.focusWidget()
        focus_in_details = focus is self.panel.details_scroll or (
            focus is not None and self.panel.details_scroll.isAncestorOf(focus)
        )
        index = self.panel._proposal_index
        identity = self.panel.proposals[index].identity if 0 <= index < len(self.panel.proposals) else None
        return self._shown.fold, self._shown.scroll, identity, focus_in_details, dict(self._shown.order_keys)

    def _restore_nearby_view(self, reading: _Reading, state: tuple[bool, int, Any, bool, dict[Any, Any]]) -> None:
        folded, scroll, identity, focus_in_details, _orders = state
        index = next((i for i, item in enumerate(self.panel.proposals) if item.identity == identity), 0)
        if index:
            self.panel._choose(index)
        reading.fold, reading.scroll, reading.proposal_index = folded, scroll, index
        self.panel.restore((folded, scroll))
        if focus_in_details and folded and self.panel.details_scroll.isVisible():
            self.panel.details_scroll.setFocus(Qt.FocusReason.OtherFocusReason)

    def _delay_identity(self) -> tuple[Any, ...] | None:
        address, _name = self.sheet._physical_target()
        if address is None:
            return None
        mode = getattr(self.engine, "rare_plan_source", "session")
        if mode == "session":
            choice = getattr(self.engine, "estimate_ship_stamp", ())[:2]
        else:
            role_stamp = getattr(self.engine, "role_context_stamp", None)
            choice = role_stamp(("rare_goods",)) if callable(role_stamp) else None
        return (
            address,
            self.sheet._document_navigation,
            self._navigation(),
            mode,
            choice,
            i18n.current(),
            terms.current(),
            self._capture[6] if self._capture is not None and len(self._capture) > 6 else None,
        )

    def _reset_delay(self) -> None:
        self._delay_timer.stop()
        self._delay_key = None
        self._delay_elapsed = False

    def _delay_timeout(self) -> None:
        if self._stopped or self._delay_key is None:
            return
        if not self._visible() or self._history_active():
            self._reset_delay()
            return
        if self._delay_identity() != self._delay_key:
            self._reset_delay()
            return
        remaining = self._delay_deadline - monotonic()
        if remaining > 0:
            self._delay_timer.start(max(1, int(remaining * 1000) + 1))
            return
        self._delay_elapsed = True
        if self._visible() and not self._history_active():
            eddn_state = getattr(self.engine, "rare_eddn_state", "ready")
            personal_state = getattr(self.engine, "rare_personal_state", "ready")
            if personal_state == "error":
                eddn_state = "error"
            elif personal_state == "pending" and eddn_state == "ready":
                eddn_state = "pending"
            if eddn_state == "error":
                self._render(self._shown.packet if self._shown else None, activation=self._activation, state="error")
                return
            state = "checking" if eddn_state == "pending" or self._delay_checking else "pending"
            self._render(self._shown.packet if self._shown else None, activation=self._activation, state=state)

    def _start_delay(self) -> None:
        identity = self._delay_identity()
        if identity is not None and identity != self._delay_key:
            self._reset_delay()
            self._delay_key = identity
            self._delay_deadline = monotonic() + DELAY_SECONDS
            self._delay_timer.start(int(DELAY_SECONDS * 1000))

    def _retry_guard_refusal(self) -> None:
        if self._stopped:
            return
        retry, self._guard_retry = self._guard_retry, None
        if retry is None:
            return
        request, frame, source = retry
        if (
            self._capture != frame
            or self.sheet._document_navigation != frame[1]
            or self._navigation() != frame[5]
            or (request is not None and (self._pending != frame or self._seq != request[0]))
        ):
            return
        if self._source_context() != source:
            self.sync()

    def _schedule_guard_recheck(
        self, request: tuple[Any, ...] | None, frame: tuple[Any, ...], source: tuple[Any, ...]
    ) -> None:
        identity = request if request is not None else ("cache", frame)
        if self._guard_retry_request != identity:
            self._guard_retry_request = identity
            self._guard_retry = (request, frame, source)
            self._guard_retry_timer.start(0)

    def _render(self, packet: Mapping[str, Any] | None, *, activation: int, state: str) -> None:
        self._automatic_received = state == "received" and not self._history_active()
        self._delay_checking = state == "checking"
        if self._history_active():
            self._reset_delay()
            return
        if state in {"pending", "checking"}:
            self._start_delay()
            if self._delay_elapsed:
                state = "checking_delayed" if state == "checking" else "delayed"
        else:
            self._reset_delay()
        self.panel.bind_order_keys(self._shown.order_keys if self._shown is not None else {})
        self.panel.render(packet, activation=activation, state=state)
        sellers = getattr(self.sheet, "rare_sellers", None)
        if sellers is not None:
            sellers.sync()

    def select_order(
        self, token: int, common: tuple[Any, ...], key: rare_circuit_present.OrderKey, generation: int
    ) -> None:
        """Change only a received sequence after the existing RAM admission guards."""
        if (
            self._stopped
            or token != self._activation
            or not self._automatic_received
            or not self._visible()
            or self._shown is None
            or self._capture is None
            or self.sheet._document_navigation != self._capture[1]
            or self._navigation() != self._capture[5]
            or self.engine.rare_circuit_context_stamp != self._capture[2]
        ):
            return
        if self._eddn_action_admitted(self._capture[2]) and self.panel.choose_order(common, key, generation):
            self._save()

    def sync(self) -> None:
        """Keep automatic admissions separate from the single historical draft."""
        if self._stopped:
            return
        if self._history_shown is not None and self.panel._history_mode:
            self._history_shown.fold, self._history_shown.scroll = self.panel._reading_to_remember()
        self._sync_automatic()
        self._update_retry_button()
        self._sync_history()
        sellers = getattr(self.sheet, "rare_sellers", None)
        if sellers is not None:
            sellers.sync()

    def _sync_automatic(self) -> None:
        """An unchanged visible tab reuses its packet without scheduling work."""
        if self._stopped:
            return
        visible = self._visible()
        self.panel.setVisible(visible)
        address, _name = self.sheet._physical_target()
        lookup = getattr(self.main, "_nearby_reference", None)
        nearby = lookup(self.sheet.key, address) if callable(lookup) else None
        source = self._source_context()
        if source is None:
            self._save()
            if self._capture is not None or self._pending is not None:
                self._automatic_cancel.set()
                self._automatic_cancel = Event()
            self._seq += 1
            self._pending = self._capture = None
            if self._remote_failed:
                self._update_retry_button()
            self._version_retry_identity = None
            self._version_retry_remote = None
            self._version_retry_frame = None
            self._version_retry_remote_revision = None
            self._activation += 1
            if address != self._shown_address:
                self._shown = None
                self._shown_key = None
                self._shown_address = address
            if visible:
                self._render(self._shown.packet if self._shown else None, activation=self._activation, state="pending")
            return
        stamp, semantic, mode = source
        remote_receiver = getattr(self.sheet, "receive_remote_rare", None)
        selection_stamp = getattr(self.main, "_market_selection_stamp", None)
        remote_key = self._remote_key(address, stamp, mode, selection_stamp) if callable(remote_receiver) else None
        # A completed reading can be reused across source-mode epochs only if its
        # semantic inputs and the entire EDDN guard remain unchanged.  Strict
        # request/receiver admission still uses remote_key and the current stamp.
        reuse_key = (
            (address, semantic, selection_stamp, stamp[-1]) if remote_key is not None and semantic is not None else None
        )
        restored_failure = False
        if remote_key != self._remote_identity:
            if (
                self._remote_cache_current is not None
                and self._pending is None
                and not self._remote_retry_requested
                and (self._remote_reading is not None or self._remote_failed)
            ):
                self._remote_cache[self._remote_cache_current] = (
                    deepcopy(self._remote_reading),
                    self._remote_attempts,
                    self._remote_failed,
                    self._remote_reason,
                )
                self._remote_cache.move_to_end(self._remote_cache_current)
                while len(self._remote_cache) > CACHE_LIMIT:
                    self._remote_cache.popitem(last=False)
            self._remote_identity = remote_key
            self._remote_reading = None
            self._remote_cache_current = reuse_key
            self._remote_attempts = 0
            self._remote_failed = False
            self._remote_reason = None
            self._remote_retry_requested = False
            self._remote_user_retry = False
            self._remote_terminal_generation = None
            self._remote_verify_inflight = False
            if callable(remote_receiver):
                remote_receiver(None, address, stamp)
            retained_remote = self._remote_cache.get(reuse_key) if reuse_key is not None else None
            if retained_remote is not None:
                reading, self._remote_attempts, self._remote_failed, self._remote_reason = retained_remote
                self._remote_reading = deepcopy(reading)
                restored_failure = self._remote_failed
                self._remote_terminal_generation = stamp[6]
                self._remote_cache.move_to_end(reuse_key)
        elif (
            semantic is not None
            and self._remote_terminal_generation is not None
            and stamp[6] != self._remote_terminal_generation
            and (self._remote_failed or self._remote_reading is not None)
        ):
            self._remote_verify_inflight = (
                self._remote_reading is not None and self._remote_reading.get("status") != "empty"
            )
            verification = getattr(self.sheet, "set_remote_verification", None)
            if self._remote_verify_inflight and callable(verification):
                verification(remote_key, "pending")
            self._remote_failed = False
            self._remote_attempts = 0
            self._remote_retry_requested = True
            self._remote_terminal_generation = stamp[6]
        nearby_epoch = nearby.epoch if nearby is not None else None
        nearby_key = nearby.content_key if nearby is not None else None
        frame = (address, self.sheet._document_navigation, stamp, i18n.current(), terms.current(), self._navigation())
        if nearby is not None:
            frame += (nearby_epoch,)
        if callable(remote_receiver):
            frame += (selection_stamp,)
        if frame != self._capture:
            self._save()
        self.panel.receive_source(mode)
        arrange = getattr(self.sheet, "arrange_advice_sources", None)
        if callable(arrange):
            arrange(mode)
        selector = getattr(self.sheet, "fleet_selector", None)
        if selector is not None:
            selector.receive(
                None,
                getattr(self.engine, "estimate_ship_stamp", (None,))[0],
                loading=getattr(selector, "_loading", False),
                rare_source=mode,
                failed=getattr(selector, "_failed", False),
            )
        if frame != self._capture:
            self._automatic_cancel.set()
            self._automatic_cancel = Event()
            if self._version_retry_frame is not None and self._version_retry_frame != frame:
                self._version_retry_identity = None
                self._version_retry_remote = None
                self._version_retry_frame = None
                self._version_retry_remote_revision = None
            self._capture = frame
            self._seq += 1
            self._pending = None
            if self._remote_failed:
                self._update_retry_button()
            self._activation += 1
            if address != self._shown_address:
                self._shown = None
                self._shown_key = None
                self._shown_address = address
                self.panel.fold.setChecked(False)
        if not visible:
            self._reset_delay()
            return
        if self._deferred_nearby_center == address and self._history_active():
            return
        if self._deferred_nearby_center == address:
            self._deferred_nearby_center = None
        if address is None or stamp is None:
            self._render(None, activation=self._activation, state="waiting")
            return
        if semantic is None:
            eddn_state = getattr(self.engine, "rare_eddn_state", "ready")
            if self._remote_reading is not None and self._remote_reading.get("status") != "empty":
                verification = getattr(self.sheet, "set_remote_verification", None)
                if callable(verification):
                    verification(remote_key, "failed" if eddn_state == "error" else "pending")
            same_failed_navigation = self._failure_navigation == (
                address,
                self.sheet._document_navigation,
                self._navigation(),
            )
            state = (
                "error"
                if eddn_state == "error" or same_failed_navigation
                else "checking"
                if eddn_state == "pending"
                else "pending"
            )
            self._render(self._shown.packet if self._shown else None, activation=self._activation, state=state)
            return
        if not self._remote_verify_inflight and self._remote_reading is not None:
            verification = getattr(self.sheet, "set_remote_verification", None)
            if callable(verification):
                verification(remote_key, None)
        if (
            remote_key is not None
            and self._remote_attempts >= 2
            and (self._remote_reading is None or self._remote_verify_inflight)
            and not self._remote_failed
            and self._pending != frame
            and self._version_retry_identity is None
            and not self._history_active()
        ):
            self._remote_failed = True
            self._remote_reason = "remote_unavailable"
            self._remote_user_retry = False
            self._remote_terminal_generation = stamp[6]
            remote_failed = getattr(self.sheet, "remote_rare_failed", None)
            if callable(remote_failed):
                remote_failed("remote_unavailable", address, stamp)
            verification = getattr(self.sheet, "set_remote_verification", None)
            if self._remote_verify_inflight and callable(verification):
                verification(remote_key, "failed")
        key = (address, semantic, i18n.current(), terms.current())
        if nearby_key is not None:
            key += (nearby_key,)
        if callable(remote_receiver):
            key += (selection_stamp,)
        navigation = (address, self.sheet._document_navigation, self._navigation())
        attempt_key = (navigation, key)
        if attempt_key != self._attempt_key:
            self._attempt_key = attempt_key
            self._version_retry_used = False
            self._version_retry_identity = None
            self._version_retry_remote = None
            self._version_retry_frame = None
            self._version_retry_remote_revision = None
        cached = self._cache.get(key)
        needs_remote = (
            remote_key is not None
            and (self._remote_reading is None or self._remote_retry_requested or self._remote_verify_inflight)
            and self._remote_attempts < 2
            and not self._remote_failed
            and not self._history_active()
        )
        if self._version_retry_identity is not None and self._version_retry_remote_revision != self._remote_revision:
            self._version_retry_identity = None
            self._version_retry_remote = None
            self._version_retry_frame = None
            self._version_retry_remote_revision = None
        if self._version_retry_identity is not None:
            needs_remote = self._version_retry_remote is True
        if cached is not None and needs_remote:
            cached = None
        if cached is not None:
            if not self._eddn_action_admitted(stamp):
                self._render(self._shown.packet if self._shown else None, activation=self._activation, state="checking")
                self._schedule_guard_recheck(None, frame, source)
                return
            changed = self._shown is not cached or self._shown_key != key
            retained = self._nearby_view_state(address) if changed and nearby is not None else None
            if retained is not None:
                cached.order_keys = retained[4]
            self._shown, self._shown_key, self._shown_address = cached, key, address
            self._failed = self._failed_key = None
            self._failure_at = self._failure_navigation = None
            self._cache.move_to_end(key)
            if (
                remote_key is not None
                and self._remote_reading is not None
                and not self._remote_failed
                and not self._history_active()
            ):
                remote_receiver(deepcopy(self._remote_reading), address, stamp)
            elif restored_failure and self._remote_reason:
                remote_failed = getattr(self.sheet, "remote_rare_failed", None)
                if callable(remote_failed):
                    remote_failed(self._remote_reason, address, stamp)
            self._render(cached.packet, activation=self._activation, state="received")
            if changed and not self._history_active():
                if retained is not None:
                    self._restore_nearby_view(cached, retained)
                else:
                    if cached.proposal_index:
                        self.panel._choose(cached.proposal_index)
                    self.panel.restore((cached.fold, cached.scroll))
            return
        packet = self._shown.packet if self._shown is not None else None
        if self._failed_key == attempt_key:
            self._failed = frame
            self._render(packet, activation=self._activation, state="error")
            return
        if self._failure_navigation == navigation and self._failure_at is not None:
            remaining = self._failure_at + FAILURE_RETRY_SECONDS - monotonic()
            if remaining > 0:
                self._render(packet, activation=self._activation, state="error")
                if not self._failure_timer.isActive():
                    self._failure_timer.start(max(1, int(remaining * 1000) + 1))
                return
        self._failed = None
        self._render(packet, activation=self._activation, state="pending")
        if self._pending == frame:
            return
        if self._version_retry_identity is not None and self._history_active():
            return
        if getattr(self.main, "quitting", False) or getattr(self.main, "_rare_stopping", False):
            return
        expected_identity = self._version_retry_identity
        if expected_identity is not None:
            stopped = getattr(self.engine, "stop_event", None)
            if stopped is not None and stopped.is_set():
                return
            if not self._eddn_action_admitted(stamp):
                self._schedule_guard_recheck(None, frame, source)
                return
        self._version_retry_identity = None
        self._version_retry_remote = None
        self._version_retry_frame = None
        self._version_retry_remote_revision = None
        self._pending = frame
        self._seq += 1
        request = (self._seq, self.sheet._document_navigation, address)
        cancel_signal = self._automatic_cancel
        include_remote = needs_remote
        remote_revision = self._remote_revision
        if include_remote:
            self._remote_attempts += 1
            self._remote_retry_requested = False

        def compute() -> Any:
            try:
                if cancel_signal.is_set():
                    raise RareReadCancelled()
                options = {"expected_database_identity": expected_identity} if expected_identity is not None else {}
                if nearby is not None:
                    options["nearby"] = nearby
                if include_remote:
                    options["include_remote"] = True
                return self.engine.rare_circuit_plan(
                    address, request=request, context_stamp=stamp, cancelled=cancel_signal.is_set, **options
                )
            except RareReadCancelled:
                return {
                    "address": address,
                    "request": request,
                    "context_stamp": stamp,
                    "nearby_epoch": nearby_epoch,
                    "nearby_content_key": nearby_key,
                    "cancelled": True,
                }
            except RareReadVersionChanged as exc:
                return {
                    "address": address,
                    "request": request,
                    "context_stamp": stamp,
                    "nearby_epoch": nearby_epoch,
                    "nearby_content_key": nearby_key,
                    "error": True,
                    "retry_database_identity": exc.database_identity,
                }
            except Exception:  # noqa: BLE001 - failures retain their own request identity
                return {
                    "address": address,
                    "request": request,
                    "context_stamp": stamp,
                    "nearby_epoch": nearby_epoch,
                    "nearby_content_key": nearby_key,
                    "error": True,
                }

        def receive(result: Any) -> None:
            if (
                self._stopped
                or cancel_signal.is_set()
                or self._capture != frame
                or self._pending != frame
                or request[0] != self._seq
                or self._navigation() != frame[5]
                or self.sheet._document_navigation != frame[1]
                or (i18n.current(), terms.current()) != frame[3:5]
            ):
                if include_remote and self._remote_identity == remote_key and self._remote_failed:
                    self._update_retry_button()
                return
            if not isinstance(result, dict) or (
                result.get("address") != address
                or result.get("request") != request
                or result.get("context_stamp") != stamp
                or result.get("semantic_key", semantic) != semantic
                or result.get("source_mode", mode) != mode
                or result.get("nearby_epoch") != nearby_epoch
                or result.get("nearby_content_key") != nearby_key
            ):
                return
            if result.get("cancelled"):
                return
            if include_remote and getattr(self.main, "_market_selection_stamp", None) != selection_stamp:
                return
            if include_remote and not result.get("error") and result.get("market_selection_stamp") != selection_stamp:
                result = {**result, "error": True}
            if self.engine.rare_circuit_context_stamp != stamp or self._source_context() != source:
                self._schedule_guard_recheck(request, frame, source)
                return
            if callable(lookup):
                current_nearby = lookup(self.sheet.key, address)
                if self.engine.rare_circuit_context_stamp != stamp or self._source_context() != source:
                    self._schedule_guard_recheck(request, frame, source)
                    return
                if (current_nearby.epoch if current_nearby is not None else None) != nearby_epoch:
                    return
            if not self._eddn_action_admitted(stamp):
                self._schedule_guard_recheck(request, frame, source)
                return
            self._pending = None
            if self._remote_failed:
                self._update_retry_button()
            if result.get("error"):
                identity = result.get("retry_database_identity")
                if (
                    not self._version_retry_used
                    and isinstance(identity, tuple)
                    and len(identity) == 2
                    and all(type(part) is int for part in identity)
                    and not getattr(self.main, "quitting", False)
                    and not getattr(self.main, "_rare_stopping", False)
                ):
                    self._version_retry_used = True
                    self._version_retry_identity = identity
                    self._version_retry_remote = include_remote
                    self._version_retry_frame = frame
                    self._version_retry_remote_revision = remote_revision
                    if self._visible() and not self._history_active():
                        self._sync_automatic()
                    return
                if include_remote and self._remote_identity == remote_key and self._remote_revision == remote_revision:
                    self._remote_failed = True
                    self._remote_reason = "remote_read_failed"
                    self._remote_user_retry = False
                    self._remote_terminal_generation = stamp[6]
                    self._remote_cache_current = reuse_key
                    remote_failed = getattr(self.sheet, "remote_rare_failed", None)
                    if callable(remote_failed):
                        remote_failed("remote_read_failed", address, stamp)
                    verification = getattr(self.sheet, "set_remote_verification", None)
                    if self._remote_verify_inflight and callable(verification):
                        verification(remote_key, "failed")
                    self._update_retry_button()
                elif include_remote and self._remote_identity == remote_key and self._remote_failed:
                    self._update_retry_button()
                self._failed = frame
                self._failed_key = attempt_key
                self._failure_at = monotonic()
                self._failure_navigation = navigation
                self._render(packet, activation=self._activation, state="error")
                return
            self._failed = self._failed_key = None
            self._failure_at = self._failure_navigation = None
            retained = self._nearby_view_state(address) if nearby is not None else None
            self._save()
            reading = _Reading(deepcopy(result))
            if retained is not None:
                reading.order_keys = retained[4]
            self._cache[key] = reading
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_LIMIT:
                self._cache.popitem(last=False)
            self._shown, self._shown_key, self._shown_address = reading, key, address
            remote_accepted = False
            if include_remote and self._remote_identity == remote_key and self._remote_revision == remote_revision:
                remote = result.get("remote_plan")
                role_owner = mode != "role" or (
                    isinstance(remote, dict)
                    and remote.get("source_kind") == "role"
                    and remote.get("ship_key") is None
                    and isinstance(semantic, tuple)
                    and len(semantic) > 1
                    and remote.get("role_identity") == semantic[1]
                )
                partial_purchase = (
                    isinstance(remote, dict)
                    and remote.get("status") == "unavailable"
                    and isinstance(remote.get("purchase"), Mapping)
                    and bool(remote["purchase"])
                    and isinstance(remote.get("departure"), Mapping)
                    and remote["departure"].get("system_address") == address
                    and remote.get("power") == stamp[1]
                    and (
                        (mode == "session" and remote.get("ship_key") is not None)
                        or (
                            mode == "role"
                            and remote.get("source_kind") == "role"
                            and remote.get("ship_key") is None
                            and isinstance(semantic, tuple)
                            and len(semantic) > 1
                            and remote.get("role_identity") == semantic[1]
                        )
                    )
                    and isinstance(remote.get("source_at"), str)
                    and 0 < len(remote["source_at"]) <= 64
                )
                role_budget_refusal = (
                    mode == "role"
                    and role_owner
                    and isinstance(remote, dict)
                    and remote.get("status") == "unavailable"
                    and any(
                        reason in (remote.get("reasons") or ())
                        for reason in ("future_budget_unknown", "future_budget_invalid", "future_budget_zero")
                    )
                    and isinstance(remote.get("departure"), Mapping)
                    and remote["departure"].get("system_address") == address
                    and remote.get("power") == stamp[1]
                    and isinstance(remote.get("source_at"), str)
                )
                if (
                    role_owner
                    and isinstance(remote, dict)
                    and (remote.get("status") != "unavailable" or partial_purchase or role_budget_refusal)
                ):
                    self._remote_reading = deepcopy(remote)
                    self._remote_failed = False
                    self._remote_reason = None
                    remote_accepted = True
                else:
                    self._remote_failed = True
                    reasons = remote.get("reasons") if isinstance(remote, dict) else None
                    allowed = {"remote_deadline", "remote_read_failed", "remote_ship_unavailable"}
                    reason = next((item for item in reasons or () if item in allowed), "remote_unavailable")
                    self._remote_reason = reason
                    remote_failed = getattr(self.sheet, "remote_rare_failed", None)
                    if callable(remote_failed):
                        remote_failed(reason, address, stamp)
                self._remote_cache_current = reuse_key
                self._remote_user_retry = False
                self._remote_terminal_generation = stamp[6]
                self._update_retry_button()
            elif include_remote and self._remote_identity == remote_key:
                # A revoked request may finish after its retry button was disabled.
                # It cannot admit its remote result, but the user must be able to retry.
                self._update_retry_button()
            if (
                remote_key is not None
                and self._remote_reading is not None
                and not self._remote_failed
                and not self._history_active()
            ):
                remote_receiver(deepcopy(self._remote_reading), address, stamp)
                personal_confirmation = getattr(self.sheet, "confirm_personal_remote_reading", None)
                if remote_accepted and callable(personal_confirmation):
                    personal_confirmation(remote_key)
                verification = getattr(self.sheet, "set_remote_verification", None)
                if self._remote_verify_inflight and callable(verification):
                    verification(remote_key, None)
                self._remote_verify_inflight = False
            elif self._remote_failed and self._remote_verify_inflight:
                verification = getattr(self.sheet, "set_remote_verification", None)
                if callable(verification):
                    verification(remote_key, "failed")
            self._activation += 1
            self._render(reading.packet, activation=self._activation, state="received")
            if not self._history_active():
                if retained is not None:
                    self._restore_nearby_view(reading, retained)
                else:
                    self.panel.restore((False, 0))

        request_rare = getattr(self.main, "_request_rare_view", self.main._request_view)
        request_rare(self.sheet._view("rare_circuit"), compute, receive)

    def _history_active(self) -> bool:
        return self._history_seed is not None and self.sheet._physical_target()[0] == self._history_seed.sale_key[0]

    def _schedule_history_recheck(
        self, request: tuple[Any, ...] | None, frame: tuple[Any, ...], source: tuple[Any, ...]
    ) -> None:
        identity = request if request is not None else ("history-cache", frame)
        if identity != self._history_retry_identity:
            self._history_retry_identity = identity
            self._history_retry = (request, frame, source)
            self._history_retry_timer.start(0)

    def _retry_history_guard_refusal(self) -> None:
        if self._stopped:
            return
        retry, self._history_retry = self._history_retry, None
        if retry is None:
            return
        request, frame, source = retry
        if (
            self._history_capture != frame
            or self._history_seed != frame[6]
            or self._history_revision != frame[7]
            or self.sheet._document_navigation != frame[1]
            or self._navigation() != frame[5]
            or not self._history_active()
            or not self._visible()
            or (request is not None and (self._history_pending != frame or self._history_seq != request[0]))
        ):
            return
        if self._source_context() != source:
            self.sync()

    def prepare_history(self, seed: rare_circuits.HistoryRouteSeed | rare_circuits.HistoryTwoOriginRouteSeed) -> None:
        """Replace only after the sheet has received the historical creation action."""
        if (
            self._stopped
            or not isinstance(seed, rare_circuits.HistoryRouteSeed | rare_circuits.HistoryTwoOriginRouteSeed)
            or not self._visible()
        ):
            return
        if self.sheet._physical_target()[0] != seed.sale_key[0]:
            return
        if seed == self._history_seed:
            self.sync()
            return
        self._reset_delay()
        self._save()
        self._history_cancel.set()
        self._history_seed = seed
        self._history_revision += 1
        self._history_seq += 1
        self._history_capture = self._history_pending = self._history_failed = None
        self._history_shown = None
        self._history_key = None
        self.panel.fold.setChecked(False)
        self.sync()

    def discard_history(self, revision: int) -> None:
        """Discard in RAM; an old return action cannot discard a newer draft."""
        if self._stopped or revision != self._history_revision or not self._history_active() or not self._visible():
            return
        self._history_cancel.set()
        self._history_seed = None
        self._history_revision += 1
        self._history_seq += 1
        self._history_capture = self._history_pending = self._history_failed = None
        self._history_shown = None
        self._history_key = None
        self._shown_key = None  # Restore the automatic reading, not the draft's physical scroll.
        self.sync()

    def _sync_history(self) -> None:
        if self._stopped:
            return
        seed = self._history_seed
        if seed is None:
            return
        source = self._source_context()
        revision = self._history_revision
        frame = (
            self.sheet._physical_target()[0],
            self.sheet._document_navigation,
            source,
            i18n.current(),
            terms.current(),
            self._navigation(),
            seed,
            revision,
        )
        if frame != self._history_capture:
            self._history_cancel.set()
            self._history_cancel = Event()
            if self._history_shown is not None and self.panel._history_mode:
                self._history_shown.fold, self._history_shown.scroll = self.panel._reading_to_remember()
            self._history_capture = frame
            self._history_pending = self._history_failed = None
            self._history_version_retry_used = False
            self._history_version_retry_identity = None
            self._history_seq += 1
            self._history_activation += 1
        if not self._history_active() or not self._visible() or seed is None:
            return
        packet = self._history_shown.packet if self._history_shown is not None else None

        def render(state: str) -> None:
            self.panel.render_history(seed, packet, revision=revision, activation=self._history_activation, state=state)

        if source is None or source[0] is None or source[1] is None:
            eddn_state = getattr(self.engine, "rare_eddn_state", "ready")
            render(eddn_state if eddn_state in ("pending", "error") else "waiting")
            return
        stamp, semantic, mode = source
        address = frame[0]
        key = (address, semantic, frame[3], frame[4], seed, revision)
        if self._history_key == key and self._history_shown is not None:
            if not self._eddn_action_admitted(stamp):
                render("pending")
                self._schedule_history_recheck(None, frame, source)
                return
            restore = not self.panel._history_mode
            render("received")
            if restore:
                self.panel.restore((self._history_shown.fold, self._history_shown.scroll))
            return
        if self._history_failed == frame:
            render("error")
            return
        render("pending")
        if self._history_pending == frame:
            return
        if getattr(self.main, "quitting", False) or getattr(self.main, "_rare_stopping", False):
            return
        expected_identity = self._history_version_retry_identity
        if expected_identity is not None:
            stopped = getattr(self.engine, "stop_event", None)
            if stopped is not None and stopped.is_set():
                return
            if not self._eddn_action_admitted(stamp):
                self._schedule_history_recheck(None, frame, source)
                return
        self._history_version_retry_identity = None
        self._history_pending = frame
        self._history_seq += 1
        request = (self._history_seq, frame[1], address, "history_route", revision)
        cancel_signal = self._history_cancel

        def compute() -> Any:
            try:
                if cancel_signal.is_set():
                    raise RareReadCancelled()
                options = {"expected_database_identity": expected_identity} if expected_identity is not None else {}
                return self.engine.rare_circuit_plan(
                    address,
                    request=request,
                    context_stamp=stamp,
                    history_seed=seed,
                    history_revision=revision,
                    cancelled=cancel_signal.is_set,
                    **options,
                )
            except RareReadCancelled:
                return {"address": address, "request": request, "context_stamp": stamp, "cancelled": True}
            except RareReadVersionChanged as exc:
                return {
                    "address": address,
                    "request": request,
                    "context_stamp": stamp,
                    "error": True,
                    "retry_database_identity": exc.database_identity,
                }
            except Exception:  # noqa: BLE001 - failure belongs to this exact draft request
                return {"address": address, "request": request, "context_stamp": stamp, "error": True}

        def receive(result: Any) -> None:
            if (
                self._stopped
                or cancel_signal.is_set()
                or self._history_capture != frame
                or self._history_pending != frame
                or self._history_seed != seed
                or self._history_revision != revision
                or self._history_seq != request[0]
                or self.sheet._document_navigation != frame[1]
                or self._navigation() != frame[5]
                or (i18n.current(), terms.current()) != frame[3:5]
            ):
                return
            if not isinstance(result, dict) or (
                result.get("address") != address
                or result.get("request") != request
                or result.get("context_stamp") != stamp
            ):
                return
            if result.get("cancelled"):
                return
            draft = result.get("history_draft")
            if not result.get("error") and (
                result.get("history_revision") != revision
                or result.get("semantic_key") != semantic
                or result.get("source_mode") != mode
                or not isinstance(draft, dict)
                or draft.get("seed") != seed.packet()
            ):
                return
            if self._source_context() != source:
                self._schedule_history_recheck(request, frame, source)
                return
            if not self._eddn_action_admitted(stamp):
                self._schedule_history_recheck(request, frame, source)
                return
            if result.get("error"):
                self._history_pending = None
                identity = result.get("retry_database_identity")
                if (
                    not self._history_version_retry_used
                    and isinstance(identity, tuple)
                    and len(identity) == 2
                    and all(type(part) is int for part in identity)
                    and not getattr(self.main, "quitting", False)
                    and not getattr(self.main, "_rare_stopping", False)
                ):
                    self._history_version_retry_used = True
                    self._history_version_retry_identity = identity
                    if self._history_active() and self._visible():
                        self._sync_history()
                    return
                self._history_failed = frame
                if self._visible():
                    render("error")
                return
            self._history_pending = None
            self._history_shown = _Reading(deepcopy(result))
            self._history_key = key
            self._history_activation += 1
            if self._visible():
                self.panel.render_history(
                    seed,
                    self._history_shown.packet,
                    revision=revision,
                    activation=self._history_activation,
                    state="received",
                )
                self.panel.restore((False, 0))

        request_rare = getattr(self.main, "_request_rare_view", self.main._request_view)
        request_rare(self.sheet._view("rare_history_draft"), compute, receive)

    def activate(
        self, token: int, identity: tuple[Any, ...], port: rare_circuit_present.PortAction, action: str
    ) -> None:
        """A retained button can act only for the proposal still on screen."""
        if self._stopped:
            return
        if identity and identity[0] == "history_route":
            self._activate_history(token, identity, port, action)
            return
        if (
            token != self._activation
            or not self._automatic_received
            or not self._visible()
            or self._shown is None
            or self._capture is None
            or self.sheet._document_navigation != self._capture[1]
            or self._navigation() != self._capture[5]
            or self.engine.rare_circuit_context_stamp != self._capture[2]
        ):
            return
        proposals = self.panel.proposals
        index = self.panel._proposal_index
        if (
            not 0 <= index < len(proposals)
            or proposals[index].identity != identity
            or port not in proposals[index].ports
        ):
            return
        if not self._eddn_action_admitted(self._capture[2]):
            return
        if action == "open":
            self.main.open_system(port.address, port.system_name, facet="markets", allow_enrichment=False)
        elif action == "copy":
            self.main._copy_name(port.system_name)

    def _activate_history(
        self, token: int, identity: tuple[Any, ...], port: rare_circuit_present.PortAction, action: str
    ) -> None:
        """A stale result stays readable but its port actions lose admission."""
        source = self._source_context()
        frame = self._history_capture
        if (
            not self._history_active()
            or not self._visible()
            or not self.panel._history_mode
            or token != self._history_activation
            or self._history_shown is None
            or frame is None
            or self._history_pending is not None
            or self._history_failed is not None
            or self.sheet._document_navigation != frame[1]
            or self._navigation() != frame[5]
            or source is None
            or source != frame[2]
            or source[1] is None
            or self._history_key
            != (frame[0], source[1], i18n.current(), terms.current(), self._history_seed, self._history_revision)
            or not self.panel.proposals
            or self.panel.proposals[0].identity != identity
            or port not in self.panel.proposals[0].ports
        ):
            return
        if isinstance(self._history_seed, rare_circuits.HistoryTwoOriginRouteSeed):
            index = rare_circuit_present.history_route_port_index(port, self._history_seed)
            if index is None:
                return
            draft = self._history_shown.packet.get("history_draft") or {}
            stops = [
                stop for stop in draft.get("stops", ()) if type(stop.get("index")) is int and stop["index"] == index
            ]
            if (
                len(stops) != 1
                or stops[0].get("side") != port.side
                or (stops[0].get("system_address"), stops[0].get("market_id")) != (port.address, port.market_id)
            ):
                return
        if not self._eddn_action_admitted(frame[2][0]):
            return
        if action == "open":
            self.main.open_system(port.address, port.system_name, facet="markets", allow_enrichment=False)
        elif action == "copy":
            self.main._copy_name(port.system_name)
