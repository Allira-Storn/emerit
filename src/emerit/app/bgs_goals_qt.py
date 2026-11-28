# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native, private BGS goal controls and shared post-commit acknowledgement.

The controller owns local requests and pending write handles for one window.
Panels own their drafts. Only an explicit Apply or Delete action submits a write;
neither exploration nor incoming facts changes a confirmed faction selection.
"""

from __future__ import annotations

import math
import weakref
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from emerit import bgs_goals, i18n, sheet, terms
from emerit.app import present, theme
from emerit.app.fit import FlowLayout, install_text_tips, rich
from emerit.bgs_goals import Goal, GoalContext, GoalDocument, GoalWriteReceipt, RequestContext
from emerit.i18n import N_, Nn_, ntr, tr
from emerit.msg import Msg, Term
from emerit.storage.repo import BgsGoalChanged

MODE_LABELS = {
    "avoid_conflict": N_("Éviter un conflit"),
    "prepare_conflict": N_("Préparer un conflit"),
    "favor_state": N_("Favoriser un état"),
    "resolve_state": N_("Répondre à un état reçu"),
    "observe_state": N_("Observer un état"),
    "maintain_influence": N_("Maintenir une plage d’influence"),
}
KNOWLEDGE_LABELS = {
    "rules_known": N_("Règles documentées, avec réserves"),
    "effects_only": N_("Effets documentés seulement"),
    "insufficient": N_("Connaissances insuffisantes"),
}
GROUP_LABELS = (
    N_("Conflits"),
    N_("Influence et présence"),
    N_("Économie et sécurité"),
    N_("Événements et autres états"),
)
CATALOGUE_LABELS = Nn_("État et règles connus ({count})", "États et règles connus ({count})")
OTHER_LABELS = Nn_("Autre objectif ({count})", "Autres objectifs ({count})")


@dataclass(frozen=True, slots=True)
class _Reply:
    """Carry the original admission identity even when a read or renderer fails."""

    capture: RequestContext
    value: GoalContext | None = None
    summary: tuple[str, ...] = ()
    html: str = ""
    error: BaseException | None = None


@dataclass(frozen=True, slots=True)
class _Presentation:
    """Bind an admitted context to a panel's current navigation, never a new read."""

    original: RequestContext
    navigation_seq: int
    request_seq: int
    document: GoalDocument


@dataclass(slots=True)
class _Operation:
    request_id: str
    address: int
    faction: str
    system: str
    revision: int
    remove: bool
    handle: Any
    owner: weakref.ReferenceType[BgsGoalPanel]


@dataclass(slots=True)
class _Feedback:
    request_id: str
    faction: str
    system: str
    phase: str
    remove: bool = False
    committed: bool = False
    reason: str = ""


@dataclass(slots=True)
class _Draft:
    """Widget values belong to a single panel and an exact system/faction pair."""

    faction: str
    mode: str = "avoid_conflict"
    state: str | None = None
    opponent: str | None = None
    preferred: str | None = None
    lower: str = ""
    upper: str = ""
    revision: int = 0
    original_bounds: tuple[float, float] | None = None
    original_bound_text: tuple[str, str] | None = None


def _pair_revision(document: GoalDocument | None, faction: str) -> int:
    entry = document.entry(faction) if document is not None else None
    return entry.revision if entry is not None else 0


def _reason(error: BaseException) -> str:
    if isinstance(error, bgs_goals.GoalDataError):
        return tr("Les données locales de l’objectif sont invalides ou illisibles.")
    if isinstance(error, i18n.Refusal):
        return i18n.reason(error)
    return tr("La lecture ou le calcul local n’a pas abouti.")


class BgsGoalUi(QObject):
    """Share confirmed documents and pair writes without sharing panel drafts."""

    advice_changed = Signal(object)
    advice_loaded = Signal(object)

    def __init__(self, main: Any) -> None:
        super().__init__(main if isinstance(main, QObject) else None)
        self.main = main
        self.engine = main.engine
        self.panels: weakref.WeakSet[BgsGoalPanel] = weakref.WeakSet()
        self.confirmed: dict[int, GoalDocument] = {}
        self.contexts: dict[int, GoalContext] = {}
        self.accepted_read_errors: dict[int, tuple[RequestContext, str]] = {}
        self.pending: dict[tuple[int, str], _Operation] = {}
        self.feedback: dict[int, _Feedback] = {}
        self._pair_feedback: dict[tuple[int, str], _Feedback] = {}
        self._generation = 0
        self._facts_generation: dict[int, int] = {}
        self._serial = 0
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.poll)

    def register(self, panel: BgsGoalPanel) -> None:
        self.panels.add(panel)
        reference = weakref.ref(panel)

        def unregister(_object: Any = None) -> None:
            member = reference()
            if member is not None:
                self.panels.discard(member)
                appliers = getattr(self.main, "_appliers", None)
                if appliers is not None:
                    appliers.pop(member._view_name, None)

        panel.destroyed.connect(unregister)

    def context_for(self, address: int) -> GoalContext | None:
        """Return the selected, admitted private projection, never a draft faction."""
        return self.contexts.get(address)

    def read_error_for(self, address: int) -> str | None:
        """Keep an admitted read failure distinct from a genuinely empty document."""
        error = self.accepted_read_errors.get(address)
        return error[1] if error is not None else None

    def generation_for(self, address: int) -> int:
        """Expose the local fact generation for other private view captures."""
        return self._facts_generation.get(address, 0)

    def feedback_for(self, panel: BgsGoalPanel) -> _Feedback | None:
        if panel.editor.isVisible() and panel._editing_faction is not None:
            paired = self._pair_feedback.get((panel.address, panel._editing_faction))
            if paired is not None:
                return paired
        return self.feedback.get(panel.address)

    def invalidate(self, address: int | None = None) -> None:
        """Invalidate only local advice and request the currently visible panels."""
        self._generation += 1
        addresses = {panel.address for panel in self.panels if panel.address is not None}
        if address is None:
            addresses.update(self.contexts)
            addresses.update(self.confirmed)
            addresses.update(self.accepted_read_errors)
            addresses.update(self._facts_generation)
        else:
            addresses = {address}
        for current in addresses:
            self._facts_generation[current] = self._generation
            self.contexts.pop(current, None)
            self.advice_changed.emit(current)
        for panel in tuple(self.panels):
            if panel.address in addresses:
                panel._presentation = None
                if panel.isVisible():
                    panel.refresh()

    def _confirmed_context(self, panel: BgsGoalPanel) -> GoalContext | None:
        """Return only facts whose original admission still matches this controller."""
        address = panel.address
        value = self.contexts.get(address)
        if value is None or value.context is None or address is None:
            return None
        original = value.context
        document = self.confirmed.get(address)
        if (
            original.system_address != address
            or value.system_address != address
            or value.document != document
            or original.facts_generation != self.generation_for(address)
            or original.lang != i18n.current()
            or original.terms_code != terms.current()
            or self.read_error_for(address) is not None
            or any(pending_address == address for pending_address, _faction in self.pending)
        ):
            return None
        return value

    def presentation_current(self, panel: BgsGoalPanel) -> bool:
        """A warm presentation does not revive its original worker's navigation."""
        received = panel._presentation
        value = self._confirmed_context(panel)
        return bool(
            received is not None
            and value is not None
            and panel._capture is None
            and panel._context is value
            and received.original == value.context
            and received.document == value.document
            and received.navigation_seq == panel._navigation_seq
            and received.request_seq == panel._request_seq
        )

    def activate_confirmed(self, panel: BgsGoalPanel) -> bool:
        """Present current admitted facts without a request, sequence or database read."""
        value = self._confirmed_context(panel)
        if value is None:
            return False
        try:
            language = i18n.lang(value.context.lang)
            summary = tuple(
                present.bgs_goal_summary(value, self.engine.rules, lang=language, terms_code=value.context.terms_code)
            )
            details = present.local_bgs_document(
                value, self.engine.rules, lang=language, terms_code=value.context.terms_code
            )
            text = sheet.render_html_doc(details, colors=theme.html_colors())
        except Exception:  # noqa: BLE001 - fall back to the native request's correlated error handling
            return False
        panel._capture = None
        panel._presentation = _Presentation(value.context, panel._navigation_seq, panel._request_seq, value.document)
        panel.show_context(value, summary, text)
        return True

    def request(self, panel: BgsGoalPanel) -> None:
        address = panel.address
        if address is None:
            return
        panel._presentation = None
        document = self.confirmed.get(address)
        faction = document.selected_faction if document is not None else None
        panel._request_seq += 1
        capture = RequestContext(
            address,
            faction or "",
            _pair_revision(document, faction or ""),
            document.revision if document is not None else 0,
            document.selected_faction if document is not None else None,
            panel._navigation_seq,
            panel._request_seq,
            self.generation_for(address),
            i18n.current(),
            terms.current(),
        )
        panel._capture = capture
        engine, rules = self.engine, self.engine.rules
        colors = tuple(theme.html_colors().items())

        def compute() -> _Reply:
            try:
                value = engine.bgs_goal_context(address, context=capture)
                language = i18n.lang(capture.lang)
                summary = tuple(present.bgs_goal_summary(value, rules, lang=language, terms_code=capture.terms_code))
                details = present.local_bgs_document(value, rules, lang=language, terms_code=capture.terms_code)
                text = sheet.render_html_doc(details, colors=dict(colors))
                return _Reply(capture, value, summary, text)
            except Exception as error:  # noqa: BLE001 - all worker errors retain their captured identity
                return _Reply(capture, error=error)

        self.main._request_view(panel._view_name, compute, panel.receive_context)

    def current(self, panel: BgsGoalPanel, capture: RequestContext) -> bool:
        """Compare the old confirmed snapshot, not the fresh document in a reply."""
        document = self.confirmed.get(capture.system_address)
        return (
            capture == panel._capture
            and panel.address == capture.system_address
            and panel._navigation_seq == capture.navigation_seq
            and panel._request_seq == capture.request_seq
            and self.generation_for(capture.system_address) == capture.facts_generation
            and i18n.current() == capture.lang
            and terms.current() == capture.terms_code
            and (document.revision if document is not None else 0) == capture.document_revision
            and (document.selected_faction if document is not None else None) == capture.selected_faction
            and _pair_revision(document, capture.faction) == capture.pair_revision
            and not any(address == capture.system_address for address, _faction in self.pending)
        )

    def accept(self, panel: BgsGoalPanel, reply: _Reply) -> bool:
        if not self.current(panel, reply.capture):
            return False
        if reply.error is not None:
            code = reply.error.code if isinstance(reply.error, bgs_goals.GoalDataError) else "local_read_failed"
            prior_error = self.read_error_for(reply.capture.system_address)
            self.accepted_read_errors[reply.capture.system_address] = reply.capture, code
            for pair, feedback in self._pair_feedback.items():
                if pair[0] == reply.capture.system_address and feedback.committed:
                    feedback.phase = "advice_failed"
                    feedback.reason = _reason(reply.error)
            panel.show_read_error(reply.error)
            if prior_error != code:
                self.advice_changed.emit(reply.capture.system_address)
            return True
        value = reply.value
        if value is None or value.system_address != reply.capture.system_address:
            return False
        previous = self.confirmed.get(value.system_address)
        if previous is not None and value.document.revision < previous.revision:
            return False
        prior_context = self.contexts.get(value.system_address)
        prior_error = self.read_error_for(value.system_address)
        self.confirmed[value.system_address] = value.document
        self.contexts[value.system_address] = value
        self.accepted_read_errors.pop(value.system_address, None)
        for pair, feedback in self._pair_feedback.items():
            if pair[0] != value.system_address:
                continue
            if feedback.committed:
                feedback.phase = "removed" if feedback.remove else "saved"
                feedback.reason = ""
            elif feedback.phase == "reviewing":
                feedback.phase = "draft"
        panel.show_context(value, reply.summary, reply.html)
        if previous is None and prior_context is None and prior_error is None:
            self.advice_loaded.emit(value.system_address)
        elif (
            previous != value.document
            or prior_error is not None
            or self._advice_inputs(prior_context) != self._advice_inputs(value)
        ):
            self.advice_changed.emit(value.system_address)
        # Another sheet may have captured the former selection. It needs its own
        # new request rather than admission of that obsolete result.
        if previous != value.document:
            for other in tuple(self.panels):
                if other is not panel and other.address == value.system_address and other.isVisible():
                    other.refresh()
        return True

    @staticmethod
    def _advice_inputs(value: GoalContext | None) -> tuple[Any, ...]:
        """Identify the local guidance facts independently of the request sequence and calculation time."""
        if value is None or value.advice is None:
            return ()
        return value.facts, value.catalogue, replace(value.advice, calculated_at="")

    def begin(self, panel: BgsGoalPanel, goal: Goal | None, *, faction: str, revision: int) -> bool:
        address = panel.address
        if address is None or (address, faction) in self.pending:
            return False
        self._serial += 1
        request_id = f"bgs-goal:{self._serial}"
        feedback = _Feedback(request_id, faction, panel.system_name, "writing", goal is None)
        self.feedback[address] = feedback
        self._pair_feedback[address, faction] = feedback
        try:
            handle = (
                self.engine.remove_bgs_goal(address, faction, expected_pair_revision=revision, request_id=request_id)
                if goal is None
                else self.engine.set_bgs_goal(goal, expected_pair_revision=revision, request_id=request_id)
            )
            if handle is None or not hasattr(handle, "done"):
                raise RuntimeError("BGS goal writer returned no handle")
        except Exception as error:  # noqa: BLE001 - preserve the attributed draft on immediate refusal
            feedback.phase = "conflict" if isinstance(error, BgsGoalChanged) else "failed"
            feedback.reason = _reason(error)
            self._notify(address)
            if feedback.phase == "conflict":
                self.invalidate(address)
            return False
        self.pending[address, faction] = _Operation(
            request_id, address, faction, panel.system_name, revision, goal is None, handle, weakref.ref(panel)
        )
        self._notify(address)
        self.timer.start()
        self.poll()
        return True

    def _notify(self, address: int) -> None:
        for panel in tuple(self.panels):
            if panel.address == address:
                panel.update_feedback()

    def poll(self) -> None:
        """Only a done, committed handle can confirm its frozen write receipt."""
        for pair, operation in tuple(self.pending.items()):
            handle = operation.handle
            if not handle.done.is_set():
                continue
            del self.pending[pair]
            feedback = self._pair_feedback.get(pair)
            if feedback is None or feedback.request_id != operation.request_id:
                continue
            if not getattr(handle, "committed", False):
                error = getattr(handle, "error", None)
                feedback.phase = "conflict" if isinstance(error, BgsGoalChanged) else "failed"
                feedback.reason = _reason(error) if isinstance(error, BaseException) else ""
                self._notify(operation.address)
                if feedback.phase == "conflict":
                    self.invalidate(operation.address)
                continue
            feedback.committed = True
            receipt = getattr(handle, "receipt", None)
            valid = (
                isinstance(receipt, GoalWriteReceipt)
                and receipt.request_id == operation.request_id
                and receipt.system_address == operation.address
                and receipt.faction == operation.faction
                and receipt.expected_pair_revision == operation.revision
                and receipt.document.system_address == operation.address
                and _pair_revision(receipt.document, operation.faction) == receipt.pair_revision
                and receipt.pair_revision >= operation.revision
            )
            if valid:
                self.accepted_read_errors.pop(operation.address, None)
                previous = self.confirmed.get(operation.address)
                if previous is None or receipt.document.revision >= previous.revision:
                    self.confirmed[operation.address] = receipt.document
                owner = operation.owner()
                if owner is not None:
                    owner.write_confirmed(operation, receipt)
                if not receipt.changed:
                    feedback.phase = "removed" if operation.remove else "saved"
                    self._notify(operation.address)
                    continue
            feedback.phase = "reading"
            if not valid or getattr(handle, "callback_error", None) is not None:
                feedback.phase = "advice_failed"
                feedback.reason = tr("Une relecture locale est nécessaire.")
            self._notify(operation.address)
            # A committed write remains saved even if its callback or subsequent
            # calculation failed. Refresh performs reads, never another write.
            self.invalidate(operation.address)
        if not self.pending:
            self.timer.stop()


class BgsGoalPanel(QFrame):
    """A compact confirmed summary with an on-demand native editor and catalogue."""

    def __init__(
        self,
        controller: BgsGoalUi,
        *,
        advice_changed: Callable[[int], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.address: int | None = None
        self.system_name = ""
        self._navigation_seq = 0
        self._request_seq = 0
        self._capture: RequestContext | None = None
        self._presentation: _Presentation | None = None
        self._view_name = f"bgs-goal:{id(self)}"
        self._context: GoalContext | None = None
        self._details_html: str | None = None
        self._catalogue_render_stamp: tuple[Any, ...] | None = None
        self._other_render_stamp: tuple[Any, ...] | None = None
        self._drafts: dict[tuple[int, str], _Draft] = {}
        self._session_pairs: set[tuple[int, str]] = set()
        self._editing_faction: str | None = None
        self._opening_focus: QWidget | None = None
        self._review_draft = False
        self._loading_editor = False
        self.setObjectName("bgsGoalPanel")
        self.setStyleSheet(theme.frame_style("bgsGoalPanel", hover=False))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)
        self.title = QLabel(tr("Objectif BGS"))
        layout.addWidget(self.title)
        self.summary_labels = tuple(self._label() for _index in range(5))
        for label in self.summary_labels:
            layout.addWidget(label)
            label.hide()
        self.status = self._label()
        layout.addWidget(self.status)
        self.status.hide()
        commands = FlowLayout(spacing=6)
        self.edit_button = QPushButton(tr("Définir un objectif"))
        self.catalogue_button = QPushButton()
        self.other_button = QPushButton()
        self.detail_button = QPushButton(tr("Situation observée"))
        self.retry_button = QPushButton(tr("Relire l’objectif enregistré"))
        for button in (
            self.edit_button,
            self.catalogue_button,
            self.other_button,
            self.detail_button,
            self.retry_button,
        ):
            commands.addWidget(button)
        layout.addLayout(commands)
        self.edit_button.clicked.connect(self.begin_edit)
        self.catalogue_button.clicked.connect(self._toggle_catalogue)
        self.other_button.clicked.connect(self._toggle_other)
        self.detail_button.clicked.connect(self._toggle_details)
        self.retry_button.clicked.connect(self._retry)
        self.retry_button.hide()
        self.details = QTextBrowser()
        self.details.setOpenLinks(False)
        self.details.setOpenExternalLinks(False)
        self.details.setMaximumHeight(240)
        install_text_tips(self.details)
        layout.addWidget(self.details)
        self.details.hide()
        self.catalogue_box = QWidget()
        catalogue_layout = QVBoxLayout(self.catalogue_box)
        catalogue_layout.setContentsMargins(0, 4, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Rechercher un état par nom ou identifiant"))
        self.search.setAccessibleName(tr("Rechercher un état par nom ou identifiant"))
        catalogue_layout.addWidget(self.search)
        self.catalogue_scroll = QScrollArea()
        self.catalogue_scroll.setWidgetResizable(True)
        self.catalogue_scroll.setMaximumHeight(280)
        self.catalogue_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.catalogue_rows = QWidget()
        self.catalogue_layout = QVBoxLayout(self.catalogue_rows)
        self.catalogue_layout.setContentsMargins(4, 4, 4, 4)
        self.catalogue_scroll.setWidget(self.catalogue_rows)
        catalogue_layout.addWidget(self.catalogue_scroll)
        self.search.textChanged.connect(self._render_catalogue)
        layout.addWidget(self.catalogue_box)
        self.catalogue_box.hide()
        self.other_box = QScrollArea()
        self.other_box.setWidgetResizable(True)
        self.other_box.setMaximumHeight(250)
        self.other_box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.other_rows = QWidget()
        self.other_layout = QVBoxLayout(self.other_rows)
        self.other_layout.setContentsMargins(0, 4, 0, 0)
        self.other_box.setWidget(self.other_rows)
        layout.addWidget(self.other_box)
        self.other_box.hide()
        self.editor = QWidget()
        editor_layout = QVBoxLayout(self.editor)
        editor_layout.setContentsMargins(0, 6, 0, 0)
        self.editor_scroll = QScrollArea()
        self.editor_scroll.setWidgetResizable(True)
        self.editor_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.editor_scroll.setMaximumHeight(275)
        self.editor_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        form_widget = QWidget()
        self.form = QFormLayout(form_widget)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.system_value = self._label()
        self.faction = QComboBox()
        self.mode = QComboBox()
        self.opponent = QComboBox()
        self.preferred = QComboBox()
        self.state = QComboBox()
        self.lower = QLineEdit()
        self.upper = QLineEdit()
        self._field_labels = {
            "system": QLabel(tr("Système")),
            "faction": QLabel(tr("Faction")),
            "mode": QLabel(tr("Intention")),
            "opponent": QLabel(tr("Faction adverse")),
            "preferred": QLabel(tr("Type de conflit souhaité (facultatif)")),
            "state": QLabel(tr("État")),
            "lower": QLabel(tr("Borne basse d’influence (%)")),
            "upper": QLabel(tr("Borne haute d’influence (%)")),
        }
        for key, widget in (
            ("system", self.system_value),
            ("faction", self.faction),
            ("mode", self.mode),
            ("opponent", self.opponent),
            ("preferred", self.preferred),
            ("state", self.state),
            ("lower", self.lower),
            ("upper", self.upper),
        ):
            self.form.addRow(self._field_labels[key], widget)
            self._field_labels[key].setBuddy(widget)
            widget.setAccessibleName(self._field_labels[key].text())
            widget.setMinimumWidth(0)
        for key, label in MODE_LABELS.items():
            self.mode.addItem(tr(label), key)
        self.editor_notice = self._label()
        self.form.addRow(self.editor_notice)
        self.editor_scroll.setWidget(form_widget)
        editor_layout.addWidget(self.editor_scroll)
        editor_commands = FlowLayout(spacing=6)
        self.apply_button = QPushButton(tr("Appliquer"))
        self.cancel_button = QPushButton(tr("Annuler"))
        self.remove_button = QPushButton(tr("Supprimer l’objectif"))
        for button in (self.apply_button, self.cancel_button, self.remove_button):
            editor_commands.addWidget(button)
        editor_layout.addLayout(editor_commands)
        self.apply_button.clicked.connect(self.apply)
        self.cancel_button.clicked.connect(self.cancel)
        self.remove_button.clicked.connect(self.remove)
        self.faction.currentIndexChanged.connect(self._faction_changed)
        self.mode.currentIndexChanged.connect(self._draft_changed)
        self.opponent.currentIndexChanged.connect(self._draft_changed)
        self.preferred.currentIndexChanged.connect(self._draft_changed)
        self.state.currentIndexChanged.connect(self._draft_changed)
        self.lower.textChanged.connect(self._draft_changed)
        self.upper.textChanged.connect(self._draft_changed)
        layout.addWidget(self.editor)
        self.editor.hide()
        self.escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.editor)
        self.escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape.activated.connect(self.cancel)
        controller.register(self)
        if advice_changed is not None:
            controller.advice_changed.connect(advice_changed)
            controller.advice_loaded.connect(advice_changed)
        self.clear()

    @staticmethod
    def _label(text: str = "") -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setMinimumWidth(0)
        return label

    def show_system(
        self,
        address: int | None,
        name: str = "",
        navigation_seq: int | None = None,
        *,
        reuse_confirmed: bool = False,
    ) -> None:
        """Follow document navigation while keeping an operation's original pair."""
        changed = address != self.address or (navigation_seq is not None and navigation_seq != self._navigation_seq)
        if changed:
            self._save_draft()
            self.editor.hide()
            self._editing_faction = None
            self._capture = None
            self._presentation = None
            self._context = None
            self._navigation_seq = navigation_seq if navigation_seq is not None else self._navigation_seq + 1
        self.address, self.system_name = address, name
        self.system_value.setText(name)
        if address is None:
            self.clear()
            return
        if reuse_confirmed and self.controller.activate_confirmed(self):
            self.setVisible(True)
            self.update_feedback()
            return
        self.setVisible(True)
        if changed:
            self.summary_labels[0].setText(tr("Lecture de l’objectif BGS…"))
            self.summary_labels[0].show()
            for label in self.summary_labels[1:]:
                label.hide()
            self.details.clear()
            self._details_html = None
            self.details.hide()
            self.catalogue_box.hide()
            self.other_box.hide()
        self.update_feedback()
        if self.isVisible():
            self.refresh()

    def clear(self) -> None:
        self.address = None
        self._capture = None
        self._presentation = None
        self._context = None
        self.editor.hide()
        self.setVisible(False)

    def refresh(self) -> None:
        if self.address is not None:
            self.controller.request(self)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if self.address is not None and self._capture is None and not self.controller.presentation_current(self):
            self.refresh()

    def receive_context(self, reply: Any) -> None:
        if isinstance(reply, _Reply):
            self.controller.accept(self, reply)

    def show_read_error(self, error: BaseException) -> None:
        """Corrupt data stays visible and cannot be overwritten through this form."""
        self._context = None
        self._presentation = None
        self.controller.contexts.pop(self.address, None)
        self.summary_labels[0].setText(
            Msg(
                N_("Impossible de lire l’objectif de {faction} dans {system} : {reason}."),
                faction=self._effective_faction() or tr("la faction choisie"),
                system=self.system_name,
                reason=_reason(error).removesuffix("."),
            ).render(i18n.interface(), terms.current())
        )
        self.summary_labels[0].show()
        for label in self.summary_labels[1:]:
            label.hide()
        self.details.clear()
        self._details_html = None
        self.edit_button.setEnabled(False)
        self.catalogue_button.setEnabled(False)
        self.other_button.setEnabled(False)
        self.detail_button.setEnabled(False)
        self.apply_button.setEnabled(False)
        self.remove_button.setEnabled(False)
        self.retry_button.show()
        self.update_feedback()

    def show_context(self, value: GoalContext, summary: tuple[str, ...], details: str) -> None:
        self._context = value
        if value.facts is not None:
            self.system_name = value.facts.system_name
        for index, label in enumerate(self.summary_labels):
            label.setText(summary[index] if index < min(5, len(summary)) else "")
            label.setVisible(bool(label.text()))
        if details != self._details_html:
            bar = self.details.verticalScrollBar()
            scroll = bar.value()
            cursor = self.details.textCursor()
            anchor, position, selected = cursor.anchor(), cursor.position(), cursor.selectedText()
            self._details_html = details
            self.details.setHtml(rich(details))
            cursor = self.details.textCursor()
            limit = max(0, self.details.document().characterCount() - 1)
            cursor.setPosition(min(anchor, limit))
            cursor.setPosition(min(position, limit), cursor.MoveMode.KeepAnchor)
            if cursor.selectedText() != selected:
                cursor.clearSelection()
            self.details.setTextCursor(cursor)
            bar.setValue(min(scroll, bar.maximum()))

            def restore() -> None:
                if self._context is value and self._details_html == details:
                    bar.setValue(min(scroll, bar.maximum()))

            QTimer.singleShot(0, self.details, restore)
        self.edit_button.setEnabled(bool(self._faction_names()))
        self.edit_button.setText(tr("Modifier") if self._confirmed_goal() is not None else tr("Définir un objectif"))
        self.catalogue_button.setText(ntr(*CATALOGUE_LABELS, len(value.catalogue)).format(count=len(value.catalogue)))
        self.catalogue_button.setEnabled(bool(value.catalogue))
        entries = self._other_entries()
        self.other_button.setText(ntr(*OTHER_LABELS, len(entries)).format(count=len(entries)))
        self.other_button.setEnabled(bool(entries))
        self.detail_button.setEnabled(bool(details))
        if self.catalogue_box.isVisible():
            self._render_catalogue()
        if self.other_box.isVisible():
            self._render_other()
        if self.editor.isVisible():
            if self._review_draft:
                self._review_draft = False
                draft = self._drafts.get((self.address, self._editing_faction))
                if draft is not None:
                    draft.revision = _pair_revision(value.document, draft.faction)
            self._validate_editor()
        self.update_feedback()

    def _effective_faction(self) -> str | None:
        document = self.controller.confirmed.get(self.address)
        return document.selected_faction if document is not None else None

    def _confirmed_goal(self) -> Goal | None:
        document = self.controller.confirmed.get(self.address)
        faction = self._effective_faction()
        entry = document.entry(faction) if document is not None and faction is not None else None
        return entry.goal if entry is not None else None

    def _faction_names(self) -> tuple[str, ...]:
        value = self._context
        if value is None:
            return ()
        names = {faction.name for faction in value.facts.factions} if value.facts is not None else set()
        names.update(entry.faction for entry in value.document.entries if entry.goal is not None)
        return tuple(sorted(names, key=lambda name: (name.casefold(), name)))

    def _other_entries(self) -> tuple[Any, ...]:
        document = self.controller.confirmed.get(self.address)
        return (
            tuple(
                entry
                for entry in document.entries
                if entry.goal is not None and entry.faction != document.selected_faction
            )
            if document
            else ()
        )

    def begin_edit(self, _checked: bool = False, *, faction: str | None = None, origin: QWidget | None = None) -> None:
        if self.address is None or self._context is None:
            return
        if not self.editor.isVisible():
            self._session_pairs.clear()
        self._opening_focus = origin or self.edit_button
        names = self._faction_names()
        selected = faction or self._effective_faction() or (names[0] if names else None)
        if selected is None:
            return
        with QSignalBlocker(self.faction):
            self.faction.clear()
            for name in names:
                self.faction.addItem(name, name)
            self.faction.setCurrentIndex(self.faction.findData(selected))
        self.system_value.setText(self.system_name)
        self._load_faction(selected)
        self.editor.show()
        self.faction.setFocus(Qt.FocusReason.OtherFocusReason)
        self._validate_editor()

    def _faction_changed(self, _index: int) -> None:
        if self._loading_editor:
            return
        self._save_draft()
        faction = self.faction.currentData()
        if isinstance(faction, str):
            self._load_faction(faction)

    def _load_faction(self, faction: str) -> None:
        if self.address is None:
            return
        self._session_pairs.add((self.address, faction))
        document = self.controller.confirmed.get(self.address)
        entry = document.entry(faction) if document is not None else None
        draft = self._drafts.get((self.address, faction))
        if draft is None:
            goal = entry.goal if entry is not None else None
            draft = _Draft(faction, revision=entry.revision if entry is not None else 0)
            if goal is not None:
                draft.mode, draft.state, draft.opponent, draft.preferred = (
                    goal.mode,
                    goal.state_key,
                    goal.opponent,
                    goal.preferred_conflict_type,
                )
                if goal.influence_bounds is not None:
                    draft.lower, draft.upper = (format(bound * 100, ".15g") for bound in goal.influence_bounds)
                    draft.original_bounds = goal.influence_bounds
                    draft.original_bound_text = draft.lower, draft.upper
            self._drafts[self.address, faction] = draft
        self._editing_faction = faction
        self._loading_editor = True
        controls = (self.mode, self.opponent, self.preferred, self.state, self.lower, self.upper)
        blockers = [QSignalBlocker(control) for control in controls]
        try:
            self.mode.setCurrentIndex(self.mode.findData(draft.mode))
            self.opponent.clear()
            self.opponent.addItem(tr("Toutes les factions adverses"), None)
            names = [name for name in self._faction_names() if name != faction]
            if draft.opponent is not None and draft.opponent not in names:
                names.append(draft.opponent)
            for name in names:
                self.opponent.addItem(name, name)
            self.opponent.setCurrentIndex(self.opponent.findData(draft.opponent))
            self.preferred.clear()
            self.preferred.addItem(tr("Sans préférence"), None)
            for state in self._context.catalogue:
                if state.conflict_type is not None:
                    self.preferred.addItem(
                        Term("bgs_state", state.key).render(i18n.interface(), terms.current()), state.conflict_type
                    )
            if draft.preferred is not None and self.preferred.findData(draft.preferred) < 0:
                self.preferred.addItem(
                    Term("war_type", draft.preferred).render(i18n.interface(), terms.current()), draft.preferred
                )
            self.preferred.setCurrentIndex(max(0, self.preferred.findData(draft.preferred)))
            self.state.clear()
            self.state.addItem(tr("Choisir un état"), None)
            for state in self._context.catalogue:
                self.state.addItem(Term("bgs_state", state.key).render(i18n.interface(), terms.current()), state.key)
            if draft.state is not None and self.state.findData(draft.state) < 0:
                self.state.addItem(draft.state, draft.state)
            self.state.setCurrentIndex(max(0, self.state.findData(draft.state)))
            self.lower.setText(draft.lower)
            self.upper.setText(draft.upper)
        finally:
            del blockers
            self._loading_editor = False
        self._validate_editor()

    def _save_draft(self) -> None:
        if self.address is None or self._editing_faction is None or self._loading_editor:
            return
        draft = self._drafts[self.address, self._editing_faction]
        draft.mode, draft.state = self.mode.currentData(), self.state.currentData()
        draft.opponent, draft.preferred = self.opponent.currentData(), self.preferred.currentData()
        draft.lower, draft.upper = self.lower.text(), self.upper.text()

    def _draft_changed(self, _value: Any = None) -> None:
        if not self._loading_editor:
            self._save_draft()
            self._validate_editor()

    def _goal(self) -> Goal:
        if self.address is None or self._editing_faction is None:
            raise ValueError(tr("Choisis une faction."))
        mode = self.mode.currentData()
        bounds = None
        if mode == "maintain_influence":
            try:
                low, high = (float(edit.text().strip().replace(",", ".")) / 100 for edit in (self.lower, self.upper))
            except ValueError as error:
                raise ValueError(tr("Choisis deux bornes d’influence entre 0 et 100 %.")) from error
            if not all(math.isfinite(value) and 0 <= value <= 1 for value in (low, high)) or low > high:
                raise ValueError(
                    tr(
                        "Les bornes doivent être comprises entre 0 et 100 %,"
                        " avec la borne basse inférieure ou égale à la borne haute."
                    )
                )
            bounds = low, high
            draft = self._drafts.get((self.address, self._editing_faction))
            if draft is not None and (self.lower.text(), self.upper.text()) == draft.original_bound_text:
                bounds = draft.original_bounds
        goal = Goal(
            self.address,
            self._editing_faction,
            mode,
            self.state.currentData() if mode in ("favor_state", "resolve_state", "observe_state") else None,
            self.opponent.currentData() if mode in ("avoid_conflict", "prepare_conflict") else None,
            self.preferred.currentData() if mode == "prepare_conflict" else None,
            bounds,
        )
        bgs_goals.validate_goal_structure(goal)
        return goal

    def _validate_editor(self) -> None:
        mode = self.mode.currentData()
        visibility = {
            "opponent": mode in ("avoid_conflict", "prepare_conflict"),
            "preferred": mode == "prepare_conflict",
            "state": mode in ("favor_state", "resolve_state", "observe_state"),
            "lower": mode == "maintain_influence",
            "upper": mode == "maintain_influence",
        }
        for key, visible in visibility.items():
            self._field_labels[key].setVisible(visible)
            getattr(self, key).setVisible(visible)
        notice = tr("Brouillon")
        absence_notice: str | None = None
        valid = self._context is not None
        goal: Goal | None = None
        try:
            goal = self._goal()
        except ValueError:
            valid = False
            if mode == "maintain_influence":
                notice = tr(
                    "Choisis deux bornes d’influence entre 0 et 100 %,"
                    " avec la borne basse inférieure ou égale à la borne haute."
                )
            elif mode == "prepare_conflict":
                notice = tr("Choisis une faction adverse distincte et présente dans le dernier relevé.")
            elif mode in ("favor_state", "resolve_state", "observe_state"):
                notice = tr("Choisir un état")
        else:
            document = self.controller.confirmed.get(self.address)
            entry = document.entry(goal.faction) if document is not None else None
            unchanged = entry is not None and entry.goal == goal
            facts = self._context.facts if self._context is not None else None
            faction = facts.faction(goal.faction) if facts is not None else None
            if faction is None:
                notice = Msg(
                    N_("{faction} est absente du dernier relevé de {system}."),
                    faction=goal.faction,
                    system=self.system_name,
                ).render(i18n.interface(), terms.current())
                absence_notice = notice
                valid = unchanged
            if goal.mode == "prepare_conflict" and (
                facts is None or facts.faction(goal.opponent) is None or goal.opponent == goal.faction
            ):
                notice = tr("Choisis une faction adverse distincte et présente dans le dernier relevé.")
                valid = unchanged
            if goal.state_key is not None and self._context is not None:
                state = next((state for state in self._context.catalogue if state.key == goal.state_key), None)
                capable = (
                    goal.mode == "observe_state"
                    or state is not None
                    and (state.favor if goal.mode == "favor_state" else state.resolve)
                )
                received = True
                if goal.mode == "resolve_state":
                    current = (
                        next(
                            (
                                condition
                                for condition in bgs_goals.validate_goal(
                                    goal, facts, self.controller.engine.rules.bgs_goals
                                )
                                if condition.code == "state_current"
                            ),
                            None,
                        )
                        if facts is not None
                        else None
                    )
                    proof = faction.states_evidence if faction is not None else None
                    received = (
                        current is not None
                        and current.status == "met"
                        and proof is not None
                        and proof.quality in ("observation", "observed")
                    )
                if not capable or goal.mode == "resolve_state" and not received:
                    notice = tr(
                        "Ce choix n’est pas disponible pour cette intention."
                        " L’état reste consultable avec Observer un état."
                    )
                    valid = unchanged
                elif state is not None:
                    notice = "\n".join(
                        present.bgs_goal_state_limits(state, lang=i18n.interface(), terms_code=terms.current())
                    )
            if goal.mode == "maintain_influence" and valid:
                notice = tr(
                    "Les bornes et la marge de veille sont ta politique de suivi,"
                    " pas des seuils du jeu ni une garantie d’éviter un conflit."
                )
        pending = (self.address, self._editing_faction) in self.controller.pending
        feedback = self.controller.feedback_for(self)
        conflict = feedback is not None and feedback.phase == "conflict" and feedback.faction == self._editing_faction
        identity = Msg(
            N_("Brouillon pour {faction} dans {system}."), faction=self._editing_faction or "", system=self.system_name
        ).render(i18n.interface(), terms.current())
        if absence_notice is not None and absence_notice != notice:
            notice = absence_notice + "\n" + notice
        if goal is not None and self._context is not None:
            observed = present.bgs_goal_editor_context(
                self._context, goal, self.controller.engine.rules, lang=i18n.interface(), terms_code=terms.current()
            )
            if observed:
                notice = "\n".join(dict.fromkeys((*notice.splitlines(), *observed)))
        self.editor_notice.setText(identity + "\n" + notice)
        self.apply_button.setEnabled(valid and not pending and not conflict and self._context is not None)
        confirmed = self._confirmed_goal()
        self.remove_button.setVisible(confirmed is not None)
        if confirmed is not None:
            self.remove_button.setText(tr("Supprimer l’objectif de {faction}").format(faction=confirmed.faction))
        self.remove_button.setEnabled(
            confirmed is not None
            and (self.address, self._effective_faction()) not in self.controller.pending
            and self._context is not None
        )

    def apply(self) -> None:
        self._save_draft()
        self._validate_editor()
        if not self.apply_button.isEnabled() or self.address is None or self._editing_faction is None:
            return
        goal = self._goal()
        draft = self._drafts[self.address, self._editing_faction]
        self.controller.begin(self, goal, faction=goal.faction, revision=draft.revision)

    def cancel(self) -> None:
        """Cancel exploration; a submitted operation retains its independent owner."""
        for pair in self._session_pairs:
            if pair not in self.controller.pending:
                self._drafts.pop(pair, None)
        self._session_pairs.clear()
        self.editor.hide()
        self._editing_faction = None
        origin = self._opening_focus
        try:
            if origin is not None and origin.isVisible() and origin.isEnabled():
                origin.setFocus(Qt.FocusReason.OtherFocusReason)
                return
        except RuntimeError:
            pass  # A locally opened catalogue entry may have been removed.
        self.edit_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def remove(self) -> None:
        goal = self._confirmed_goal()
        if goal is not None and self.address is not None and self.remove_button.isEnabled():
            self.controller.begin(
                self,
                None,
                faction=goal.faction,
                revision=_pair_revision(self.controller.confirmed.get(self.address), goal.faction),
            )

    def review(self) -> None:
        """Explicitly review a competing record before applying the retained draft."""
        feedback = self.controller.feedback_for(self)
        self._review_draft = feedback is not None and feedback.phase == "conflict"
        if self._review_draft:
            feedback.phase = "reviewing"
        self.refresh()

    def _retry(self) -> None:
        feedback = self.controller.feedback_for(self)
        draft = self._drafts.get((self.address, feedback.faction)) if feedback is not None else None
        if feedback is not None and feedback.phase == "failed" and draft is not None:
            if not self.editor.isVisible() or self._editing_faction != feedback.faction:
                self.begin_edit(faction=feedback.faction)
            self.apply()
        else:
            self.review()

    def write_confirmed(self, operation: _Operation, receipt: GoalWriteReceipt) -> None:
        """Only this panel's completed submission updates its draft CAS baseline."""
        draft = self._drafts.get((operation.address, operation.faction))
        if draft is not None:
            draft.revision = receipt.pair_revision

    def update_feedback(self) -> None:
        feedback = self.controller.feedback_for(self)
        messages = {
            "writing": N_("Enregistrement en cours pour {faction} dans {system}."),
            "failed": N_(
                "Objectif non enregistré pour {faction} dans {system}."
                " L’objectif précédent et ton brouillon sont conservés."
            ),
            "conflict": N_(
                "L’objectif de {faction} dans {system} a changé entre-temps."
                " Relis l’objectif enregistré avant d’appliquer de nouveau ton brouillon."
            ),
            "reading": N_("Objectif enregistré pour {faction} dans {system}. Calcul des conseils en cours."),
            "saved": N_("Objectif enregistré pour {faction} dans {system}."),
            "removed": N_("Objectif supprimé pour {faction} dans {system}. Les autres objectifs sont conservés."),
            "advice_failed": N_(
                "Objectif enregistré pour {faction} dans {system}."
                " Les conseils n’ont pas pu être recalculés : {reason}."
            ),
            "reviewing": N_("Lecture de l’objectif BGS…"),
            "draft": N_("Brouillon"),
        }
        if feedback is not None:
            template = messages[feedback.phase]
            if feedback.phase == "failed" and (self.address, feedback.faction) not in self._drafts:
                template = N_(
                    "Objectif non enregistré pour {faction} dans {system}. L’objectif précédent est conservé."
                )
            self.status.setText(
                Msg(
                    template, faction=feedback.faction, system=feedback.system, reason=feedback.reason.removesuffix(".")
                ).render(i18n.interface(), terms.current())
            )
        self.status.setVisible(feedback is not None)
        self.retry_button.setVisible(
            feedback is not None
            and feedback.phase in ("failed", "conflict", "advice_failed")
            or self._context is None
            and self.address is not None
        )
        retry = feedback is not None and feedback.phase == "failed" and (self.address, feedback.faction) in self._drafts
        self.retry_button.setText(tr("Réessayer l’enregistrement") if retry else tr("Relire l’objectif enregistré"))
        document = self.controller.confirmed.get(self.address)
        if feedback is not None and feedback.committed and feedback.phase in ("reading", "advice_failed"):
            # The old projection is no longer current advice for the committed
            # goal. Keep its public facts available to the retained editor only.
            self.summary_labels[0].setText(self.status.text())
            self.summary_labels[0].show()
            for label in self.summary_labels[1:]:
                label.hide()
            self.details.clear()
            self.detail_button.setEnabled(False)
        if document is not None:
            self.edit_button.setText(
                tr("Modifier") if self._confirmed_goal() is not None else tr("Définir un objectif")
            )
        if self.editor.isVisible():
            self._validate_editor()

    def _toggle_details(self) -> None:
        self.details.setVisible(not self.details.isVisible())

    def _toggle_catalogue(self) -> None:
        self.catalogue_box.setVisible(not self.catalogue_box.isVisible())
        if self.catalogue_box.isVisible():
            self._render_catalogue()
            self.search.setFocus(Qt.FocusReason.OtherFocusReason)

    @staticmethod
    def _clear_rows(layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _render_catalogue(self, _text: str = "") -> None:
        if self._context is None:
            return
        stamp = self._context.catalogue, self.search.text(), i18n.current(), terms.current()
        if stamp == self._catalogue_render_stamp:
            return
        self._catalogue_render_stamp = stamp
        scroll = self.catalogue_scroll.verticalScrollBar().value()
        self._clear_rows(self.catalogue_layout)
        query = self.search.text()
        matches = terms.match("bgs_state", query)
        needle = terms.fold(query)
        groups: list[list[Any]] = [[], [], [], []]
        for state in self._context.catalogue:
            if needle and state.key not in matches and needle not in terms.fold(state.key):
                continue
            group = (
                0
                if state.dimension == "conflict"
                else 1
                if state.dimension in ("influence", "presence")
                else 2
                if state.dimension in ("economy", "security")
                else 3
            )
            groups[group].append(state)
        for title, states in zip(GROUP_LABELS, groups, strict=True):
            if not states:
                continue
            self.catalogue_layout.addWidget(self._label(f"{tr(title)} ({len(states)})"))
            for state in states:
                word = Term("bgs_state", state.key).render(i18n.interface(), terms.current())
                known = tr(KNOWLEDGE_LABELS.get(state.knowledge, KNOWLEDGE_LABELS["insufficient"]))
                modes = [tr(MODE_LABELS["observe_state"])]
                if state.favor:
                    modes.append(tr(MODE_LABELS["favor_state"]))
                if state.resolve:
                    modes.append(tr(MODE_LABELS["resolve_state"]))
                if state.conflict_type is not None:
                    modes.extend((tr(MODE_LABELS["avoid_conflict"]), tr(MODE_LABELS["prepare_conflict"])))
                status = terms.status("bgs_state", state.key, terms.current())
                qualification = (
                    tr("Terme du client à confirmer en jeu")
                    if status == "emerit" or status == "missing" and terms.current() != "fr"
                    else tr("Terme français non relevé")
                    if status == "missing"
                    else ""
                )
                if status is None:
                    qualification = tr("État non répertorié : {state}").format(state=state.key)
                limits = present.bgs_goal_state_limits(state, lang=i18n.interface(), terms_code=terms.current())
                lines = [
                    f"{word} · {state.key} · {known}",
                    qualification,
                    tr("Modes disponibles : {modes}").format(modes=", ".join(modes)),
                    tr("Limites : {limits}").format(limits=" ".join(limits)),
                ]
                row = self._label("\n".join(line for line in lines if line))
                row.setToolTip(terms.tip("bgs_state", state.key, terms.current()))
                self.catalogue_layout.addWidget(row)
        self.catalogue_layout.addStretch(1)
        bar = self.catalogue_scroll.verticalScrollBar()
        bar.setValue(min(scroll, bar.maximum()))

    def _toggle_other(self) -> None:
        self.other_box.setVisible(not self.other_box.isVisible())
        if self.other_box.isVisible():
            self._render_other()

    def _render_other(self) -> None:
        entries = self._other_entries()
        facts = self._context.facts if self._context is not None else None
        absent_factions = tuple(
            entry.faction for entry in entries if facts is None or facts.faction(entry.faction) is None
        )
        stamp = self.address, self.system_name, entries, absent_factions, i18n.current(), terms.current()
        if stamp == self._other_render_stamp:
            return
        self._other_render_stamp = stamp
        scroll = self.other_box.verticalScrollBar().value()
        self._clear_rows(self.other_layout)
        for entry in entries:
            absent = facts is None or facts.faction(entry.faction) is None
            text = f"{entry.faction} · {tr(MODE_LABELS[entry.goal.mode])}"
            if absent:
                text += "\n" + tr("{faction} est absente du dernier relevé de {system}.").format(
                    faction=entry.faction, system=self.system_name
                )
            row = QWidget()
            row_layout = FlowLayout(row, spacing=6)
            row_layout.addWidget(self._label(text), 1)
            button = QPushButton(tr("Modifier"))
            button.setProperty("bgsFaction", entry.faction)
            button.setAccessibleName(tr("Modifier l’objectif de {faction}").format(faction=entry.faction))
            button.clicked.connect(
                lambda _checked=False, faction=entry.faction, origin=button: self.begin_edit(
                    faction=faction, origin=origin
                )
            )
            row_layout.addWidget(button)
            self.other_layout.addWidget(row)
        bar = self.other_box.verticalScrollBar()
        bar.setValue(min(scroll, bar.maximum()))

    def language_changed(self) -> None:
        """Reread rendered advice with a new captured interface/terms identity."""
        self._save_draft()
        self._capture = None
        self._presentation = None
        self.title.setText(tr("Objectif BGS"))
        self.detail_button.setText(tr("Situation observée"))
        self.search.setPlaceholderText(tr("Rechercher un état par nom ou identifiant"))
        self.search.setAccessibleName(self.search.placeholderText())
        labels = (
            N_("Système"),
            N_("Faction"),
            N_("Intention"),
            N_("Faction adverse"),
            N_("Type de conflit souhaité (facultatif)"),
            N_("État"),
            N_("Borne basse d’influence (%)"),
            N_("Borne haute d’influence (%)"),
        )
        for (key, label), source in zip(self._field_labels.items(), labels, strict=True):
            label.setText(tr(source))
            widget = self.system_value if key == "system" else getattr(self, key)
            widget.setAccessibleName(label.text())
        with QSignalBlocker(self.mode):
            for index, label in enumerate(MODE_LABELS.values()):
                self.mode.setItemText(index, tr(label))
        self.apply_button.setText(tr("Appliquer"))
        self.cancel_button.setText(tr("Annuler"))
        if self._editing_faction is not None:
            self._load_faction(self._editing_faction)
        self.refresh()

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.PaletteChange:
            style = theme.frame_style("bgsGoalPanel", hover=False)
            if self.styleSheet() != style:
                self.setStyleSheet(style)
        return super().event(event)
