# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Controls for the Strategy screen. The scope editor stages the tracked faction, opponents and history selection
until Apply. Escape or a click outside dismisses the changes. Radius and measurement period select the view. The
action controls open the target dialog, sharing preview and report help.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import QPoint, QStringListModel, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from emerit.app import theme
from emerit.app.fit import show_placeholder
from emerit.i18n import N_, tr

PERIMETER_WORDS = N_("{0} · {1} ▾")  # la puce du périmètre : la faction suivie, les adversaires suivis
ALL_RIVALS_WORDS = N_("tous les adversaires")
RIVALS_COUNT_WORDS = N_("{0} adversaires")
NO_FACTION_CHIP_WORDS = N_("aucune faction")
FOLLOWED_FACTION_WORDS = N_("Faction suivie")
RIVALS_WORDS = N_("Adversaires suivis")
TRACK_WORDS = N_("Suivre aussi l'historique de leur zone (leurs systèmes et leurs voisins à 30 al)")
TRACK_TIP = N_(
    "Emerit rejoue alors {0} journées d'archives EDDN pour chaque puissance nouvellement suivie : une dizaine de"
    " mégaoctets par jour, déjà en cache s'ils ont servi à ta puissance. Rien n'est effacé si tu cesses de la suivre."
)
# aucun adversaire coché : « tous », un seul mot avec la puce et la page Cibles
RIVALS_TIP = N_("Les listes d'attaque ne montrent que ces adversaires ; aucun coché : tous.")
EDITOR_MIN_WIDTH = 440
RIVAL_COLUMNS = 3


class PerimeterEditor(QFrame):
    """L'encart du périmètre. `apply(values)` enregistre et renvoie None, ou la raison du refus (l'encart reste alors
    ouvert et la dit) ; `values` : `faction` (le texte saisi, vide : celle de l'escadron), `powers` (les adversaires
    cochés), `track` (suivre l'historique des nouvelles)."""

    def __init__(
        self,
        parent: QWidget,
        powers: Sequence[str],
        apply: Callable[[dict[str, Any]], str | None],
        factions: QStringListModel,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Popup)
        self._apply = apply
        self.setObjectName("perimeterEditor")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumWidth(EDITOR_MIN_WIDTH)
        column = QVBoxLayout(self)
        column.setContentsMargins(12, 10, 12, 10)
        column.setSpacing(4)
        caption = QLabel(tr(FOLLOWED_FACTION_WORDS))
        theme.set_font(caption, "body", bold=True)
        column.addWidget(caption)
        self.faction_edit = QLineEdit()
        completer = QCompleter(factions, self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.faction_edit.setCompleter(completer)
        column.addWidget(self.faction_edit)
        self.faction_info = QLabel("")
        self.faction_info.setStyleSheet(theme.muted_style())
        column.addWidget(self.faction_info)
        caption = QLabel(tr(RIVALS_WORDS))
        theme.set_font(caption, "body", bold=True)
        caption.setToolTip(tr(RIVALS_TIP))
        column.addWidget(caption)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        self.power_boxes: dict[str, QCheckBox] = {}
        for index, power in enumerate(sorted(powers)):
            box = QCheckBox(power)
            box.toggled.connect(self._sync)
            grid.addWidget(box, index // RIVAL_COLUMNS, index % RIVAL_COLUMNS)
            self.power_boxes[power] = box
        column.addLayout(grid)
        self.track_box = QCheckBox(tr(TRACK_WORDS))
        column.addWidget(self.track_box)
        self.message = QLabel("")
        self.message.setStyleSheet(f"color: {theme.color('warn')};")
        self.message.setVisible(False)
        column.addWidget(self.message)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton(tr("Annuler"))
        cancel.clicked.connect(self.hide)
        self.apply_button = QPushButton(tr("Appliquer"))
        self.apply_button.setDefault(True)
        self.apply_button.clicked.connect(self.apply)
        buttons.addWidget(cancel)
        buttons.addWidget(self.apply_button)
        column.addLayout(buttons)
        self._tracked: set[str] = set()
        self._targeted: set[str] = set()

    def load(
        self,
        typed: str,
        placeholder: str,
        resolved: str,
        targeted: set[str],
        tracked: set[str],
        mine: str | None,
        archive_days: int,
    ) -> None:
        """Le périmètre tel que le moteur le tient, relu à chaque ouverture : ce que tu avais changé sans appliquer
        est oublié."""
        self.faction_edit.setText(typed)
        self.faction_edit.setPlaceholderText(placeholder)
        show_placeholder(self.faction_edit, 220)
        self.faction_info.setText(resolved)
        self.faction_info.setVisible(bool(resolved))
        for power, box in self.power_boxes.items():
            box.blockSignals(True)
            box.setChecked(power in targeted)
            box.setEnabled(power != mine)
            box.blockSignals(False)
        self._tracked = set(tracked)
        self._targeted = set(targeted)
        self.track_box.setChecked(False)
        self.track_box.setToolTip(tr(TRACK_TIP).format(archive_days))
        self._show_message("")
        self._sync()

    def values(self) -> dict[str, Any]:
        return {
            "faction": self.faction_edit.text().strip(),
            "powers": {power for power, box in self.power_boxes.items() if box.isChecked()},
            "track": self.track_box.isChecked(),
        }

    def _sync(self, *_args: object) -> None:
        """La question de l'historique n'a de sens que pour une puissance nouvellement cochée qu'Emerit ne suit pas."""
        new = self.values()["powers"] - self._targeted - self._tracked
        self.track_box.setEnabled(bool(new))

    def _show_message(self, text: str) -> None:
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.adjustSize()

    def open_below(self, anchor: QWidget) -> None:
        self.adjustSize()
        point = anchor.mapToGlobal(QPoint(0, anchor.height() + 2))
        screen = anchor.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            x = max(area.left(), min(point.x(), area.right() - self.width()))
            y = point.y()
            if y + self.height() > area.bottom():
                y = max(area.top(), anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - 2)
            point = QPoint(x, y)
        self.move(point)
        self.show()
        self.activateWindow()
        self.faction_edit.setFocus(Qt.FocusReason.PopupFocusReason)

    def apply(self) -> None:
        problem = self._apply(self.values())
        if problem:
            self._show_message(problem)
            return
        self.hide()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - API Qt
        """Entrée applique ; Échap ferme sans rien changer (comportement d'un encart Qt)."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            popup = self.faction_edit.completer().popup() if self.faction_edit.completer() else None
            if popup is None or not popup.isVisible():
                self.apply()
                return
        super().keyPressEvent(event)


TARGET_TITLE_WORDS = N_("Cibler un système")
TARGET_FIELD_WORDS = N_("système à cibler")
SQUAD_CHOICE_WORDS = N_("★ d'escadron (partagée sur Discord)")
PERSO_CHOICE_WORDS = N_("☆ perso (privée)")
TARGET_BUTTON_WORDS = N_("Cibler")


class TargetDialog(QDialog):
    """Choose a system and target kind, recording whether the player explicitly selected the kind."""

    def __init__(
        self,
        parent: QWidget,
        hits: Callable[[str], list[tuple[str, int | None]]],
        target: Callable[[str, int | None, str, bool], str | None],
        default_kind: str,
        squad_tip: str,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr(TARGET_TITLE_WORDS))
        self._hits = hits
        self._target = target
        self._found: dict[str, tuple[str, int | None]] = {}
        column = QVBoxLayout(self)
        self.field = QLineEdit()
        self.field.setPlaceholderText(tr(TARGET_FIELD_WORDS))
        self.model = QStringListModel(self)
        completer = QCompleter(self.model, self)
        completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.field.setCompleter(completer)
        self.field.textEdited.connect(self._suggest)
        column.addWidget(self.field)
        self.squad = QRadioButton(tr(SQUAD_CHOICE_WORDS))
        self.squad.setToolTip(squad_tip)
        self.perso = QRadioButton(tr(PERSO_CHOICE_WORDS))
        self.perso.setToolTip(tr("Suivie par Emerit, jamais partagée"))
        (self.squad if default_kind == "squad" else self.perso).setChecked(True)
        self._explicit_kind = False
        self.squad.clicked.connect(self._kind_chosen)
        self.perso.clicked.connect(self._kind_chosen)
        column.addWidget(self.squad)
        column.addWidget(self.perso)
        self.message = QLabel("")
        self.message.setStyleSheet(f"color: {theme.color('warn')};")
        self.message.setVisible(False)
        self.message.setWordWrap(True)
        column.addWidget(self.message)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton(tr(TARGET_BUTTON_WORDS), QDialogButtonBox.ButtonRole.AcceptRole)
        # le bouton standard de Qt dirait « Cancel » dans l'interface française : le nôtre, traduit
        buttons.addButton(tr("Annuler"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.submit)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)

    def kind(self) -> str:
        return "squad" if self.squad.isChecked() else "perso"

    def _kind_chosen(self) -> None:
        self._explicit_kind = True

    def _suggest(self, text: str) -> None:
        hits = self._hits(text) if text.strip() else []
        self._found = {name: (name, address) for name, address in hits}
        self.model.setStringList(list(self._found))

    def submit(self) -> None:
        text = self.field.text().strip()
        if not text:
            return
        name, address = self._found.get(text, (text, None))
        problem = self._target(name, address, self.kind(), self._explicit_kind)
        if problem:
            self.message.setText(problem)
            self.message.setVisible(True)
            return
        self.accept()
