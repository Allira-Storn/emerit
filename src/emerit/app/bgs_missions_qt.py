# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Inspect received mission effects without changing the followed faction."""

from __future__ import annotations

import copy
import html
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from emerit import bgs_missions, i18n
from emerit.app import theme
from emerit.app.fit import FlowLayout
from emerit.app.strategy_qt import SharePreview, personal_report_context, webhook_configured
from emerit.app.tables_qt import DataTable
from emerit.i18n import tr
from emerit.powerplay import parse_timestamp

if TYPE_CHECKING:
    from emerit.app.bgs_recap_qt import BgsRecapPage


class MissionDiscovery(QWidget):
    """Share the pure overview and one local navigation action between both tabs."""

    def __init__(self, open_missions: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.text = QLabel()
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.text.setWordWrap(True)
        layout.addWidget(self.text)
        self.button = QPushButton(tr("Voir les missions par faction"))
        self.button.clicked.connect(open_missions)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft)
        self.hide()

    def receive(self, snapshot: dict[str, Any] | None) -> None:
        if snapshot is None:
            self.clear()
            return
        lines = bgs_missions.overview(snapshot, lang=i18n.interface())
        self.text.setText("\n".join(lines))
        self.setVisible(snapshot["facts"]["coverage"]["completed_events"] > 0)

    def clear(self) -> None:
        self.text.clear()
        self.hide()


class BgsMissionsView(QWidget):
    """Keep faction selection, details and previews within the received snapshot."""

    def __init__(self, owner: BgsRecapPage) -> None:
        super().__init__(owner)
        self.owner = owner
        self.main = owner.main
        self.snapshot: dict[str, Any] | None = None
        self.personal_context: dict[str, Any] | None = None
        self.selected_key: str | None = None
        self.detail_kind: str | None = None
        self._summary_scroll = 0
        self._detail_scroll = 0
        self._unattributed_count = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.overview = QLabel()
        self.overview.setTextFormat(Qt.TextFormat.PlainText)
        self.overview.setWordWrap(True)
        layout.addWidget(self.overview)
        self.note = QLabel(
            tr(
                "Les factions nommées dans les effets peuvent différer du donneur. "
                "Une remise peut toucher plusieurs factions : leurs comptes ne s'additionnent pas. "
                "Les crans relevés ne mesurent pas un effet sur l'influence."
            )
        )
        self.note.setWordWrap(True)
        self.note.setStyleSheet(theme.muted_style())
        layout.addWidget(self.note)
        bar = FlowLayout(spacing=8, line_spacing=4)
        self.back_button = QPushButton(tr("Retour aux factions"))
        self.back_button.clicked.connect(self.show_factions)
        bar.addWidget(self.back_button)
        self.details_button = QPushButton(tr("Voir les remises"))
        self.details_button.clicked.connect(self.show_details)
        bar.addWidget(self.details_button)
        self.unattributed_button = QPushButton(tr("Voir les remises aux effets non attribués"))
        self.unattributed_button.clicked.connect(self.show_unattributed)
        bar.addWidget(self.unattributed_button)
        self.share_button = QPushButton(tr("Partager ces missions…"))
        self.share_button.clicked.connect(self.share)
        bar.addWidget(self.share_button)
        layout.addLayout(bar)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.pages = QStackedWidget()
        self.faction_table = self._table()
        self.detail_table = self._table()
        self.pages.addWidget(self.faction_table)
        self.pages.addWidget(self.detail_table)
        layout.addWidget(self.pages, 1)
        self.faction_table.itemSelectionChanged.connect(self._selection_changed)
        self.open_keys = []
        for sequence in (QKeySequence(Qt.Key.Key_Return), QKeySequence(Qt.Key.Key_Enter)):
            shortcut = QShortcut(sequence, self.faction_table)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self.show_details)
            self.open_keys.append(shortcut)
        self._sync_buttons()

    def _table(self) -> DataTable:
        table = DataTable(self.main, facet="measures", row_actions=False)
        table.setWordWrap(True)
        table.setTextElideMode(Qt.TextElideMode.ElideNone)
        table.horizontalHeader().sectionResized.connect(lambda *_args: table.resizeRowsToContents())
        return table

    def remember_scroll(self) -> None:
        if self.snapshot is None:
            return
        self._summary_scroll = self.faction_table.verticalScrollBar().value()
        if self.detail_kind is not None:
            self._detail_scroll = self.detail_table.verticalScrollBar().value()

    def begin_refresh(self) -> None:
        self.remember_scroll()
        self.snapshot = None
        self.personal_context = None
        self._unattributed_count = 0
        self.overview.clear()
        self.status.setText(tr("Calcul des missions par faction en cours…"))
        for table in (self.faction_table, self.detail_table):
            blocked = table.blockSignals(True)
            table.setRowCount(0)
            table.blockSignals(blocked)
            table.setEnabled(False)
        self._sync_buttons()

    def receive(
        self,
        snapshot: dict[str, Any] | None,
        *,
        personal_context: dict[str, Any] | None = None,
    ) -> None:
        if personal_context is not None:
            if snapshot is None:
                raise ValueError("Missing BGS mission snapshot")
            personal_report_context(
                personal_context, part="bgs", identity=snapshot["identity"], computed_at=snapshot["computed_at"]
            )
            if personal_context["report_lang"].code != snapshot["report_lang"].code:
                raise ValueError("Incompatible BGS mission language")
        self.personal_context = personal_context
        self.snapshot = snapshot
        if snapshot is None:
            self.status.setText(tr("Les missions par faction seront disponibles après réception du calcul."))
            self._sync_buttons()
            return
        ui = i18n.interface()
        lines = bgs_missions.overview(snapshot, lang=ui)
        rows = bgs_missions.factions(snapshot, lang=ui)
        self._unattributed_count = bgs_missions.unattributed_count(snapshot)
        keys = {row["key"] for row in rows}
        missing = self.selected_key is not None and self.selected_key not in keys
        if missing:
            self.selected_key = None
            self.detail_kind = None
        self.overview.setText("\n".join(lines))
        table = self.faction_table
        blocked = table.blockSignals(True)
        table.fill(
            [ui.tr(word) for word in bgs_missions.FACTION_COLUMNS],
            rows,
            numeric={1},
            column_help={index: ui.tr(word) for index, word in enumerate(bgs_missions.FACTION_COLUMN_HELP)},
        )
        table.clearSelection()
        table.setCurrentCell(-1, -1)
        for row in range(table.rowCount()):
            if table.row_key(row) == self.selected_key:
                table.selectRow(row)
                break
        table.verticalScrollBar().setValue(self._summary_scroll)
        table.resizeRowsToContents()
        table.blockSignals(blocked)
        table.setEnabled(True)
        self.detail_table.setEnabled(True)
        if self.detail_kind == "faction" and self.selected_key:
            self.show_details()
        elif self.detail_kind == "unattributed" and self._unattributed_count:
            self.show_unattributed()
        else:
            self.show_factions()
        if missing:
            self.status.setText(
                tr("La faction sélectionnée n'apparaît plus dans ce calcul. Choisis-en une dans la liste.")
                if keys
                else tr("La faction sélectionnée n'apparaît plus dans ce calcul.")
            )

    def _selection_changed(self) -> None:
        key = self.faction_table.row_key(self.faction_table.currentRow())
        if key != self.selected_key:
            self._detail_scroll = 0
        self.selected_key = key
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        ready = self.snapshot is not None
        selected = ready and self.selected_key is not None
        count = self._unattributed_count if ready else 0
        self.back_button.setVisible(self.detail_kind is not None)
        self.back_button.setEnabled(ready)
        self.details_button.setVisible(self.detail_kind is None)
        self.details_button.setEnabled(selected)
        self.unattributed_button.setVisible(self.detail_kind is None and bool(count))
        self.unattributed_button.setEnabled(ready)
        self.unattributed_button.setText(
            tr("Voir les remises aux effets non attribués ({0})").format(
                bgs_missions.integer_text(count, lang=i18n.interface())
            )
        )
        self.share_button.setEnabled(selected and self.detail_kind != "unattributed")
        if selected:
            faction = next(item for item in self.snapshot["facts"]["factions"] if item["key"] == self.selected_key)
            self.details_button.setText(
                tr("Voir les remises ({0})").format(
                    bgs_missions.integer_text(faction["completed_count"], lang=i18n.interface())
                )
            )
        else:
            self.details_button.setText(tr("Voir les remises"))

    def show_factions(self) -> None:
        if self.detail_kind is not None:
            self._detail_scroll = self.detail_table.verticalScrollBar().value()
        self.detail_kind = None
        self.pages.setCurrentWidget(self.faction_table)
        if self.snapshot is not None:
            self.status.setText(
                tr("Aucune remise de mission relevée sur cette période dans les journaux disponibles.")
                if not self.snapshot["facts"]["coverage"]["completed_events"]
                else tr("Sélectionne une faction pour consulter ses remises.")
                if self.snapshot["facts"]["factions"]
                else tr("Aucune faction nommée dans les effets des missions disponibles.")
            )
        self._sync_buttons()
        self._restore_scroll_later(self.faction_table, self._summary_scroll)

    def _restore_scroll_later(self, table: DataTable, position: int) -> None:
        """Restore after Qt receives the row geometry, only for this received view."""
        received, key, kind = self.snapshot, self.selected_key, self.detail_kind

        def restore() -> None:
            if self.snapshot is received and self.selected_key == key and self.detail_kind == kind:
                table.verticalScrollBar().setValue(position)

        QTimer.singleShot(0, self, restore)

    def _show_rows(self, rows: list[dict[str, Any]], heading: str) -> None:
        ui = i18n.interface()
        self.detail_table.fill(
            [ui.tr(word) for word in bgs_missions.MISSION_COLUMNS],
            rows,
            column_help={index: ui.tr(word) for index, word in enumerate(bgs_missions.MISSION_COLUMN_HELP)},
        )
        self.detail_table.resizeRowsToContents()
        self.detail_table.verticalScrollBar().setValue(self._detail_scroll)
        self.pages.setCurrentWidget(self.detail_table)
        self.status.setText(heading)
        self._sync_buttons()
        self._restore_scroll_later(self.detail_table, self._detail_scroll)

    def show_details(self) -> None:
        if self.snapshot is None or self.selected_key is None:
            return
        rows = bgs_missions.rows(self.snapshot, self.selected_key, lang=i18n.interface())
        faction = next(item for item in self.snapshot["facts"]["factions"] if item["key"] == self.selected_key)
        self._remember_summary()
        self.detail_kind = "faction"
        self._show_rows(rows, str(faction["name"]))

    def show_unattributed(self) -> None:
        if self.snapshot is None:
            return
        self._remember_summary()
        self.detail_kind = "unattributed"
        self._show_rows(
            bgs_missions.unattributed_rows(self.snapshot, lang=i18n.interface()),
            tr("Remises aux effets non attribués ou inconnus"),
        )

    def _remember_summary(self) -> None:
        """Capture the user's visible list, never a hidden table being reacquired."""
        if self.pages.currentWidget() is self.faction_table:
            self._summary_scroll = self.faction_table.verticalScrollBar().value()

    def share(self) -> None:
        if self.snapshot is None or self.selected_key is None or self.detail_kind == "unattributed":
            return
        snapshot = self.snapshot
        if (
            snapshot["identity"]["generation"] != self.owner.owner.engine.recap_generation()
            or snapshot["facts"]["period"] != self.owner.owner.period()
        ):
            self.begin_refresh()
            self.owner.owner.stale = True
            return
        lang = snapshot["report_lang"]
        moment = parse_timestamp(snapshot["computed_at"])
        payload = bgs_missions.report(
            snapshot,
            self.selected_key,
            lang=lang,
            signature=snapshot["signature"],
            now=moment,
            kind="activity_bgs" if self.personal_context is not None else "activity",
        )
        page = self.owner.owner
        enriched = getattr(page, "bgs_data", None) is not None
        configured = (
            self.personal_context["configured"]
            if self.personal_context is not None
            else getattr(page, "report_configured", None)
        )
        if enriched and type(configured) is not bool:
            page.invalidate_missions()
            return
        scope = tr(
            "Ce rapport utilise les résultats du calcul du {0}. Les changements dans l'écran Bilan "
            "ne modifient pas cet aperçu."
        ).format(i18n.interface().day_month(moment.astimezone()) + f" {moment.astimezone():%H:%M}")
        dialog = SharePreview(
            page,
            "activity_bgs" if self.personal_context is not None else "activity",
            copy.deepcopy(payload),
            configured if enriched else webhook_configured(page.engine, "activity"),
            scope=html.escape(scope),
            lang=lang,
            now=moment,
            personal_context=self.personal_context,
        )
        page.share_dialog = dialog
        dialog.open()
