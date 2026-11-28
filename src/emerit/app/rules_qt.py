# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Own one deferred Rules document independently of the compact combat reply."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from math import isfinite
from typing import Any

from emerit import activities, i18n, msg, terms
from emerit.app import navigation
from emerit.applied_rules import ActivityTargetRule
from emerit.i18n import N_

CALCULATING = N_("Calcul du document des règles…")
DIRTY = N_("Document des règles à recalculer.")
FAILED = N_("Calcul du document des règles impossible.")
PREVIOUS = N_("Le dernier document des règles calculé reste affiché.")
EMPTY = N_("Aucun document de règles affiché")
WAITING_HELP = N_("Le catalogue des activités et leurs conditions vont s’afficher ici avec tes mesures locales.")
RETRY_HELP = N_("Utilise « Recalculer avec tes mesures » pour ouvrir le catalogue des activités et leurs conditions.")
COMPLETED = N_("Calcul du document des règles terminé le {0}.")
COMPLETED_AGED = N_("Calcul du document des règles terminé le {0} ({1}).")
GLOSSARY_LINK = N_("Lexique ›")
AT_SYSTEM = N_("À {0}")
TARGET_PASSED = N_("Condition de cible remplie")
TARGET_FAILED = N_("Condition de cible non remplie")
TARGET_POWER = N_("Puissance cible : {0}")


@dataclass(frozen=True, eq=False)
class RulesContext:
    owner: Any
    window_settings: Any
    engine_settings: Any
    paths: tuple[str, ...]
    rules_paths: tuple[str | None, str | None]
    window_rules: Any
    engine_rules: Any
    powers: tuple[str, str]
    language: i18n.Lang
    interface: i18n.InterfaceState
    game_language: str


@dataclass(frozen=True, eq=False)
class RulesRequest:
    context: RulesContext
    revision: int
    serial: int
    interest: tuple[int, bool]


@dataclass(frozen=True)
class RulesResult:
    request: RulesRequest
    status: str
    document: activities.RulesDocumentView | None = None
    completed_at: datetime | None = None

    @property
    def html(self) -> str | None:
        return self.document.html if type(self.document) is activities.RulesDocumentView else None


@dataclass
class _ActivityLink:
    source: Any
    receipt: ActivityTargetRule
    context: RulesContext
    serial: int
    received: RulesResult | None = None
    html: str = ""
    pending: bool = True


@dataclass(frozen=True, eq=False)
class _RulesAgeCadence:
    owner: Any
    clock: Any
    context: RulesContext
    interest: tuple[int, bool]
    serial: int


def _rules_paths(window_settings: Any, engine_settings: Any) -> tuple[str | None, str | None]:
    return tuple(
        None if value is None else str(value) for value in (window_settings.rules_file, engine_settings.rules_file)
    )


def _data_paths(window_settings: Any, engine_settings: Any) -> tuple[str, ...]:
    return tuple(
        str(value)
        for settings in (window_settings, engine_settings)
        for value in (settings.data_dir, settings.db_path, settings.journal_dir)
    )


def _utc_date(value: Any) -> datetime | None:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    try:
        return value.astimezone(UTC) if value.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


class RulesDocumentMixin:
    """Keep the one-flight state on the GUI and expose only RAM guards to compute."""

    def _add_rules_content(self, layout: Any, reader: Any) -> None:
        """Show the initial calculation in the same space as the accepted reader and keep one local retry action."""
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QVBoxLayout, QWidget

        from emerit.app.empty_qt import EmptyState
        from emerit.app.fit import WrapLabel

        self.rules_refresh.setAutoDefault(True)
        self.rules_empty_body = WrapLabel()
        self.rules_empty_body.setTextFormat(Qt.TextFormat.PlainText)
        self.rules_empty = EmptyState("rulesEmpty", self.rules_empty_body)
        self.rules_reader = reader
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.rules_empty, 0, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        column.addWidget(reader, 1)
        layout.addWidget(content, 1)

    def _init_rules_document(self) -> None:
        self._rules_stopping = False
        self._rules_interest = (0, False)
        self._rules_context_held = None
        self._rules_revision = 0
        self._rules_serial = 0
        self._rules_dirty = True
        self._rules_failed_revision = None
        self._rules_inflight = None
        self._rules_received = None
        self._rules_render_generation = 0
        self._rules_base_html = ""
        self._rules_combat_html = None
        self._rules_combat_fragment = ""
        self._rules_combat_context = None
        self._rules_combat_notice = ""
        self._rules_outline_received = None
        self._rules_navigation_serial = 0
        self._pending_glossary: tuple[RulesContext, int] | None = None
        self._activity_link: _ActivityLink | None = None
        self._activity_return = None
        self._rules_age_serial = 0
        self._rules_age_sample: tuple[_RulesAgeCadence, datetime] | None = None

    def _capture_rules_age_cadence(self, owner: Any, clock: Any) -> _RulesAgeCadence | None:
        """Capture an existing visible context before the frame's one clock call."""
        self._rules_age_serial += 1
        self._rules_age_sample = None
        context = self._rules_context_held
        if not isinstance(context, RulesContext):
            return None
        token = _RulesAgeCadence(owner, clock, context, self._rules_interest, self._rules_age_serial)
        return token if self._valid_rules_age_cadence(token) else None

    def _valid_rules_age_cadence(self, token: _RulesAgeCadence) -> bool:
        return (
            token.serial == self._rules_age_serial
            and token.owner is self.engine
            and token.clock is getattr(token.owner, "clock", None)
            and callable(token.clock)
            and token.context is self._rules_context_held
            and token.interest == self._rules_interest
            and token.interest[1]
            and self._rules_context_valid(token.context)
            and self.tabs.currentWidget() is self.rules_page
            and self.rules_page.isVisible()
            and self.isVisible()
        )

    def _receive_rules_age_cadence(self, token: _RulesAgeCadence | None, now: Any) -> None:
        """Admit only the same cadence; never obtain another time or document."""
        if token is None or token.serial != self._rules_age_serial:
            return
        moment = _utc_date(now)
        self._rules_age_sample = (
            (token, moment) if moment is not None and self._valid_rules_age_cadence(token) else None
        )
        self._render_rules_age_status()

    def _rules_status_text(
        self,
        context: RulesContext,
        received: RulesResult | None,
        pending: bool,
        failed: bool,
        dirty: bool,
    ) -> str:
        """Compose the existing status from received RAM, including a valid age."""
        lines = []
        if pending:
            lines.append(context.language.tr(CALCULATING))
        elif failed:
            lines.append(context.language.tr(FAILED))
        elif dirty:
            lines.append(context.language.tr(DIRTY))
        if received is not None:
            if pending or failed or dirty:
                lines.append(context.language.tr(PREVIOUS))
            moment = _utc_date(received.completed_at)
            if moment is not None:
                date = f"{context.language.date(moment)} {moment:%H:%M} UTC"
                sample = self._rules_age_sample
                hours = None
                if sample is not None:
                    token, now = sample
                    if token.context is context and self._valid_rules_age_cadence(token):
                        value = (now - moment).total_seconds() / 3600
                        if isfinite(value) and value >= 0:
                            hours = value
                if hours is None:
                    lines.append(context.language.tr(COMPLETED).format(date))
                else:
                    age = context.language.tr(msg.AGO).format(msg.duration(hours, context.language))
                    lines.append(context.language.tr(COMPLETED_AGED).format(date, age))
        return "\n".join(lines)

    def _render_rules_age_status(self) -> None:
        """Update only the label, stopping if a setter receives newer state."""
        context = self._rules_context_held
        if not self._rules_context_valid(context):
            return
        state = (
            self._rules_render_generation,
            self._rules_revision,
            self._rules_dirty,
            self._rules_failed_revision,
            self._rules_age_serial,
        )
        interest, sample = self._rules_interest, self._rules_age_sample
        received_owner, inflight = self._rules_received, self._rules_inflight

        def guard() -> bool:
            return (
                state
                == (
                    self._rules_render_generation,
                    self._rules_revision,
                    self._rules_dirty,
                    self._rules_failed_revision,
                    self._rules_age_serial,
                )
                and self._rules_received is received_owner
                and self._rules_inflight is inflight
                and self._rules_age_sample is sample
                and context is self._rules_context_held
                and interest == self._rules_interest
                and interest[1]
                and self._rules_context_valid(context)
                and self.tabs.currentWidget() is self.rules_page
                and self.rules_page.isVisible()
                and self.isVisible()
            )

        received = self._rules_received
        if received is not None and not self._rules_context_valid(received.request.context):
            received = None
        pending = self._rules_inflight is not None and self._rules_context_valid(self._rules_inflight.context)
        failed = self._rules_failed_revision == self._rules_revision
        status = self._rules_status_text(context, received, pending, failed, self._rules_dirty)
        if guard() and self.rules_status.text() != status:
            self.rules_status.setText(status)
        visible = bool(status) and received is not None
        if guard() and self.rules_status.isHidden() == visible:
            self.rules_status.setVisible(visible)

    def _rules_context(self) -> RulesContext:
        """Capture on the GUI; the worker never obtains a new catalogue or widget."""
        owner = self.engine
        window_settings, engine_settings = self.settings, owner.settings
        return RulesContext(
            owner,
            window_settings,
            engine_settings,
            _data_paths(window_settings, engine_settings),
            _rules_paths(window_settings, engine_settings),
            self.rules,
            owner.rules,
            (window_settings.power, engine_settings.power),
            i18n.interface(),
            i18n.capture_interface(),
            terms.language(),
        )

    def _rules_context_valid(self, context: RulesContext | None) -> bool:
        """Only ordinary Python state and lexical paths, also safe outside the GUI."""
        if (
            not isinstance(context, RulesContext)
            or self._rules_stopping
            or self.quitting
            or context.owner is not self.engine
            or context.owner.stop_event.is_set()
        ):
            return False
        try:
            current = i18n.capture_interface()
            return (
                context.window_settings is self.settings
                and context.engine_settings is context.owner.settings
                and context.paths == _data_paths(self.settings, context.owner.settings)
                and context.rules_paths == _rules_paths(self.settings, context.owner.settings)
                and context.window_rules is self.rules
                and context.engine_rules is context.owner.rules
                and context.powers == (self.settings.power, context.owner.settings.power)
                and context.interface.code == current.code
                and context.interface.catalogue is current.catalogue
                and context.game_language == terms.language()
            )
        except (AttributeError, TypeError, ValueError):
            return False

    def _sync_rules_interest(self, *, hidden: bool = False) -> None:
        """Publish actual visibility on the GUI before any queued computation."""
        active = (
            not hidden
            and not self._rules_stopping
            and not self.quitting
            and self.tabs.currentWidget() is self.rules_page
            and self.rules_page.isVisible()
            and self.isVisible()
        )
        epoch, previous = self._rules_interest
        if active != previous:
            self._rules_interest = (epoch + 1, active)
            if not active:
                self._pending_glossary = None
                self._activity_link = None
                self._rules_navigation_serial += 1
            self._rules_age_sample = None
            self._rules_age_serial += 1
            self._rules_render_generation += 1
            if active and self._rules_failed_revision == self._rules_revision:
                self._invalidate_rules_document(retire_link=False)
        if active:
            self._sync_rules_document()

    def _invalidate_rules_document(self, *, retire_link: bool = True) -> None:
        if self._rules_stopping or self.quitting:
            return
        self._rules_revision += 1
        if retire_link:
            self._activity_link = None
        self._rules_dirty = True
        self._rules_failed_revision = None
        self._rules_render_generation += 1
        self._render_rules_document()

    def refresh_rules(self) -> None:
        """The existing explicit local action; a hidden call only marks it dirty."""
        self._invalidate_rules_document()
        self._sync_rules_interest()
        if self._rules_interest[1]:
            self._show_rules_combat(force=True)

    def _sync_rules_document(self) -> None:
        if self._rules_stopping or self.quitting:
            return
        if not self._rules_context_valid(self._rules_context_held):
            self._rules_age_sample = None
            self._rules_age_serial += 1
            self._rules_context_held = self._rules_context()
            self._rules_revision += 1
            self._rules_dirty = True
            self._rules_failed_revision = None
            self._rules_received = None
            self._rules_base_html = ""
            self._rules_render_generation += 1
        if not self._rules_context_valid(self._rules_context_held):
            return
        if not self._rules_interest[1]:
            return
        if self._rules_inflight is None and self._rules_dirty:
            self._rules_serial += 1
            request = RulesRequest(
                self._rules_context_held,
                self._rules_revision,
                self._rules_serial,
                self._rules_interest,
            )
            self._rules_inflight = request
            self._rules_render_generation += 1
            self._render_rules_document()
            if not self._rules_context_valid(request.context) or self._rules_interest != request.interest:
                self._receive_rules_document(request, RulesResult(request, "retired"))
                return
            self._request_view(
                "rules_document",
                lambda: self._compute_rules_document(request),
                lambda result: self._receive_rules_document(request, result),
            )
        else:
            self._render_rules_document()

    def _compute_rules_document(self, request: RulesRequest) -> RulesResult:
        """No Qt getter, global interface installation, retry or exception payload."""
        try:
            if self._rules_interest != request.interest or not self._rules_context_valid(request.context):
                return RulesResult(request, "retired")
            with terms.using(request.context.game_language):
                document = request.context.owner.rules_document_for_ui(lang=request.context.language)
            if not self._rules_context_valid(request.context):
                return RulesResult(request, "retired")
            completed = _utc_date(request.context.owner.clock())
            if not self._rules_context_valid(request.context):
                return RulesResult(request, "retired")
            if not activities.is_rules_document_view(document) or completed is None:
                return RulesResult(request, "error")
            return RulesResult(request, "ok", document, completed)
        except Exception:  # noqa: BLE001 - a correlated terminal never carries diagnostics
            return RulesResult(request, "error" if self._rules_context_valid(request.context) else "retired")

    def _receive_rules_document(self, request: RulesRequest, result: Any) -> None:
        if not isinstance(result, RulesResult) or result.request is not request or self._rules_inflight is not request:
            return
        self._rules_inflight = None
        self._rules_render_generation += 1
        if self._rules_context_valid(request.context):
            valid_success = (
                result.status == "ok"
                and activities.is_rules_document_view(result.document)
                and _utc_date(result.completed_at) is not None
            )
            if valid_success:
                # Even an older data revision is useful as a qualified last document.
                self._rules_received = result
                self._rules_base_html = result.html
                if request.revision == self._rules_revision:
                    self._rules_dirty = False
                    self._rules_failed_revision = None
            elif request.revision == self._rules_revision:
                changed_interest = self._rules_interest != request.interest
                if result.status == "retired" and changed_interest:
                    self._rules_dirty = True
                else:
                    self._rules_dirty = False
                    self._rules_failed_revision = self._rules_revision
        else:
            self._rules_dirty = True
        self._sync_rules_document()

    def _render_rules_document(self) -> None:
        """One guarded painter composes two compatible received owners from RAM."""
        if self._rules_stopping or self.quitting or not self._rules_interest[1]:
            return
        context = self._rules_context_held
        if not self._rules_context_valid(context):
            return
        self._rules_render_generation += 1
        generation = self._rules_render_generation

        def guard() -> bool:
            return (
                generation == self._rules_render_generation
                and self._rules_interest[1]
                and not self._rules_stopping
                and not self.quitting
                and self.tabs.currentWidget() is self.rules_page
                and self.rules_page.isVisible()
                and self.isVisible()
                and self._rules_context_valid(context)
            )

        received = self._rules_received
        if received is not None and not self._rules_context_valid(received.request.context):
            received = None
        pending = self._rules_inflight is not None and self._rules_context_valid(self._rules_inflight.context)
        failed = self._rules_failed_revision == self._rules_revision and self._rules_context_valid(
            self._rules_context_held
        )
        status = self._rules_status_text(context, received, pending, failed, self._rules_dirty)
        base = received.html if received is not None else ""
        combat = ""
        if self._rules_context_valid(self._rules_combat_context):
            combat = self._rules_combat_notice + self._rules_combat_fragment
        body = combat + self._contextual_rule_html(received, base)
        if not guard():
            return
        self._rules_base_html = base
        empty = received is None
        if empty:
            self.rules_empty.set_heading(status or context.language.tr(EMPTY), warning=failed)
            if not guard():
                return
            self.rules_empty_body.setText(context.language.tr(WAITING_HELP if pending else RETRY_HELP))
        for setter, value in (
            (self.rules_empty.setVisible, empty),
            (self.rules_reader.setVisible, bool(body)),
            (self.rules_status.setText, status),
            (self.rules_status.setVisible, bool(status) and not empty),
            (self.rules_refresh.setEnabled, self._rules_inflight is None),
        ):
            if not guard():
                return
            setter(value)
        if not guard():
            return
        from emerit.app.system_sheet import SystemSheet

        painted = SystemSheet._show_html(self.rules_view, self._rules_combat_html, body)
        if guard():
            self._rules_combat_html = painted
            self._render_rules_outline(received, guard)
            if guard():
                self._follow_glossary_link()
            if guard():
                self._follow_activity_link()

    def open_rule(self, rule_id: str, *, context: ActivityTargetRule) -> bool:
        """Open only a rule attested by the activity sheet that issued the gesture."""
        source = self.tabs.currentWidget()
        if (
            source not in self.sheets
            or not self.isVisible()
            or type(context) is not ActivityTargetRule
            or not source.activity_rule_current(context)
            or rule_id != context.rule_id
        ):
            return False
        rules_context = self._rules_context()
        activity = rules_context.engine_rules.activities.get(context.activity)
        if (
            not self._rules_context_valid(rules_context)
            or source.rules is not rules_context.engine_rules
            or activity is None
        ):
            return False
        field = activity.target_rule_field(context.effect, context.target_power)
        if rule_id != f"powerplay.activities.{context.activity}.{field}":
            return False
        origin = self._activity_rule_location(source, context)
        self._rules_navigation_serial += 1
        self._pending_glossary = None
        self._activity_link = _ActivityLink(source, context, rules_context, self._rules_navigation_serial)
        self._show_rules_page(origin)
        return True

    def _activity_link_current(self, link: _ActivityLink) -> bool:
        return (
            self._rules_context_valid(link.context)
            and (not link.pending or link.serial == self._rules_navigation_serial)
            and link.source.activity_rule_current(link.receipt)
        )

    def refresh_activity_rule_context(self) -> None:
        """Remove a displayed local condition as soon as its sheet retires the receipt."""
        link = self._activity_link
        if link is not None and not self._activity_link_current(link):
            self._activity_link = None
            self._render_rules_document()

    def _contextual_rule_html(self, received: RulesResult | None, base: str) -> str:
        link = self._activity_link
        if link is None:
            return base
        if not self._activity_link_current(link) or self._rules_failed_revision == self._rules_revision:
            self._activity_link = None
            return base
        if received is None or self._rules_dirty or received.request.revision != self._rules_revision:
            return base
        if link.received is received:
            return link.html
        receipt = link.receipt
        position = received.document.payment_position(receipt.activity)
        if position is None:
            self._activity_link = None
            return base
        language = link.context.language
        details = [
            language.tr(AT_SYSTEM).format(receipt.system_name),
            terms.term("activity", receipt.activity, link.context.game_language),
        ]
        facts = [terms.term("effect", receipt.effect, link.context.game_language)]
        if receipt.target_power:
            facts.append(language.tr(TARGET_POWER).format(receipt.target_power))
        facts.append(language.tr(TARGET_PASSED if receipt.eligible else TARGET_FAILED))
        caption = f"<b>{escape(' · '.join(details))}</b><br>{escape(' · '.join(facts))}<br>"
        link.received, link.html = received, base[:position] + caption + base[position:]
        return link.html

    def _follow_activity_link(self) -> None:
        link = self._activity_link
        if (
            link is None
            or not link.pending
            or link.received is None
            or link.received is not self._rules_outline_received
        ):
            return
        if not self._activity_link_current(link):
            self.refresh_activity_rule_context()
            return
        link.pending = False
        self._open_rules_outline_key(
            link.received,
            activities.activity_section_key(link.receipt.activity),
            anchor=activities.payment_anchor(link.receipt.activity),
        )

    def open_glossary(self) -> None:
        """Open the glossary from local help, retaining the screen that issued the gesture."""
        context = self._rules_context()
        if not self.isVisible() or not self._rules_context_valid(context):
            return
        self._rules_navigation_serial += 1
        showed_local_rule = self._activity_link is not None
        self._activity_link = None
        self._pending_glossary = (context, self._rules_navigation_serial)
        self._show_rules_page(self._location())
        if showed_local_rule and self._rules_interest[1] and self._rules_received is not None:
            self._render_rules_document()
        self._follow_glossary_link()

    def _show_rules_page(self, origin: navigation.Location) -> None:
        if self.tabs.currentWidget() is not self.rules_page:
            navigation.push(self.history, origin)
            self._navigating = True
            try:
                self.tabs.setCurrentWidget(self.rules_page)
            finally:
                self._navigating = False
            self._show_back_buttons()

    def _follow_glossary_link(self) -> None:
        pending = self._pending_glossary
        if pending is None:
            return
        context, serial = pending
        if serial != self._rules_navigation_serial or not self._rules_context_valid(context):
            self._pending_glossary = None
            return
        received = self._rules_outline_received
        if received is None:
            if self._rules_failed_revision == self._rules_revision:
                self._pending_glossary = None
            return
        if self._rules_interest[1] and received is self._rules_received:
            self._pending_glossary = None
            self._open_rules_outline_key(received, "rules-glossary")

    def _navigate_rules_section(self, received: RulesResult, key: str, *, anchor: str | None = None) -> bool:
        """Navigate the displayed receipt locally; the last accepted gesture wins."""

        def compatible() -> bool:
            return (
                not self._rules_stopping
                and not self.quitting
                and self._rules_interest[1]
                and received is self._rules_received
                and received is self._rules_outline_received
                and self._rules_context_valid(received.request.context)
                and self.tabs.currentWidget() is self.rules_page
                and self.rules_page.isVisible()
                and self.isVisible()
                and activities.is_rules_document_view(received.document)
                and type(key) is str
                and sum(section_key == key for section_key, _title in received.document.sections) == 1
                and (
                    anchor is None
                    or (
                        self._activity_link is not None
                        and self._activity_link.received is received
                        and self._activity_link_current(self._activity_link)
                        and anchor == activities.payment_anchor(self._activity_link.receipt.activity)
                    )
                )
            )

        if not compatible():
            return False
        self._rules_navigation_serial += 1
        serial = self._rules_navigation_serial

        def navigate() -> None:
            if serial == self._rules_navigation_serial and compatible():
                self._place_rules_cursor(anchor or key)
                self.rules_view.scrollToAnchor(anchor or key)

        navigate()
        # _show_html has already scheduled its one layout restoration. A bounded
        # local phase preserves the accepted gesture without changing that owner.
        self._defer_rules_navigation(navigate)
        return True

    def _stop_rules_document(self) -> None:
        self._pending_glossary = None
        self._activity_link = None
        self._activity_return = None
        self._rules_age_sample = None
        self._rules_age_serial += 1
        self._rules_stopping = True
        self._rules_interest = (self._rules_interest[0] + 1, False)
        self._rules_inflight = None
        self._rules_render_generation += 1
