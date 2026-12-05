# SPDX-License-Identifier: GPL-3.0-or-later
"""Inline editors for preferences that take effect on the next launch."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QLocale, Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout, QWidget

from emerit import i18n
from emerit import startup_preferences as prefs
from emerit.app import settings_view
from emerit.app.fit import WrapLabel
from emerit.catalog import MINEABLE_COMMODITIES
from emerit.i18n import tr

DEFAULT_WATCHLIST = ", ".join(sorted(MINEABLE_COMMODITIES))


class StartupPreferencesBar(QWidget):
    """Keep edits across navigation and acknowledge writes only after the commit."""

    def __init__(self, window: Any) -> None:
        super().__init__()
        self.window = window
        self.engine = window.engine
        self.editors: dict[str, QWidget] = {}
        self.active_notes: dict[str, WrapLabel] = {}
        self.saved: dict[str, Any] = {}
        self.dirty: set[str] = set()
        self.handle = None
        self.ready = False
        self.section = ""
        self.update_choice: QCheckBox | None = None
        self.update_active: WrapLabel | None = None
        self.note = WrapLabel()
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.save = QPushButton(tr("Enregistrer les modifications"))
        self.cancel = QPushButton(tr("Annuler les modifications"))
        self.restart = QPushButton(tr("Redémarrer Emerit"))
        self.save.clicked.connect(self._save)
        self.cancel.clicked.connect(self._cancel)
        self.restart.clicked.connect(window.restart)
        column = QVBoxLayout(self)
        column.setContentsMargins(12, 4, 12, 4)
        column.addWidget(self.note)
        bar = QHBoxLayout()
        for button in (self.save, self.cancel, self.restart):
            bar.addWidget(button)
        bar.addStretch()
        column.addLayout(bar)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._settled)
        self._status()

    def add_update_choice(self, layout: QVBoxLayout) -> None:
        if "update_check" in self.engine.settings.locked_startup_options:
            layout.insertWidget(0, WrapLabel(tr("La vérification automatique est imposée au lancement.")))
            return
        self.saved = self.engine.startup_options()
        check = QCheckBox(tr("Vérifier automatiquement les mises à jour"))
        check.setChecked(self.saved["update_check"])
        self.update_choice = check
        check.toggled.connect(lambda: self._changed("update_check", check))
        layout.insertWidget(0, check)
        self.update_active = WrapLabel()
        layout.insertWidget(1, self.update_active)
        self._active_value("update_check")
        if not self.engine.settings.jobs_enabled and not self.engine.settings.offline_mode:
            layout.insertWidget(
                2,
                WrapLabel(
                    tr(
                        "Pour vérifier automatiquement la version, active aussi les tâches automatiques "
                        "dans la rubrique Avancé."
                    )
                ),
            )

    def select_section(self, section: str) -> None:
        self.section = section
        self._buttons()
        self.setVisible(section in {"advanced", "application"} and bool(self.note.text()))

    def row(self, key: str, raw: QWidget) -> QWidget:
        route = {"journal_dir": ("data", "journals"), "power": ("profile", "ship_roles")}.get(key)
        if key not in prefs.OPTIONS and route is None:
            return raw
        row = QWidget()
        column = QVBoxLayout(row)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(raw)
        if route is not None:
            if key == "journal_dir" and self.window._journal_choice_allowed is False:
                column.addWidget(WrapLabel(tr("Valeur imposée au lancement.")))
            else:
                title = (
                    tr("Choisir le dossier des journaux…") if key == "journal_dir" else tr("Accéder au profil de jeu")
                )
                button = QPushButton(title)
                if key == "journal_dir":
                    button.clicked.connect(self.window.choose_journal_dir)
                else:
                    button.clicked.connect(lambda: self.window.show_settings(*route))
                column.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            return row
        spec = prefs.OPTIONS[key]
        if key in self.engine.settings.locked_startup_options:
            column.addWidget(WrapLabel(tr("Valeur imposée au lancement.")))
            return row
        if key == "min_demand" and not self.window.rules.state_prices.demand_limits_sale:
            column.addWidget(WrapLabel(tr("Les règles actuelles autorisent la vente quelle que soit la demande.")))
            return row
        raw.hide()
        if not self.saved:
            self.saved = self.engine.startup_options()
        if spec.kind == "bool":
            editor = QCheckBox()
            editor.toggled.connect(lambda: self._changed(key, editor))
        elif spec.kind == "choice":
            editor = QComboBox()
            editor.addItems(list(spec.choices))
            editor.currentIndexChanged.connect(lambda: self._changed(key))
        else:
            editor = QLineEdit()
            editor.setLocale(QLocale(i18n.current()))
            editor.textChanged.connect(lambda: self._changed(key))
        name = settings_view.session_configuration_label(key, i18n.interface()).splitlines()[0]
        editor.setAccessibleName(name)
        column.addWidget(editor)
        active = WrapLabel()
        active.setTextFormat(Qt.TextFormat.PlainText)
        self.active_notes[key] = active
        column.addWidget(active)
        if spec.kind in {"float", "int"}:
            editor.setToolTip(tr("De {0} à {1}").format(spec.minimum, spec.maximum))
            editor.setAccessibleDescription(editor.toolTip())
        if key == "commodity_watchlist":
            column.addWidget(
                WrapLabel(
                    tr("Symboles séparés par des virgules. Vide : minerais par défaut. * : toutes les marchandises.")
                )
            )
        if key in {"market_history_days", "history_retention_days"}:
            column.addWidget(
                WrapLabel(tr("Une durée plus courte supprime les relevés plus anciens lors du prochain nettoyage."))
            )
        if key == "archive_days":
            column.addWidget(
                WrapLabel(tr("Chaque journée ajoutée étend le rattrapage des archives pour chaque puissance suivie."))
            )
        self.editors[key] = editor
        row.setFocusProxy(editor)
        value = (
            self.update_choice.isChecked()
            if key == "update_check" and self.update_choice is not None
            else self.saved[key]
        )
        self._set_editor(key, value)
        self._active_value(key)
        return row

    def forget(self, key: str) -> None:
        self.editors.pop(key, None)
        self.active_notes.pop(key, None)
        self.dirty.discard(key)

    def set_available(self, available: bool) -> None:
        self.ready = available and self.engine is self.window.engine
        if self.handle is None and not self.dirty:
            self._status()
        else:
            self._buttons()

    def _set_editor(self, key: str, value: Any) -> None:
        if key == "update_check" and self.update_choice is not None:
            previous = self.update_choice.blockSignals(True)
            self.update_choice.setChecked(value)
            self.update_choice.blockSignals(previous)
        editor = self.editors.get(key)
        if editor is None:
            return
        blocked = editor.blockSignals(True)
        try:
            if isinstance(editor, QCheckBox):
                editor.setChecked(value)
                editor.setText(tr("oui") if value else tr("non"))
            elif isinstance(editor, QComboBox):
                editor.setCurrentText(value)
            else:
                text = str(value)
                if key == "commodity_watchlist" and not text:
                    text = DEFAULT_WATCHLIST
                if prefs.OPTIONS[key].kind == "float":
                    text = text.replace(".", editor.locale().decimalPoint())
                editor.setText(text)
                editor.setCursorPosition(0)
        finally:
            editor.blockSignals(blocked)

    def _value(self, key: str) -> Any:
        if key == "update_check" and self.update_choice is not None:
            return self.update_choice.isChecked()
        editor = self.editors[key]
        if isinstance(editor, QCheckBox):
            return editor.isChecked()
        if isinstance(editor, QComboBox):
            return editor.currentText()
        text = editor.text().strip()
        if key == "commodity_watchlist" and text == DEFAULT_WATCHLIST:
            return ""
        kind = prefs.OPTIONS[key].kind
        if kind == "int":
            return int(text)
        if kind == "float":
            return float(text.replace(editor.locale().decimalPoint(), "."))
        return text

    def _changed(self, key: str, source: QCheckBox | None = None) -> None:
        if source is not None:
            self._set_editor(key, source.isChecked())
        try:
            value = self._value(key)
            changed = value != self.saved[key]
        except ValueError:
            changed = True
        if changed:
            self.dirty.add(key)
        else:
            self.dirty.discard(key)
        self._active_value(key)
        self._status()

    def _active_value(self, key: str) -> None:
        note = self.active_notes.get(key)
        active = prefs.value_for(self.engine.settings, key)
        pending = key in self.dirty or self.saved[key] != active
        notes = [note]
        if key == "update_check":
            notes.append(self.update_active)
        for label in notes:
            if label is not None:
                label.setVisible(pending)
                if pending:
                    raw = getattr(self.window, "session_configuration_values", {}).get(key)
                    text = (
                        raw.toPlainText()
                        if raw is not None
                        else settings_view.session_configuration_value(key, str(active), i18n.interface())
                    )
                    label.setText(tr("Valeur de la session en cours : {0}").format(text))

    def _focus_option(self, key: str) -> None:
        self.window.show_settings("advanced")
        for group, members in self.window._session_config_group_members.items():
            if key in members:
                self.window._session_config_group_buttons[group].setChecked(True)
                break
        editor = self.editors[key]
        self.window.settings_page.ensureWidgetVisible(editor)
        editor.setFocus()

    def _buttons(self) -> None:
        can_edit = (
            (self.ready or self.section == "application") and self.handle is None and self.engine is self.window.engine
        )
        for editor in self.editors.values():
            editor.setEnabled(can_edit)
        if self.update_choice is not None:
            self.update_choice.setEnabled(self.handle is None and self.engine is self.window.engine)
        self.save.setVisible(bool(self.dirty))
        self.cancel.setVisible(bool(self.dirty))
        self.save.setEnabled(can_edit and bool(self.dirty))
        self.cancel.setEnabled(can_edit and bool(self.dirty))
        pending = any(self.saved[key] != prefs.value_for(self.engine.settings, key) for key in self.saved)
        self.restart.setVisible(pending and not self.dirty and can_edit)

    def _status(self, message: str = "") -> None:
        self._buttons()
        if not message:
            if self.dirty:
                message = tr("Modifications en attente d’enregistrement.")
            elif not self.restart.isHidden():
                message = tr("Préférences enregistrées. Elles prendront effet au prochain lancement.")
        self.note.setText(message)
        self.setVisible(bool(message) and self.section in {"advanced", "application"})

    def _cancel(self) -> None:
        changed, self.dirty = self.dirty, set()
        for key in changed:
            self._set_editor(key, self.saved[key])
            self._active_value(key)
        self._status()

    def _save(self) -> None:
        if not self.save.isEnabled() or self.handle is not None or not self.dirty:
            return
        changes = {}
        for key in sorted(self.dirty):
            editor = self.editors.get(key) or self.update_choice
            spec = prefs.OPTIONS[key]
            try:
                value = self._value(key)
                if spec.kind in {"float", "int"} and not spec.minimum <= value <= spec.maximum:
                    raise ValueError
            except ValueError:
                self._focus_option(key)
                self._status(
                    tr("{0} : saisis une valeur entre {1} et {2}.").format(
                        editor.accessibleName(), spec.minimum, spec.maximum
                    )
                )
                return
            changes[key] = value
        target = self.saved | changes
        if (
            changes.keys() & {"market_fresh_hours", "market_max_age_hours"}
            and target["market_fresh_hours"] > target["market_max_age_hours"]
        ):
            self._focus_option("market_fresh_hours" if "market_fresh_hours" in self.dirty else "market_max_age_hours")
            self._status(tr("Le seuil des prix à confirmer doit être inférieur ou égal au seuil des prix anciens."))
            return
        try:
            self.handle = self.engine.save_startup_options(changes)
        except (ValueError, RuntimeError, OSError):
            self._status(tr("Enregistrement impossible. Vérifie les valeurs puis réessaie."))
            return
        self._status(tr("Enregistrement en cours…"))
        self.timer.start()
        self._settled()

    def _settled(self) -> None:
        if self.handle is None or not self.handle.done.is_set():
            return
        self.timer.stop()
        handle, self.handle = self.handle, None
        if not handle.committed or handle.error is not None:
            self._status(tr("Les modifications n’ont pas été enregistrées. Tu peux réessayer."))
            return
        self.saved = self.engine.startup_options()
        self._cancel()
