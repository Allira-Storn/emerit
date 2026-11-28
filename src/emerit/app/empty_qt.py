# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Shared panel shown in place of content that has not arrived or cannot be displayed."""

from collections.abc import Callable

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QStyle, QVBoxLayout, QWidget

from emerit.app import theme
from emerit.i18n import N_

LAST_RESULT = N_("Le dernier résultat de cette sélection reste affiché.")


class EmptyState(QFrame):
    """A short heading, a wrapping explanation and the actions offered by the screen."""

    def __init__(self, name: str, body: QWidget) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setMaximumWidth(760)
        self.setStyleSheet(theme.frame_style(name, hover=False))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        heading = QHBoxLayout()
        self.icon = QLabel()
        self.icon.setFixedSize(20, 20)
        heading.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        theme.set_font(self.title, "subtitle")
        heading.addWidget(self.title, 1)
        layout.addLayout(heading)
        layout.addWidget(body)
        self.actions = QHBoxLayout()
        self.actions.addStretch(1)
        layout.addLayout(self.actions)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        # A centred wrapping label otherwise chooses a narrow column even on a wide screen.
        return QSize(self.maximumWidth(), self.heightForWidth(self.maximumWidth()))

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt API
        return self.layout().totalHeightForWidth(min(width, self.maximumWidth()))

    def set_heading(self, title: str, *, warning: bool = False) -> None:
        self.title.setText(title)
        self.setAccessibleName(title)
        self.title.setVisible(bool(title))
        self.icon.setVisible(bool(title))
        symbol = (
            QStyle.StandardPixmap.SP_MessageBoxWarning if warning else QStyle.StandardPixmap.SP_MessageBoxInformation
        )
        self.icon.setPixmap(self.style().standardIcon(symbol).pixmap(self.icon.size()))

    def add_action(self, text: str, tip: str, activate: Callable[[], None]) -> QPushButton:
        button = QPushButton(text)
        button.setToolTip(tip)
        button.clicked.connect(activate)
        self.actions.insertWidget(self.actions.count() - 1, button)
        return button
