# SPDX-License-Identifier: GPL-3.0-or-later
"""Select an activity from one received system evaluation."""

from collections.abc import Mapping

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QWidget

from emerit.app.present import ActivityReading
from emerit.i18n import tr


class ActivitySelector(QWidget):
    changed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.box = QComboBox()
        label = QLabel(tr("Activité"))
        label.setBuddy(self.box)
        self.box.setAccessibleName(label.text())
        self.box.setPlaceholderText(tr("Choisir une activité"))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label)
        layout.addWidget(self.box, 1)
        self.pages: Mapping[str, ActivityReading] = {}
        self._address: int | None = None
        self.choice: str | None = None
        self.box.currentIndexChanged.connect(self._select)
        self.hide()

    def receive(self, pages: Mapping[str, ActivityReading], address: int | None, preferred: str | None) -> None:
        if self._address != address or self.choice not in pages:
            self.choice = None
        options = [(key, page.label) for key, page in pages.items()]
        rebuild = options != [(key, page.label) for key, page in self.pages.items()]
        self._address, self.pages = address, pages
        blocked = self.box.blockSignals(True)
        if rebuild:
            self.box.clear()
            for key, label in options:
                self.box.addItem(label, key)
        self.box.setCurrentIndex(self.box.findData(self.choice or preferred))
        self.box.blockSignals(blocked)
        self.setVisible(bool(pages))

    def _select(self) -> None:
        self.choice = self.box.currentData()
        if page := self.pages.get(self.choice):
            self.changed.emit(page.html)

    def choose(self, key: str | None) -> None:
        if key in self.pages:
            self.choice = key
            self.box.setCurrentIndex(self.box.findData(key))

    def document(self, fallback: str) -> str:
        page = self.pages.get(self.box.currentData())
        if self.pages and page is None:
            return ""
        return page.html if page is not None else fallback
