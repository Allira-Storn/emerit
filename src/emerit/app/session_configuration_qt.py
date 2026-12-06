# SPDX-License-Identifier: GPL-3.0-or-later
"""Observe session settings once per compatible Advanced exposure."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFormLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import i18n
from emerit.app import session_configuration, settings_view
from emerit.app.fit import WrapLabel
from emerit.app.startup_preferences_qt import StartupPreferencesBar
from emerit.app.tab_workspace import exposed


class SessionConfigurationMixin:
    """Keep the existing selectable rows, without periodic acquisition."""

    def _build_session_configuration(
        self,
        value_factory: Callable[[str], QWidget],
        preferences: StartupPreferencesBar | None = None,
    ) -> QGroupBox:
        self._session_config_generation = getattr(self, "_session_config_generation", 0) + 1
        self._session_config_stopped = getattr(self, "_session_config_stopped", False)
        self._session_config_engine = self.engine
        self._session_config_path = str(self.engine.settings.db_path)
        self._session_config_epoch = 0
        self._session_config_visible = False
        self._session_config_busy = False
        self._session_config_attempt_context = None
        self._session_config_attempt_settings = None
        self._session_config_snapshot = None
        self._session_config_snapshot_owner = None
        self._session_config_status = "initial"
        self._session_config_words = ("", "")
        self._session_config_language = i18n.interface()
        self._session_config_render_generation = 0
        self._session_config_factory = value_factory
        self._session_preferences = preferences
        self._session_config_rows = {}
        box = QGroupBox()
        self.session_configuration_box = box
        layout = QVBoxLayout(box)
        if preferences is not None:
            help_text = WrapLabel(
                i18n.tr(
                    "Déplie une rubrique pour modifier ses préférences. "
                    "Enregistre tes choix puis redémarre Emerit pour les appliquer."
                )
            )
            layout.addWidget(help_text)
        status = WrapLabel()
        status.setTextFormat(Qt.TextFormat.PlainText)
        status.setWordWrap(True)
        self.session_configuration_status = status
        layout.addWidget(status)
        source_help = WrapLabel()
        source_help.setTextFormat(Qt.TextFormat.PlainText)
        source_help.setWordWrap(True)
        self.session_configuration_source_help = source_help
        self.session_configuration_copy_button = QPushButton()
        self.session_configuration_copy_button.clicked.connect(self._copy_session_configuration)
        copy_help = WrapLabel()
        copy_help.setTextFormat(Qt.TextFormat.PlainText)
        copy_help.setWordWrap(True)
        self.session_configuration_copy_help = copy_help
        content = QWidget()
        self._session_config_content = content
        form = QFormLayout(content)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.session_configuration_form = form
        self.session_configuration_values = {}
        self._session_config_labels = {}
        self._session_config_keys = ()
        self._session_config_group_buttons = {}
        self._session_config_group_members = {}
        self._session_config_group_open = {}
        self._session_config_group_tokens = {}
        layout.addWidget(content)
        layout.addWidget(source_help)
        layout.addWidget(self.session_configuration_copy_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(copy_help)
        self._session_config_owner = (id(self), id(box), id(form), self._session_config_generation)
        self._render_session_configuration()
        return box

    def _session_config_owner_current(self) -> bool:
        return self._session_config_owner == (
            id(self),
            id(self.session_configuration_box),
            id(self.session_configuration_form),
            self._session_config_generation,
        )

    def _session_config_session_current(self) -> bool:
        try:
            engine = self.engine
            if getattr(self, "quitting", False) or self._session_config_engine.stop_event.is_set():
                self._session_config_stopped = True
            return (
                self._session_config_owner_current()
                and not self._session_config_stopped
                and engine is self._session_config_engine
                and str(engine.settings.db_path) == self._session_config_path
            )
        except (AttributeError, RuntimeError):
            return False

    def _session_config_exposed(self) -> bool:
        page = getattr(self, "settings_page", None)
        try:
            return bool(
                page is not None
                and self.isVisible()
                and exposed(self.tabs, page)
                and page.isVisible()
                and page.section == "advanced"
            )
        except RuntimeError:
            return False

    def _session_config_context(self) -> tuple[Any, ...] | None:
        if not self._session_config_session_current() or not self._session_config_exposed():
            return None
        return (self._session_config_owner, self._session_config_epoch, id(self.engine), self._session_config_path)

    def _session_config_previous_compatible(self) -> bool:
        return (
            self._session_config_snapshot is not None
            and self._session_config_session_current()
            and self._session_config_snapshot_owner == self._session_config_owner
        )

    def _render_session_configuration(self) -> None:
        language = i18n.interface()
        state = self._session_config_status
        snapshot = self._session_config_snapshot
        self._session_config_render_generation += 1
        generation = self._session_config_render_generation
        owner = self._session_config_owner
        form_generation = self._session_config_generation
        box, form = self.session_configuration_box, self.session_configuration_form
        values = settings_view.session_configuration_view(state, language)

        def frame_current() -> bool:
            return (
                self._session_config_render_generation == generation
                and self._session_config_snapshot is snapshot
                and self._session_config_status == state
                and self._session_config_owner == owner
                and self._session_config_generation == form_generation
                and self.session_configuration_box is box
                and self.session_configuration_form is form
            )

        def current() -> bool:
            return frame_current() and self._session_config_previous_compatible() and self._session_config_exposed()

        def ready() -> bool:
            if not current():
                return False
            if i18n.interface() is language:
                return True
            # Keep D393's conservative term fallback without touching a newer projection.
            key = "stronghold_carrier_names"
            label = self._session_config_labels.get(key)
            if label is not None:
                if label.text() != key and current():
                    label.setText(key)
                if label.toolTip() and current():
                    label.setToolTip("")
            return False

        try:
            self.session_configuration_box.setTitle(
                language.tr("Préférences de démarrage") if self._session_preferences is not None else values["title"]
            )
            status = self.session_configuration_status
            if status.text() != values["status"]:
                status.setText(values["status"])
            status.setVisible(bool(values["status"]))
            compatible = self._session_config_previous_compatible()
            if self._session_preferences is not None:
                self._session_preferences.set_available(
                    compatible and state == "received" and self._session_config_exposed()
                )
            self._session_config_content.setVisible(compatible)
            copy_help = self.session_configuration_copy_help
            if copy_help.text() != values["copy_help"]:
                copy_help.setText(values["copy_help"])
            copy_help.setVisible(compatible and self._session_config_exposed())
            if not frame_current():
                return
            source_help = self.session_configuration_source_help
            if source_help.text() != values["source_help"]:
                source_help.setText(values["source_help"])
            if not frame_current():
                return
            source_help.setVisible(compatible and self._session_config_exposed() and i18n.interface() is language)
            if not frame_current():
                return
            self._session_config_words = (values["title"], values["status"])
            self._session_config_language = language
            if compatible and self._session_config_exposed():
                self._render_session_configuration_groups(language, ready)
                if not ready():
                    return
                term = self._session_configuration_term_context(language)
                sources = snapshot.sources
                chosen = (
                    sources.chosen_keys
                    if session_configuration.valid_sources(snapshot.settings, sources)
                    and sources.owner is self._session_config_engine
                    else frozenset()
                )
                for key, raw in snapshot.rows:
                    if not ready():
                        return
                    label = self._session_config_labels[key]
                    text = settings_view.session_configuration_label(
                        key, language, term=term, chosen_in_window=key in chosen
                    )
                    tooltip = settings_view.session_configuration_tip(key, language, term=term)
                    if self._session_preferences is not None and key in self._session_preferences.editors:
                        text = text.splitlines()[0]
                        tooltip = key
                    displayed = settings_view.session_configuration_value(
                        key, raw, language, built_in_rules=snapshot.settings.rules_file is None
                    )
                    if key == "stronghold_carrier_names" and (
                        term is None
                        or self._session_configuration_term_context(language) is not term
                        or i18n.interface() is not language
                    ):
                        text, tooltip = key, ""
                    if not ready():
                        return
                    if label.text() != text:
                        label.setText(text)
                    if not ready():
                        return
                    if label.toolTip() != tooltip:
                        label.setToolTip(tooltip)
                    if not ready():
                        return
                    field = self.session_configuration_values[key]
                    if field.toPlainText() != displayed:
                        field.setPlainText(displayed)
                if not ready():
                    return
            button = self.session_configuration_copy_button
            button.setText(values["copy"])
            button.setEnabled(
                self._session_config_status in {"received", "previous"}
                and self._session_config_previous_compatible()
                and self._session_config_exposed()
            )
        except RuntimeError:
            return  # The synchronous projection may have lost its window owner.

    def _session_config_group_current(
        self,
        group: str,
        button: QToolButton,
        owner: tuple[Any, ...],
        snapshot: session_configuration.Snapshot | None,
        status: str,
        members: tuple[str, ...],
    ) -> bool:
        return (
            snapshot is not None
            and owner == self._session_config_owner
            and self._session_config_group_buttons.get(group) is button
            and self._session_config_group_members.get(group) == members
            and self._session_config_snapshot is snapshot
            and self._session_config_status == status
            and status in {"received", "previous"}
            and self._session_config_previous_compatible()
            and self._session_config_exposed()
        )

    def _apply_session_configuration_group_visibility(
        self,
        group: str,
        button: QToolButton,
        opened: bool,
        *,
        move_focus: bool = False,
        guard: Callable[[], bool] | None = None,
    ) -> None:
        """Apply one group's visibility without withdrawing a fresh values render."""
        owner = self._session_config_owner
        snapshot, status = self._session_config_snapshot, self._session_config_status
        members = self._session_config_group_members.get(group, ())
        if (
            not members
            or not self._session_config_group_current(group, button, owner, snapshot, status, members)
            or (guard is not None and not guard())
        ):
            return
        token = object()
        self._session_config_group_tokens[group] = token

        def current() -> bool:
            return (
                self._session_config_group_tokens.get(group) is token
                and self._session_config_group_open.get(group, False) is opened
                and self._session_config_group_current(group, button, owner, snapshot, status, members)
                and (guard is None or guard())
            )

        try:
            if not current():
                return
            if button.isChecked() != opened:
                blocked = button.blockSignals(True)
                try:
                    button.setChecked(opened)
                finally:
                    button.blockSignals(blocked)
            if not current():
                return
            arrow = Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow
            if button.arrowType() != arrow:
                button.setArrowType(arrow)
            if not current():
                return
            if move_focus and not opened:
                focused = QApplication.focusWidget()
                if focused is not None and any(
                    focused is self._session_config_rows[key] or self._session_config_rows[key].isAncestorOf(focused)
                    for key in members
                ):
                    # Move only the field about to be hidden; never steal a later focus.
                    if not current():
                        return
                    button.setFocus(Qt.FocusReason.OtherFocusReason)
            for key in members:
                if not current():
                    return
                self.session_configuration_form.setRowVisible(self._session_config_rows[key], opened)
        except RuntimeError:
            return  # A detached/deleted owner cannot continue its old visibility pass.

    def _toggle_session_configuration_group(
        self, group: str, button: QToolButton, owner: tuple[Any, ...], opened: bool
    ) -> None:
        snapshot, status = self._session_config_snapshot, self._session_config_status
        members = self._session_config_group_members.get(group, ())
        if type(opened) is not bool or not members:
            return
        if not self._session_config_group_current(group, button, owner, snapshot, status, members):
            return
        self._session_config_group_open[group] = opened
        self._apply_session_configuration_group_visibility(group, button, opened, move_focus=True)

    def _render_session_configuration_groups(self, language: i18n.Lang, ready: Callable[[], bool]) -> None:
        for group, button in tuple(self._session_config_group_buttons.items()):
            if not ready():
                return
            members = self._session_config_group_members[group]
            text = settings_view.session_configuration_group_label(group, len(members), language)
            if button.text() != text:
                button.setText(text)
            if not ready():
                return
            opened = self._session_config_group_open.get(group, False)
            self._apply_session_configuration_group_visibility(group, button, opened, guard=ready)

    def _session_configuration_term_context(self, language: i18n.Lang) -> session_configuration.TermReceipt | None:
        if not self._session_config_previous_compatible() or not self._session_config_exposed():
            return None
        getter = getattr(self._session_config_engine, "configuration_term_context", None)
        if getter is None:
            return None
        try:
            return getter(expected_lang=language)
        except Exception:
            return None  # A legacy or unavailable optional annotation never triggers a repair read.

    def _session_config_copy_current(
        self, snapshot: session_configuration.Snapshot | None, status: str, words: tuple[str, str]
    ) -> bool:
        return (
            not self._session_config_busy
            and snapshot is not None
            and self._session_config_snapshot is snapshot
            and status in {"received", "previous"}
            and status == self._session_config_status
            and words == self._session_config_words
            and all(type(word) is str and word for word in words)
            and self._session_config_previous_compatible()
            and self._session_config_exposed()
        )

    def _copy_session_configuration(self) -> None:
        """Use accepted RAM only; observe the clipboard only after our own write."""
        snapshot = self._session_config_snapshot
        status = self._session_config_status
        words = self._session_config_words
        language = self._session_config_language
        confirmed = False
        if self._session_config_copy_current(snapshot, status, words):
            try:
                payload = session_configuration.to_text(snapshot, title=words[0], notice=words[1])
                clipboard = QApplication.clipboard()
                if clipboard is not None and self._session_config_copy_current(snapshot, status, words):
                    clipboard.setText(payload)
                    confirmed = clipboard.text() == payload and self._session_config_copy_current(
                        snapshot, status, words
                    )
            except Exception:
                confirmed = False
        try:
            self.statusBar().showMessage(settings_view.session_configuration_copy_result(confirmed, language), 4000)
        except RuntimeError:
            return  # A retired window cannot present copy feedback.

    def _apply_session_configuration(self, snapshot: session_configuration.Snapshot) -> None:
        language = i18n.interface()
        form = self.session_configuration_form
        fields = self.session_configuration_values
        labels = self._session_config_labels
        keys = tuple(key for key, _value in snapshot.rows)
        group_buttons = None
        group_members = None
        if keys != self._session_config_keys:
            additions = {}
            for key, value in snapshot.rows:
                if key not in fields:
                    field = self._session_config_factory(
                        settings_view.session_configuration_value(
                            key, value, language, built_in_rules=snapshot.settings.rules_file is None
                        )
                    )
                    label = QLabel(key)
                    label.setTextFormat(Qt.TextFormat.PlainText)
                    label.setWordWrap(True)
                    label.setBuddy(field)
                    additions[key] = (field, label)
            old_buttons = self._session_config_group_buttons
            self._session_config_group_buttons = {}
            self._session_config_group_members = {}
            self._session_config_group_tokens = {}
            while form.rowCount():
                form.takeRow(0)
            for key in tuple(fields):
                if key not in keys:
                    fields.pop(key)
                    row = self._session_config_rows.pop(key)
                    if self._session_preferences is not None:
                        self._session_preferences.forget(key)
                    label = labels.pop(key)
                    row.hide()
                    label.hide()
                    row.deleteLater()
                    label.deleteLater()
            for key, _value in snapshot.rows:
                if key not in fields:
                    fields[key], labels[key] = additions[key]
                    row = (
                        fields[key]
                        if self._session_preferences is None
                        else self._session_preferences.row(key, fields[key])
                    )
                    self._session_config_rows[key] = row
                    labels[key].setBuddy(row.focusProxy() or fields[key])
            self.session_configuration_values = {key: fields[key] for key in keys}
            self._session_config_labels = {key: labels[key] for key in keys}
            group_buttons = {}
            group_members = dict(settings_view.session_configuration_groups(keys))
            for group, members in group_members.items():
                button = old_buttons.get(group)
                if button is None:
                    button = QToolButton()
                    button.setCheckable(True)
                    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                    owner = self._session_config_owner
                    button.toggled.connect(
                        lambda opened, group=group, button=button, owner=owner: (
                            self._toggle_session_configuration_group(group, button, owner, opened)
                        )
                    )
                self._session_config_group_open.setdefault(group, False)
                form.addRow(button)
                for key in members:
                    form.addRow(labels[key], self._session_config_rows[key])
                group_buttons[group] = button
            for group, button in old_buttons.items():
                if group not in group_buttons:
                    button.hide()
                    button.deleteLater()
            self._session_config_keys = keys
        self._session_config_snapshot = snapshot
        self._session_config_snapshot_owner = self._session_config_owner
        self._session_config_status = "received"
        if group_buttons is not None:
            self._session_config_group_members = group_members
            self._session_config_group_buttons = group_buttons
        self._render_session_configuration()

    def _session_config_unavailable(self) -> None:
        self._session_config_status = "previous" if self._session_config_previous_compatible() else "unavailable"
        self._render_session_configuration()

    def _sync_session_configuration(self, *, hidden: bool = False) -> None:
        if not hasattr(self, "session_configuration_box"):
            return
        exposed = not hidden and self._session_config_exposed()
        if not exposed:
            if self._session_config_visible:
                self._session_config_epoch += 1
            self._session_config_visible = False
            self._session_config_attempt_context = None
            self._session_config_attempt_settings = None
            return
        if not self._session_config_visible:
            self._session_config_epoch += 1
            self._session_config_visible = True
        context = self._session_config_context()
        if context is None:
            self._session_config_unavailable()
            return
        settings = self.engine.settings
        if self._session_config_busy or (
            self._session_config_attempt_context == context and self._session_config_attempt_settings is settings
        ):
            return
        self._session_config_attempt_context = context
        self._session_config_attempt_settings = settings  # Retain identity even after an unsuccessful observation.
        self._session_config_busy = True
        try:
            data = self._session_config_engine.settings_view(expected_settings=settings)
            sources = None
            try:
                getter = getattr(self._session_config_engine, "configuration_sources", None)
                if getter is not None:
                    received = getter(expected_settings=settings)
                    if (
                        session_configuration.valid_sources(settings, received)
                        and received.owner is self._session_config_engine
                    ):
                        sources = received
            except Exception:
                pass  # Optional provenance does not discard otherwise legitimate values.
            snapshot = session_configuration.receive(settings, data, sources=sources)
            if self._session_config_context() != context or self.engine.settings is not settings:
                self._session_config_unavailable()
                return
            self._apply_session_configuration(snapshot)
            if self._session_config_context() != context or self.engine.settings is not settings:
                self._session_config_unavailable()
        except Exception:
            self._session_config_unavailable()
        finally:
            self._session_config_busy = False

    def _stop_session_configuration(self) -> None:
        if not hasattr(self, "session_configuration_box"):
            return
        self._session_config_stopped = True
        self._sync_session_configuration(hidden=True)
        self._session_config_unavailable()
