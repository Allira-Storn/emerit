# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep a stable set of pages while displaying one or two of them in the main window."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRubberBand,
    QScrollArea,
    QSplitter,
    QStackedLayout,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from emerit.app.navigation import Location
from emerit.i18n import tr


def pages(tabs):
    """Also accept the ordinary Qt tab widget used by standalone screens."""
    return tabs.visible_pages() if isinstance(tabs, TabWorkspace) else (tabs.currentWidget(),)


def exposed(tabs, page):
    if tabs.currentWidget() is page:
        return True
    return (
        isinstance(tabs, TabWorkspace)
        and tabs.split_active
        and any(pane.scroll.widget() is page for pane in tabs.panes)
    )


class _Pane(QWidget):
    def __init__(self, alone):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QHBoxLayout()
        self.title = QLabel()
        self.history: list[Location] = []
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setMinimumWidth(0)
        header.addWidget(self.title, 1)
        self.expand = QPushButton(tr("Afficher seul"))
        self.expand.clicked.connect(lambda: alone(self))
        header.addWidget(self.expand)
        layout.addLayout(header)
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll, 1)

    def caption(self, title: str, active: bool) -> None:
        self.title.setText(title)
        font = self.title.font()
        font.setBold(active)
        self.title.setFont(font)
        self.expand.setAccessibleName(tr("Afficher uniquement {0}").format(title))


class TabWorkspace(QWidget):
    """The navigation bar addresses the original pages, regardless of their current pane."""

    currentChanged = Signal(int)
    visibleChanged = Signal()

    def __init__(self):
        super().__init__()
        self.book = QTabWidget()
        self.book.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stack = QStackedLayout(self)
        self.stack.addWidget(self.book)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.stack.addWidget(self.splitter)
        self.panes = (_Pane(self._expand), _Pane(self._expand))
        for pane in self.panes:
            self.splitter.addWidget(pane)
        self._pages: list[QWidget] = []
        self._slots: dict[QWidget, QVBoxLayout] = {}
        self._active: _Pane | None = None
        self._moving = False
        self.keeping_page = False
        self._single_history: list[Location] = []
        self.preview = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self.preview.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.book.currentChanged.connect(self.currentChanged)

    def addTab(self, page, title):  # noqa: N802 - Qt navigation API
        slot = QWidget()
        layout = QVBoxLayout(slot)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(page)
        self._pages.append(page)
        self._slots[page] = layout
        return self.book.addTab(slot, title)

    def tabBar(self):  # noqa: N802
        return self.book.tabBar()

    def tabText(self, index):  # noqa: N802
        return self.book.tabText(index)

    def tabToolTip(self, index):  # noqa: N802
        return self.book.tabToolTip(index)

    def setTabToolTip(self, index, tip):  # noqa: N802
        self.book.setTabToolTip(index, tip)

    def count(self):
        return len(self._pages)

    def widget(self, index):
        return self._pages[index] if 0 <= index < len(self._pages) else None

    def indexOf(self, page):  # noqa: N802
        return self._pages.index(page) if page in self._slots else -1

    def currentIndex(self):  # noqa: N802
        return self.indexOf(self.currentWidget()) if self._active else self.book.currentIndex()

    def currentWidget(self):  # noqa: N802
        return self._active.scroll.widget() if self._active else self.widget(self.book.currentIndex())

    def visible_pages(self):
        if self._active:
            return tuple(pane.scroll.widget() for pane in self.panes)
        return (self.currentWidget(),)

    @property
    def split_active(self):
        return self._active is not None

    @property
    def history(self):
        return self._active.history if self._active else self._single_history

    def setCurrentIndex(self, index):  # noqa: N802
        self.setCurrentWidget(self.widget(index))

    def setCurrentWidget(self, page):  # noqa: N802
        if page not in self._slots or page is self.currentWidget():
            return
        if not self._active:
            self.book.setCurrentIndex(self.indexOf(page))
            return
        for pane in self.panes:
            if pane.scroll.widget() is page:
                self._activate(pane)
                return
        self._moving = True
        try:
            self._mount(self._active, page)
        finally:
            self._moving = False
        self._changed()

    def _mount(self, pane, page):
        previous = pane.scroll.takeWidget()
        if previous is not None:
            self._slots[previous].addWidget(previous)
            previous.show()
        if page is not None:
            pane.scroll.setWidget(page)
            page.show()

    def captions(self):
        if self._active:
            for pane in self.panes:
                page = pane.scroll.widget()
                target = getattr(page, "followed", None)
                title = str(target[1] or target[0]) if target else self.tabText(self.indexOf(page))
                pane.caption(title, pane is self._active)

    def _changed(self):
        self.captions()
        self.currentChanged.emit(self.currentIndex())
        self.visibleChanged.emit()

    def _activate(self, pane):
        if not self._moving and self._active is not pane:
            self._active = pane
            self.captions()
            self.keeping_page = True
            try:
                self.currentChanged.emit(self.currentIndex())
            finally:
                self.keeping_page = False

    def place(self, page: QWidget, side: int) -> None:
        current = self.currentWidget()
        if page not in self._slots or (page is current and not self._active) or current is None:
            return
        target, other = self.panes[side], self.panes[1 - side]
        if self._active and target.scroll.widget() is page:
            self._activate(target)
            return
        swapping = self._active is not None and other.scroll.widget() is page
        self._moving = True
        try:
            if self._active is None:
                other.history = self._single_history
                target.history = []
                self._mount(other, current)
                self._mount(target, page)
                self.stack.setCurrentWidget(self.splitter)
                self.splitter.setSizes([max(1, self.width() // 2)] * 2)
                QApplication.instance().installEventFilter(self)
            elif swapping:
                previous = target.scroll.widget()
                target.history, other.history = other.history, target.history
                self._mount(other, None)
                self._mount(target, page)
                self._mount(other, previous)
            else:
                target.history = []
                self._mount(target, page)
            self._active = target
        finally:
            self._moving = False
        self.keeping_page = swapping
        try:
            self._changed()
        finally:
            self.keeping_page = False

    def _expand(self, pane):
        page = pane.scroll.widget()
        if page is None:
            return
        self._moving = True
        try:
            QApplication.instance().removeEventFilter(self)
            self._single_history = pane.history
            for column in self.panes:
                self._mount(column, None)
            self._active = None
            blocked = self.book.blockSignals(True)
            try:
                self.book.setCurrentIndex(self.indexOf(page))
            finally:
                self.book.blockSignals(blocked)
            self.stack.setCurrentWidget(self.book)
        finally:
            self._moving = False
        self.keeping_page = True
        try:
            self._changed()
        finally:
            self.keeping_page = False
        page.setFocus(Qt.FocusReason.OtherFocusReason)

    def eventFilter(self, watched, event):  # noqa: N802
        if self._active and not self._moving and event.type() in (QEvent.Type.FocusIn, QEvent.Type.MouseButtonPress):
            if isinstance(watched, QWidget):
                other = self.panes[1] if self._active is self.panes[0] else self.panes[0]
                if watched is other or other.isAncestorOf(watched):
                    self._activate(other)
        return False

    def drop_side(self, global_position: QPoint) -> int | None:
        point = self.mapFromGlobal(global_position)
        if self.isVisible() and self.rect().contains(point):
            return int(point.x() >= self.width() // 2)
        return None

    def show_drop(self, side: int | None):
        if side is None:
            self.preview.hide()
            return
        middle = self.width() // 2
        self.preview.setGeometry(
            QRect(middle if side else 0, 0, self.width() - middle if side else middle, self.height())
        )
        self.preview.show()
        self.preview.raise_()
