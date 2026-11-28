# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared activity and mining-method controls, without persistence or engine access."""

from __future__ import annotations

from collections.abc import Collection

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QGridLayout, QLabel, QVBoxLayout, QWidget

from emerit import terms
from emerit.app import present, theme
from emerit.app.fit import FlowLayout
from emerit.candidates import SCOREABLE_ACTIVITIES
from emerit.i18n import tr
from emerit.rules import METHODS, MINING_ACTIVITY, GameRules

ACTIVITY_COLUMNS = 3


class ActivityChoices(QWidget):
    """Keep raw selections; each host owns confirmation and its write intentions."""

    changed = Signal()

    def __init__(self, rules: GameRules, *, context: str = "profile", parent: QWidget | None = None) -> None:
        if context not in ("profile", "welcome", "revisit"):
            raise ValueError("Unknown activity-choice context")
        super().__init__(parent)
        self._context = context
        self._loading = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.activities_caption = QLabel()
        theme.set_font(self.activities_caption, "body", bold=True)
        layout.addWidget(self.activities_caption)
        activities = QWidget()
        grid = QGridLayout(activities)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(2)
        self.activity_boxes: dict[str, QCheckBox] = {}
        self.method_boxes: dict[str, QCheckBox] = {}
        for index, key in enumerate(SCOREABLE_ACTIVITIES):
            box = QCheckBox()
            box.toggled.connect(self._sync)
            self.activity_boxes[key] = box
            grid.addWidget(box, index // ACTIVITY_COLUMNS, index % ACTIVITY_COLUMNS)
        layout.addWidget(activities)
        self.methods_caption = QLabel()
        theme.set_font(self.methods_caption, "body", bold=True)
        layout.addWidget(self.methods_caption)
        methods = QWidget()
        flow = FlowLayout(methods, spacing=12, line_spacing=2)
        for method in METHODS:
            box = QCheckBox()
            box.toggled.connect(self._sync)
            self.method_boxes[method] = box
            flow.addWidget(box)
        layout.addWidget(methods)
        self.relabel(rules)
        self._loading = False

    def load(self, activities: Collection[str], methods: Collection[str]) -> None:
        """Project received sets without emitting a user change or confirming anything."""
        previous, self._loading = self._loading, True
        try:
            for key, box in self.activity_boxes.items():
                box.setChecked(key in activities)
            for key, box in self.method_boxes.items():
                box.setChecked(key in methods)
            self._sync()
        finally:
            self._loading = previous

    def values(self) -> dict[str, frozenset[str]]:
        """Return only the two raw sets, including explicit empty selections."""
        return {
            "activities": frozenset(key for key, box in self.activity_boxes.items() if box.isChecked()),
            "methods": frozenset(key for key, box in self.method_boxes.items() if box.isChecked()),
        }

    def problem(self) -> str:
        values = self.values()
        if not values["activities"]:
            return tr("garde au moins une activité")
        if MINING_ACTIVITY in values["activities"] and not values["methods"]:
            return tr("garde au moins une méthode de minage")
        return ""

    def relabel(self, rules: GameRules) -> None:
        """Translate labels and help without replacing controls or their selections."""
        self.activities_caption.setText(tr("Activités pratiquées"))
        self.methods_caption.setText(tr("Méthodes de minage"))
        for key, box in self.activity_boxes.items():
            box.setText(present.activity_box_label(key))
            tip = terms.tip("activity", key, short=True)
            help_text = present.activity_box_help(key, rules, context=self._context)
            box.setToolTip(f"{tip}\n\n{help_text}" if tip else help_text)
        for key, box in self.method_boxes.items():
            name = present.method_name(key)
            box.setText(name[:1].upper() + name[1:])
        previous, self._loading = self._loading, True
        try:
            self._sync()
        finally:
            self._loading = previous

    def _sync(self, *_args: object) -> None:
        mining = self.activity_boxes[MINING_ACTIVITY].isChecked()
        label = self.activity_boxes[MINING_ACTIVITY].text()
        off = (
            tr("Sans le minage pratiqué, les méthodes ne comptent pas : coche « {0} » pour les régler.")
            if self._context in ("welcome", "revisit")
            else tr(
                "Sans le minage pratiqué, les méthodes et la soute ne comptent pas : coche « {0} » pour les régler."
            )
        ).format(label)
        self.methods_caption.setEnabled(mining)
        for key, box in self.method_boxes.items():
            box.setEnabled(mining)
            box.setToolTip(
                tr(
                    "Évaluer le minage {0}. Plusieurs cases : "
                    "les marchandises de chaque méthode sont comparées ensemble."
                ).format(present.method_name(key))
                if mining
                else off
            )
        if not self._loading:
            self.changed.emit()
