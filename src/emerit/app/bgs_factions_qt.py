# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Inspect received faction work without acquiring another journal or setting."""

from __future__ import annotations

import copy
import html
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import bgs_factions, bgs_recap, i18n, share
from emerit.app import navigation, theme
from emerit.app.fit import FlowLayout, rich
from emerit.app.strategy_qt import SharePreview, personal_report_context
from emerit.app.tables_qt import DataTable
from emerit.bgs import faction_key
from emerit.i18n import Nn_, tr
from emerit.powerplay import parse_timestamp

if TYPE_CHECKING:
    from emerit.app.bgs_recap_qt import BgsRecapPage


ACTION_WORDS = Nn_("Voir l'action ({0})", "Voir les actions ({0})")
UNATTRIBUTED_WORDS = Nn_("Voir l'action non attribuée ({0})", "Voir les actions non attribuées ({0})")


class BgsFactionWorkView(QWidget):
    """Keep the displayed faction, row selection and report scope separate."""

    def __init__(self, owner: BgsRecapPage) -> None:
        super().__init__(owner)
        self.owner = owner
        self.main = owner.main
        self.snapshot: dict[str, Any] | None = None
        self.activity: dict[str, Any] | None = None
        self.report_configured: bool | None = None
        self.personal_context: dict[str, Any] | None = None
        self.selected_faction: str | None = None
        self.detail_kind: str | None = None
        self._rows: dict[str, dict[str, Any]] = {}
        self._summary_states: dict[str | None, tuple[str | None, int]] = {}
        self._pending_select: tuple[int | None, int, str | None] | None = None
        self._contexts: dict[int, tuple[str, str]] = {}
        self._scope_count = 0
        self._unattributed_count = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        filter_bar = FlowLayout(spacing=8, line_spacing=4)
        filter_bar.addWidget(QLabel(tr("Faction affichée")))
        self.faction_box = QComboBox()
        self.faction_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.faction_box.setMinimumContentsLength(16)
        self.faction_box.setMaximumWidth(460)
        self.faction_box.addItem(tr("Toutes les factions avec des actions relevées"), None)
        self.faction_box.currentIndexChanged.connect(self._filter_changed)
        filter_bar.addWidget(self.faction_box)
        layout.addLayout(filter_bar)
        self.filter_note = self._label(
            tr("Ce filtre change seulement la vue ; le rapport complet reste celui de toutes les factions."), muted=True
        )
        layout.addWidget(self.filter_note)
        self.scope_count = self._label()
        layout.addWidget(self.scope_count)
        summaries = FlowLayout(spacing=12, line_spacing=4)
        self.summary = [self._label() for _ in range(3)]
        for label in self.summary:
            label.setMinimumWidth(180)
            label.setMaximumWidth(320)
            summaries.addWidget(label)
        layout.addLayout(summaries)
        self.limits = self._label(
            tr(
                "Actions relevées ; leur effet sur l'influence n'est pas mesuré. "
                "Les comptes par faction ne s'additionnent pas."
            ),
            muted=True,
        )
        layout.addWidget(self.limits)
        self.coverage = self._label(muted=True)
        layout.addWidget(self.coverage)
        self.deliveries = QTextBrowser()
        self.deliveries.setAccessibleName(tr("Livraisons aux chantiers"))
        self.deliveries.setMaximumHeight(110)
        self.deliveries.hide()
        layout.addWidget(self.deliveries)
        self.status = self._label(muted=True)
        layout.addWidget(self.status)

        actions = FlowLayout(spacing=8, line_spacing=4)
        self.details_button = QPushButton()
        self.details_button.setToolTip(
            tr("Les actions relevées dans la portée du filtre, indépendamment de la ligne sélectionnée")
        )
        self.details_button.clicked.connect(lambda: self.show_details())
        actions.addWidget(self.details_button)
        self.unattributed_button = QPushButton()
        self.unattributed_button.clicked.connect(lambda: self.show_details(unattributed=True))
        actions.addWidget(self.unattributed_button)
        self.back_button = QPushButton(tr("Retour au bilan BGS"))
        self.back_button.clicked.connect(self.show_summary)
        actions.addWidget(self.back_button)
        self.open_system_button = QPushButton(tr("Ouvrir le système"))
        self.open_system_button.clicked.connect(self.open_system)
        actions.addWidget(self.open_system_button)
        self.context_button = QToolButton()
        self.context_button.setText(tr("Contexte de la faction suivie (1)"))
        self.context_button.setCheckable(True)
        self.context_button.toggled.connect(self._show_context)
        actions.addWidget(self.context_button)
        self.share_faction_button = QPushButton(tr("Partager le rapport de cette faction…"))
        self.share_faction_button.clicked.connect(self.share_faction)
        actions.addWidget(self.share_faction_button)
        layout.addLayout(actions)
        self.context = self._label(muted=True)
        layout.addWidget(self.context)

        self.table = DataTable(self.main, facet="powerplay", open_on_single_click=False)
        self.table.setToolTip(
            tr("Clic : sélectionner. Ouvrir le système ou Entrée : sa fiche. Ctrl+C : copier son nom.")
        )
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.report = QTextBrowser()
        self.report.setOpenLinks(False)
        self.report.setOpenExternalLinks(False)
        self.report.hide()
        self.report_scope = self._label(muted=True)
        self.report_scope.hide()
        report_container = QWidget()
        report_layout = QVBoxLayout(report_container)
        report_layout.setContentsMargins(0, 0, 0, 0)
        report_layout.addWidget(self.report_scope)
        report_layout.addWidget(self.report, 1)
        self.report_container = report_container
        report_container.hide()
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(self.table)
        self.splitter.addWidget(report_container)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.detail_table = DataTable(self.main, facet="measures", row_actions=False)
        for table in (self.table, self.detail_table):
            table.setWordWrap(True)
            table.setTextElideMode(Qt.TextElideMode.ElideNone)
            table.horizontalHeader().sectionResized.connect(lambda *_args, t=table: t.resizeRowsToContents())
        self.pages = QStackedWidget()
        self.pages.addWidget(self.splitter)
        self.pages.addWidget(self.detail_table)
        layout.addWidget(self.pages, 1)
        self._sync_buttons()

    @staticmethod
    def _label(text: str = "", *, muted: bool = False) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        if muted:
            label.setStyleSheet(theme.muted_style())
        return label

    def _number(self, count: int) -> str:
        return bgs_recap._number(count, i18n.interface())

    def _current(self) -> bool:
        if self.snapshot is None:
            return False
        page = self.owner.owner
        if (
            self.snapshot["identity"]["generation"] != page.engine.recap_generation()
            or self.snapshot["facts"]["period"] != page.period()
        ):
            page.invalidate_missions()
            return False
        return True

    def begin_refresh(self) -> None:
        self._remember_summary()
        self.snapshot = None
        self.activity = None
        self.report_configured = None
        self.personal_context = None
        self._rows = {}
        self._contexts = {}
        self._scope_count = self._unattributed_count = 0
        self._clear_context()
        self.report.clear()
        self.report_scope.clear()
        self.scope_count.clear()
        self.coverage.clear()
        self.deliveries.clear()
        self.deliveries.hide()
        self.status.clear()
        for label in self.summary:
            label.clear()
        for table in (self.table, self.detail_table):
            blocked = table.blockSignals(True)
            table.setRowCount(0)
            table.blockSignals(blocked)
            table.setEnabled(False)
        self._sync_buttons()

    def receive(
        self,
        snapshot: dict[str, Any],
        activity: dict[str, Any],
        configured: bool,
        *,
        personal_context: dict[str, Any] | None = None,
    ) -> None:
        bgs_factions.validate(snapshot)
        if personal_context is not None:
            personal_report_context(
                personal_context, part="bgs", identity=snapshot["identity"], computed_at=snapshot["computed_at"]
            )
            if (
                personal_context["configured"] is not configured
                or personal_context["report_lang"].code != snapshot["report_lang"].code
            ):
                raise ValueError("Incompatible BGS personal destination")
        self.personal_context = personal_context
        if type(configured) is not bool:
            raise ValueError("Missing received personal-report configuration")
        self._remember_summary()
        self.snapshot, self.activity, self.report_configured = snapshot, activity, configured
        if not self._current():
            return
        self._clear_context()
        options = bgs_factions.faction_options(snapshot, lang=i18n.interface())
        keys = {item["key"] for item in options}
        missing = self.selected_faction is not None and self.selected_faction not in keys
        if missing:
            self.selected_faction = None
            self.detail_kind = None
        blocked = self.faction_box.blockSignals(True)
        self.faction_box.clear()
        self.faction_box.addItem(tr("Toutes les factions avec des actions relevées"), None)
        for item in options:
            self.faction_box.addItem(item["name"], item["key"])
            self.faction_box.setItemData(self.faction_box.count() - 1, item["name"], Qt.ItemDataRole.ToolTipRole)
        self.faction_box.setCurrentIndex(max(0, self.faction_box.findData(self.selected_faction)))
        self.faction_box.blockSignals(blocked)
        self._contexts = {
            row["address"]: (row["name"], row["cells"][4][0])
            for row in bgs_recap.rows(activity, lang=i18n.interface())
            if type(row.get("address")) is int
        }
        self._fill_summary()
        if missing:
            self.status.setText(
                tr("La faction sélectionnée n'apparaît plus dans ce calcul. Toutes les factions sont affichées.")
            )
        if self.detail_kind is not None:
            self.show_details(unattributed=self.detail_kind == "unattributed")

    def _scope_name(self) -> str:
        if self.snapshot is not None and self.selected_faction is not None:
            return next(
                item["name"] for item in self.snapshot["facts"]["factions"] if item["key"] == self.selected_faction
            )
        return tr("Toutes les factions")

    def _remember_summary(self) -> None:
        if self.snapshot is not None and self.pages.currentWidget() is self.splitter:
            self._summary_states[self.selected_faction] = (
                self.table.row_key(self.table.currentRow()),
                self.table.verticalScrollBar().value(),
            )

    def _filter_changed(self) -> None:
        if not self._current():
            return
        self._remember_summary()
        self.selected_faction = self.faction_box.currentData()
        self.detail_kind = None
        self.status.clear()
        self._clear_context()
        self._fill_summary()

    def _fill_summary(self) -> None:
        if not self._current():
            return
        ui, snapshot = i18n.interface(), self.snapshot
        rows = bgs_factions.rows(snapshot, lang=ui, faction_key=self.selected_faction)
        self._rows = {row["key"]: row for row in rows}
        self._scope_count = bgs_factions.action_count(snapshot, faction_key=self.selected_faction)
        self._unattributed_count = bgs_factions.action_count(snapshot, unattributed=True)
        self.scope_count.setText(
            tr("{0} · actions relevées : {1}").format(self._scope_name(), self._number(self._scope_count))
        )
        self.filter_note.setText(
            tr(
                "Ce filtre ne change pas le rapport complet. Pour partager cette faction seulement, "
                "utilise « Partager le rapport de cette faction… »."
            )
            if self.selected_faction is not None
            else tr("Ce filtre change seulement la vue ; le rapport complet reste celui de toutes les factions.")
        )
        for label, text in zip(
            self.summary, bgs_factions.summary_lines(snapshot, lang=ui, faction_key=self.selected_faction), strict=True
        ):
            label.setText(text)
            label.setVisible(bool(text))
        deliveries = (
            bgs_factions.delivery_lines(snapshot["facts"].get("deliveries", []), ui)
            if self.selected_faction is None
            else []
        )
        self.deliveries.setPlainText(
            "\n".join([ui.tr(bgs_factions.DELIVERY_LABEL), *(f"{place} · {cargo}" for place, cargo in deliveries)])
            if deliveries
            else ""
        )
        self.deliveries.setVisible(bool(deliveries))
        overview = bgs_factions.overview(snapshot, lang=ui)
        self.coverage.setText("\n".join(overview[2:]))
        self.coverage.setVisible(bool(self.coverage.text()))
        blocked = self.table.blockSignals(True)
        self.table.fill(
            [ui.tr(word) for word in bgs_factions.COLUMNS],
            rows,
            column_help={index: ui.tr(word) for index, word in enumerate(bgs_factions.COLUMN_HELP)},
        )
        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)
        key, scroll = self._summary_states.get(self.selected_faction, (None, 0))
        if key in self._rows:
            self.table.select_address(self._rows[key]["address"], scroll, key)
        else:
            self.table.verticalScrollBar().setValue(scroll)
        self.table.resizeRowsToContents()
        self.table.blockSignals(blocked)
        self.table.setEnabled(True)
        self.pages.setCurrentWidget(self.splitter)
        self._restore_selection()
        self._sync_buttons()
        self.set_report_visible(self.owner.report_button.isChecked())

    def _sync_buttons(self) -> None:
        ready = self.snapshot is not None
        summary = self.detail_kind is None
        selected = self._rows.get(self.table.row_key(self.table.currentRow()) or "") if summary else None
        ui = i18n.interface()
        self.faction_box.setEnabled(ready)
        self.details_button.setVisible(summary)
        self.details_button.setEnabled(ready and self._scope_count > 0)
        self.details_button.setText(ui.ntr(*ACTION_WORDS, self._scope_count).format(self._number(self._scope_count)))
        self.unattributed_button.setVisible(summary and self._unattributed_count > 0)
        self.unattributed_button.setEnabled(ready)
        self.unattributed_button.setText(
            ui.ntr(*UNATTRIBUTED_WORDS, self._unattributed_count).format(self._number(self._unattributed_count))
        )
        self.back_button.setVisible(not summary)
        self.back_button.setEnabled(ready)
        self.open_system_button.setVisible(summary and selected is not None)
        self.open_system_button.setEnabled(ready and selected is not None and selected["address"] is not None)
        followed = faction_key((self.activity or {}).get("faction"))
        context = selected is not None and selected["faction_key"] == followed and selected["address"] in self._contexts
        self.context_button.setVisible(ready and summary and context)
        self.context_button.setEnabled(ready and context)
        self.share_faction_button.setVisible(summary and self.selected_faction is not None)
        self.share_faction_button.setEnabled(ready and type(self.report_configured) is bool)

    def _selection_changed(self) -> None:
        self._clear_context()
        self._sync_buttons()

    def _clear_context(self) -> None:
        blocked = self.context_button.blockSignals(True)
        self.context_button.setChecked(False)
        self.context_button.blockSignals(blocked)
        self.context.clear()
        self.context.hide()

    def _show_context(self, shown: bool) -> None:
        if not shown or not self._current():
            self.context.clear()
            self.context.hide()
            return
        row = self._rows.get(self.table.row_key(self.table.currentRow()) or "")
        if (
            row is None
            or row["faction_key"] != faction_key((self.activity or {}).get("faction"))
            or row["address"] not in self._contexts
        ):
            self._clear_context()
            return
        name, value = self._contexts[row["address"]]
        self.context.setText(
            tr("{0} · {1}").format(self.activity["faction"], name)
            + "\n"
            + value
            + "\n"
            + tr("Évolution collective observée, sans attribution à tes actions.")
        )
        self.context.show()

    def show_details(self, *, unattributed: bool = False) -> None:
        if not self._current():
            return
        self._remember_summary()
        self._clear_context()
        rows = bgs_factions.detail_rows(
            self.snapshot,
            lang=i18n.interface(),
            faction_key=None if unattributed else self.selected_faction,
            unattributed=unattributed,
        )
        self.detail_kind = "unattributed" if unattributed else "scope"
        self.scope_count.setText(
            tr("Actions avec une faction inconnue : {0}").format(self._number(len(rows)))
            if unattributed
            else tr("Actions relevées · {0} : {1}").format(self._scope_name(), self._number(len(rows)))
        )
        self.detail_table.fill(
            [i18n.interface().tr(word) for word in bgs_factions.DETAIL_COLUMNS],
            rows,
            column_help={
                index: i18n.interface().tr(word) for index, word in enumerate(bgs_factions.DETAIL_COLUMN_HELP)
            },
        )
        self.detail_table.resizeRowsToContents()
        self.detail_table.setEnabled(True)
        self.pages.setCurrentWidget(self.detail_table)
        self._sync_buttons()

    def show_summary(self) -> None:
        if not self._current():
            return
        self.detail_kind = None
        self._fill_summary()

    def open_system(self) -> None:
        if self._current() and self.detail_kind is None:
            self.table.open_row(self.table.currentRow())

    def set_report_visible(self, shown: bool) -> None:
        self.report_container.setVisible(shown and self.detail_kind is None)
        self.report.setVisible(shown)
        self.report_scope.setVisible(shown)
        if not shown or self.detail_kind is not None or not self._current():
            return
        language = self.snapshot["report_lang"]
        payload = bgs_factions.report(
            self.snapshot,
            lang=language,
            faction_key=self.selected_faction,
            kind="activity_bgs" if self.personal_context is not None else "activity",
        )
        self.report_scope.setText(tr("Rapport BGS affiché : {0}").format(self._scope_name()))
        self.report.setHtml(
            rich(share.preview_html(payload, lang=language, now=parse_timestamp(self.snapshot["computed_at"])))
        )

    def share_faction(self) -> None:
        if not self._current() or self.selected_faction is None or type(self.report_configured) is not bool:
            return
        snapshot = copy.deepcopy(self.snapshot)
        language, moment = snapshot["report_lang"], parse_timestamp(snapshot["computed_at"])
        payload = bgs_factions.report(
            snapshot,
            lang=language,
            faction_key=self.selected_faction,
            kind="activity_bgs" if self.personal_context is not None else "activity",
        )
        scope = tr(
            "Faction consultée : {0}. Rapport figé au calcul du {1} ; "
            "les changements dans l'écran ne modifient pas cet aperçu."
        ).format(self._scope_name(), i18n.interface().day_month(moment.astimezone()) + f" {moment.astimezone():%H:%M}")
        page = self.owner.owner
        dialog = SharePreview(
            page,
            "activity_bgs" if self.personal_context is not None else "activity",
            copy.deepcopy(payload),
            self.report_configured,
            scope=html.escape(scope),
            lang=language,
            now=moment,
            personal_context=self.personal_context,
        )
        page.share_dialog = dialog
        dialog.open()

    def location(self) -> navigation.Location:
        self._remember_summary()
        found = self.table.row_system(self.table.currentRow())
        return navigation.Location(
            "squad",
            "bgs",
            address=found[0] if found else None,
            name=found[1] if found else None,
            scroll=self.table.verticalScrollBar().value(),
            row=self.table.row_key(self.table.currentRow()),
        )

    def restore(self, location: navigation.Location) -> None:
        self._pending_select = (location.address, location.scroll, location.row)
        self._restore_selection()

    def _restore_selection(self) -> None:
        if self._pending_select is None or self.snapshot is None:
            return
        address, scroll, key = self._pending_select
        if key is not None and key not in self._rows:
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
            self._pending_select = None
            return
        if self.table.select_address(address, scroll, key):
            self._pending_select = None
