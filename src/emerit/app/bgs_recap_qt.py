# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Display the received personal faction recap without another reader."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import bgs_missions, bgs_recap, contribution, i18n, share
from emerit.app import navigation, theme
from emerit.app.bgs_factions_qt import BgsFactionWorkView
from emerit.app.bgs_missions_qt import BgsMissionsView, MissionDiscovery
from emerit.app.fit import FlowLayout, rich
from emerit.app.tables_qt import DataTable
from emerit.i18n import N_, tr
from emerit.powerplay import parse_timestamp

if TYPE_CHECKING:
    from emerit.app.squad_qt import SquadPage

PERIOD_LABELS = {
    "tick": N_("ce cycle Powerplay"),
    "previous": N_("cycle Powerplay précédent"),
}
LIMITS = N_(
    "Les journaux décrivent tes actions ; ils ne mesurent pas leur effet sur l'influence de la faction. "
    "Les crans viennent des missions. Le bénéfice commercial ne compte que les ventes à bénéfice positif. "
    "Les autres meurtres dans la juridiction ne prouvent pas l'appartenance de la victime. "
    "La couverture dépend des journaux disponibles et des actions attribuables."
)
INFLUENCE_NOTE = N_(
    "Influence : dernier relevé connu, date du relevé inconnue. Son évolution est collective, "
    "sans attribution à tes actions ni garantie de clôture à la fin de la période."
)
COLUMNS = bgs_recap.COLUMNS


class BgsRecapPage(QWidget):
    """Render only the canonical snapshot received by the parent recap page."""

    def __init__(self, owner: SquadPage) -> None:
        super().__init__(owner)
        self.owner = owner
        self.main = owner.main
        self.snapshot: dict[str, Any] | None = None
        self.computed_at: str | None = None
        self.report_lang: i18n.Lang | None = None
        self._dirty = False
        self._ready = False
        self._pending_select: tuple[int | None, int] | None = None
        self._mission_snapshot: dict[str, Any] | None = None
        self.bgs_snapshot: dict[str, Any] | None = None
        self.report_configured: bool | None = None
        self.personal_context: dict[str, Any] | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = FlowLayout(spacing=8, line_spacing=4)
        bar.addWidget(QLabel(tr("Période du bilan")))
        self.period_box = QComboBox()
        for key, label in contribution.PERIODS.items():
            self.period_box.addItem(tr(PERIOD_LABELS.get(key, label)), key)
        self.sync_period()
        self.period_box.setToolTip(
            tr("La même période pour les onglets Mérites et factions et Factions (BGS) ; les sessions gardent la leur")
        )
        self.period_box.currentIndexChanged.connect(
            lambda: owner.set_period(str(self.period_box.currentData() or "tick"))
        )
        bar.addWidget(self.period_box)
        self.refresh_button = QPushButton(tr("Rafraîchir"))
        self.refresh_button.clicked.connect(lambda: owner.refresh(force=True))
        bar.addWidget(self.refresh_button)
        self.share_button = QPushButton(tr("Partager mon rapport BGS…"))
        self.share_button.setToolTip(
            tr("Ouvre l’aperçu du Bilan BGS. Tu choisis ensuite de publier un message ou de le mettre à jour.")
        )
        self.share_button.clicked.connect(lambda: owner.share("bgs"))
        bar.addWidget(self.share_button)
        self.report_button = QToolButton()
        self.report_button.setText(tr("Rapport"))
        self.report_button.setCheckable(True)
        self.report_button.toggled.connect(self._show_report)
        bar.addWidget(self.report_button)
        layout.addLayout(bar)
        mode_bar = FlowLayout(spacing=8, line_spacing=4)
        mode_bar.addWidget(QLabel(tr("Consulter")))
        self.mode_box = QComboBox()
        self.mode_box.addItem(tr("Toutes les actions BGS"), "all")
        self.mode_box.addItem(tr("Missions par faction"), "missions")
        self.mode_box.currentIndexChanged.connect(self._mode_changed)
        mode_bar.addWidget(self.mode_box)
        self.mode_note = QLabel(tr("Ce filtre de lecture ne change pas la faction suivie dans l'écran Stratégie."))
        self.mode_note.setWordWrap(True)
        self.mode_note.setStyleSheet(theme.muted_style())
        mode_bar.addWidget(self.mode_note)
        layout.addLayout(mode_bar)
        self.heading = QLabel(tr("Bilan BGS"))
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)
        self.status = QLabel(tr("Le bilan apparaîtra après réception du calcul de la période."))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet(theme.muted_style())
        layout.addWidget(self.status)
        self.mission_discovery = MissionDiscovery(self.open_missions, self)
        layout.addWidget(self.mission_discovery)
        self.settings_button = QPushButton(tr("Ouvrir l'écran Stratégie"))
        self.settings_button.clicked.connect(self._choose_faction)
        layout.addWidget(self.settings_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.summary = [QLabel() for _ in range(3)]
        for label in self.summary:
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        self.limit_note = QLabel(tr(LIMITS))
        self.limit_note.setWordWrap(True)
        self.limit_note.setStyleSheet(theme.muted_style())
        layout.addWidget(self.limit_note)
        self.influence_note = QLabel(tr(INFLUENCE_NOTE))
        self.influence_note.setWordWrap(True)
        self.influence_note.setStyleSheet(theme.muted_style())
        layout.addWidget(self.influence_note)
        self.table = DataTable(self.main, facet="powerplay")
        self.table.setToolTip(
            tr(
                "Clic ou Entrée : la fiche du système ; le retour retrouve cet onglet et la ligne. "
                "Ctrl+C : copier le nom."
            )
        )
        self.table.setWordWrap(True)
        self.table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.table.horizontalHeader().sectionResized.connect(lambda *_args: self.table.resizeRowsToContents())
        self.report = QTextBrowser()
        self.report.setOpenLinks(False)
        self.report.setOpenExternalLinks(False)
        self.report.hide()
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(self.table)
        self.splitter.addWidget(self.report)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        layout.addWidget(self.splitter, 1)
        self.all_factions = BgsFactionWorkView(self)
        layout.addWidget(self.all_factions, 1)
        self.all_factions.hide()
        self.missions = BgsMissionsView(self)
        layout.addWidget(self.missions, 1)
        self.missions.hide()
        self.share_button.setEnabled(False)
        self.report_button.setEnabled(False)
        self.settings_button.hide()

    def _choose_faction(self) -> None:
        self.owner.open_strategy_page("faction")

    def open_missions(self) -> None:
        self.owner.show_tab("bgs")
        self.mode_box.setCurrentIndex(self.mode_box.findData("missions"))

    def _mode_changed(self) -> None:
        self.missions.remember_scroll()
        self._dirty = True
        self._sync_mode()
        self.show_received()

    def _sync_mode(self) -> None:
        followed = self.mode_box.currentData() != "missions"
        enriched = self.bgs_snapshot is not None
        self.splitter.setVisible(followed and not enriched)
        self.all_factions.setVisible(followed and enriched)
        self.missions.setVisible(not followed)
        self.share_button.setVisible(followed or enriched)
        self.report_button.setVisible(followed)
        self.limit_note.setVisible(followed and not enriched)
        self.mission_discovery.setVisible(
            followed
            and not enriched
            and self._mission_snapshot is not None
            and self._mission_snapshot["facts"]["coverage"]["completed_events"] > 0
        )
        if not followed or enriched:
            self.settings_button.hide()
            self.influence_note.hide()
            for label in self.summary:
                label.hide()

    def sync_period(self) -> None:
        previous = self.period_box.blockSignals(True)
        self.period_box.setCurrentIndex(self.period_box.findData(self.owner.period()))
        self.period_box.blockSignals(previous)

    def begin_refresh(self) -> None:
        found = self.table.row_system(self.table.currentRow())
        if found and self._pending_select is None:
            self._pending_select = (found[0], self.table.verticalScrollBar().value())
        self.sync_period()
        self._ready = False
        self.snapshot = None
        self.report_lang = None
        self.computed_at = None
        self._dirty = False
        self._mission_snapshot = None
        self.bgs_snapshot = None
        self.report_configured = None
        self.personal_context = None
        self.mission_discovery.clear()
        self.missions.begin_refresh()
        self.all_factions.begin_refresh()
        self.status.setText(tr("Calcul du bilan BGS en cours…"))
        self.heading.setText(tr("Bilan BGS") + " · " + self.period_box.currentText())
        self.table.setRowCount(0)
        for label in self.summary:
            label.clear()
        self.influence_note.hide()
        self.table.setEnabled(False)
        self.share_button.setEnabled(False)
        self.report_button.setEnabled(False)
        self.report.clear()

    def show_error(self, error: Exception) -> None:
        self.missions.status.clear()
        self.status.setText(
            self.period_box.currentText()
            + "\n"
            + tr("Bilan BGS indisponible : {0}. Tu peux réessayer avec Rafraîchir.").format(error)
        )

    def receive(
        self,
        snapshot: dict[str, Any],
        computed_at: str | None,
        report_lang: i18n.Lang | None,
        mission_snapshot: dict[str, Any] | None = None,
        bgs_snapshot: dict[str, Any] | None = None,
        report_configured: bool | None = None,
        *,
        personal_context: dict[str, Any] | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.computed_at = computed_at
        self.report_lang = report_lang
        self._mission_snapshot = mission_snapshot
        self.bgs_snapshot = bgs_snapshot
        self.report_configured = report_configured
        self.personal_context = personal_context
        if bgs_snapshot is None:
            self.all_factions.begin_refresh()
        if mission_snapshot is not None:
            count = mission_snapshot["facts"]["coverage"]["completed_events"]
            self.mode_box.setItemText(
                self.mode_box.findData("missions"),
                tr("Missions par faction ({0})").format(bgs_missions.integer_text(count, lang=i18n.interface())),
            )
        if bgs_snapshot is None:
            self.mission_discovery.receive(mission_snapshot)
        else:
            self.mission_discovery.clear()
        self._dirty = True
        if self.owner.current_tab() == "bgs":
            self.show_received()

    def show_received(self) -> None:
        if not self._dirty or self.snapshot is None:
            return
        data = self.snapshot
        self.sync_period()
        if data.get("period") != self.owner.period():
            return
        self._sync_mode()
        ui = i18n.interface()
        faction = data.get("faction")
        self.heading.setText(tr("Bilan BGS · {0}").format(faction) if faction else tr("Bilan BGS"))
        start = parse_timestamp(str(data["start"])).astimezone()
        end = parse_timestamp(str(data["end"])).astimezone()
        period = tr("du {0} au {1}").format(
            ui.day_month(start) + f" {start:%H:%M}", ui.day_month(end) + f" {end:%H:%M}"
        )
        if self.computed_at:
            at = parse_timestamp(self.computed_at).astimezone()
            period += " · " + tr("calculé à {0}").format(f"{at:%H:%M}")
        if self.mode_box.currentData() == "missions":
            self.heading.setText(tr("Missions BGS par faction"))
            self.status.setText(period)
            self.missions.receive(self._mission_snapshot, personal_context=self.personal_context)
            self._dirty = False
            self._ready = True
            self.share_button.setEnabled(self.bgs_snapshot is not None or bool(faction))
            return
        if self.bgs_snapshot is not None:
            self.heading.setText(tr("Bilan BGS"))
            self.status.setText(period)
            self.all_factions.receive(
                self.bgs_snapshot, data, self.report_configured, personal_context=self.personal_context
            )
            self._dirty = False
            self._ready = True
            self.settings_button.setVisible(not bool(faction))
            self.share_button.setEnabled(True)
            self.report_button.setEnabled(True)
            return
        rows = bgs_recap.rows(data, lang=ui) if faction else []
        state = (
            tr("Aucune faction suivie : choisis-en une dans l'écran Stratégie.")
            if not faction
            else tr("Aucune action relevée pour cette faction sur la période.")
            if not rows
            else tr("Systèmes avec des actions relevées : {0}").format(ui.num(len(rows)))
        )
        self.status.setText(period + "\n" + state)
        self.settings_button.setVisible(not bool(faction))
        for label, text in zip(self.summary, bgs_recap.summary_lines(data, lang=ui), strict=True):
            label.setText(text if faction else "")
            label.setVisible(bool(faction and text))
        selected = self.table.row_system(self.table.currentRow())
        scroll = self.table.verticalScrollBar().value()
        self.table.fill(
            [tr(word) for word in COLUMNS],
            rows,
            column_help={index: ui.tr(word) for index, word in enumerate(bgs_recap.COLUMN_HELP)},
        )
        self.table.resizeRowsToContents()
        if self._pending_select is None and selected:
            self._pending_select = (selected[0], scroll)
        self._restore_selection()
        self._pending_select = None
        self._dirty = False
        self._ready = True
        self.table.setEnabled(True)
        self.share_button.setEnabled(bool(faction))
        self.report_button.setEnabled(bool(faction and self.report_lang is not None and self.computed_at))
        self.influence_note.setVisible(bool(rows))
        if self.report_button.isChecked():
            self._show_report(True)

    def _show_report(self, shown: bool) -> None:
        if self.bgs_snapshot is not None:
            self.report.hide()
            if self.mode_box.currentData() != "missions":
                self.all_factions.set_report_visible(shown)
            return
        self.report.setVisible(shown)
        if (
            not shown
            or self.mode_box.currentData() == "missions"
            or not self._ready
            or self.snapshot is None
            or self.report_lang is None
            or self.computed_at is None
        ):
            return
        payload = share.activity_report(
            self.snapshot,
            lang=self.report_lang,
            scope="bgs",
            signature=str(self.snapshot.get("signature") or ""),
            now=parse_timestamp(self.computed_at),
        )
        self.report.setHtml(
            rich(share.preview_html(payload, now=parse_timestamp(self.computed_at), lang=self.report_lang))
        )

    def location(self) -> navigation.Location:
        if self.bgs_snapshot is not None and self.mode_box.currentData() != "missions":
            return self.all_factions.location()
        found = self.table.row_system(self.table.currentRow())
        return navigation.Location(
            "squad",
            "bgs",
            address=found[0] if found else None,
            name=found[1] if found else None,
            scroll=self.table.verticalScrollBar().value(),
        )

    def restore(self, location: navigation.Location) -> None:
        if self.bgs_snapshot is not None and self.mode_box.currentData() != "missions":
            self.all_factions.restore(location)
            return
        self._pending_select = (location.address, location.scroll)
        self._restore_selection()

    def _restore_selection(self) -> None:
        if self._pending_select is not None:
            if self.table.select_address(*self._pending_select):
                self._pending_select = None
