# SPDX-License-Identifier: GPL-3.0-or-later
"""Native local mining search panel; computation remains outside Qt."""

from __future__ import annotations

from threading import Event
from typing import Any

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from emerit import i18n, sheet, terms
from emerit.app import destinations_qt, system_menu, theme
from emerit.app import mineral_search_view as view
from emerit.app.fit import FlowLayout, pair, rich
from emerit.app.tables_qt import DataTable
from emerit.i18n import N_
from emerit.mineral_search import Request, Result, SearchFailure


class SearchPanel(QWidget):
    """An explicit local query, with immutable admission and retained old results."""

    def __init__(self, main: Any, return_to_ranking: Any) -> None:
        super().__init__()
        self.main = main
        self.return_to_ranking = return_to_ranking
        self.result: Result | None = None
        self._serial = 0
        self._cancel: Event | None = None
        self._running = False
        self._selected: int | None = None
        self._detail_offset = 0
        self._ready = False
        self._failure: str | None = None
        self._stale = False
        self.setMinimumWidth(0)
        box = QVBoxLayout(self)
        head = QWidget()
        row = FlowLayout(head)
        self.title = QLabel()
        theme.set_font(self.title, "subtitle")
        self.back = QPushButton()
        self.back.clicked.connect(lambda _checked=False: return_to_ranking())
        self.settings = QPushButton()
        self.settings.clicked.connect(self._edit_mining)
        self.data_settings = QPushButton()
        self.data_settings.clicked.connect(main.show_data_settings)
        for widget in (self.title, self.back, self.settings, self.data_settings):
            row.addWidget(widget)
        box.addWidget(head)
        self.intro = QLabel()
        self.intro.setWordWrap(True)
        box.addWidget(self.intro)
        form = QWidget()
        row = FlowLayout(form)
        self.center = QLineEdit()
        self.center.setMinimumWidth(160)
        self.center.setMaximumWidth(320)
        self.center.returnPressed.connect(self.start)
        self.radius = destinations_qt.DecimalBox()
        self.radius.setRange(1, 100_000)
        self.radius.setDecimals(0)
        self.radius.setValue(50)
        self.mineral = QComboBox()
        self.mineral.setMinimumWidth(130)
        self.mineral.setMaximumWidth(260)
        self.method = QComboBox()
        self.method.setMaximumWidth(260)
        self.search = QPushButton()
        self.search.clicked.connect(self.start)
        self.labels = []
        for text, widget in (
            (view.CENTER, self.center),
            (view.RADIUS, self.radius),
            (view.MINERAL, self.mineral),
            (view.METHOD, self.method),
        ):
            label = QLabel(i18n.tr(text))
            label.setBuddy(widget)
            self.labels.append((label, text, widget))
            row.addWidget(pair(label, widget))
        row.addWidget(self.search)
        box.addWidget(form)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.status)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.summary)
        self.context = QLabel()
        self.context.setWordWrap(True)
        self.context.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.context)
        self.groups = QTabWidget()
        self.tables = []
        for _ in range(3):
            table = DataTable(main, facet="mining", row_actions=False)
            table.setTabKeyNavigation(False)
            table.itemSelectionChanged.connect(self._selection_changed)
            table.cellDoubleClicked.connect(lambda _row, _column: self.open_current())
            system_menu.install_list_keys(table, open_current=self.open_current, copy_current=self.copy_current)
            self.tables.append(table)
            self.groups.addTab(table, "")
        self.groups.currentChanged.connect(self._selection_changed)
        details = QWidget()
        detail_box = QVBoxLayout(details)
        detail_box.setContentsMargins(0, 0, 0, 0)
        actions = QWidget()
        actions_row = FlowLayout(actions)
        self.open_button = QPushButton()
        self.copy_button = QPushButton()
        self.previous_sites = QPushButton()
        self.next_sites = QPushButton()
        self.open_button.clicked.connect(self.open_current)
        self.copy_button.clicked.connect(self.copy_current)
        self.previous_sites.clicked.connect(lambda: self._detail_page(-20))
        self.next_sites.clicked.connect(lambda: self._detail_page(20))
        actions_row.addWidget(self.open_button)
        actions_row.addWidget(self.copy_button)
        actions_row.addWidget(self.previous_sites)
        actions_row.addWidget(self.next_sites)
        detail_box.addWidget(actions)
        self.detail = QTextBrowser()
        self.detail.setOpenLinks(False)
        self.detail.setOpenExternalLinks(False)
        detail_box.addWidget(self.detail, 1)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.groups)
        split.addWidget(details)
        split.setChildrenCollapsible(False)
        split.setSizes([450, 260])
        box.addWidget(split, 1)
        self.escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self.escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape.activated.connect(lambda: return_to_ranking())
        self.center.textChanged.connect(self.mark_stale)
        self.radius.valueChanged.connect(self.mark_stale)
        self.mineral.currentIndexChanged.connect(self.mark_stale)
        self.method.currentIndexChanged.connect(self.mark_stale)
        self._ready = True
        self.retranslate()

    def retranslate(self) -> None:
        """Keep immutable keys and result evidence when the display language changes."""
        lang = i18n.interface()
        self.title.setText(lang.tr(view.TITLE))
        self.back.setText(lang.tr(view.BACK))
        self.settings.setText(lang.tr(view.SETTINGS))
        self.data_settings.setText(lang.tr(view.DATA_SETTINGS))
        self.intro.setText(lang.tr(view.INTRO))
        self.search.setText(lang.tr(view.SEARCH))
        self.open_button.setText(lang.tr(view.OPEN))
        self.copy_button.setText(lang.tr(view.COPY))
        self.previous_sites.setText(lang.tr(N_("Sites précédents")))
        self.next_sites.setText(lang.tr(N_("Sites suivants")))
        for label, text, widget in self.labels:
            label.setText(lang.tr(text))
            widget.setAccessibleName(lang.tr(text))
        for widget, values in (
            (self.mineral, view.minerals(self.main.rules, terms.current())),
            (self.method, view.method_choices(lang)),
        ):
            chosen = widget.currentData()
            widget.blockSignals(True)
            widget.clear()
            for key, label in values:
                widget.addItem(label, key)
            index = widget.findData(chosen)
            widget.setCurrentIndex(max(index, 0))
            widget.blockSignals(False)
        self._render()

    def mark_stale(self, *_args: Any) -> None:
        if not self._ready:
            return
        self._serial += 1
        if self._cancel is not None:
            self._cancel.set()
        self._running = False
        self._failure = None
        self._stale = self.result is not None
        self._render_status()

    def activate(self) -> None:
        if not self.center.text().strip():
            self.center.setText(self.main.engine.reference_system or "")
        self.retranslate()
        self.center.setFocus(Qt.FocusReason.OtherFocusReason)
        self.center.selectAll()

    def start(self, *_args: Any) -> None:
        """Snapshot settings before dispatch, never change the departure or ranking."""
        self.mark_stale()
        serial = self._serial
        request = Request(
            self.center.text().strip(),
            self.radius.value(),
            str(self.mineral.currentData() or ""),
            str(self.method.currentData() or "configured"),
        )
        try:
            context = self.main.engine.mineral_search_context()
        except SearchFailure as exc:
            self._failure = str(exc)
            self._running = False
            self._render_status()
            return
        setting_key = context.key
        cancel = Event()
        self._cancel = cancel
        self._running = True
        self._render_status()

        def compute() -> tuple[int, str, Result | str]:
            try:
                result: Result | str = self.main.engine.search_mineral(request, context, cancel=cancel)
            except SearchFailure as exc:
                result = str(exc)
            except Exception:  # noqa: BLE001 - return a bounded, context-tagged refusal without private diagnostics
                result = "unavailable"
            return serial, setting_key, result

        self.main._request_view("mineral_search", compute, self._receive)

    def _receive(self, receipt: Any) -> None:
        if not isinstance(receipt, tuple) or len(receipt) != 3:
            if self._running:
                self._failure = "unavailable"
                self._running = False
                self._render_status()
            return
        serial, setting_key, result = receipt
        if serial != self._serial:
            return
        try:
            current_key = self.main.engine.mineral_search_context().key
        except SearchFailure:
            self.mark_stale()
            return
        if setting_key != current_key:
            self.mark_stale()
            return
        if isinstance(result, Result) and hasattr(self.main.engine, "mineral_result_current"):
            if not self.main.engine.mineral_result_current(result):
                self.mark_stale()
                return
        self._running = False
        if isinstance(result, Result):
            self.result = result
            self._failure = None
            self._stale = False
        else:
            self._failure = str(result)
            self._stale = self.result is not None
        self._render()
        if isinstance(result, Result):
            group = 0 if result.comparable else 1 if result.leads else 2
            self.groups.setCurrentIndex(group)
            if self.tables[group].rowCount():
                self.tables[group].setCurrentCell(0, 0)

    def _render_status(self) -> None:
        lang = i18n.interface()
        if self._running:
            text = lang.tr(view.RUNNING)
        elif self._failure:
            text = view.error(self._failure, lang)
            if self.result is not None:
                text += "\n" + lang.tr(view.FAILED_OLD)
        elif self._stale:
            text = lang.tr(view.STALE)
        elif self.result is None:
            text = lang.tr(view.INITIAL)
        elif not (self.result.comparable or self.result.leads):
            text = lang.tr(view.EMPTY)
        else:
            text = ""
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {theme.color('warn' if self._stale or self._failure else 'text')}")

    def _render(self) -> None:
        lang = i18n.interface()
        self._render_status()
        result = self.result
        groups = (result.comparable, result.leads, result.rejected) if result else ((), (), ())
        for index, (table, options, title) in enumerate(
            zip(self.tables, groups, (view.COMPARABLE, view.LEADS, view.REJECTED), strict=True)
        ):
            rows = view.table_rows(options, lang)
            table.fill(tuple(lang.tr(column) for column in view.COLUMNS), rows, numeric=frozenset({1, 3}))
            self.groups.setTabText(index, lang.tr(title).format(lang.num(len(rows))))
            self.groups.setTabToolTip(index, view.coverage(len(rows), len(options), lang))
        self.summary.setText(view.summary(result, lang, terms.current()) if result else "")
        self.context.setText(view.context_label(result, lang) if result else "")
        self._selection_changed()

    def _selection_changed(self) -> None:
        table = self.tables[max(self.groups.currentIndex(), 0)]
        item = table.item(table.currentRow(), 0)
        selected = int(item.data(Qt.ItemDataRole.UserRole)) if item and item.data(Qt.ItemDataRole.UserRole) else None
        if selected != self._selected:
            self._detail_offset = 0
        self._selected = selected
        self.open_button.setEnabled(self._selected is not None)
        self.copy_button.setEnabled(self._selected is not None)
        count = (
            sum(
                option.site.address == self._selected
                for group in (self.result.comparable, self.result.leads, self.result.rejected)
                for option in group
            )
            if self.result
            else 0
        )
        self.previous_sites.setEnabled(self._detail_offset > 0)
        self.next_sites.setEnabled(self._detail_offset + 20 < count)
        if self.result is not None and self._selected is not None:
            document = view.detail(
                self.result, self._selected, i18n.interface(), terms.current(), offset=self._detail_offset
            )
            self.detail.setHtml(rich(sheet.render_html_doc(document, colors=theme.html_colors())))
        else:
            self.detail.setPlainText(i18n.tr(view.NO_SELECTION))

    def _detail_page(self, delta: int) -> None:
        self._detail_offset = max(0, self._detail_offset + delta)
        self._selection_changed()

    def _selected_name(self) -> str | None:
        if self.result is not None:
            return next(
                (
                    option.site.system
                    for group in (self.result.comparable, self.result.leads, self.result.rejected)
                    for option in group
                    if option.site.address == self._selected
                ),
                None,
            )
        return None

    def open_current(self, *_args: Any) -> None:
        name = self._selected_name()
        if self._selected is not None and name:
            self.main.open_system(self._selected, name, facet="mining", allow_enrichment=False)

    def copy_current(self, *_args: Any) -> None:
        self.main._copy_name(self._selected_name())

    def _edit_mining(self, *_args: Any) -> None:
        self.return_to_ranking()
        self.main.open_profile_editor()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if self._ready and self._running:
            self.mark_stale()
        super().hideEvent(event)

    def changeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if self._ready and event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.ApplicationPaletteChange,
            QEvent.Type.FontChange,
        ):
            self._render_status()
            self._selection_changed()
