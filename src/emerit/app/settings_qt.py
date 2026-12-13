# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Settings controls and navigation, hosted by the main window."""

from __future__ import annotations

import html
import math
import re
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from threading import Event
from typing import Any

from PySide6.QtCore import QDateTime, QLocale, QStringListModel, Qt, QTimer, QTimeZone, Signal
from PySide6.QtGui import QAction, QColor, QPalette, QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDateTimeEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QSystemTrayIcon,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import PROJECT_URL, __version__, alerts, i18n, profile, seed, share, terms, update
from emerit import strategy as strategy_engine
from emerit.app import frame_view, guide_qt, present, settings_view, theme
from emerit.app.engine import (
    JOURNAL_FILE_COUNT_ENTRY_LIMIT,
    PublicDestination,
    PublicDestinationChanged,
    RecapSuperseded,
)
from emerit.app.faction_preview_qt import FactionPreviewMixin
from emerit.app.fit import ElidedLabel, FlowLayout, WrapLabel, WrappingWidget, bounded_resize, pair, rich
from emerit.app.interface_language_qt import InterfaceLanguageMixin
from emerit.app.session_configuration_qt import SessionConfigurationMixin
from emerit.app.settings_view import (
    FIXED_KEPT_WORDS,
    FIXED_LEFT_WORDS,
    FIXED_PENDING_WORDS,
    GAME_LANGUAGE_ITEM,
    GAME_LANGUAGE_REWRITE_WORDS,
    GAME_LANGUAGE_SET_WORDS,
    GAME_LANGUAGE_UNKNOWN,
    GAME_TERMS_TIP,
    LANGUAGE_REWRITE_WORDS,
    LANGUAGE_SET_WORDS,
    LANGUAGE_TIP,
    PREVIEW_LANGUAGE_WORDS,
    WEBHOOK_LANGUAGE_TIP,
    WEBHOOK_LANGUAGE_UNLINKED,
    auto_kept,
)
from emerit.app.startup_preferences_qt import StartupPreferencesBar
from emerit.app.tab_workspace import exposed
from emerit.i18n import N_, ntr, tr
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.rules import squadron_periods
from emerit.storage import update_checks, usage

FACTION_FIELD_MIN = 160
WEBHOOK_REQUESTS = count(1)
AUTO_SCOPE_CONTROLS = (
    "radius_ly",
    "center",
    "center_system",
    "window_hours",
    "powers",
    "squad_section",
    "faction",
    "controlled_only",
)


def _manual_send_feedback(result: Any) -> tuple[str, int]:
    if isinstance(result, PublicDestinationChanged):
        return tr("Le salon a changé. Vérifie-le avant de réessayer."), 10000
    if isinstance(result, share.ManualSendUnconfirmed):
        return tr("Le message a peut-être été publié. Vérifie dans Discord avant de renvoyer."), 15000
    if isinstance(result, Exception):
        return tr("envoi impossible : {0}").format(i18n.reason(result)), 15000
    return str(result), 8000


def _line(*widgets: QWidget, stretch: bool = True) -> QWidget:
    """Place controls side by side, without margins, in a form row."""
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    for index, widget in enumerate(widgets):
        row.addWidget(widget, 1 if index == 0 and (not stretch) else 0)
    if stretch:
        row.addStretch(1)
    return holder


def _flow(*widgets: QWidget) -> QWidget:
    """Wrap controls when their card narrows rather than widening the whole page."""
    holder = QWidget()
    flow = FlowLayout(holder)
    flow.setContentsMargins(0, 0, 0, 0)
    for widget in widgets:
        flow.addWidget(widget)
    return holder


def _choices(options: tuple[tuple[str, Any], ...]) -> QComboBox:
    """Build a translated choice list from marked labels and values."""
    combo = QComboBox()
    for text, value in options:
        combo.addItem(tr(text), value)
    return combo


def show_update_history(label: QLabel, state: update_checks.CheckState | None) -> None:
    lang = i18n.interface()
    lines = []
    if state and state.succeeded:
        lines.append(
            lang.tr(N_("Dernière vérification réussie le {0}.")).format(
                lang.date_time(state.succeeded.astimezone(), year=True)
            )
        )
    if state and state.failed:
        lines.append(
            lang.tr(N_("Dernière tentative en échec le {0}.")).format(
                lang.date_time(state.failed.astimezone(), year=True)
            )
        )
    label.setText("\n".join(lines))
    label.setVisible(bool(lines))


class PowersButton(QToolButton):
    """Choose powers for Powerplay digests and reports; no selection means all powers."""

    changed = Signal()

    def __init__(self, powers: Sequence[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        self.setToolTip(
            tr(
                "Les systèmes à faire tomber de la synthèse et du rapport Powerplay : ceux des puissances"
                " cochées, ou de toutes (tour d'horizon des opportunités) quand aucune ne l'est. "
                "Indépendant des puissances ciblées de l'écran Stratégie."
            )
        )
        self._quiet = False
        menu = QMenu(self)
        every = QAction(tr("Toutes : tour d'horizon"), menu)
        every.triggered.connect(self._clear)
        menu.addAction(every)
        menu.addSeparator()
        self.choices: dict[str, QAction] = {}
        for power in powers:
            action = QAction(power, menu)
            action.setCheckable(True)
            action.toggled.connect(lambda _checked: self._changed())
            menu.addAction(action)
            self.choices[power] = action
        self.setMenu(menu)
        self._label()

    def value(self) -> list[str]:
        return [power for power, action in self.choices.items() if action.isChecked()]

    def set_value(self, powers: Sequence[str]) -> None:
        self._quiet = True
        try:
            for power, action in self.choices.items():
                action.setChecked(power in powers)
        finally:
            self._quiet = False
        self._label()

    def _clear(self) -> None:
        self.set_value([])
        self.changed.emit()

    def _changed(self) -> None:
        self._label()
        if not self._quiet:
            self.changed.emit()

    def _label(self) -> None:
        """Show all powers, their names or the selected count."""
        chosen = self.value()
        if not chosen:
            text = tr("toutes")
        elif len(chosen) <= 2:
            text = ", ".join(chosen)
        else:
            text = tr("{0} choisies").format(len(chosen))
        self.setText(f"{text} ▾")


class AutoPreview(QDialog):
    """Preview the pending alert and weekly report for a channel, without sending."""

    def __init__(self, parent: QWidget, kind: str, data: dict[str, Any]) -> None:
        super().__init__(parent)
        self.kind = kind
        self.data = data
        self.lang = share.channel_lang(kind, data.get("language"))
        label = share.destination_label(kind, i18n.interface())
        self.setWindowTitle(tr("Envois automatiques — webhook {0}").format(label))
        bounded_resize(self, 760, 700)
        layout = QVBoxLayout(self)
        self.language = QLabel(tr(PREVIEW_LANGUAGE_WORDS).format(tr(terms.LANGUAGE_WORDS[self.lang.code])))
        self.language.setStyleSheet(theme.muted_style())
        layout.addWidget(self.language)
        self.scope = QLabel(rich(present.discord_scope_html(data.get("scope") or {}, kind, theme.color("warn"))))
        self.scope.setTextFormat(Qt.TextFormat.RichText)
        self.scope.setWordWrap(True)
        self.scope.setStyleSheet(theme.muted_style())
        self.scope.setVisible(bool(data.get("scope")))
        layout.addWidget(self.scope)
        self.preview = QTextBrowser()
        self.preview.setOpenLinks(False)
        self.preview.setOpenExternalLinks(False)
        batches = list(data.get("alert_batches") or [])
        first = data.get("alerts")
        inconsistent_batches = bool(first and batches and first != batches[0])
        if first and first not in batches:
            batches.insert(0, first)
        heading = (
            ntr("{0} message d'alerte dans l'aperçu", "{0} messages d'alerte dans l'aperçu", len(batches)).format(
                present.integer_text(len(batches))
            )
            if len(batches) > 1
            else tr("Alertes automatiques")
        )
        parts = [f"<h3>{html.escape(heading)}</h3>"]
        enabled = data.get("alerts_enabled")
        conflicts = data.get("conflicts_enabled")
        if kind == "powerplay":
            status = (
                tr("Alertes de défense Powerplay activées.")
                if enabled is True
                else tr("Alertes de défense Powerplay désactivées.")
                if enabled is False
                else tr("État des alertes de défense Powerplay indisponible.")
            )
            inactive = enabled is False
            checked = enabled is True
        else:
            approach = (
                tr("Alertes de rapprochement BGS activées.")
                if enabled is True
                else tr("Alertes de rapprochement BGS désactivées.")
                if enabled is False
                else tr("État des alertes de rapprochement BGS indisponible.")
            )
            conflict = (
                tr("Alertes de conflit BGS activées.")
                if conflicts is True
                else tr("Alertes de conflit BGS désactivées.")
                if conflicts is False
                else tr("État des alertes de conflit BGS indisponible.")
            )
            status = f"{approach} {conflict}"
            inactive = enabled is False and conflicts is False
            checked = type(enabled) is bool and type(conflicts) is bool and (enabled or conflicts)
        parts.append(f"<p>{html.escape(status)}</p>")
        if inconsistent_batches or (inactive and (batches or data.get("alert_refusals"))):
            parts.append(f"<p>{html.escape(tr('État des alertes incohérent ; aperçu conservé.'))}</p>")
        if batches:
            parts.append("<hr>".join(share.preview_html(batch, lang=self.lang) for batch in batches))
        elif data.get("alert_refusals"):
            pass  # The refusal below describes pending alerts accurately.
        elif checked:
            parts.append(f"<p>{html.escape(tr('Aucune alerte en attente pour les observations disponibles.'))}</p>")
        if data.get("alert_refusals"):
            label = tr("Alertes impossibles à préparer sans perdre leur identité :")
            names = ", ".join(str(name) for name in data["alert_refusals"])
            parts.append(f"<p><strong>{html.escape(label)}</strong> {html.escape(names)}</p>")
        parts.append(f"<h3>{html.escape(tr('Rapport de la semaine'))}</h3>")
        parts.append(share.preview_html(data["report"], lang=self.lang))
        self.preview.setHtml(rich("".join(parts)))
        layout.addWidget(self.preview, 1)
        self.status = QLabel("")
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        copy = QPushButton(tr("Copier le rapport pour Discord"))
        copy.setToolTip(tr("Met le rapport au presse-papiers en texte Discord, sans rien envoyer"))
        copy.clicked.connect(self.copy)
        close = QPushButton(tr("Fermer"))
        close.clicked.connect(self.reject)
        buttons.addWidget(copy)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def copy(self) -> None:
        QApplication.clipboard().setText(share.to_markdown(self.data["report"], lang=self.lang))
        self.status.setText(tr("Rapport copié : colle-le dans Discord."))


class ConfigValue(QTextEdit):
    """A selectable value that wraps long path segments without changing copied text."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setStyleSheet("QTextEdit { background: transparent; }")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setPlainText(text)
        self.document().documentLayout().documentSizeChanged.connect(self._fit_height)
        self._fit_height()

    def _fit_height(self, *_args: Any) -> None:
        margins = self.contentsMargins()
        height = math.ceil(self.document().size().height()) + margins.top() + margins.bottom()
        height = max(self.fontMetrics().height() + 8, height)
        if self.height() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._fit_height()


class JournalValue(ConfigValue):
    """Keep journal paths plain, selectable and keyboard-reachable at any width."""

    def __init__(self) -> None:
        super().__init__("")
        self.setTabChangesFocus(True)
        self.setStyleSheet(
            "QTextEdit { background: transparent; border: 1px solid transparent; }"
            f" QTextEdit:focus {{ border-color: {theme.color('accent')}; }}"
        )

    def text(self) -> str:
        """Return the exact composed status without soft-wrap characters."""
        return self.toPlainText()

    def setText(self, text: str) -> None:  # noqa: N802 - compatibility API
        """Treat paths and status notes as opaque plain text."""
        self.setPlainText(text)


class SettingsPage(QWidget):
    """A persistent section selector with independently scrollable, bounded forms."""

    section_changed = Signal(str)

    def __init__(
        self,
        sections: Mapping[str, QWidget],
        selected: str,
        parent: QWidget | None = None,
        *,
        advanced_footer: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.keys = tuple(key for key, _title in settings_view.SECTIONS)
        self.contents = dict(sections)
        self.navigation = QListWidget()
        self.navigation.setFixedWidth(180)
        self.navigation.setAccessibleName(tr("Rubriques"))
        palette = self.navigation.palette()
        palette.setColor(QPalette.ColorRole.Highlight, QColor(theme.color("highlight")))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor(theme.color("text")))
        self.navigation.setPalette(palette)
        self.stack = QStackedWidget()
        self.scrolls: dict[str, QScrollArea] = {}
        for key, title in settings_view.SECTIONS:
            self.navigation.addItem(tr(title))
            content = sections[key]
            for form in content.findChildren(QFormLayout):
                form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            content.setMaximumWidth(760)
            content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            holder = QWidget()
            layout = QVBoxLayout(holder)
            layout.setContentsMargins(12, 12, 12, 12)
            layout.addWidget(content)
            layout.addStretch(1)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(holder)
            self.stack.addWidget(scroll)
            self.scrolls[key] = scroll
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 8, 8, 8)
        row.addWidget(self.navigation)
        column = QVBoxLayout()
        column.addWidget(self.stack, 1)
        if advanced_footer is not None:
            column.addWidget(advanced_footer)
        row.addLayout(column, 1)
        index = self.keys.index(settings_view.section_key(selected))
        self.stack.setCurrentIndex(index)
        self.navigation.setCurrentRow(index)
        self.navigation.currentRowChanged.connect(self._select)

    @property
    def section(self) -> str:
        return self.keys[self.stack.currentIndex()]

    def _select(self, index: int) -> None:
        if 0 <= index < len(self.keys):
            self.stack.setCurrentIndex(index)
            self.section_changed.emit(self.keys[index])

    def select_section(self, section: str) -> None:
        """Select by key; invalid explicit links are programming errors."""
        self.navigation.setCurrentRow(self.keys.index(section))

    def ensureWidgetVisible(self, widget: QWidget) -> None:
        """Reveal a control's section, nested channel tab and scroll position."""
        for key, content in self.contents.items():
            if content is widget or content.isAncestorOf(widget):
                self.select_section(key)
                ancestor = widget
                while ancestor.parentWidget() is not None:
                    parent = ancestor.parentWidget()
                    if isinstance(parent, QStackedWidget) and isinstance(parent.parentWidget(), QTabWidget):
                        parent.parentWidget().setCurrentWidget(ancestor)
                    ancestor = parent
                self.scrolls[key].ensureWidgetVisible(widget)
                return


class SettingsMixin(FactionPreviewMixin, InterfaceLanguageMixin, SessionConfigurationMixin):
    """Keep existing controls and callbacks on their main-window host."""

    def on_revisit_welcome(self) -> None:
        """Keep one post-engine choice dialog and return to its actual entry."""
        from emerit.app.revisit_qt import RevisitDialog

        if getattr(self, "quitting", False) or getattr(self, "_revisit_dialog", None) is not None:
            return
        dialog = RevisitDialog(
            self.engine,
            journal_choice_allowed=getattr(self, "_journal_choice_allowed", None),
            parent=self,
        )
        self._revisit_dialog = dialog
        self.revisit_welcome_button.setEnabled(False)
        try:
            dialog.exec()
        finally:
            dialog.finish_owned_work()
            self._revisit_dialog = None
            if not getattr(self, "quitting", False):
                self.revisit_welcome_button.setEnabled(True)
                self.revisit_welcome_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def _build_settings(self) -> None:
        self._deferred_settings: set[str] = set()
        self._data_locations_health: dict[str, Any] | None = None
        self._data_locations_context = self._data_locations_current_context()
        self._data_locations_stopping = False
        self._journal_refusal_note = ""
        self._journal_document_key: tuple[Any, ...] | None = None
        self._database_file_size_serial = 0
        self._database_file_size_exposure: tuple[tuple[int, int], str] | None = None
        self._database_file_size_stopping = False
        self._database_file_size_receipt: dict[str, Any] | None = None
        self._journal_file_count_serial = 0
        self._journal_file_count_exposure: tuple[tuple[int, int], str] | None = None
        self._journal_file_count_worker: Any = None
        self._journal_file_count_cancel: Event | None = None
        self._journal_file_count_receipt: dict[str, Any] | None = None
        self._journal_file_count_stopping = False
        self._recognised_commander_serial = 0
        self._recognised_commander_exposure: tuple[tuple[int, int], str, str] | None = None
        self._recognised_commander_stopping = False
        self._recognised_commander_receipt: dict[str, Any] | None = None
        sections: dict[str, QWidget] = {}
        for key, title in settings_view.SECTIONS:
            # Discord's bounded column must reserve height at its actual width.
            page = WrappingWidget() if key == "discord" else QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 0, 0, 0)
            heading = QLabel(tr(title))
            theme.set_font(heading, "title")
            layout.addWidget(heading)
            sections[key] = page

        profile_form = QFormLayout()
        self.language_box = QComboBox()
        for code, name in i18n.LANGUAGES.items():
            self.language_box.addItem(name, code)
        self.language_box.setCurrentIndex(max(0, self.language_box.findData(i18n.current())))
        self.language_box.setToolTip(tr(LANGUAGE_TIP).format(present.settings_path("discord")))
        self.terms_box = QComboBox()
        self.terms_box.setToolTip(tr(GAME_TERMS_TIP).format(present.settings_path("discord")))
        self._fill_terms_box()
        self.terms_box.currentIndexChanged.connect(self.on_game_terms_changed)
        profile_form.addRow(tr("Langue"), self.language_box)
        profile_form.addRow("", self._build_language_confirmation())
        self.restart_button = QPushButton(tr("Redémarrer Emerit"))
        self.restart_button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.restart_button.clicked.connect(self.restart)
        profile_form.addRow("", self.restart_button)
        self.language_box.activated.connect(self.on_language_changed)
        terms_label = QLabel(tr("Termes du jeu"))
        terms_label.setToolTip(self.terms_box.toolTip())
        profile_form.addRow(terms_label, self.terms_box)
        self.recognised_commander_value = QLabel(tr("Lecture indisponible"))
        self.recognised_commander_value.setTextFormat(Qt.TextFormat.PlainText)
        self.recognised_commander_value.setWordWrap(True)
        self.recognised_commander_value.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.recognised_commander_value.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.recognised_commander_value.setAccessibleName(tr("Commandant reconnu"))
        profile_form.addRow(tr("Commandant reconnu"), self.recognised_commander_value)
        self.commander_identity_note = QLabel(tr("Nom lu dans les journaux utilisés pour cette session."))
        self.commander_identity_note.setTextFormat(Qt.TextFormat.PlainText)
        self.commander_identity_note.setWordWrap(True)
        self.commander_identity_note.setStyleSheet(theme.muted_style())
        profile_form.addRow("", self.commander_identity_note)
        sections["profile"].layout().addLayout(profile_form)
        self.ship_roles_button = QPushButton(tr("Modifier le profil et les vaisseaux…"))
        self.ship_roles_button.clicked.connect(
            lambda: self.open_profile_editor(anchor=self.ship_roles_button, roles=True)
        )
        sections["profile"].layout().addWidget(self.ship_roles_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.revisit_welcome_button = QPushButton(tr("Revoir l'accueil"))
        self.revisit_welcome_button.clicked.connect(self.on_revisit_welcome)
        sections["profile"].layout().addWidget(self.revisit_welcome_button, 0, Qt.AlignmentFlag.AlignLeft)
        sections["squadron"].layout().addWidget(self._squadron_box())
        sections["discord"].layout().addWidget(self._discord_box())
        sections["data"].layout().addWidget(self._journal_box())
        self.data_folder_value = JournalValue()
        self.data_folder_value.setAccessibleName(tr("Dossier des données : {0}").format(""))
        self.data_folder_value.setText(tr("Dossier des données : {0}").format(str(self.settings.data_dir)))
        sections["data"].layout().addWidget(self.data_folder_value)
        database_form = QFormLayout()
        database_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.database_file_size_value = QLabel(tr("Taille indisponible"))
        self.database_file_size_value.setTextFormat(Qt.TextFormat.PlainText)
        self.database_file_size_value.setWordWrap(True)
        self.database_file_size_value.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.database_file_size_value.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.database_file_size_value.setAccessibleName(tr("Taille du fichier de base local"))
        database_form.addRow(tr("Taille du fichier de base local"), self.database_file_size_value)
        self.database_file_size_note = QLabel(
            tr("Fichier principal uniquement, hors autres fichiers de données et archives.")
        )
        self.database_file_size_note.setTextFormat(Qt.TextFormat.PlainText)
        self.database_file_size_note.setWordWrap(True)
        database_form.addRow("", self.database_file_size_note)
        sections["data"].layout().addLayout(database_form)
        self.data_folder_button = QPushButton(tr("Ouvrir le dossier des données"))
        self.data_folder_button.clicked.connect(lambda: self._open_path(self.settings.data_dir))
        sections["data"].layout().addWidget(self.data_folder_button, 0, Qt.AlignmentFlag.AlignLeft)
        sections["data"].layout().addWidget(self._starter_data_box())
        self.startup_preferences = StartupPreferencesBar(self)
        update_box = self._update_box()
        self.startup_preferences.add_update_choice(update_box.layout())
        sections["application"].layout().addWidget(update_box)
        sections["application"].layout().addWidget(guide_qt.settings_box(self))
        self.about_button = QPushButton(tr("À propos d'Emerit…"))
        self.about_button.setToolTip(tr("Version, licence, sources et provenance des données"))
        self.about_button.clicked.connect(self.show_about)
        sections["application"].layout().addWidget(self.about_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.quit_application_button = QPushButton(tr("Quitter (arrête la collecte)"))
        self.quit_application_button.clicked.connect(self.quit)
        sections["application"].layout().addWidget(self.quit_application_button, 0, Qt.AlignmentFlag.AlignLeft)
        sections["advanced"].layout().addWidget(
            self._build_session_configuration(ConfigValue, self.startup_preferences)
        )
        self.advanced_configuration_note = QLabel(tr(settings_view.ADVANCED_CONFIGURATION_NOTE))
        self.advanced_configuration_note.setTextFormat(Qt.TextFormat.PlainText)
        self.advanced_configuration_note.setWordWrap(True)
        sections["advanced"].layout().addWidget(self.advanced_configuration_note)
        self.settings_page = SettingsPage(
            sections, self._ui_state(settings_view.SECTION_KEY) or "profile", advanced_footer=self.startup_preferences
        )
        self.settings_page.section_changed.connect(lambda key: self._persist(settings_view.SECTION_KEY, key))
        self.settings_page.section_changed.connect(lambda _key: self._sync_recognised_commander_visibility())
        self.settings_page.section_changed.connect(lambda _key: self._sync_database_file_size_visibility())
        self.settings_page.section_changed.connect(lambda _key: self._sync_journal_file_count_visibility())
        self.settings_page.section_changed.connect(lambda _key: self._render_data_locations())
        self.settings_page.section_changed.connect(lambda _key: self._sync_faction_preview())
        self.settings_page.section_changed.connect(lambda _key: self._sync_deferred_settings(scope=True))
        self.discord_channels.currentChanged.connect(lambda _index: self._sync_deferred_settings(scope=True))
        self.settings_page.section_changed.connect(lambda _key: self._sync_language_confirmation())
        self.settings_page.section_changed.connect(lambda _key: self._sync_session_configuration())
        self.settings_page.section_changed.connect(self.startup_preferences.select_section)
        self.startup_preferences.select_section(self.settings_page.section)
        self.add_screen("settings", self.settings_page)

    def _sync_deferred_settings(self, *, scope: bool = False) -> None:
        """Refresh periodic job information when its section can actually be read."""
        due = getattr(self, "_deferred_settings", None)
        if due is None or (not due and not scope):
            return
        page = getattr(self, "settings_page", None)
        if page is None or not exposed(self.tabs, page) or not self.isVisible() or self.isMinimized() or self.quitting:
            return
        index = self.discord_channels.currentIndex()
        bot = share.KINDS[index] if page.section == "discord" and 0 <= index < len(share.KINDS) else None
        if (page.section == "squadron" or bot == "powerplay") and "squadron" in due:
            try:
                self.refresh_squadron()
            except (sqlite3.Error, usage.UsageError, OSError):
                pass  # Keep the request pending while independent report controls catch up.
            else:
                due.discard("squadron")
        if bot:
            if "discord" in due:
                self.refresh_auto_share()
            elif scope:
                self.refresh_auto_scope()

    def _journal_file_count_visible_context(self) -> tuple[tuple[int, int], str] | None:
        """Describe the exposed journal count without acquiring folder metadata."""
        page = getattr(self, "settings_page", None)
        if (
            not hasattr(self, "journal_file_count_value")
            or self._journal_file_count_stopping
            or self.quitting
            or page is None
            or not self.isVisible()
            or not exposed(self.tabs, page)
            or not page.isVisible()
            or page.section != "data"
        ):
            return None
        return (id(self), id(self.engine)), str(self.engine.settings.journal_dir)

    def _set_journal_file_count_text(self, text: str) -> None:
        """Keep the static value and its accessible metric name together."""
        label = self.journal_file_count_value
        if label.text() != text:
            label.setText(text)
        name = "\n".join((tr("Fichiers de journaux présents"), text))
        if label.accessibleName() != name:
            label.setAccessibleName(name)

    def _invalidate_journal_file_count(self) -> None:
        """Cancel the old exposure before dropping or replacing its receipt."""
        previous = self._journal_file_count_cancel
        if previous is not None:
            previous.set()
        self._journal_file_count_serial += 1
        self._journal_file_count_cancel = None
        self._journal_file_count_exposure = None
        self._journal_file_count_worker = None
        self._journal_file_count_receipt = None
        if hasattr(self, "journal_file_count_value"):
            self._set_journal_file_count_text(tr("Nombre indisponible"))

    def _render_journal_file_count(self) -> None:
        """Reject stale facts without dispatching or reading the folder."""
        if not hasattr(self, "journal_file_count_value"):
            return
        receipt = self._journal_file_count_receipt
        context = self._journal_file_count_visible_context()
        worker = self._journal_file_count_worker
        if self._journal_file_count_exposure is not None and (
            context != self._journal_file_count_exposure
            or self.views is not worker
            or getattr(worker, "_stopping", True) is not False
            or self.engine.stop_event.is_set()
        ):
            self._invalidate_journal_file_count()
            return
        if receipt is None:
            self._set_journal_file_count_text(tr("Nombre indisponible"))
            return
        count = receipt["count"]
        status = receipt["status"]
        if status == "received":
            text = (
                i18n.interface()
                .ntr("{0} fichier de journal", "{0} fichiers de journaux", count)
                .format(present.integer_text(count))
            )
        elif status == "reading":
            text = tr("Relevé en cours…")
        elif status == "missing":
            text = tr("Dossier introuvable")
        elif status == "interrupted":
            text = tr("Relevé interrompu")
        else:
            text = tr("Nombre indisponible")
        self._set_journal_file_count_text(text)

    def _sync_journal_file_count_visibility(self, *, hidden: bool = False) -> None:
        """Admit one metadata-only worker request for a newly exposed folder."""
        if not hasattr(self, "journal_file_count_value"):
            return
        context = None if hidden else self._journal_file_count_visible_context()
        worker = self.views if context is not None else None
        if context == self._journal_file_count_exposure and worker is self._journal_file_count_worker:
            return
        self._invalidate_journal_file_count()
        if (
            context is None
            or worker is None
            or getattr(worker, "_stopping", True) is not False
            or self.engine.stop_event.is_set()
        ):
            return
        self._journal_file_count_exposure = context
        self._journal_file_count_worker = worker
        cancelled = Event()
        self._journal_file_count_cancel = cancelled
        engine = self.engine
        owner, path = context
        ticket = {"serial": self._journal_file_count_serial, "owner": owner, "path": path}
        self._journal_file_count_receipt = {**ticket, "status": "reading", "count": None}
        self._render_journal_file_count()

        def stopped() -> bool:
            # Only thread-safe local state; never call a Qt object in the worker.
            return cancelled.is_set() or engine.stop_event.is_set() or getattr(worker, "_stopping", True) is not False

        def compute() -> dict[str, Any]:
            try:
                result = engine.journal_file_count(expected_path=path, cancelled=stopped)
            except Exception:
                # Keep private errors away from the generic worker logger.
                result = None
            values = result if type(result) is dict else {}
            return {
                "serial": ticket["serial"],
                "owner": owner,
                "path": values.get("path"),
                "status": values.get("status"),
                "count": values.get("count"),
            }

        def apply(result: Any) -> None:
            if (
                self._journal_file_count_exposure != context
                or self._journal_file_count_serial != ticket["serial"]
                or self._journal_file_count_visible_context() != context
                or self.views is not worker
                or self._journal_file_count_worker is not worker
                or stopped()
            ):
                return
            if (
                type(result) is not dict
                or type(result.get("serial")) is not int
                or result.get("serial") != ticket["serial"]
                or result.get("owner") != owner
            ):
                return
            if type(result.get("path")) is not str or result["path"] != path:
                self._invalidate_journal_file_count()
                return
            status, count = result.get("status"), result.get("count")
            if type(status) is not str:
                status, count = "unavailable", None
            elif status == "received" and type(count) is int and 0 <= count <= JOURNAL_FILE_COUNT_ENTRY_LIMIT:
                pass
            elif status in ("missing", "unavailable", "interrupted") and count is None:
                pass
            else:
                status, count = "unavailable", None
            self._journal_file_count_receipt = {**ticket, "status": status, "count": count}
            self._render_journal_file_count()

        # Admission rendering can already observe an invalidating stop or owner.
        if (
            self._journal_file_count_exposure != context
            or self._journal_file_count_serial != ticket["serial"]
            or self._journal_file_count_cancel is not cancelled
            or self._journal_file_count_visible_context() != context
            or self.views is not worker
            or self._journal_file_count_worker is not worker
            or stopped()
        ):
            self._render_journal_file_count()
            return
        self._request_view("settings-journal-file-count", compute, apply)

    def _database_file_size_visible_context(self) -> tuple[tuple[int, int], str] | None:
        """Describe the exposed local-size field without touching the filesystem."""
        if (
            not hasattr(self, "database_file_size_value")
            or self._database_file_size_stopping
            or self.quitting
            or not self.isVisible()
            or not exposed(self.tabs, self.settings_page)
            or not self.settings_page.isVisible()
            or self.settings_page.section != "data"
        ):
            return None
        return (id(self), id(self.engine)), str(self.engine.settings.db_path)

    def _sync_database_file_size_visibility(self, *, hidden: bool = False) -> None:
        """Read once per exposure, accepting only its returned owner and actual path."""
        if not hasattr(self, "database_file_size_value"):
            return
        context = None if hidden else self._database_file_size_visible_context()
        if context == self._database_file_size_exposure:
            return
        self._database_file_size_serial += 1
        self._database_file_size_exposure = context
        self._database_file_size_receipt = None
        if context is None:
            return
        if self.views is None:
            # The general dispatcher runs inline without a worker; never stat here.
            self.database_file_size_value.setText(tr("Taille indisponible"))
            return
        self.database_file_size_value.setText(tr("Lecture de la taille…"))
        engine = self.engine
        owner, path = context
        ticket = {"serial": self._database_file_size_serial, "owner": owner, "path": path}

        def compute() -> dict[str, Any]:
            try:
                result = engine.database_file_size()
            except Exception:
                # Do not let the worker log a private exception or path.
                return {**ticket, "status": "unavailable", "size_bytes": None}
            if type(result) is not dict:
                return {**ticket, "status": "unavailable", "size_bytes": None}
            return {
                "serial": ticket["serial"],
                "owner": owner,
                "path": result.get("path"),
                "status": result.get("status"),
                "size_bytes": result.get("size_bytes"),
            }

        def apply(result: Any) -> None:
            # The latest callback can receive a result from an older exposure.
            if (
                self._database_file_size_exposure != context
                or self._database_file_size_serial != ticket["serial"]
                or self._database_file_size_visible_context() != context
                or type(result) is not dict
                or type(result.get("serial")) is not int
                or any(result.get(key) != value for key, value in ticket.items())
            ):
                return
            size = result.get("size_bytes")
            if result.get("status") == "received" and type(size) is int and size >= 0:
                status = "received"
                text = i18n.interface().ntr("{0} octet", "{0} octets", size).format(present.integer_text(size))
            elif result.get("status") == "missing" and size is None:
                status = "missing"
                text = tr("Fichier introuvable")
            else:
                status, size = "unavailable", None
                text = tr("Taille indisponible")
            self._database_file_size_receipt = {**ticket, "status": status, "size_bytes": size}
            self.database_file_size_value.setText(text)

        self._request_view("settings-database-file-size", compute, apply)

    def _recognised_commander_visible_context(self) -> tuple[tuple[int, int], str, str] | None:
        """Read only the active, visible UI context; never inspect the journal folder here."""
        if (
            not hasattr(self, "recognised_commander_value")
            or self._recognised_commander_stopping
            or self.quitting
            or not self.isVisible()
            or not exposed(self.tabs, self.settings_page)
            or not self.settings_page.isVisible()
            or self.settings_page.section != "profile"
        ):
            return None
        return (id(self), id(self.engine)), str(self.engine.settings.journal_dir), i18n.current()

    def _sync_recognised_commander_visibility(self, *, hidden: bool = False) -> None:
        """Request once per exposure and refuse results belonging to an earlier exposure."""
        if not hasattr(self, "recognised_commander_value"):
            return
        context = None if hidden else self._recognised_commander_visible_context()
        if context == self._recognised_commander_exposure:
            return
        self._recognised_commander_serial += 1
        self._recognised_commander_exposure = context
        self._recognised_commander_receipt = None
        if context is None:
            return
        if self.views is None:
            # The general dispatcher computes inline without a worker; this reader must not.
            self.recognised_commander_value.setText(tr("Lecture indisponible"))
            return
        self.recognised_commander_value.setText(tr("Lecture du nom…"))
        engine = self.engine
        instance, path, language = context
        ticket = {
            "serial": self._recognised_commander_serial,
            "context": instance,
            "path": path,
            "language": language,
            "requested_at": engine.clock(),
        }

        def compute() -> dict[str, Any]:
            try:
                name = engine.commander_name()
                status = "received"
            except Exception:
                # Keep the failure correlated without disclosing a name, path or exception text.
                name, status = None, "unavailable"
            return {**ticket, "ended_at": engine.clock(), "status": status, "name": name}

        def apply(result: Any) -> None:
            # _appliers keeps the latest callback, so the returned ticket is essential.
            if (
                self._recognised_commander_exposure != context
                or self._recognised_commander_serial != ticket["serial"]
                or self._recognised_commander_visible_context() != context
                or not isinstance(result, dict)
                or any(result.get(key) != value for key, value in ticket.items())
                or not isinstance(result.get("ended_at"), datetime)
            ):
                return
            self._recognised_commander_receipt = dict(result)
            name = result.get("name")
            if result.get("status") == "received" and name is None:
                text = tr("Aucun commandant reconnu")
            elif result.get("status") == "received" and type(name) is str and name:
                text = name
            else:
                text = tr("Lecture indisponible")
            self.recognised_commander_value.setText(text)

        self._request_view("settings-commander", compute, apply)

    def show_settings(self, section: str | None = None, field: str | None = None) -> None:
        """Open the requested section and focus its control without changing settings."""
        fields = {
            ("profile", "language"): self.language_box,
            ("profile", "terms"): self.terms_box,
            ("profile", "ship_roles"): self.ship_roles_button,
            ("squadron", "name"): self.squadron_name,
            ("squadron", "faction"): self.squadron_faction,
            ("data", "journals"): self.journal_button,
            ("data", "folder"): self.data_folder_button,
            ("application", "update"): self.update_button,
            ("application", "about"): self.about_button,
        }
        if section is not None:
            self.settings_page.select_section(section)
        self.tabs.setCurrentWidget(self.settings_page)
        self._sync_recognised_commander_visibility()
        self._sync_database_file_size_visibility()
        self._sync_journal_file_count_visibility()
        self._sync_faction_preview()
        self._sync_language_confirmation()
        self._sync_session_configuration()
        if field is not None:
            if section == "discord" and field in share.CURRENT_WEBHOOK_KINDS:
                self.discord_channels.setCurrentIndex(share.CURRENT_WEBHOOK_KINDS.index(field))
                edit = self.webhook_edits[field]
                fields[("discord", field)] = self.discord_channels.tabBar() if edit.isHidden() else edit
            widget = fields[(self.settings_page.section, field)]
            if widget is self.journal_button and self._journal_choice_allowed is False:
                widget = self.journal_label
            if widget in (self.squadron_name, self.squadron_faction) and self.squadron_fields.isHidden():
                widget = self.squadron_membership_button
            elif widget is self.squadron_name and self.squadron_name.isReadOnly():
                widget = self.observed_squadron_name
            anchor = widget
            if widget is self.update_button and not (widget.isVisible() and widget.isEnabled()):
                anchor = self.update_label
                target = (
                    self.check_update_button if self.check_update_button.isEnabled() else self.settings_page.navigation
                )
            else:
                target = widget if widget.isEnabled() else self.settings_page.navigation
            self.settings_page.ensureWidgetVisible(anchor)
            target.setFocus(Qt.FocusReason.OtherFocusReason)

    def show_data_settings(self) -> None:
        self.show_settings("data", "folder")

    def show_squadron_settings(self) -> None:
        self.show_settings("squadron", "name")

    def _data_locations_current_context(self) -> tuple[int, int, str, str]:
        """Capture configured ownership without inspecting either directory."""
        return (id(self), id(self.engine), str(self.engine.settings.journal_dir), str(self.settings.data_dir))

    def _starter_data_box(self) -> QGroupBox:
        """Keep local starter-data records separate from download and replacement actions."""
        box = QGroupBox(tr("Données de départ"))
        self.starter_data_box = box
        layout = QVBoxLayout(box)
        self.starter_data_labels = {}
        for name, text in frame_view.starter_data_view(None).items():
            label = QLabel(text, box)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            if name in ("status_text", "dates_text"):
                label.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
                )
                label.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            label.setVisible(bool(text))
            self.starter_data_labels[name] = label
            layout.addWidget(label)
        return box

    def _received_starter_data(self, value: Any) -> dict[str, Any] | None:
        """Detach only a well-shaped record for both currently configured database paths."""
        if not isinstance(value, Mapping):
            return None
        path, markers = value.get("path"), value.get("markers")
        if (
            type(path) is not str
            or path != str(self.engine.settings.db_path)
            or path != str(self.settings.db_path)
            or not isinstance(markers, Mapping)
            or any(
                type(key) is not str
                or key not in (seed.INSTALLED_META_KEY, seed.DECLINED_META_KEY)
                or type(item) not in (str, bytes, int, float, type(None))
                for key, item in markers.items()
            )
        ):
            return None
        return {"path": path, "markers": dict(markers)}

    def _receive_data_locations_health(self, health: Any, *, owner: Any, context: tuple[int, int, str, str]) -> None:
        """Receive the complete health snapshot already acquired by the frame."""
        if not hasattr(self, "journal_label") or self._data_locations_stopping or self.quitting:
            return
        current = self._data_locations_current_context()
        if self._data_locations_context != current:
            self._data_locations_context = current
            self._data_locations_health = None
            self._journal_refusal_note = ""
            self._journal_document_key = None
        if owner is not self.engine or context != current:
            self._render_data_locations()
            return
        values = health if isinstance(health, Mapping) else {}
        journal = values.get("journal")
        accepted = {}
        if isinstance(journal, Mapping) and type(journal.get("path")) is str and journal["path"] == current[2]:
            accepted = {name: journal[name] for name in ("reading", "why", "path") if name in journal}
        choice = values.get("journal_choice")
        moment = values.get("last_journal_at")
        self._data_locations_health = {
            "journal": accepted,
            "journal_choice": choice if type(choice) is str and choice else None,
            "last_journal_at": moment if type(moment) is str else None,
            "starter_data": self._received_starter_data(values.get("starter_data")),
            **{name: values[name] for name in ("offline", "starter_data_configured") if type(values.get(name)) is bool},
        }
        self._render_data_locations()

    def _render_data_locations(self) -> None:
        """Paint local facts without reading the engine, files, database or clock."""
        if not hasattr(self, "journal_label") or self._data_locations_stopping or self.quitting:
            return
        self._render_journal_file_count()
        context = self._data_locations_current_context()
        if self._data_locations_context != context:
            self._data_locations_context = context
            self._data_locations_health = None
            self._journal_refusal_note = ""
            self._journal_document_key = None
        health = self._data_locations_health
        if health is not None:
            # The D367 context does not include an independently changed engine data path.
            health["starter_data"] = self._received_starter_data(health.get("starter_data"))
        page = getattr(self, "settings_page", None)
        if page is None or not self.isVisible() or not exposed(self.tabs, page) or page.section != "data":
            return
        if hasattr(self, "starter_data_labels"):
            for name, text in frame_view.starter_data_view(health).items():
                label = self.starter_data_labels[name]
                if label.text() != text:
                    label.setText(text)
                label.setVisible(bool(text))
        details = frame_view.journal_details_view(health)
        for name in ("status_text", "known_event_text", "known_event_note"):
            label = getattr(self, "journal_" + name)
            if label.text() != details[name]:
                label.setText(details[name])
        journal = (health.get("journal") or {}) if health is not None else {}
        path = journal.get("path")
        choice = health.get("journal_choice") if health is not None else None
        key = (context, path, choice, self._journal_refusal_note, i18n.current())
        if key != self._journal_document_key:
            lines = [tr("Dossier actuel des journaux : {0}").format(path if path is not None else "—")]
            if self._journal_choice_allowed is False:
                lines.append(tr("Le dossier est fixé par l’option --journal-dir. Modifie cette option au lancement."))
            elif choice is not None:
                lines.append(tr("Dossier choisi : {0}. Il sera lu au prochain lancement d'Emerit.").format(choice))
            if self._journal_refusal_note:
                lines.append(self._journal_refusal_note)
            self.journal_label.setText("\n".join(lines))
            self._journal_document_key = key
        if hasattr(self, "data_folder_value"):
            text = tr("Dossier des données : {0}").format(context[3])
            if self.data_folder_value.text() != text:
                self.data_folder_value.setText(text)

    def _journal_box(self) -> QGroupBox:
        """Show the journal folder, its read status and the folder picker. The saved choice takes effect at the
        next launch."""
        box = QGroupBox(tr("Journaux du jeu"))
        self.journal_box = box
        layout = QVBoxLayout(box)
        for name in ("status_text", "known_event_text", "known_event_note"):
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            setattr(self, "journal_" + name, label)
            layout.addWidget(label)
        count_form = QFormLayout()
        count_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.journal_file_count_value = QLabel()
        self.journal_file_count_value.setTextFormat(Qt.TextFormat.PlainText)
        self.journal_file_count_value.setWordWrap(True)
        self.journal_file_count_value.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._set_journal_file_count_text(tr("Nombre indisponible"))
        count_form.addRow(tr("Fichiers de journaux présents"), self.journal_file_count_value)
        layout.addLayout(count_form)
        self.journal_file_count_note = QLabel(
            tr(
                "Relevé à chaque affichage de cette rubrique : fichiers Journal.*.log du dossier courant, "
                "hors liens et sous-dossiers. Ce nombre ne dit pas combien de fichiers ont été lus."
            )
        )
        self.journal_file_count_note.setTextFormat(Qt.TextFormat.PlainText)
        self.journal_file_count_note.setWordWrap(True)
        layout.addWidget(self.journal_file_count_note)
        self.journal_label = JournalValue()
        layout.addWidget(self.journal_label)
        bar = QHBoxLayout()
        self.journal_button = QPushButton(tr(frame_view.BANNER_JOURNAL_ACTION), box)
        self.journal_button.setToolTip(
            tr(
                "Le dossier où Elite Dangerous écrit ses journaux (Journal.*.log), d'ordinaire « Parties "
                "enregistrées\\Frontier Developments\\Elite Dangerous ». Emerit le lit sans jamais y écrire"
                " ; le choix vaut au prochain lancement d'Emerit."
            )
        )
        self.journal_button.clicked.connect(self.choose_journal_dir)
        self.journal_button.setVisible(self._journal_choice_allowed is not False)
        bar.addWidget(self.journal_button)
        bar.addStretch(1)
        layout.addLayout(bar)
        self._show_journal_setting()
        return box

    def _show_journal_setting(self, note: str | None = None) -> None:
        """Keep the local refusal until a new choice explicitly replaces or clears it."""
        if not hasattr(self, "journal_label"):
            return
        if self._data_locations_context != self._data_locations_current_context():
            self._render_data_locations()
        if note is not None:
            self._journal_refusal_note = note
        self._render_data_locations()

    def show_journal_setting(self) -> None:
        """Open the Settings screen at the journal folder controls."""
        self._show_journal_setting()
        self.show_settings("data", "journals")

    def _pick_directory(self, start: str) -> str:
        """Open the system folder picker; isolated so offscreen tests can replace it."""
        return QFileDialog.getExistingDirectory(self, tr("Dossier des journaux d'Elite Dangerous"), start)

    def choose_journal_dir(self) -> None:
        """Choose a journal folder and explain any rejection. It must exist and must not contain Emerit's data
        folder."""
        if self._journal_choice_allowed is False:
            return
        current = self.settings.journal_dir
        start = str(current if current.is_dir() else current.parent if current.parent.is_dir() else Path.home())
        folder = self._pick_directory(start)
        if not folder:
            return
        try:
            chosen = self.engine.set_journal_dir(folder)
        except ValueError as exc:
            reasons = {
                profile.NOT_A_FOLDER: tr("{0} n'est pas un dossier : rien n'est changé."),
                profile.HOLDS_DATA: tr(
                    "{0} contient le dossier des données d'Emerit : ce ne peut pas être celui des journaux du jeu."
                ),
            }
            self._show_journal_setting(
                reasons[str(exc)].format(folder)
                if str(exc) in reasons
                else tr("{0} : {1}").format(folder, i18n.reason(exc))
            )
            return
        self._show_journal_setting("")
        self._show_health()
        self.statusBar().showMessage(tr("dossier des journaux : {0}, lu au prochain lancement").format(chosen), 8000)

    def _update_box(self) -> QGroupBox:
        """Show checks and background preparation separately from the explicit install action."""
        box = QGroupBox(tr("Mise à jour"))
        layout = QVBoxLayout(box)
        self.pending_installer: Path | None = None
        self._update_announced: str | None = None
        if not self.settings.update_url:
            status = tr("Aucune adresse de vérification des mises à jour n'est configurée.")
        elif self.settings.offline_mode:
            status = tr("Mode hors ligne : les mises à jour ne sont pas vérifiées.")
        elif not self.settings.update_check or not self.settings.jobs_enabled:
            status = tr("La vérification automatique des mises à jour est désactivée.")
        else:
            status = tr(
                "Emerit vérifie la version au plus tôt cinq minutes après le lancement, puis une fois par jour. "
                "Deux vérifications automatiques sont espacées d’au moins six heures."
            )
        project_link = tr("Page du projet : <a href='{0}'>{0}</a>.").format(html.escape(PROJECT_URL))
        self.update_label = QLabel(status + "<br>" + project_link)
        self.update_label.setWordWrap(True)
        self.update_label.setOpenExternalLinks(True)
        self.update_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.update_label)
        self.update_preparation_label = QLabel()
        self.update_preparation_label.setWordWrap(True)
        self.update_preparation_label.hide()
        layout.addWidget(self.update_preparation_label)
        self.update_history_label = QLabel()
        self.update_history_label.setWordWrap(True)
        layout.addWidget(self.update_history_label)
        show_update_history(self.update_history_label, getattr(self.engine, "update_history", None))
        self.check_update_status = QLabel()
        self.check_update_status.setWordWrap(True)
        self.check_update_status.hide()
        layout.addWidget(self.check_update_status)
        self.check_update_button = QPushButton(tr("Rechercher des mises à jour"))
        self.check_update_button.setEnabled(bool(self.settings.update_url) and not self.settings.offline_mode)
        self.check_update_button.clicked.connect(lambda: self._check_for_updates())
        self.update_button = QPushButton(tr("Installer la mise à jour…"))
        self.update_button.setToolTip(
            tr(
                "Un seul clic : télécharge l'installeur (empreinte vérifiée, annulable), ferme Emerit, "
                "l'installe à sa place et le relance. Une copie portable n'a pas d'installeur : le lien "
                "mène à la page."
            )
        )
        self.update_button.setEnabled(False)
        self.update_button.setVisible(False)
        self.update_button.clicked.connect(self.install_update)
        layout.addWidget(_flow(self.check_update_button, self.update_button))
        if self.engine.available_update is not None:
            self._show_update(self.engine.available_update.version, self.engine.available_update.notes_url)
        return box

    def _check_for_updates(self) -> None:
        if self.engine.request_update_check():
            self.check_update_button.setEnabled(False)
            self.check_update_status.setText(tr("Recherche de mises à jour en cours…"))
            self.check_update_status.show()

    def _finish_update_check(self, result: Mapping[str, Any]) -> None:
        self.check_update_button.setEnabled(bool(self.settings.update_url) and not self.settings.offline_mode)
        if result["status"] == "ok":
            self.check_update_status.hide()
            return
        self.check_update_status.setText(tr("Impossible de vérifier les mises à jour. Vérifie ta connexion."))
        self.check_update_status.show()

    def _show_update_preparation(self) -> None:
        state = self.engine.update_preparation
        saved = self.engine.startup_options()
        if state and (
            saved["offline_mode"] or not all(saved[key] for key in ("jobs_enabled", "update_check", "update_install"))
        ):
            message = tr("Installation automatique désactivée pour le prochain démarrage.")
        elif state == "downloading":
            message = tr("Téléchargement en arrière-plan… Tu peux continuer à utiliser Emerit.")
        elif state == "ready":
            message = tr("Mise à jour vérifiée. Emerit l’installera au prochain démarrage puis se relancera.")
        elif state == "failed":
            message = tr("Téléchargement interrompu. Tu peux réessayer avec le bouton d’installation.")
        elif state == "manual":
            message = tr("Installation automatique non terminée. Utilise le bouton d’installation pour réessayer.")
        else:
            message = ""
        self.update_preparation_label.setText(message)
        self.update_preparation_label.setVisible(bool(message))
        if not self.update_button.isHidden():
            self.update_button.setEnabled(state != "downloading")

    def _show_update(self, version: str | None, notes: str | None) -> None:
        had_focus = self.update_button.hasFocus()
        project_link = tr("Page du projet : <a href='{0}'>{0}</a>.").format(html.escape(PROJECT_URL))
        if not version:
            self.update_preparation_label.hide()
            self.update_label.setText(
                tr("Emerit {0} était à jour lors de la vérification.").format(__version__) + "<br>" + project_link
            )
            self.update_button.setEnabled(False)
            self.update_button.setVisible(False)
            if had_focus and getattr(self, "settings_page", None) is not None:
                self.settings_page.navigation.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        link = html.escape(notes or PROJECT_URL)
        shown = html.escape(version)
        installed = update.installed_copy()
        portable_page = notes if notes == update.github_release_url(version) else PROJECT_URL
        self.update_button.setVisible(installed)
        if not installed and had_focus and getattr(self, "settings_page", None) is not None:
            self.settings_page.navigation.setFocus(Qt.FocusReason.OtherFocusReason)
        if installed:
            self.update_label.setText(
                tr("<b>Version {0} disponible</b> (tu as la {1}). Notes : <a href='{2}'>{2}</a>.").format(
                    shown, __version__, link
                )
                + "<br>"
                + project_link
            )
            self.update_button.setEnabled(True)
        else:
            self.update_label.setText(
                tr(
                    "<b>Version {0} disponible</b> (tu as la {1}). Cette copie n'a pas d'installeur : "
                    "télécharge-la sur <a href='{2}'>{2}</a>."
                ).format(shown, __version__, html.escape(portable_page))
            )
            self.update_button.setEnabled(False)
        self._show_update_preparation()
        tray = getattr(self, "tray", None)
        if tray is not None and self._update_announced != version:
            self._update_announced = version
            tray.showMessage(
                tr("Emerit {0} disponible").format(version),
                self.update_preparation_label.text()
                or tr("{0} pour l'installer en un clic.").format(present.settings_path("application"))
                if installed
                else tr("Cette copie n'a pas d'installeur : télécharge-la sur {0}.").format(portable_page),
                QSystemTrayIcon.MessageIcon.Information,
                15000,
            )

    def _squadron_box(self) -> QGroupBox:
        """Show the squadron, faction and selected advantages. The UTC date determines which measurements
        already include them."""
        state = self.engine.squadron()
        box = QGroupBox(tr("Escadron"))
        layout = QVBoxLayout(box)
        self._squadron_membership_handle = None
        self._squadron_membership_timer = QTimer(box)
        self._squadron_membership_timer.setInterval(100)
        self._squadron_membership_timer.timeout.connect(self._finish_squadron_membership)
        self.squadron_membership_button = QPushButton()
        self.squadron_membership_button.clicked.connect(self._change_squadron_membership)
        layout.addWidget(self.squadron_membership_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.squadron_membership_help = WrapLabel()
        layout.addWidget(self.squadron_membership_help)
        self.squadron_membership_status = WrapLabel()
        self.squadron_membership_status.hide()
        layout.addWidget(self.squadron_membership_status)
        self.squadron_fields = QWidget()
        layout.addWidget(self.squadron_fields)
        form = QFormLayout(self.squadron_fields)
        form.setContentsMargins(0, 0, 0, 0)
        self.squadron_name = QLineEdit(state.get("name", ""))
        self.squadron_name.setPlaceholderText(tr("nom de ton escadron"))
        form.addRow(tr("Escadron"), self.squadron_name)
        self.observed_squadron_name = QLabel()
        self.observed_squadron_name.setTextFormat(Qt.TextFormat.PlainText)
        self.observed_squadron_name.setWordWrap(True)
        self.observed_squadron_name.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.observed_squadron_name.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.observed_squadron_name.setAccessibleName(tr("Nom lu dans les journaux"))
        form.addRow(tr("Nom lu dans les journaux"), self.observed_squadron_name)
        self.squadron_faction = QLineEdit(state.get("faction", ""))
        self.squadron_faction.setPlaceholderText(tr("faction mineure soutenue (avantage de faction)"))
        self.squadron_faction.setToolTip(tr(present.SQUADRON_FACTION_HELP))
        self.squadron_principal = QComboBox()
        self.squadron_faction_advantage = QComboBox()
        for combo, faction_only in ((self.squadron_principal, False), (self.squadron_faction_advantage, True)):
            combo.addItem(tr("aucun"), "")
            for key, advantage in self.rules.squadron.items():
                if faction_only and (not advantage.faction):
                    continue
                combo.addItem(key, key)
            self._label_advantages(combo)
            wanted = state.get("principal" if not faction_only else "faction_advantage", "")
            index = combo.findData(wanted)
            combo.setCurrentIndex(index if index >= 0 else 0)
            combo.setToolTip(tr(present.SQUADRON_HELP))
        self.squadron_changed = QDateTimeEdit()
        self.squadron_changed.setTimeZone(QTimeZone.utc())
        language = i18n.current()
        self.squadron_changed.setLocale(QLocale(language))
        day = "dd/MM/yyyy" if language == "fr" else "d MMM yyyy"
        self.squadron_changed.setDisplayFormat(f"{day} HH:mm 'UTC'")
        self.squadron_changed.setCalendarPopup(True)
        self.squadron_changed.setToolTip(tr(present.SQUADRON_DATE_HELP))
        floor = self._apply_squadron_journal(state)
        self._set_squadron_date(state, floor)
        self._squadron_date_set = False
        self.squadron_changed.dateTimeChanged.connect(self._squadron_date_edited)
        for combo in (self.squadron_principal, self.squadron_faction_advantage):
            combo.currentIndexChanged.connect(self._squadron_advantage_edited)
        save = QPushButton(tr("Enregistrer l'escadron"))
        self.squadron_save_button = save
        save.clicked.connect(self.save_squadron)
        form.addRow(tr("Faction"), self.squadron_faction)
        form.addRow(self._build_faction_preview())
        self.squadron_details = QWidget()
        details = QFormLayout(self.squadron_details)
        details.setContentsMargins(0, 0, 0, 0)
        details.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        details.addRow(tr("Avantage principal"), self.squadron_principal)
        details.addRow(tr("Avantage de faction"), self.squadron_faction_advantage)
        details.addRow(tr("Actifs depuis (UTC)"), self.squadron_changed)
        self.squadron_date_help = QLabel(tr(present.SQUADRON_DATE_HELP))
        self.squadron_date_help.setTextFormat(Qt.TextFormat.PlainText)
        self.squadron_date_help.setWordWrap(True)
        self.squadron_date_help.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.squadron_date_help.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        details.addRow(self.squadron_date_help)
        form.addRow(self.squadron_details)
        self.squadron_details_note = QLabel(
            tr("Renseigne le nom ou la faction de ton escadron pour afficher les avantages et leur date d’effet.")
        )
        self.squadron_details_note.setTextFormat(Qt.TextFormat.PlainText)
        self.squadron_details_note.setWordWrap(True)
        form.addRow(self.squadron_details_note)
        self.squadron_info = QLabel(present.squadron_text(state, self.rules))
        self.squadron_info.setWordWrap(True)
        form.addRow(save)
        layout.addWidget(self.squadron_info)
        self._squadron_details_state = dict(state)
        self._show_squadron_membership(state)
        self.squadron_name.textChanged.connect(self._sync_squadron_details)
        self.squadron_faction.textChanged.connect(self._sync_squadron_details)
        for combo in (self.squadron_principal, self.squadron_faction_advantage):
            combo.currentIndexChanged.connect(self._sync_squadron_details)
        self.squadron_changed.dateTimeChanged.connect(self._sync_squadron_details)
        self._sync_squadron_details()
        return box

    def _sync_squadron_details(self, *_args: Any) -> None:
        """Hide only a completely empty received profile, without changing its draft."""
        fields = (
            "name",
            "faction",
            "principal",
            "faction_advantage",
            "changed_at",
            "id",
            "joined_at",
            "source",
            "history",
        )
        state = self._squadron_details_state
        if isinstance(state, Mapping) and any(value != "" for value in state.values()):
            # A later incomplete observation must not hide previously received data.
            self._squadron_details_had_saved_data = True
        empty = (
            isinstance(state, Mapping)
            and set(state) == set(fields)
            and all(isinstance(state[key], str) and state[key] == "" for key in fields)
        )
        visible = (
            getattr(self, "_squadron_details_had_saved_data", False)
            or not empty
            or bool(self.squadron_name.text().strip() or self.squadron_faction.text().strip())
            or bool(self.squadron_principal.currentData() or self.squadron_faction_advantage.currentData())
            or bool(self._squadron_date_set)
        )
        focused = QApplication.focusWidget()
        return_focus = (
            not visible
            and focused is not None
            and (focused is self.squadron_details or self.squadron_details.isAncestorOf(focused))
        )
        self.squadron_details.setVisible(visible)
        self.squadron_details_note.setVisible(not visible)
        if return_focus:
            self.squadron_name.setFocus(Qt.FocusReason.OtherFocusReason)

    def _discord_box(self) -> QGroupBox:
        """Discord webhooks: Strategy screen shares on request (D153), optional alerts and cycle reports
        (D154), and the personal report. Addresses are encrypted for the Windows session and never displayed
        again."""
        box = QGroupBox(tr("Partage Discord"))
        layout = QVBoxLayout(box)
        intro = QLabel(
            tr(
                "Messages publics : données du jeu et cibles d'escadron ; jamais ta position, tes distances, "
                "ton classement ou tes cibles personnelles."
            )
            + "\n"
            + tr("Bilans personnels : la partie affichée, envoyée seulement après aperçu et ton choix.")
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        help_button = QToolButton()
        help_button.setText(tr("Créer un webhook…"))
        help_button.setCheckable(True)
        help_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        help_button.setArrowType(Qt.ArrowType.RightArrow)
        help_text = WrapLabel(tr(present.DISCORD_HELP))
        help_text.setVisible(False)
        help_button.toggled.connect(help_text.setVisible)
        help_button.toggled.connect(
            lambda checked: help_button.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
        )
        layout.addWidget(help_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(help_text)
        self.webhook_edits: dict[str, QLineEdit] = {}
        self.webhook_states: dict[str, QLabel] = {}
        self.webhook_languages: dict[str, QComboBox] = {}
        self._webhook_language_forms: dict[str, QFormLayout] = {}
        self._webhook_actions: dict[str, tuple[QPushButton, QPushButton, QPushButton]] = {}
        self._webhook_replace_buttons: dict[str, QPushButton] = {}
        self._webhook_replacing: set[str] = set()
        self._webhook_tests: dict[str, PublicDestination] = {}
        self._webhook_test_results: dict[str, tuple[PublicDestination, str]] = {}
        self._webhook_received: dict[str, dict[str, Any]] = {}
        self._webhook_pending: dict[str, tuple[int, str]] = {}
        self._webhook_draft_revisions: dict[str, str] = {}
        self._webhook_problems: dict[str, str] = {}
        self.auto_controls: dict[str, dict[str, QWidget]] = {}
        self.auto_link_content: dict[str, QWidget] = {}
        self.auto_link_notes: dict[str, QLabel] = {}
        self.auto_report_options: dict[str, QWidget] = {}
        self.auto_report_explanations: dict[str, QWidget] = {}
        self.auto_alert_options: dict[str, tuple[QWidget, QWidget]] = {}
        self.auto_alert_states: dict[str, QLabel] = {}
        self.auto_uncertain: dict[str, tuple[QLabel, QPushButton, QPushButton]] = {}
        self.auto_uncertain_final: dict[str, tuple[QLabel, QPushButton, QPushButton]] = {}
        self.auto_uncertain_creation: dict[str, tuple[QLabel, QPushButton, QPushButton]] = {}
        self._auto_conflict_configured = False
        self.auto_report_states: dict[str, QLabel] = {}
        self.auto_request_states: dict[str, QLabel] = {}
        self._report_request_inflight: set[str] = set()
        self.auto_buttons: dict[str, QPushButton] = {}
        self.auto_dialog: AutoPreview | None = None
        self._auto_loading = False
        self.auto_scope_texts: dict[str, QLabel] = {}
        self._auto_values: dict[str, dict[str, Any]] = {}
        self._auto_received: dict[str, Any] | None = None
        self._auto_scope: dict[str, Any] | None = None
        self.auto_faction_model = QStringListModel(self)
        self._auto_names_loaded = False
        columns = QTabWidget()
        columns.setUsesScrollButtons(False)
        columns.setElideMode(Qt.TextElideMode.ElideRight)
        self.discord_channels = columns
        for kind in share.KINDS:
            group = QGroupBox(share.destination_label(kind, i18n.interface()))
            form = QFormLayout(group)
            edit = QLineEdit()
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.setPlaceholderText("https://discord.com/api/webhooks/…")
            edit.setToolTip(tr("Colle l'adresse du webhook, puis « Relier » ; elle n'est plus réaffichée ensuite"))
            save = QPushButton(tr("Relier"))
            save.clicked.connect(lambda _checked=False, k=kind: self.save_webhook(k))
            test = QPushButton(tr("Tester"))
            test.setToolTip(tr("Publie un court message d'essai sur ce webhook"))
            test.clicked.connect(lambda _checked=False, k=kind: self.test_webhook(k))
            replace_button = QPushButton(tr("Remplacer…"))
            replace_button.clicked.connect(lambda _checked=False, k=kind: self._replace_webhook(k))
            clear = QPushButton(tr("Délier"))
            clear.clicked.connect(lambda _checked=False, k=kind: self._confirm_clear_webhook(k))
            state = QLabel("")
            state.setWordWrap(True)
            state.setStyleSheet(theme.muted_style())
            form.addRow("", state)
            form.addRow(tr("Webhook"), _line(edit, save, test, replace_button, clear, stretch=False))
            self._add_webhook_language(form, kind)
            self.webhook_edits[kind] = edit
            self.webhook_states[kind] = state
            self._webhook_replace_buttons[kind] = replace_button
            self._wire_webhook_controls(kind, edit, save, test, clear)
            outer_form = form
            automatic = WrappingWidget()
            form = QFormLayout(automatic)
            form.setContentsMargins(0, 0, 0, 0)
            outer_form.addRow("", automatic)
            self.auto_link_content[kind] = automatic
            link_note = WrapLabel(tr("Relie un salon pour activer les alertes et le rapport du cycle."))
            outer_form.addRow("", link_note)
            self.auto_link_notes[kind] = link_note
            controls: dict[str, QWidget] = {}
            scope_text = WrapLabel("")
            scope_text.setTextFormat(Qt.TextFormat.RichText)
            scope_text.setStyleSheet(theme.muted_style())
            self.auto_scope_texts[kind] = scope_text
            if kind == "powerplay":
                check = QCheckBox(tr("Urgences à défendre avant le tick"))
                controls.update(
                    alerts=check,
                    min_severity=_choices(present.MIN_SEVERITY_CHOICES),
                    remind_hours=_choices(present.REMIND_CHOICES),
                )
                first_options = pair(QLabel(tr("gravité")), controls["min_severity"])
                first = _flow(check, first_options)
                second = _flow(pair(QLabel(tr("rappel")), controls["remind_hours"]))
                powers = PowersButton(sorted(p for p in self.rules.headquarters if p != self.settings.power))
                squad = QCheckBox(self._squad_section_label(getattr(self, "_squadron_details_state", {})))
                squad.setToolTip(
                    tr(
                        "Les cibles d'escadron qu'aucune autre section ne montre, avec leur état ; les autres "
                        "portent leur ★ là où elles paraissent"
                    )
                )
                radius = QComboBox()
                for value in strategy_engine.RADIUS_CHOICES:
                    radius.addItem(strategy_engine.radius_text(value, tr), value)
                radius.setToolTip(tr(present.AUTO_HELP["radius_ly"]))
                center = _choices(present.CENTER_CHOICES)
                center.setToolTip(tr(present.AUTO_HELP["center"]))
                fixed = QLineEdit()
                fixed.setPlaceholderText(tr("système fixe"))
                fixed.setToolTip(tr(present.AUTO_HELP["center_system"]))
                fixed.setMaxLength(alerts.NAME_MAX)
                self._system_completion(fixed)
                fixed.setVisible(False)
                fixed.installEventFilter(self)
                self.auto_fixed_edit = fixed
                self.auto_center_label = QLabel(tr("autour de"))
                window = QComboBox()
                for hours in self.rules.strategy.windows_hours:
                    window.addItem(tr("{0} h").format(hours), hours)
                window.setToolTip(tr(present.AUTO_HELP["window_hours"]))
                controls.update(
                    radius_ly=radius, center=center, center_system=fixed, window_hours=window, powers=powers
                )
                controls.update(squad_section=squad)
                scope_row = _flow(
                    pair(QLabel(tr("Rayon")), radius),
                    pair(self.auto_center_label, center),
                    fixed,
                    pair(QLabel(tr("Rythme mesuré sur")), window),
                )
                form.addRow(tr("Périmètre"), scope_row)
                form.addRow("", _flow(pair(QLabel(tr("Puissances")), powers), squad))
            else:
                check = QCheckBox(tr("Rapprochement d'une rivale"))
                gap = QSpinBox()
                gap.setRange(min(alerts.GAP_POINTS), max(alerts.GAP_POINTS))
                gap.setSuffix(" " + tr("pt infl."))
                gap.setToolTip(tr("Écart d'influence avec la faction des messages, en points"))
                faction = QLineEdit()
                faction.setToolTip(tr(present.AUTO_HELP["faction"]).format(present.settings_path("squadron")))
                faction.setMaxLength(alerts.NAME_MAX)
                faction.setPlaceholderText(tr(present.FACTION_DEFAULT_WORDS))
                faction.setMinimumWidth(FACTION_FIELD_MIN)
                completer = QCompleter(self.auto_faction_model, faction)
                completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
                completer.setFilterMode(Qt.MatchFlag.MatchContains)
                faction.setCompleter(completer)
                self.auto_faction_note = ElidedLabel("")
                self.auto_faction_note.setStyleSheet(theme.muted_style())
                controls.update(
                    alerts=check,
                    faction=faction,
                    gap_points=gap,
                    trend_days=_choices(present.TREND_CHOICES),
                    quiet_hours=_choices(present.QUIET_CHOICES),
                    where=_choices(present.WHERE_CHOICES),
                )
                first_options = _flow(
                    pair(QLabel(tr("Une rivale se rapproche à moins de")), gap),
                    pair(QLabel(tr("en se resserrant sur")), controls["trend_days"]),
                )
                first = _flow(check, first_options)
                second = _flow(pair(QLabel(tr("pas de rappel avant")), controls["quiet_hours"]), controls["where"])
                form.addRow(tr("Faction"), _line(faction, self.auto_faction_note, stretch=False))
            limited = QCheckBox(
                tr("Limiter aux systèmes contrôlés par la faction et aux cibles d’escadron")
                if kind == "powerplay"
                else tr("Limiter aux systèmes contrôlés par la faction")
            )
            controls["controlled_only"] = limited
            form.addRow("", limited)
            form.addRow("", scope_text)
            check.setToolTip(tr(present.AUTO_HELP[f"{kind}_alerts"]))
            self.auto_alert_options[kind] = first_options, second
            form.addRow(tr("Alertes"), first)
            form.addRow("", second)
            if kind == "bgs":
                conflict_check = QCheckBox(tr(present.CONFLICT_ALERTS_WORDS))
                conflict_check.setEnabled(False)
                controls["conflicts"] = conflict_check
                form.addRow("", conflict_check)
                self.auto_conflict_coverage = WrapLabel(tr(present.CONFLICT_COVERAGE_WORDS))
                form.addRow("", self.auto_conflict_coverage)
                self.auto_conflict_state = WrapLabel("")
                self.auto_conflict_state.setStyleSheet(theme.muted_style())
                form.addRow("", self.auto_conflict_state)
                self.auto_conflict_memory = WrapLabel(tr(present.CONFLICT_MEMORY_WORDS))
                self.auto_conflict_memory.setStyleSheet(theme.muted_style())
                form.addRow("", self.auto_conflict_memory)
            else:
                self.auto_powerplay_coverage = WrapLabel(
                    tr(present.POWERPLAY_ALERT_COVERAGE_WORDS).format(
                        strategy_engine.section_title("defend_now", None, tr),
                        strategy_engine.section_title("verify_now", None, tr),
                    )
                )
                form.addRow("", self.auto_powerplay_coverage)
            alert_state = WrapLabel("")
            alert_state.setStyleSheet(theme.muted_style())
            form.addRow("", alert_state)
            uncertain = WrapLabel("")
            uncertain.setTextFormat(Qt.TextFormat.PlainText)
            seen = QPushButton(tr("Vue sur Discord"))
            absent = QPushButton(tr("Absente : autoriser un prochain envoi"))
            seen.setToolTip(tr("Garder cette alerte comme publiée, sans envoyer de message."))
            absent.setToolTip(
                tr("Autoriser le prochain passage automatique à l'envoyer si elle est encore nécessaire.")
            )
            seen.clicked.connect(lambda _checked=False, k=kind: self._resolve_uncertain_alert(k, seen=True))
            absent.clicked.connect(lambda _checked=False, k=kind: self._resolve_uncertain_alert(k, seen=False))
            outer_form.addRow("", uncertain)
            outer_form.addRow("", _line(seen, absent))
            uncertain.hide()
            seen.hide()
            absent.hide()
            self.auto_uncertain[kind] = (uncertain, seen, absent)
            report = QCheckBox(tr("Rapport du cycle"))
            report.setToolTip(tr(present.AUTO_HELP["report"]))
            recap = QCheckBox(tr("rapport final au tick"))
            recap.setToolTip(tr("Au tick du jeudi, publie la dernière version du rapport en nouveau message"))
            controls.update(report=report, report_hours=_choices(present.REPORT_HOURS_CHOICES), recap=recap)
            report_options = _flow(pair(QLabel(tr("Réécrit toutes les")), controls["report_hours"]), recap)
            self.auto_report_options[kind] = report_options
            form.addRow("", report)
            form.addRow("", report_options)
            report_state = WrapLabel("")
            report_state.setStyleSheet(theme.muted_style())
            form.addRow("", report_state)
            final_uncertain = WrapLabel("")
            final_uncertain.setTextFormat(Qt.TextFormat.PlainText)
            final_seen = QPushButton(tr("Vu sur Discord"))
            final_absent = QPushButton(tr("Absent : autoriser un prochain envoi"))
            final_seen.setToolTip(tr("Garder ce rapport final comme publié, sans envoyer de message."))
            final_absent.setToolTip(tr("Autoriser une nouvelle tentative si le même salon reste relié."))
            final_seen.clicked.connect(lambda _checked=False, k=kind: self._resolve_uncertain_final(k, seen=True))
            final_absent.clicked.connect(lambda _checked=False, k=kind: self._resolve_uncertain_final(k, seen=False))
            outer_form.addRow("", final_uncertain)
            outer_form.addRow("", _line(final_seen, final_absent))
            final_uncertain.hide()
            final_seen.hide()
            final_absent.hide()
            self.auto_uncertain_final[kind] = (final_uncertain, final_seen, final_absent)
            creation_uncertain = WrapLabel("")
            creation_uncertain.setTextFormat(Qt.TextFormat.PlainText)
            creation_seen = QPushButton(tr("Vu sur Discord"))
            creation_absent = QPushButton(tr("Absent : autoriser un prochain envoi"))
            creation_seen.setToolTip(tr("Garder ce rapport sans le modifier jusqu'au prochain cycle."))
            creation_absent.setToolTip(tr("Autoriser une nouvelle tentative si le même salon reste relié."))
            creation_seen.clicked.connect(lambda _checked=False, k=kind: self._resolve_uncertain_creation(k, seen=True))
            creation_absent.clicked.connect(
                lambda _checked=False, k=kind: self._resolve_uncertain_creation(k, seen=False)
            )
            outer_form.addRow("", creation_uncertain)
            outer_form.addRow("", _line(creation_seen, creation_absent))
            creation_uncertain.hide()
            creation_seen.hide()
            creation_absent.hide()
            self.auto_uncertain_creation[kind] = (creation_uncertain, creation_seen, creation_absent)
            preview = QPushButton(tr("Aperçu"))
            preview.setToolTip(
                tr("Ce que partirait maintenant sur ce webhook : alerte en attente et rapport, sans envoi")
            )
            preview.clicked.connect(lambda _checked=False, k=kind: self.preview_auto(k))
            rewrite = QPushButton(tr("Republier au prochain passage"))
            rewrite.clicked.connect(lambda _checked=False, k=kind: self.report_now(k))
            form.addRow("", _line(preview, rewrite))
            report_help = WrapLabel(
                tr(
                    "Le rapport existant est réécrit ; s'il manque, un nouveau est publié. "
                    "La demande attend le prochain passage et est oubliée si Emerit ferme avant."
                )
            )
            self.auto_report_explanations[kind] = report_help
            form.addRow("", report_help)
            request_state = WrapLabel("")
            outer_form.addRow("", request_state)
            self.auto_request_states[kind] = request_state
            for widget in controls.values():
                if isinstance(widget, QCheckBox):
                    widget.toggled.connect(lambda _value, k=kind: self.save_auto(k))
                elif isinstance(widget, QComboBox):
                    widget.currentIndexChanged.connect(lambda _index, k=kind: self.save_auto(k))
                elif isinstance(widget, QSpinBox):
                    widget.valueChanged.connect(lambda _value, k=kind: self.save_auto(k))
                elif isinstance(widget, PowersButton):
                    widget.changed.connect(lambda k=kind: self.save_auto(k))
                elif isinstance(widget, QLineEdit):
                    widget.editingFinished.connect(lambda k=kind: self.save_auto(k))
            self.auto_controls[kind] = controls
            self.auto_alert_states[kind] = alert_state
            self.auto_report_states[kind] = report_state
            self.auto_buttons[kind] = rewrite
            columns.addTab(group, share.destination_label(kind, i18n.interface()))
        self.report_preview_buttons: dict[str, QPushButton] = {}
        for part, kind in share.PERSONAL_KINDS.items():
            columns.addTab(self._activity_webhook_box(part), share.destination_label(kind, i18n.interface()))
        layout.addWidget(columns)
        self.personal_signature = QWidget()
        signature_form = QFormLayout(self.personal_signature)
        signature_form.setContentsMargins(0, 0, 0, 0)
        self.signature_edit = QLineEdit(self.engine.activity_signature())
        self.signature_edit.setPlaceholderText(present.signature_placeholder(self.engine.commander_name()))
        self.signature_edit.setToolTip(tr(present.SIGNATURE_HELP))
        self.signature_edit.setMaxLength(share.SIGNATURE_MAX)
        self.signature_edit.editingFinished.connect(self.save_signature)
        signature_form.addRow(tr("Signature commune aux deux bilans"), self.signature_edit)
        layout.addWidget(self.personal_signature)
        columns.currentChanged.connect(lambda index: self.personal_signature.setVisible(index >= len(share.KINDS)))
        self.personal_signature.setVisible(columns.currentIndex() >= len(share.KINDS))
        self.legacy_recap_notice = WrapLabel(
            tr(
                "L’ancien salon Bilan reste mémorisé. Relie séparément Bilan Powerplay et Bilan BGS ; "
                "il n’est pas repris automatiquement."
            )
        )
        self.legacy_recap_notice.setStyleSheet(theme.muted_style())
        layout.addWidget(self.legacy_recap_notice)
        note = QLabel(tr(present.AUTO_SHARE_NOTE))
        note.setWordWrap(True)
        note.setStyleSheet(theme.muted_style())
        layout.addWidget(note)
        self.refresh_webhooks()
        return box

    def _system_completion(self, edit: QLineEdit) -> None:
        """Complete system names using the banner's system index, without rereading the database."""
        model = QStringListModel(edit)
        completer = QCompleter(model, edit)
        completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        completer.setMaxVisibleItems(frame_view.SEARCH_LIMIT)
        edit.setCompleter(completer)

        def suggest(text: str) -> None:
            bar = getattr(self, "context_bar", None)
            model.setStringList(bar.index.matches(text) if bar is not None else [])

        edit.textEdited.connect(suggest)

    def _activity_webhook_box(self, part: str) -> QGroupBox:
        """Configure one personal destination; the common signature belongs to its parent."""
        kind = share.PERSONAL_KINDS[part]
        group = QGroupBox(share.destination_label(kind, i18n.interface()))
        form = QFormLayout(group)
        edit = QLineEdit()
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        edit.setPlaceholderText("https://discord.com/api/webhooks/…")
        edit.setToolTip(tr("Colle l'adresse du webhook, puis « Relier » ; elle n'est plus réaffichée ensuite"))
        save = QPushButton(tr("Relier"))
        save.clicked.connect(lambda: self.save_webhook(kind))
        test = QPushButton(tr("Tester"))
        test.setToolTip(tr("Publie un court message d'essai sur ce webhook"))
        test.clicked.connect(lambda: self.test_webhook(kind))
        replace_button = QPushButton(tr("Remplacer…"))
        replace_button.clicked.connect(lambda: self._replace_webhook(kind))
        clear = QPushButton(tr("Délier"))
        clear.clicked.connect(lambda: self._confirm_clear_webhook(kind))
        state = QLabel("")
        state.setWordWrap(True)
        state.setStyleSheet(theme.muted_style())
        self.webhook_edits[kind] = edit
        self.webhook_states[kind] = state
        self._webhook_replace_buttons[kind] = replace_button
        self._wire_webhook_controls(kind, edit, save, test, clear)
        preview = QPushButton(tr("Aperçu…"))
        preview.setToolTip(tr("Seule la partie affichée est envoyée ou copiée."))
        preview.clicked.connect(lambda: self.squad_page.share(part))
        self.report_preview_buttons[part] = preview
        if part == "powerplay":
            self.report_preview_button = preview
        where = WrapLabel(
            tr(
                "période du bilan, ou une autre choisie dans l'aperçu ; aussi « Partager mon rapport » de"
                " l'écran Bilan et « Partager » de Stratégie"
            )
        )
        where.setStyleSheet(theme.muted_style())
        form.addRow("", state)
        form.addRow(tr("Webhook"), _line(edit, save, test, replace_button, clear, stretch=False))
        self._add_webhook_language(form, kind)
        form.addRow(tr("Rapport"), _line(preview, where))
        return group

    def _add_webhook_language(self, form: QFormLayout, kind: str) -> None:
        """Build a channel's message-language selector (C3, D226), enabled once connected. Its first option
        follows the game client's language."""
        box = QComboBox()
        box.addItem(tr(GAME_LANGUAGE_UNKNOWN).format(i18n.LANGUAGES[i18n.current()]), "")
        for code, name in i18n.LANGUAGES.items():
            box.addItem(name, code)
        box.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        box.setToolTip(tr(WEBHOOK_LANGUAGE_TIP))
        box.setEnabled(False)
        box.currentIndexChanged.connect(lambda _index, k=kind: self.save_webhook_language(k))
        form.addRow(tr("Langue des messages"), box)
        form.setRowVisible(box, False)
        self._webhook_language_forms[kind] = form
        self.webhook_languages[kind] = box

    def save_webhook_language(self, kind: str) -> None:
        """Confirm a channel language only after its write settles."""
        box = self.webhook_languages.get(kind)
        if box is None or getattr(self, "_languages_loading", False) or (not box.isEnabled()):
            return
        code = str(box.currentData() or "")
        state = self._webhook_received.get(kind)
        if not self._valid_webhook_state(state) or not state["configured"]:
            return
        request = next(WEBHOOK_REQUESTS)
        self._webhook_pending[kind] = (request, "language")
        self._webhook_problems.pop(kind, None)
        self._paint_webhook_state(kind)
        try:
            result = self.engine.set_webhook_language_received(
                kind, code, request_id=request, expected_revision=state["revision"]
            )
        except Exception:  # noqa: BLE001 - do not expose address or raw writer errors
            self.receive_webhook_result(
                {
                    "owner": id(self.engine),
                    "kind": kind,
                    "request_id": request,
                    "operation": "language",
                    "status": "failed",
                    "state": None,
                }
            )
            return
        if result is not None:
            self.receive_webhook_result(result)

    def save_signature(self) -> None:
        text = self.signature_edit.text()
        if " ".join(text.split()) == self.engine.activity_signature():
            return
        try:
            value = self.engine.set_activity_signature(text)
        except Exception as exc:
            self.statusBar().showMessage(tr("signature non enregistrée : {0}").format(exc), 8000)
            return
        self.signature_edit.setText(value)
        self.signature_edit.setPlaceholderText(present.signature_placeholder(self.engine.commander_name()))
        signed = value or share.activity_signature(None, self.engine.commander_name())
        self.statusBar().showMessage(
            tr("rapport personnel signé « {0} »").format(signed) if signed else tr("rapport personnel non signé"), 6000
        )
        self.squad_page.mark_stale()
        self.strategy_page.activity_changed()

    def _wire_webhook_controls(
        self, kind: str, edit: QLineEdit, save: QPushButton, test: QPushButton, clear: QPushButton
    ) -> None:
        self._webhook_actions[kind] = (save, test, clear)
        edit.textChanged.connect(lambda text, k=kind: self._webhook_draft_changed(k, text))

    def _webhook_draft_changed(self, kind: str, text: str) -> None:
        if text.strip() and kind not in self._webhook_draft_revisions:
            state = self._webhook_received.get(kind)
            if self._valid_webhook_state(state):
                self._webhook_draft_revisions[kind] = state["revision"]
        elif not text.strip() and kind not in self._webhook_replacing:
            self._webhook_draft_revisions.pop(kind, None)
        self._paint_webhook_state(kind)

    @staticmethod
    def _valid_webhook_state(state: Any) -> bool:
        return (
            type(state) is dict
            and set(state)
            == {"configured", "hint", "error", "language", "language_set", "game_language", "saved", "revision"}
            and all(type(state[key]) is bool for key in ("configured", "language_set", "saved"))
            and type(state["hint"]) is str
            and type(state["revision"]) is str
            and (state["error"] is None or type(state["error"]) is str)
            and type(state["language"]) is str
            and state["language"] in i18n.LANGUAGES
            and (
                state["game_language"] is None
                or type(state["game_language"]) is str
                and state["game_language"] in i18n.LANGUAGES
            )
            and (not state["configured"] or bool(state["hint"]) and bool(state["revision"]))
        )

    def record_manual_share(self, destination: PublicDestination, ticket: int, result: Any) -> None:
        """Keep a display-only outcome for this window, separate from test sends and connection state."""
        if self.quitting or destination.owner != id(self.engine) or destination.kind not in share.CURRENT_WEBHOOK_KINDS:
            return
        if isinstance(result, share.ManualSendReceipt):
            message = N_("Envoi confirmé par Discord.")
        elif not isinstance(result, share.ManualSendUnconfirmed) and isinstance(
            result, (PublicDestinationChanged, RecapSuperseded, share.ShareError)
        ):
            message = N_("Message non envoyé.")
        elif isinstance(result, Exception):
            message = N_("Le message a peut-être été publié. Vérifie dans Discord avant de renvoyer.")
        else:
            return
        if not hasattr(self, "_manual_share_results"):
            self._manual_share_results: dict[str, tuple[int, PublicDestination, datetime, str]] = {}
        previous = self._manual_share_results.get(destination.kind)
        if previous is not None and ticket <= previous[0]:
            return
        self._manual_share_results[destination.kind] = (ticket, destination, self.engine.clock().astimezone(), message)
        if destination.kind in getattr(self, "webhook_states", {}):
            self._paint_webhook_state(destination.kind)

    def _paint_webhook_state(self, kind: str) -> None:
        """Render only received facts and this form's masked draft; never read storage."""
        state = self._webhook_received.get(kind)
        pending = self._webhook_pending.get(kind)
        problem = self._webhook_problems.get(kind)
        draft = bool(self.webhook_edits[kind].text().strip())
        linked = state is not None and state["configured"] and problem != "unknown"
        replacing = kind in self._webhook_replacing
        if pending:
            text = tr("Effacement en cours…") if pending[1] == "clear" else tr("Enregistrement en cours…")
        else:
            if state is None or problem == "unknown":
                text = tr("État du lien indisponible.")
            elif state["configured"]:
                hint = re.sub(r"\d{5,}", lambda match: "…" + match.group()[-4:], state["hint"])
                text = tr("Salon relié · {0}").format(hint)
            else:
                text = str(state["error"] or tr("Salon non relié"))
            if draft:
                text += " · " + tr("Adresse saisie, non enregistrée.")
            if problem == "failed":
                text += " · " + tr("Modification non enregistrée. Réessaie.")
        if kind in self._webhook_tests:
            text += " · " + tr("Envoi du message en cours")
        elif (last_test := self._webhook_test_results.get(kind)) and state and not pending:
            destination, result_text = last_test
            if (destination.owner, destination.revision, destination.language) == (
                id(self.engine),
                state["revision"],
                state["language"],
            ):
                text += " · " + result_text
        last = getattr(self, "_manual_share_results", {}).get(kind)
        if last is not None and linked and not pending:
            _ticket, route, at, message = last
            if (route.owner, route.revision) == (id(self.engine), state["revision"]):
                lang = i18n.interface()
                text += "\n" + lang.tr("Dernier partage du {0} · {1}").format(lang.date_time(at), lang.tr(message))
        self.webhook_states[kind].setText(text)
        kinds = (*share.KINDS, *share.PERSONAL_KINDS.values())
        index = kinds.index(kind)
        if index < self.discord_channels.count():
            suffix = (
                tr("état inconnu")
                if state is None or problem == "unknown"
                else tr("relié")
                if linked
                else tr("non relié")
            )
            label = share.destination_label(kind, i18n.interface()) + " · " + suffix
            self.discord_channels.setTabText(index, label)
            self.discord_channels.setTabToolTip(index, label)
        self.webhook_edits[kind].setEnabled(not pending)
        save, test, clear = self._webhook_actions[kind]
        replace_button = self._webhook_replace_buttons[kind]
        editing = not linked or replacing or draft
        self.webhook_edits[kind].setVisible(editing)
        save.setVisible(editing)
        test.setVisible(linked)
        clear.setVisible(linked)
        replace_button.setVisible(linked)
        replace_button.setEnabled(not pending)
        replace_button.setText(tr("Annuler") if replacing else tr("Remplacer…"))
        save.setEnabled(not pending and self._valid_webhook_state(state) and problem != "unknown")
        clear.setEnabled(not pending and not replacing and not draft)
        usable = linked and not pending and not draft and not replacing
        test.setEnabled(bool(usable) and kind not in self._webhook_tests)
        if kind in self.auto_link_content:
            self.auto_link_content[kind].setVisible(linked)
            self.auto_link_content[kind].setEnabled(bool(usable))
            self.auto_link_notes[kind].setVisible(
                state is not None and not linked and problem != "unknown" and not pending
            )
        box = self.webhook_languages.get(kind)
        if box is not None:
            self._webhook_language_forms[kind].setRowVisible(box, bool(linked))
            box.setEnabled(bool(usable))
            box.setToolTip(
                tr(WEBHOOK_LANGUAGE_TIP)
                if usable
                else text
                if pending or draft or problem == "unknown"
                else tr(WEBHOOK_LANGUAGE_UNLINKED)
            )
        self._paint_auto_webhook_state(kind)
        if kind in self.auto_request_states:
            self._paint_report_request(kind)

    def _apply_webhook_state(self, kind: str, state: dict[str, Any]) -> None:
        self._webhook_received[kind] = dict(state)
        box = self.webhook_languages[kind]
        loading = getattr(self, "_languages_loading", False)
        self._languages_loading = True
        try:
            game = state["game_language"]
            box.setItemText(
                0,
                tr(GAME_LANGUAGE_ITEM).format(i18n.LANGUAGES[game])
                if game in i18n.LANGUAGES
                else tr("Celle de ton jeu (inconnue, sinon langue de l’interface)")
                if state["language_set"]
                else tr(GAME_LANGUAGE_UNKNOWN).format(i18n.LANGUAGES[state["language"]]),
            )
            index = box.findData(state["language"] if state["language_set"] else "")
            box.setCurrentIndex(max(index, 0))
        finally:
            self._languages_loading = loading
        self._paint_webhook_state(kind)

    def refresh_webhooks(self) -> None:
        try:
            states = self.engine.webhooks(include_saved=True)
        except Exception:
            self._deferred_settings.add("discord")
            for kind in self.webhook_states:
                if kind not in self._webhook_pending:
                    self._webhook_problems[kind] = "unknown"
                    self._paint_webhook_state(kind)
            return
        self.legacy_recap_notice.setVisible((states.get("activity") or {}).get("saved") is True)
        for kind in self.webhook_states:
            if kind in self._webhook_pending:
                continue
            state = states.get(kind)
            if self._valid_webhook_state(state):
                self._webhook_problems.pop(kind, None)
                self._apply_webhook_state(kind, state)
            else:
                self._webhook_problems[kind] = "unknown"
                self._paint_webhook_state(kind)
        self.refresh_auto_share(states)

    def receive_webhook_result(self, result: Any) -> None:
        """Admit only this Engine's latest operation, including duplicate synchronous delivery."""
        fields = {"owner", "kind", "request_id", "operation", "status", "state"}
        if type(result) is not dict or (
            set(result) != fields
            and not (
                set(result) == fields | {"validation_error"}
                and result.get("operation") == "auto"
                and result.get("status") == "failed"
                and type(result.get("validation_error")) is str
                and result.get("validation_error") in {"unknown_system", "enriching", "no_coordinates"}
            )
        ):
            return
        kind, request = result["kind"], result["request_id"]
        if (
            type(result["owner"]) is not int
            or result["owner"] != id(self.engine)
            or type(kind) is not str
            or kind not in self.webhook_states
            or type(request) is not int
            or self._webhook_pending.get(kind) != (request, result["operation"])
            or result["status"] not in ("committed", "failed")
        ):
            return
        if result["operation"] == "auto":
            self._receive_auto_result(kind, result)
            return
        self._webhook_pending.pop(kind)
        if result["status"] == "failed":
            previous = self._webhook_received.get(kind)
            state = result["state"]
            if self._valid_webhook_state(state):
                changed = self._valid_webhook_state(previous) and previous["revision"] != state["revision"]
                self._webhook_problems[kind] = "failed"
                self._apply_webhook_state(kind, state)
                if result["operation"] == "save" and self.webhook_edits[kind].text().strip():
                    self._webhook_draft_revisions[kind] = state["revision"]
                if changed:
                    self.statusBar().showMessage(tr("Le salon a changé. Vérifie-le avant de réessayer."), 10000)
                    return
            else:
                self._webhook_problems[kind] = "unknown"
                self._paint_webhook_state(kind)
            self.statusBar().showMessage(tr("Modification non enregistrée. Réessaie."), 10000)
            return
        state = result["state"]
        language_receipt = state if result["operation"] == "language" and isinstance(state, dict) else None
        if language_receipt is not None:
            state = language_receipt.get("webhook")
        if not self._valid_webhook_state(state):
            self._webhook_problems[kind] = "unknown"
            self._paint_webhook_state(kind)
            return
        self._webhook_problems.pop(kind, None)
        self._apply_webhook_state(kind, state)
        if result["operation"] == "language":
            rewrite = language_receipt.get("rewrite") is True
            words = (
                (LANGUAGE_REWRITE_WORDS if rewrite else LANGUAGE_SET_WORDS)
                if state["language_set"]
                else (GAME_LANGUAGE_REWRITE_WORDS if rewrite else GAME_LANGUAGE_SET_WORDS)
            )
            self.statusBar().showMessage(
                tr(words).format(
                    share.destination_label(kind, i18n.interface()), tr(terms.LANGUAGE_WORDS[state["language"]])
                ),
                8000,
            )
            return
        self._webhook_replacing.discard(kind)
        self._webhook_draft_revisions.pop(kind, None)
        self.webhook_edits[kind].clear()
        self._paint_webhook_state(kind)
        # Keep literal gettext markers for the two existing confirmations.
        message = tr("webhook {0} enregistré, chiffré") if result["operation"] == "save" else tr("webhook {0} effacé")
        self.statusBar().showMessage(message.format(share.destination_label(kind, i18n.interface())), 8000)

    def refresh_auto_share(self, hooks: dict[str, Any] | None = None) -> bool:
        """Reload each webhook's alert and report settings and status. Refresh scope descriptions separately,
        outside the UI thread."""
        try:
            data = self.engine.auto_share()
            hooks = hooks if hooks is not None else self.engine.webhooks()
        except Exception:
            self._deferred_settings.add("discord")
            # A previously displayed decision must still belong to the current attempt.
            for attempts in (self.auto_uncertain, self.auto_uncertain_final, self.auto_uncertain_creation):
                for _label, seen, absent in attempts.values():
                    seen.setEnabled(False)
                    absent.setEnabled(False)
            return False
        self._deferred_settings.discard("discord")
        self._auto_received = data
        for kind, (label, seen, absent) in self.auto_uncertain.items():
            attempts = (data.get("uncertain") or {}).get(kind) or []
            current = attempts[0] if attempts else None
            if current:
                try:
                    moment = parse_timestamp(current["at"])
                    when = i18n.interface().date(moment) + f" {moment:%H:%M} UTC"
                except ValueError:
                    when = tr("date inconnue")
                webhook, separator, thread = current["webhook_id"].partition("?thread_id=")
                route = tr("{0}, fil {1}").format(webhook, thread) if separator else webhook
                text = tr(
                    "Envoi incertain du {0}, webhook {1} : {2}. Vérifie Discord ; "
                    "aucun renvoi de ces alertes avant ton choix."
                )
                label.setText(text.format(when, route, ", ".join(current["labels"])))
            for widget in (label, seen, absent):
                widget.setVisible(bool(current))
                widget.setEnabled(True)
        for kind, (label, seen, absent) in self.auto_uncertain_final.items():
            attempt = ((data.get("reports") or {}).get(kind) or {}).get("final_attempt")
            valid = isinstance(attempt, dict) and not attempt.get("invalid")
            if valid:
                try:
                    moment = parse_timestamp(attempt["at"])
                    when = i18n.interface().date(moment) + f" {moment:%H:%M} UTC"
                except ValueError:
                    when = tr("date inconnue")
                webhook, separator, thread = attempt["webhook_id"].partition("?thread_id=")
                route = tr("{0}, fil {1}").format(webhook, thread) if separator else webhook
                if attempt.get("decision") == "absent":
                    label.setText(
                        tr(
                            "Rapport final du cycle {0} déclaré absent : la reprise attend le webhook {1} "
                            "et l'activation du rapport final."
                        ).format(attempt["cycle"], route)
                    )
                else:
                    label.setText(
                        tr(
                            "Rapport final du cycle {0}, envoi incertain du {1}, webhook {2}. Vérifie Discord : "
                            "aucun renvoi ni mise à jour du rapport avant ton choix."
                        ).format(attempt["cycle"], when, route)
                    )
            elif attempt:
                label.setText(tr("État du rapport final en attente illisible : aucun envoi automatique de ce rapport."))
            label.setVisible(bool(attempt))
            for button in (seen, absent):
                button.setVisible(bool(attempt) and valid)
                button.setEnabled(True)
            if valid and attempt.get("decision") == "absent":
                absent.setEnabled(False)
        for kind, (label, seen, absent) in self.auto_uncertain_creation.items():
            attempt = ((data.get("reports") or {}).get(kind) or {}).get("creation_attempt")
            valid = isinstance(attempt, dict) and not attempt.get("invalid")
            if valid:
                moment = parse_timestamp(attempt["at"])
                when = i18n.interface().date(moment) + f" {moment:%H:%M} UTC"
                webhook, separator, thread = attempt["webhook_id"].partition("?thread_id=")
                route = tr("{0}, fil {1}").format(webhook, thread) if separator else webhook
                if attempt.get("decision") == "seen":
                    label.setText(
                        tr(
                            "Rapport hebdomadaire du cycle {0} vu sur Discord, sans identifiant reçu : "
                            "aucune modification pendant ce cycle ; la reprise attend le webhook {1}."
                        ).format(attempt["cycle"], route)
                    )
                elif attempt.get("decision") == "absent":
                    label.setText(
                        tr(
                            "Rapport hebdomadaire du cycle {0} déclaré absent : la reprise attend le webhook {1}."
                        ).format(attempt["cycle"], route)
                    )
                else:
                    label.setText(
                        tr(
                            "Rapport hebdomadaire du cycle {0}, envoi incertain du {1}, webhook {2}. "
                            "Vérifie Discord avant de choisir."
                        ).format(attempt["cycle"], when, route)
                    )
            elif attempt:
                label.setText(tr("État du rapport hebdomadaire illisible : aucun envoi automatique de ce rapport."))
            label.setVisible(bool(attempt))
            for button in (seen, absent):
                button.setVisible(bool(attempt) and valid and attempt.get("decision") != "seen")
                button.setEnabled(True)
            if valid and attempt.get("decision") == "absent":
                absent.setEnabled(False)
        for kind in self.auto_controls:
            if kind not in self._webhook_pending:
                self._apply_auto_controls(kind, data["settings"][kind], preserve_typing=True)
                self._paint_auto_webhook_state(kind, configured=bool((hooks.get(kind) or {}).get("configured")))
        self.refresh_auto_scope()
        return True

    def _apply_auto_controls(self, kind: str, values: dict[str, Any], *, preserve_typing: bool = False) -> None:
        previous_loading = self._auto_loading
        self._auto_loading = True
        try:
            self._auto_values[kind] = auto_kept(values)
            typing = (
                preserve_typing
                and kind == "powerplay"
                and (self.auto_fixed_edit.hasFocus() or self.auto_fixed_edit.isModified())
            )
            for name, widget in self.auto_controls[kind].items():
                value = values.get(name)
                if typing and name in ("center", "center_system"):
                    continue
                if name == "window_hours" and value not in self.rules.strategy.windows_hours:
                    value = self.rules.strategy.default_window_hours
                if isinstance(widget, QCheckBox):
                    widget.setChecked(bool(value))
                elif isinstance(widget, QComboBox):
                    widget.setCurrentIndex(max(0, widget.findData(value)))
                elif isinstance(widget, QSpinBox):
                    widget.setValue(int(value))
                elif isinstance(widget, PowersButton):
                    widget.set_value(list(value or []))
                elif isinstance(widget, QLineEdit):
                    if not (preserve_typing and widget.isModified()):
                        widget.setText(str(value or ""))
        finally:
            self._auto_loading = previous_loading
        self._auto_enable(kind)

    def _receive_auto_result(self, kind: str, result: dict[str, Any]) -> None:
        self._webhook_pending.pop(kind)
        fixed_name = self.auto_fixed_edit.text().strip() if kind == "powerplay" else ""
        state = result.get("state")
        webhook = state.get("webhook") if isinstance(state, dict) else None
        values = state.get("settings") if isinstance(state, dict) else None
        try:
            if not self._valid_webhook_state(webhook) or not isinstance(values, dict):
                raise ValueError("Automatic settings receipt unavailable")
            alerts.parse_kind(
                kind,
                values,
                strict=True,
                known_powers=self.rules.headquarters,
                windows=self.rules.strategy.windows_hours,
            )
        except (TypeError, ValueError):
            self._webhook_problems[kind] = "unknown"
            self._paint_webhook_state(kind)
            return
        previous = self._webhook_received.get(kind)
        changed = self._valid_webhook_state(previous) and previous["revision"] != webhook["revision"]
        self._webhook_problems[kind] = "failed" if result["status"] == "failed" else ""
        self._apply_auto_controls(kind, values)
        self._apply_webhook_state(kind, webhook)
        if result["status"] == "failed":
            message = (
                tr("Le salon a changé. Vérifie-le avant de réessayer.")
                if changed
                else tr("Modification non enregistrée. Réessaie.")
            )
            reasons = {
                "unknown_system": tr("système inconnu localement : {0}"),
                "enriching": tr(
                    "coordonnées de {0} inconnues : enrichissement demandé, réessaie dans quelques minutes"
                ),
                "no_coordinates": tr("coordonnées de {0} inconnues : hors ligne ou enrichissement coupé"),
            }
            if not changed and fixed_name and result.get("validation_error") in reasons:
                message += " " + reasons[result["validation_error"]].format(fixed_name)
            self.statusBar().showMessage(message, 10000)
        else:
            self._webhook_problems.pop(kind, None)
            self.statusBar().showMessage(
                tr("envois automatiques {0} enregistrés").format(share.destination_label(kind, i18n.interface())), 6000
            )

    def _resolve_uncertain_alert(self, kind: str, *, seen: bool) -> None:
        attempts = ((self._auto_received or {}).get("uncertain") or {}).get(kind) or []
        if not attempts:
            return
        self.engine.resolve_uncertain_discord_alert(attempts[0]["id"], seen=seen)
        for widget in self.auto_uncertain[kind][1:]:
            widget.setEnabled(False)

    def _resolve_uncertain_final(self, kind: str, *, seen: bool) -> None:
        attempt = (((self._auto_received or {}).get("reports") or {}).get(kind) or {}).get("final_attempt")
        if not isinstance(attempt, dict) or not attempt.get("id"):
            return
        self.engine.resolve_uncertain_final_report(kind, attempt["id"], seen=seen)
        for button in self.auto_uncertain_final[kind][1:]:
            button.setEnabled(False)

    def _resolve_uncertain_creation(self, kind: str, *, seen: bool) -> None:
        attempt = (((self._auto_received or {}).get("reports") or {}).get(kind) or {}).get("creation_attempt")
        if not isinstance(attempt, dict) or not attempt.get("id"):
            return
        self.engine.resolve_uncertain_report_creation(kind, attempt["id"], seen=seen)
        for button in self.auto_uncertain_creation[kind][1:]:
            button.setEnabled(False)

    def _paint_auto_webhook_state(self, kind: str, *, configured: bool | None = None) -> None:
        """Keep public controls consistent with a received link, using held automatic-report facts."""
        data = self._auto_received
        if kind not in self.auto_controls or data is None:
            return
        if self._webhook_pending.get(kind, (None, None))[1] == "auto":
            self.auto_alert_states[kind].setText(tr("Enregistrement en cours…"))
            self.auto_report_states[kind].setText(tr("Enregistrement en cours…"))
            if kind == "bgs":
                self.auto_conflict_state.setText(tr("Enregistrement en cours…"))
            return
        if self._webhook_problems.get(kind) == "unknown":
            if kind == "bgs":
                self._auto_conflict_configured = False  # Availability only, not a claim of missing storage.
                self.auto_conflict_state.setText(tr("État du lien indisponible."))
            self._auto_enable(kind)
            self.auto_alert_states[kind].setText(tr("État du lien indisponible."))
            self.auto_report_states[kind].setText(tr("État du lien indisponible."))
            return
        if configured is None:
            configured = bool((self._webhook_received.get(kind) or {}).get("configured"))
        controls = self.auto_controls[kind]
        alerting = controls["alerts"].isChecked()
        reporting = controls["report"].isChecked()
        conflicts = kind == "bgs" and controls["conflicts"].isChecked()
        failures = data.get("errors") or {}
        failure = None if (data.get("uncertain") or {}).get(kind) else failures.get(kind)
        now = self.engine.clock()
        if kind == "bgs":
            self._auto_conflict_configured = configured
            self.auto_conflict_state.setText(
                present.auto_conflict_text(
                    data.get("conflicts") or {},
                    bool(conflicts),
                    configured,
                    now,
                    failure,
                    danger=theme.color("danger"),
                )
            )
        self._auto_enable(kind)
        alert_text = present.auto_alert_text(
            data["alerts"][kind],
            bool(alerting),
            configured,
            now,
            failure,
            danger=theme.color("danger"),
        )
        if conflicts:
            alert_text = tr("Alertes de rapprochement : {0}").format(alert_text)
        self.auto_alert_states[kind].setText(alert_text)
        self.auto_report_states[kind].setText(
            present.auto_report_text(
                data["reports"][kind],
                bool(reporting),
                configured,
                now,
                danger=theme.color("danger"),
            )
        )
        self._paint_report_request(kind)

    def _paint_report_request(self, kind: str) -> str:
        state = self._webhook_received.get(kind)
        revision = state["revision"] if self._valid_webhook_state(state) else None
        request = self.engine.report_request_state(kind, revision)
        label = self.auto_request_states[kind]
        label.setText(
            tr("Réécriture demandée pour le prochain passage.")
            if request == "pending"
            else tr("Demande annulée : le salon a changé.")
            if request == "route_changed"
            else tr("Le salon de cette demande doit être vérifié.")
            if request == "route_unverified"
            else tr("Vérification de la demande en cours…")
            if request == "checking"
            else ""
        )
        label.setVisible(bool(request))
        return request

    def refresh_auto_scope(self) -> None:
        """Load scope descriptions and the resolved message faction outside the UI thread; load completion
        candidates once."""
        self._request_view("discord_scope", self.engine.discord_scope_info, self._show_auto_scope)
        if not self._auto_names_loaded:
            self._auto_names_loaded = True
            self._request_view("discord_factions", self.engine.strategy_faction_names, self._apply_auto_factions)

    def _apply_auto_factions(self, names: Any) -> None:
        if isinstance(names, list):
            self.auto_faction_model.setStringList([str(name) for name in names])
        else:
            self._auto_names_loaded = False

    def _show_auto_scope(self, info: Any) -> None:
        if not isinstance(info, dict):
            return
        self._auto_scope = info
        warn = theme.color("warn")
        for kind, label in self.auto_scope_texts.items():
            label.setText(rich(present.discord_scope_html(info, kind, warn)))
        self.auto_faction_note.setText(present.discord_faction_note(info))
        faction = self.auto_controls["bgs"]["faction"]
        assert isinstance(faction, QLineEdit)
        faction.setPlaceholderText(present.discord_faction_placeholder(info))

    def _auto_enable(self, kind: str) -> None:
        """Enable alert and report settings only when selected. Scope controls also apply to digests and
        reports."""
        controls = self.auto_controls[kind]
        alerting = controls["alerts"].isChecked()
        conflicts = kind == "bgs" and controls["conflicts"].isChecked()
        reporting = controls["report"].isChecked()
        first_options, second_options = self.auto_alert_options[kind]
        first_options.setVisible(alerting)
        second_options.setVisible(alerting or conflicts)
        if kind == "bgs":
            controls["where"].setVisible(alerting and not controls["controlled_only"].isChecked())
            self.auto_conflict_coverage.setVisible(bool(conflicts))
            self.auto_conflict_memory.setVisible(bool(conflicts))
        else:
            self.auto_powerplay_coverage.setVisible(alerting)
        self.auto_report_options[kind].setVisible(reporting)
        self.auto_buttons[kind].setVisible(reporting)
        self.auto_report_explanations[kind].setVisible(reporting)
        for name, widget in controls.items():
            if name in ("alerts", "report", *AUTO_SCOPE_CONTROLS):
                continue
            if name == "conflicts":
                widget.setEnabled(self._auto_conflict_configured)
                continue
            if kind == "bgs" and name == "quiet_hours":
                widget.setEnabled(alerting or conflicts)
                continue
            widget.setEnabled(reporting if name in ("report_hours", "recap") else alerting)
        report = ((self._auto_received or {}).get("reports") or {}).get(kind) or {}
        self.auto_buttons[kind].setEnabled(
            reporting
            and kind not in self._report_request_inflight
            and not report.get("final_attempt")
            and not report.get("creation_attempt")
        )
        if kind == "powerplay":
            radius, center, fixed = (controls["radius_ly"], controls["center"], controls["center_system"])
            assert isinstance(radius, QComboBox) and isinstance(center, QComboBox)
            around = radius.currentData() is not None
            for widget in (self.auto_center_label, center, fixed):
                widget.setEnabled(around)
            fixed.setVisible(center.currentData() == alerts.CENTER_SYSTEM)

    def save_auto(self, kind: str) -> None:
        """Save a card's settings when a selection changes or a changed name field loses focus. Explain
        rejected changes and restore saved values."""
        if self._auto_loading or kind in self._webhook_pending:
            return
        stored = self._auto_values.get(kind, {})
        values: dict[str, Any] = {}
        for name, widget in self.auto_controls[kind].items():
            if isinstance(widget, QCheckBox):
                values[name] = widget.isChecked()
            elif isinstance(widget, QComboBox):
                values[name] = widget.currentData()
            elif isinstance(widget, QSpinBox):
                values[name] = widget.value()
            elif isinstance(widget, PowersButton):
                values[name] = widget.value()
            elif isinstance(widget, QLineEdit):
                values[name] = " ".join(widget.text().split())
        default = self.rules.strategy.default_window_hours
        if "window_hours" in values and stored.get("window_hours") is None and (values["window_hours"] == default):
            values["window_hours"] = None
        self._auto_enable(kind)
        # Defer only the unfinished centre choice; save other card settings normally.
        pending = values.get("center") == alerts.CENTER_SYSTEM and (not values.get("center_system"))
        if pending:
            values["center"] = stored.get("center", alerts.CENTER_DEPARTURE)
            values["center_system"] = stored.get("center_system", "")
        if values == {name: stored.get(name) for name in values} and stored:
            if pending:
                self.auto_fixed_edit.setFocus(Qt.FocusReason.OtherFocusReason)
                self.statusBar().showMessage(tr(FIXED_PENDING_WORDS), 8000)
            return
        state = self._webhook_received.get(kind)
        if not self._valid_webhook_state(state) or not state["configured"]:
            self._webhook_problems[kind] = "unknown"
            self._paint_webhook_state(kind)
            return
        request = next(WEBHOOK_REQUESTS)
        self._webhook_pending[kind] = (request, "auto")
        self._webhook_problems.pop(kind, None)
        self._paint_webhook_state(kind)
        try:
            result = self.engine.set_auto_share_received(
                kind, values, request_id=request, expected_revision=state["revision"], expected_values=stored
            )
        except Exception:  # noqa: BLE001 - the UI does not expose raw configuration or writer errors
            self.receive_webhook_result(
                {
                    "owner": id(self.engine),
                    "kind": kind,
                    "request_id": request,
                    "operation": "auto",
                    "status": "failed",
                    "state": None,
                }
            )
            return
        if result is not None:
            self.receive_webhook_result(result)

    def _show_kept_center(self, *, revert: bool = False) -> None:
        """Restore the saved centre and canonical fixed-system name; with ``revert``, restore the centre
        selector too."""
        controls = self.auto_controls["powerplay"]
        stored = self._auto_values.get("powerplay", {})
        center, fixed = (controls["center"], controls["center_system"])
        assert isinstance(center, QComboBox) and isinstance(fixed, QLineEdit)
        self._auto_loading = True
        try:
            if revert:
                center.setCurrentIndex(max(0, center.findData(stored.get("center", alerts.CENTER_DEPARTURE))))
            if center.currentData() == stored.get("center") or revert:
                fixed.setText(str(stored.get("center_system") or ""))
        finally:
            self._auto_loading = False
        self._auto_enable("powerplay")

    def _fixed_left(self, reason: Qt.FocusReason) -> None:
        """Restore the saved centre if an empty fixed-system field loses focus. Ignore focus lost to the
        completion popup or another application."""
        if reason in (Qt.FocusReason.ActiveWindowFocusReason, Qt.FocusReason.PopupFocusReason):
            return
        center = self.auto_controls["powerplay"]["center"]
        assert isinstance(center, QComboBox)
        if center.currentData() != alerts.CENTER_SYSTEM or " ".join(self.auto_fixed_edit.text().split()):
            return
        stored = self._auto_values.get("powerplay", {})
        kept = str(stored.get("center_system") or "") if stored.get("center") == alerts.CENTER_SYSTEM else ""
        self._show_kept_center(revert=True)
        self.statusBar().showMessage(tr(FIXED_LEFT_WORDS).format(kept or tr(FIXED_KEPT_WORDS)), 8000)

    def preview_auto(self, kind: str) -> None:
        self.statusBar().showMessage(
            tr("aperçu {0} en calcul…").format(share.destination_label(kind, i18n.interface()))
        )
        self._request_public_preview(kind, self.engine.auto_preview, lambda data: self._show_auto(kind, data))

    def _show_auto(self, kind: str, data: Any) -> None:
        if isinstance(data, Exception):
            self.statusBar().showMessage(tr("aperçu impossible : {0}").format(data), 10000)
            return
        self.statusBar().clearMessage()
        self.auto_dialog = AutoPreview(self, kind, data)
        self.auto_dialog.open()

    def report_now(self, kind: str) -> None:
        state = self._webhook_received.get(kind)
        if kind in self._report_request_inflight or not self._valid_webhook_state(state) or not state["configured"]:
            return
        revision = state["revision"]
        owner = self.engine
        self._report_request_inflight.add(kind)
        self._auto_enable(kind)

        def receive(result: Any) -> None:
            self._report_request_inflight.discard(kind)
            if self.quitting or self.engine is not owner:
                return
            self._auto_enable(kind)
            if isinstance(result, Exception):
                self.statusBar().showMessage(tr("rapport non demandé : {0}").format(i18n.reason(result)), 8000)
            else:
                request = self._paint_report_request(kind)
                if request == "pending":
                    self.statusBar().showMessage(tr("Réécriture demandée pour le prochain passage."), 8000)
                elif request == "route_changed":
                    self.statusBar().showMessage(tr("Demande annulée : le salon a changé."), 8000)
            self._paint_report_request(kind)

        self._request_once(
            f"report_request:{next(WEBHOOK_REQUESTS)}",
            lambda: owner.report_now(kind, expected_revision=revision),
            receive,
        )

    def _change_webhook(self, kind: str, text: str | None, *, expected_revision: str | None = None) -> None:
        if kind in self._webhook_pending:
            return
        request = next(WEBHOOK_REQUESTS)
        operation = "save" if text else "clear"
        self._webhook_pending[kind] = (request, operation)
        self._webhook_problems.pop(kind, None)
        self._paint_webhook_state(kind)
        try:
            guard = {"expected_revision": expected_revision} if expected_revision is not None else {}
            result = self.engine.set_webhook_received(kind, text, request_id=request, **guard)
        except ValueError:
            self.receive_webhook_result(
                {
                    "owner": id(self.engine),
                    "kind": kind,
                    "request_id": request,
                    "operation": operation,
                    "status": "failed",
                    "state": None,
                }
            )
            return
        except Exception:
            self._webhook_pending.pop(kind, None)
            self._webhook_problems[kind] = "unknown"
            self._paint_webhook_state(kind)
            return
        if result is not None:
            self.receive_webhook_result(result)

    def save_webhook(self, kind: str) -> None:
        text = self.webhook_edits[kind].text().strip()
        if not text:
            self.statusBar().showMessage(tr("colle d'abord l'adresse du webhook"), 6000)
            return
        state = self._webhook_received.get(kind)
        revision = self._webhook_draft_revisions.get(kind)
        if not self._valid_webhook_state(state) or revision is None:
            self._webhook_problems[kind] = "unknown"
            self._paint_webhook_state(kind)
            return
        self._change_webhook(kind, text, expected_revision=revision)

    def clear_webhook(self, kind: str) -> None:
        self._change_webhook(kind, None)

    def _replace_webhook(self, kind: str) -> None:
        if kind in self._webhook_pending:
            return
        if kind in self._webhook_replacing:
            self._webhook_replacing.remove(kind)
            self._webhook_draft_revisions.pop(kind, None)
            self.webhook_edits[kind].clear()
            self._paint_webhook_state(kind)
            self._webhook_replace_buttons[kind].setFocus(Qt.FocusReason.OtherFocusReason)
            return
        state = self._webhook_received.get(kind)
        if not self._valid_webhook_state(state) or not state["configured"]:
            return
        self._webhook_draft_revisions[kind] = state["revision"]
        self._webhook_replacing.add(kind)
        self._paint_webhook_state(kind)
        self.webhook_edits[kind].setFocus(Qt.FocusReason.OtherFocusReason)

    def _confirm_clear_webhook(self, kind: str) -> None:
        state = self._webhook_received.get(kind)
        owner = self.engine
        if not self._valid_webhook_state(state) or not state["configured"] or kind in self._webhook_pending:
            return
        revision = state["revision"]
        label = share.destination_label(kind, i18n.interface())
        answer = QMessageBox.question(
            self,
            tr("Délier le salon"),
            tr("Délier {0} ? Les envois vers ce salon s'arrêteront.").format(label),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            if (
                self.engine is not owner
                or self._webhook_received.get(kind) is not state
                or kind in self._webhook_pending
            ):
                self.statusBar().showMessage(tr("Le salon a changé ; vérifie-le avant de le délier."), 8000)
                return
            self._change_webhook(kind, None, expected_revision=revision)

    def test_webhook(self, kind: str) -> None:
        if not self._webhook_actions[kind][1].isEnabled() or kind in self._webhook_tests:
            return
        state = self._webhook_received.get(kind)
        if not self._valid_webhook_state(state) or not state["configured"]:
            return
        owner = self.engine
        destination = PublicDestination(id(owner), kind, state["revision"], state["language"], True)
        self._webhook_test_results.pop(kind, None)
        self._webhook_tests[kind] = destination
        self._paint_webhook_state(kind)
        self.statusBar().showMessage(
            tr("essai du webhook {0}…").format(share.destination_label(kind, i18n.interface()))
        )

        def send() -> str:
            if self.engine is not owner:
                raise PublicDestinationChanged
            return owner.share_hello(kind, expected=destination)

        def received(result: Any) -> None:
            if self._webhook_tests.get(kind) is not destination:
                return
            del self._webhook_tests[kind]
            if self.engine is owner:
                message, timeout = _manual_send_feedback(result)
                if isinstance(result, share.ManualSendReceipt):
                    message = tr("Message d’essai envoyé.")
                self._webhook_test_results[kind] = (destination, message)
                self.statusBar().showMessage(
                    tr("{0} · {1}").format(share.destination_label(kind, i18n.interface()), message), timeout
                )
            self._paint_webhook_state(kind)

        self._request_view(f"webhook-test:{kind}", send, received)

    def _share_done(self, result: Any) -> None:
        self.statusBar().showMessage(*_manual_send_feedback(result))

    def _squadron_date_edited(self, *_args: Any) -> None:
        """Stop following advantage changes once the player explicitly edits the date."""
        if not getattr(self, "_squadron_date_auto", False):
            self._squadron_date_set = True

    def _squadron_advantage_edited(self, *_args: Any) -> None:
        """Propose now when an advantage changes, unless the player has edited the date."""
        if self._squadron_date_set:
            return
        self._squadron_date_auto = True
        try:
            self.squadron_changed.setDateTime(
                QDateTime.fromSecsSinceEpoch(int(self.engine.clock().timestamp()), QTimeZone.utc())
            )
        finally:
            self._squadron_date_auto = False

    def _set_squadron_date(self, state: Mapping[str, str], floor: datetime | None) -> None:
        """Propose the current calculation period's start, falling back to the saved date, joining date or now,
        never before joining. A date set by Emerit is not an explicit player choice."""
        # Saving an unchanged selection must not move the calculation period's start.
        periods = squadron_periods(state)
        stored = periods[-1].since if periods else str(state.get("changed_at") or "")
        moment = (parse_timestamp(stored) if stored else None) or floor or self.engine.clock()
        self._squadron_date_auto = True
        try:
            self.squadron_changed.setDateTime(
                QDateTime.fromSecsSinceEpoch(int(max(moment, floor or moment).timestamp()), QTimeZone.utc())
            )
        finally:
            self._squadron_date_auto = False

    def _apply_squadron_journal(self, state: dict[str, str]) -> datetime | None:
        """Fill the squadron name and joining date from the journals and return the joining-date floor for
        advantages. Journal replay may finish after the window opens."""
        observed = state.get("source") == "journal"
        self.squadron_fields.layout().setRowVisible(self.squadron_name, not observed)
        self.squadron_fields.layout().setRowVisible(self.observed_squadron_name, observed)
        self.squadron_name.setReadOnly(observed)
        if observed:
            name = state.get("name", "")
            self.squadron_name.setText(name)
            self.observed_squadron_name.setText(name)
            self.observed_squadron_name.setToolTip(tr(present.SQUADRON_NAME_HELP))
        joined = state.get("joined_at") or ""
        floor = parse_timestamp(joined) if joined else None
        if floor is not None:
            # Raising the lower bound is not an explicit date edit by the player.
            self._squadron_date_auto = True
            try:
                self.squadron_changed.setMinimumDateTime(
                    QDateTime.fromSecsSinceEpoch(int(floor.timestamp()), QTimeZone.utc())
                )
            finally:
                self._squadron_date_auto = False
        return floor

    def _label_advantages(self, combo: QComboBox) -> None:
        """Label squadron advantages from their keys using the registered display term and Emerit's
        explanation, with the other language in a tooltip. Preserve selection when terms change."""
        for index in range(combo.count()):
            key = combo.itemData(index)
            advantage = self.rules.squadron.get(str(key or ""))
            if advantage is None:
                continue
            name = terms.term("squadron_advantage", key)
            detail = present.advantage_detail(advantage)
            combo.setItemText(index, name + (f" — {detail}" if detail else ""))
            tips = [terms.tip("squadron_advantage", key)]
            if advantage.effect:
                tips.append(present.squadron_effect_help(self.rules))
            tip = "\n".join(tip for tip in tips if tip)
            combo.setItemData(index, tip or None, Qt.ItemDataRole.ToolTipRole)

    def _relabel_squadron(self) -> None:
        """Relabel both advantage selectors and their summary after a game-terms change."""
        for combo in (self.squadron_principal, self.squadron_faction_advantage):
            self._label_advantages(combo)
        state = self.engine.squadron()
        self.squadron_info.setText(present.squadron_text(state, self.rules))
        self._squadron_details_state = dict(state)
        self._sync_squadron_details()
        self._render_faction_preview()

    @staticmethod
    def _squad_section_label(state: Mapping[str, str]) -> str:
        if state.get("declared_absent_at"):
            return tr("section « ★ Cibles de l'escadron » (tu joues sans escadron)")
        return tr("section « ★ Cibles de l'escadron »")

    def _show_squadron_membership(self, state: Mapping[str, str]) -> None:
        absent = bool(state.get("declared_absent_at"))
        saving = self._squadron_membership_handle is not None
        self.squadron_membership_button.setText(
            tr("Retirer ma déclaration d’absence") if absent else tr("Déclarer que je n’ai pas d’escadron")
        )
        self.squadron_membership_button.setEnabled(not saving)
        self.squadron_membership_help.setText(
            tr("Tu pourras renseigner ton escadron et ses avantages après avoir retiré ta déclaration.")
            if absent
            else tr(
                "Les avantages cessent à la date de ta déclaration. Une adhésion ultérieure relevée dans tes journaux "
                "prend effet à la date indiquée par le jeu."
            )
        )
        focused = QApplication.focusWidget()
        if absent and focused is not None and self.squadron_fields.isAncestorOf(focused):
            self.squadron_membership_button.setFocus(Qt.FocusReason.OtherFocusReason)
        self.squadron_fields.setEnabled(not absent and not saving)
        self.squadron_fields.setVisible(not absent)
        squad_section = getattr(self, "auto_controls", {}).get("powerplay", {}).get("squad_section")
        if squad_section is not None:
            squad_section.setText(self._squad_section_label(state))

    def _change_squadron_membership(self) -> None:
        if self._squadron_membership_handle is not None:
            return
        observed = self._squadron_details_state
        self._squadron_membership_goal = not bool(observed.get("declared_absent_at"))
        self.squadron_membership_status.show()
        try:
            self._squadron_membership_handle = self.engine.set_squadron_absence(
                self._squadron_membership_goal, observed
            )
        except (ValueError, RuntimeError, OSError):
            self.squadron_membership_status.setText(
                tr("Les modifications n’ont pas été enregistrées. Tu peux réessayer.")
            )
            return
        self._show_squadron_membership(observed)
        self.squadron_membership_status.setText(tr("Enregistrement en cours…"))
        self._squadron_membership_timer.start()
        self._finish_squadron_membership()

    def _finish_squadron_membership(self) -> None:
        handle = self._squadron_membership_handle
        if handle is None or not handle.done.is_set():
            return
        self._squadron_membership_timer.stop()
        self._squadron_membership_handle = None
        if not handle.committed or handle.error is not None:
            text = tr("Les modifications n’ont pas été enregistrées. Tu peux réessayer.")
        elif handle.receipt is not True:
            text = tr("L’escadron a changé depuis son affichage. Vérifie les informations avant de réessayer.")
        elif handle.settlement_error is not None:
            text = tr(
                "Tes choix sont enregistrés, mais Emerit ne peut pas confirmer que tous les changements ont pris effet."
                " Redémarre Emerit."
            )
        else:
            text = tr("Déclaration enregistrée.")
        if handle.committed and (
            handle.receipt is not True
            or self._squadron_membership_goal != bool(self._squadron_details_state.get("declared_absent_at"))
        ):
            try:
                self.refresh_squadron()
            except (OSError, sqlite3.Error, ValueError):
                text = tr("Impossible de lire les choix enregistrés. Redémarre Emerit.")
        self._show_squadron_membership(self._squadron_details_state)
        self.squadron_membership_status.setText(text)
        self.squadron_membership_status.show()

    def refresh_squadron(self) -> None:
        """Refresh squadron information from the journals without overwriting player choices."""
        state = self.engine.squadron()
        previous = self._squadron_details_state
        changed = bool(state.get("declared_absent_at")) != bool(previous.get("declared_absent_at")) or (
            bool(previous.get("joined_at"))
            and bool(state.get("joined_at"))
            and previous["joined_at"] != state["joined_at"]
        )
        if changed:
            if self._squadron_membership_handle is None:
                self.squadron_membership_status.hide()
            self.squadron_name.setText(state.get("name", ""))
            self.squadron_name.setReadOnly(False)
            self.squadron_faction.setText(state.get("faction", ""))
            for combo, key in (
                (self.squadron_principal, "principal"),
                (self.squadron_faction_advantage, "faction_advantage"),
            ):
                combo.setCurrentIndex(max(0, combo.findData(state.get(key) or "")))
        floor = self._apply_squadron_journal(state)
        if changed:
            self._set_squadron_date(state, floor)
            self._squadron_date_set = False
        self.squadron_info.setText(present.squadron_text(state, self.rules))
        self._squadron_details_state = dict(state)
        self._show_squadron_membership(state)
        self._sync_squadron_details()

    def save_squadron(self) -> None:
        principal = self.squadron_principal.currentData() or ""
        faction_advantage = self.squadron_faction_advantage.currentData() or ""
        if principal and principal == faction_advantage:
            self.statusBar().showMessage(tr("le jeu interdit le même avantage dans les deux emplacements"), 8000)
            return
        values = {
            "name": self.squadron_name.text().strip(),
            "faction": self.squadron_faction.text().strip(),
            "principal": principal,
            "faction_advantage": faction_advantage,
        }
        current = self.engine.squadron()
        if current.get("declared_absent_at"):
            self.refresh_squadron()
            return
        changed = any(
            values.get(key, "") != current.get(key, "") for key in ("principal", "faction_advantage", "faction")
        )
        if changed or self._squadron_date_set:
            moment = datetime.fromtimestamp(self.squadron_changed.dateTime().toSecsSinceEpoch(), UTC)
            if self._squadron_date_set:
                # A typed minute must not retain hidden seconds and exclude a sale in that minute.
                moment = moment.replace(second=0, microsecond=0)
                lowest = self.squadron_changed.minimumDateTime().toSecsSinceEpoch()
                if lowest > 0:
                    moment = max(moment, datetime.fromtimestamp(lowest, UTC))
            values["changed_at"] = iso_utc(moment)
        try:
            warning = self.engine.set_squadron(values)
        except Exception as exc:
            self.statusBar().showMessage(tr("escadron impossible à enregistrer : {0}").format(exc), 8000)
            return
        state = self.engine.squadron()
        self.squadron_info.setText(present.squadron_text(state, self.rules))
        self._squadron_details_state = dict(state)
        self._sync_squadron_details()
        if warning:
            self.statusBar().showMessage(warning, 20000)
            return
        self.statusBar().showMessage(tr("escadron enregistré ; recalcul des destinations demandé"), 8000)

    def _fill_terms_box(self) -> None:
        """Populate the three game-terms choices and select the saved value; an empty value follows the
        interface language."""
        box = self.terms_box
        box.blockSignals(True)
        try:
            box.clear()
            for choice, _label in terms.CHOICES:
                box.addItem(terms.choice_label(choice, i18n.current()), choice or "")
            box.setCurrentIndex(max(box.findData(self.engine.game_terms() or ""), 0))
        finally:
            box.blockSignals(False)

    def on_game_terms_changed(self) -> None:
        choice = str(self.terms_box.currentData() or "") or None
        try:
            self.engine.set_game_terms(choice)
        except Exception as exc:
            self.statusBar().showMessage(tr("termes du jeu impossibles à changer : {0}").format(exc), 8000)
            self._fill_terms_box()
            return
        self.statusBar().showMessage(
            tr("termes du jeu : {0}, appliqués tout de suite").format(terms.choice_label(choice, i18n.current())), 8000
        )
