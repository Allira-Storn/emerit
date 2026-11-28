# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Bilan › Sessions de minage.

L'ancien écran Sessions de minage, devenu un onglet du Bilan : quatre tuiles (sessions, ventes, boucles, meilleure
vente), un sélecteur de quatre tableaux triables (sessions, ventes, boucles, prévu contre réel), des filtres propres à
l'onglet (période, « tout l'historique » par défaut ; système ; marchandise des ventes), « Afficher plus ». Un clic sur
une ligne ouvre la fiche du système, sur ce que tu y as mesuré ; son retour revient ici, sur la ligne. Le calcul est
`AppEngine.trials` (hors du fil de l'interface) ; les textes, `sessions_view` (sans Qt)."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QStringListModel, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from emerit import i18n, rank_prose, terms
from emerit.app import navigation, present, sessions_view, theme
from emerit.app.empty_qt import LAST_RESULT, EmptyState
from emerit.app.fit import ElidedLabel, FlowLayout
from emerit.app.strategy_qt import SummaryCard
from emerit.app.tables_qt import DataTable
from emerit.i18n import N_, Nn_, tr

if TYPE_CHECKING:
    from emerit.app.qt import MainWindow

log = logging.getLogger("emerit.app.qt")

REFRESH_SECONDS = 60.0
PERIOD_KEY = "sessions_period"
SYSTEM_KEY = "sessions_system"
LIMIT_KEY = "sessions_limit"
VIEW_KEY = "sessions_view"
ALL_COMMODITIES = N_("toutes")
SHOWN_WORDS = Nn_("{0} ligne affichée", "{0} lignes affichées")
SHOWN_ALL_WORDS = Nn_("{0} ligne, tout est affiché", "{0} lignes, tout est affiché")
MORE_WORDS = N_("Afficher plus")
UNKNOWN_SYSTEM = N_("« {0} » : aucune session ni vente dans ce système")
NO_SESSION = N_(
    "Une session apparaît dès que tes journaux indiquent une tonne de minerai raffinée. "
    "Les ventes de ce minerai figurent dans l’onglet Ventes."
)
SEE_WHERE = N_("Voir où miner")
SYSTEM_TIP = N_(
    "Les sessions et les ventes de ce seul système ; vide : tous. La liste propose ceux où tu as miné ou vendu."
)
PERIOD_TIP = N_(
    "La période de cet onglet seulement : tout l'historique par défaut, pour qu'une session ancienne reste atteignable."
    " La période du bilan (l'onglet Mérites et faction) ne change pas."
)
TABLE_TIP = N_(
    "Clic ou Entrée : la fiche du système ; Ctrl+C : copier son nom ; clic droit : le menu du système ; clic sur un"
    " en-tête : trier ; survol d'un en-tête : ce que dit la colonne"
)


class SessionsPage(QWidget):
    """L'onglet : tuiles, filtres, les quatre tableaux et leur légende, ou l'invitation quand il n'y a rien."""

    def __init__(self, main: MainWindow) -> None:
        super().__init__()
        self.main = main
        self.engine = main.engine
        self.data: dict[str, Any] | None = None
        self.stale = True
        self.computed_at = 0.0
        self.period = sessions_view.parse_period(main._ui_state(PERIOD_KEY))
        self.limit = sessions_view.parse_limit(main._ui_state(LIMIT_KEY))
        stored = main._ui_state(SYSTEM_KEY)
        self.address: int | None = int(stored) if stored and stored.isdigit() else None
        self.commodity: str | None = None
        self._systems: list[tuple[int, str]] = []
        self._ticket = 0
        self._requested_prose: tuple[int, rank_prose.RankProseContext] | None = None
        self._admitted_prose: rank_prose.RankProseContext | None = None
        self._selection: tuple[Any, ...] | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # les tuiles : les quatre faits de l'ancien écran
        tiles = QHBoxLayout()
        self.cards = [SummaryCard("", f"sessions_{i}", "") for i in range(4)]
        for card in self.cards:
            tiles.addWidget(card, 1)
            card.hide()
        layout.addLayout(tiles)
        # les filtres, propres à l'onglet
        bar = FlowLayout(spacing=8, line_spacing=4)
        bar.addWidget(QLabel(tr("Période")))
        self.period_box = QComboBox()
        for key, label in sessions_view.PERIODS.items():
            self.period_box.addItem(tr(label), key)
        self.period_box.setCurrentIndex(max(self.period_box.findData(self.period), 0))
        self.period_box.setToolTip(tr(PERIOD_TIP))
        self.period_box.currentIndexChanged.connect(self._period_changed)
        bar.addWidget(self.period_box)
        bar.addWidget(QLabel(tr("Système")))
        self.system_edit = QLineEdit()
        self.system_edit.setText(self._selected_system_text())
        self.system_edit.setClearButtonEnabled(True)
        self.system_edit.setPlaceholderText(tr("tous"))
        self.system_edit.setToolTip(tr(SYSTEM_TIP))
        self.system_edit.setMinimumWidth(160)
        self.system_model = QStringListModel(self)
        completer = QCompleter(self.system_model, self.system_edit)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.activated.connect(lambda _text: self._system_changed())
        self.system_edit.setCompleter(completer)
        self.system_edit.editingFinished.connect(self._system_changed)
        bar.addWidget(self.system_edit)
        self.commodity_label = QLabel(tr("Marchandise"))
        bar.addWidget(self.commodity_label)
        self.commodity_box = QComboBox()
        self.commodity_box.addItem(tr(ALL_COMMODITIES), None)
        self.commodity_box.currentIndexChanged.connect(self._commodity_changed)
        bar.addWidget(self.commodity_box)
        self.info = ElidedLabel("")
        self.info.setStyleSheet(theme.muted_style())
        bar.addWidget(self.info, 1)
        refresh = QPushButton(tr("Rafraîchir"))
        refresh.clicked.connect(lambda: self.refresh(force=True))
        bar.addWidget(refresh)
        layout.addLayout(bar)
        # le sélecteur des quatre tableaux
        self.selector = QTabBar()
        self.selector.setExpanding(False)
        self.view_keys = list(sessions_view.VIEWS)
        for key in self.view_keys:
            self.selector.addTab(tr(sessions_view.VIEWS[key]))
        stored_view = main._ui_state(VIEW_KEY)
        self.selector.setCurrentIndex(self.view_keys.index(stored_view) if stored_view in self.view_keys else 0)
        self.selector.currentChanged.connect(self._view_changed)
        layout.addWidget(self.selector)
        self.stack = QStackedWidget()
        self.tables: dict[str, DataTable] = {}
        self.notes: dict[str, QLabel] = {}
        self.empties: dict[str, QLabel] = {}
        for key in self.view_keys:
            page = QWidget()
            column = QVBoxLayout(page)
            column.setContentsMargins(0, 0, 0, 0)
            table = DataTable(main, facet="measures")
            table.setToolTip(tr(TABLE_TIP))
            empty = QLabel("")
            empty.setStyleSheet(theme.faint_style())
            empty.hide()
            note = QLabel("")
            note.setWordWrap(True)
            note.setStyleSheet(theme.muted_style())
            column.addWidget(table, 1)
            column.addWidget(empty)
            column.addWidget(note)
            self.tables[key], self.notes[key], self.empties[key] = table, note, empty
            self.stack.addWidget(page)
        self.stack.setCurrentIndex(self.selector.currentIndex())
        layout.addWidget(self.stack, 1)
        footer = QHBoxLayout()
        self.shown_label = QLabel("")
        self.shown_label.setStyleSheet(theme.muted_style())
        self.more_button = QPushButton(tr(MORE_WORDS))
        self.more_button.clicked.connect(self.show_more)
        footer.addWidget(self.shown_label)
        footer.addWidget(self.more_button)
        footer.addStretch(1)
        layout.addLayout(footer)
        # l'invitation, à la place des tableaux quand il n'y a rien (décision 15)
        self.invitation_text = QLabel("")
        self.invitation_text.setWordWrap(True)
        self.invitation = EmptyState("invitation", self.invitation_text)
        self.invitation_button = self.invitation.add_action("", "", self._invitation_clicked)
        layout.addWidget(self.invitation, 0, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        # le minage hors de tes activités, des sessions passées montrées : une ligne et son bouton
        self.mining_line = QFrame()
        line = QHBoxLayout(self.mining_line)
        line.setContentsMargins(0, 0, 0, 0)
        self.mining_text = QLabel(tr(present.NO_MINING))
        self.mining_text.setStyleSheet(theme.muted_style())
        change = QPushButton(tr(present.CHANGE_ACTIVITIES))
        change.clicked.connect(self.change_activities)
        line.addWidget(self.mining_text)
        line.addWidget(change)
        line.addStretch(1)
        self.mining_line.hide()
        layout.insertWidget(2, self.mining_line)
        self._invitation_action = "destinations"
        self._sync_commodity_visibility()
        self._clear_result()

    # --- filtres -----------------------------------------------------------------------------------------------

    def current_view(self) -> str:
        return self.view_keys[self.selector.currentIndex()]

    def _view_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.main._persist(VIEW_KEY, self.current_view())
        self._sync_commodity_visibility()
        self._show_count()

    def _sync_commodity_visibility(self) -> None:
        sales = self.current_view() == "sales"
        self.commodity_label.setVisible(sales)
        self.commodity_box.setVisible(sales)

    def _period_changed(self) -> None:
        self.period = sessions_view.parse_period(self.period_box.currentData())
        self.main._persist(PERIOD_KEY, self.period)
        self.refresh(force=True)

    def _selected_system_text(self) -> str:
        if self.address is None:
            return ""
        return next((name for address, name in self._systems if address == self.address), str(self.address))

    def _system_changed(self) -> None:
        typed = " ".join(self.system_edit.text().split())
        previous = self._selected_system_text()
        if typed == previous:
            return
        if not typed:
            address = None
        else:
            folded = typed.casefold()
            address = next((a for a, name in self._systems if name.casefold() == folded), None)
            if address is None:
                self.main.statusBar().showMessage(tr(UNKNOWN_SYSTEM).format(typed), 6000)
                self.system_edit.setText(previous)
                return
        if address != self.address:
            self.address = address
            self.main._persist(SYSTEM_KEY, "" if address is None else str(address))
            self.refresh(force=True)

    def _commodity_changed(self) -> None:
        chosen = self.commodity_box.currentData()
        if chosen != self.commodity:
            self.commodity = chosen
            self.refresh(force=True)

    def show_more(self) -> None:
        """« Afficher plus » : le palier suivant (100, 300, puis tout), mémorisé."""
        self.limit = sessions_view.next_limit(self.limit)
        self.main._persist(LIMIT_KEY, str(self.limit))
        self.refresh(force=True)

    # --- calcul ------------------------------------------------------------------------------------------------

    def mark_stale(self) -> None:
        self.stale = True

    def refresh_if_stale(self) -> None:
        if self.stale or time.monotonic() - self.computed_at > REFRESH_SECONDS:
            self.refresh(force=True)

    def refresh(self, force: bool = False) -> None:
        if not force and not self.stale:
            return
        self.stale = False
        self.computed_at = time.monotonic()
        self._ticket += 1
        ticket = self._ticket
        prose = rank_prose.RankProseContext(i18n.interface(), terms.current())
        self._requested_prose = (ticket, prose)
        since = sessions_view.since(self.period, self.engine.clock())
        address, limit, commodity = self.address, self.limit, self.commodity
        selection = (self.period, since if self.period == "tick" else None, address, commodity, limit, prose.key)
        if self._selection is not None and selection != self._selection:
            self._clear_result()
        self._selection = selection
        status = prose.lang.tr("calcul…")
        if self.data is not None:
            status += " " + prose.lang.tr(LAST_RESULT)
        self.info.setText(status)

        def compute() -> tuple[int, Any]:
            try:
                view = self.engine.trials(address, since=since, limit=limit, commodity=commodity, prose=prose)
            except Exception as exc:  # noqa: BLE001 - the UI admits this error with its request
                log.exception("vue %s impossible", "sessions")
                return ticket, exc
            return ticket, view

        self.main._request_view("sessions", compute, self.apply)

    def _clear_result(self) -> None:
        """Retire the previous rows and navigation while leaving the filters usable."""
        self.data = None
        self._admitted_prose = None
        for table in self.tables.values():
            table.setRowCount(0)
        for widget in (
            *self.cards,
            self.stack,
            self.selector,
            self.shown_label,
            self.more_button,
            self.mining_line,
            self.invitation,
        ):
            widget.hide()

    def apply(self, result: Any) -> None:
        if isinstance(result, Exception):
            self.info.setText(tr("sessions de minage impossibles à afficher : {0}").format(result))
            return
        ticket, view = result
        if ticket != self._ticket:
            return
        requested = getattr(self, "_requested_prose", None)
        prose = None
        if requested is not None:
            requested_ticket, prose = requested
            if requested_ticket != ticket or (i18n.interface().code, terms.current()) != prose.key[:2]:
                self.stale = True
                return
        translate = tr if prose is None else prose.lang.tr
        if isinstance(view, Exception):
            status = translate(N_("sessions de minage impossibles à afficher : {0}")).format(view)
            if self.data is not None:
                status += " " + translate(LAST_RESULT)
            self.info.setText(status)
            return
        if not isinstance(view, dict):
            return
        self.data = view
        self._admitted_prose = prose
        self.info.setText("")
        self._systems = [(int(a), str(n)) for a, n in view.get("systems") or []]
        self.system_model.setStringList([name for _a, name in self._systems])
        if self.address is not None and not self.system_edit.hasFocus():
            self.system_edit.setText(self._selected_system_text())
        if prose is None:
            self._fill_commodities(view.get("commodities") or [])
        else:
            self._fill_commodities(view.get("commodities") or [], prose=prose)
        context = {} if prose is None else {"lang": prose.lang, "terms_code": prose.terms_code}
        facts = sessions_view.tiles(view, **context)
        for card, (title, value, lines) in zip(self.cards, facts, strict=False):
            card.show_values(title, value, lines)
        shown = len(sessions_view.tiles(view)) if prose is None else len(facts)
        for index, card in enumerate(self.cards):
            card.setVisible(index < shown)
        tables = sessions_view.tables(view, self.main.rules, **context)
        for key, data in tables.items():
            self.tables[key].fill(data["columns"], data["rows"], data["numeric"], data["help"])
            self.notes[key].setText(data["note"])
            self.notes[key].setVisible(bool(data["note"]) and bool(data["rows"]))
            self.empties[key].setText(data["empty"])
            self.empties[key].setVisible(not data["rows"])
            self.tables[key].setVisible(bool(data["rows"]))
        if prose is None:
            self._show_invitation(view)
        else:
            self._show_invitation(view, prose=prose)
        self._show_count()
        pending = getattr(self, "_pending_select", None)
        if pending is not None:
            self._pending_select = None
            self.tables[self.current_view()].select_address(*pending)

    def _fill_commodities(self, commodities: list[str], *, prose: rank_prose.RankProseContext | None = None) -> None:
        current = self.commodity
        self.commodity_box.blockSignals(True)
        self.commodity_box.clear()
        self.commodity_box.addItem(tr(ALL_COMMODITIES) if prose is None else prose.lang.tr(ALL_COMMODITIES), None)
        keys = [*commodities, current] if current and current not in commodities else commodities
        for key in keys:
            self.commodity_box.addItem(
                terms.term("commodity", key) if prose is None else terms.term("commodity", key, prose.terms_code), key
            )
        index = self.commodity_box.findData(current) if current else 0
        self.commodity_box.setCurrentIndex(max(index, 0))
        self.commodity_box.blockSignals(False)

    def _show_count(self) -> None:
        prose = getattr(self, "_admitted_prose", None)
        ui = {} if prose is None else {"lang": prose.lang}
        data = self.data or {}
        key = self.current_view()
        rows = {
            "sessions": data.get("sessions"),
            "sales": data.get("sales"),
            "loops": data.get("loops"),
            "ledger": data.get("ledger"),
        }.get(key) or []
        if self.limit == 0:
            count = len(rows)
            self.shown_label.setText(
                (i18n.interface() if prose is None else prose.lang)
                .ntr(*SHOWN_ALL_WORDS, count)
                .format(present.integer_text(count, **ui))
            )
            self.more_button.hide()
        else:
            count = len(rows)
            self.shown_label.setText(
                (i18n.interface() if prose is None else prose.lang)
                .ntr(*SHOWN_WORDS, count)
                .format(present.integer_text(count, **ui))
            )
            self.more_button.setVisible(len(rows) >= self.limit)

    def _show_invitation(self, view: dict[str, Any], *, prose: rank_prose.RankProseContext | None = None) -> None:
        """Rien de mesuré du tout : l'invitation (décision 15) ; le minage hors de tes activités : une ligne au-dessus
        des sessions passées, ou l'invitation à le cocher quand il n'y en a pas."""
        translate = tr if prose is None else prose.lang.tr
        mining = self.main._mining()
        has_history = any(view.get(key) for key in ("systems", "commodities", "sessions", "sales", "loops", "ledger"))
        nothing = not has_history and self.period == "all" and self.address is None and self.commodity is None
        if nothing:
            self.invitation.set_heading(translate(N_("Aucune session de minage enregistrée")))
            self.invitation_text.setText(translate(NO_SESSION) if mining else translate(present.NO_MINING))
            self.invitation_button.setText(translate(SEE_WHERE) if mining else translate(present.CHANGE_ACTIVITIES))
            self._invitation_action = "destinations" if mining else "activities"
        self.invitation.setVisible(nothing)
        self.stack.setVisible(not nothing)
        self.selector.setVisible(not nothing)
        self.shown_label.setVisible(not nothing)
        self.mining_line.setVisible(not nothing and not mining)

    def _invitation_clicked(self) -> None:
        if self._invitation_action == "activities":
            self.change_activities()
        else:
            self.main.show_destinations()

    def change_activities(self) -> None:
        """« Modifier mes activités » : l'encart « Modifier ▾ » de l'écran Destinations, où le minage se coche."""
        self.main.show_destinations()
        self.main.open_profile_editor()

    # --- navigation ----------------------------------------------------------------------------------------------

    def location(self) -> navigation.Location:
        table = self.tables[self.current_view()]
        found = table.row_system(table.currentRow())
        return navigation.Location(
            "squad",
            "sessions",
            address=found[0] if found else None,
            name=found[1] if found else None,
            scroll=table.verticalScrollBar().value(),
            row=table.row_key(table.currentRow()),
        )

    def restore(self, location: navigation.Location) -> None:
        """Revient sur la ligne d'où tu as ouvert la fiche : par sa clé (plusieurs sessions d'un même système), sinon
        par son adresse ; un calcul en cours la retrouvera à son arrivée."""
        table = self.tables[self.current_view()]
        if not table.select_address(location.address, location.scroll, location.row):
            self._pending_select = (location.address, location.scroll, location.row)
