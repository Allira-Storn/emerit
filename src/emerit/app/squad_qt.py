# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Render personal Recap from one canonical, period-scoped contribution snapshot.

Merits and factions combines Powerplay with recorded work for all factions.
Mining sessions retains its independent period. Factions (BGS) projects the same
received recap with optional local filters and explicit personal-report scopes.
ReportPreview may change the period and content for one message without changing
the screen; sending always remains an explicit action after that preview.

AppEngine.recap owns the shared calculation and cache. The received report
language and timestamp travel with its data; display does not acquire them again.
"""

from __future__ import annotations

import html
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QTableWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from emerit import bgs_factions, bgs_missions, bgs_recap, contribution, focus, i18n, justice, share, terms, tracking
from emerit.app import focus_qt, navigation, present, system_menu, theme, track_view
from emerit.app.bgs_missions_qt import MissionDiscovery
from emerit.app.bgs_recap_qt import BgsRecapPage
from emerit.app.empty_qt import LAST_RESULT, EmptyState
from emerit.app.fit import FLOW_SHRINK, ElidedLabel, ElidingDelegate, FlowLayout, fit_widths, lower_ceiling, rich
from emerit.app.rules_qt import GLOSSARY_LINK
from emerit.app.sessions_qt import SessionsPage
from emerit.app.strategy_qt import (
    REPORT_MENU,
    SharePreview,
    SortItem,
    SummaryCard,
    open_report_preview,
    personal_report_context,
)
from emerit.app.tab_workspace import exposed
from emerit.i18n import N_, Nn_, tr
from emerit.powerplay import parse_timestamp

if TYPE_CHECKING:
    from emerit.app.qt import MainWindow

log = logging.getLogger(__name__)
REFRESH_SECONDS = 60.0
# le tableau tient dans sa largeur (décision 12) : une colonne de texte se resserre d'abord jusqu'à TEXT_WIDTH, puis
# jusqu'à TEXT_FLOOR (ou son en-tête), les plus larges d'abord ; les chiffres ne se coupent jamais, une cellule coupée
# garde son texte entier en infobulle ; si même cela ne tient pas, le tableau défile (relevé en anglais à 1 520 px,
# 29/09/2026, avec la colonne « Ta part »)
TEXT_WIDTH = 220
TEXT_FLOOR = 110
# Keep a typical share and its pending control points visible before resorting to the tooltip.
SHARE_TEXT_FLOOR = 320
# une colonne de chiffres peut se resserrer sous la largeur de son en-tête, jusqu'à ses chiffres (au moins cette
# largeur) : l'en-tête se coupe par « … », son nom entier en infobulle (en anglais à 1 520 px, « Reinforcement » et
# « Undermining » gardaient leur en-tête entier et coupaient « Your share », relecture du 29/09/2026)
NUMBER_FLOOR = 56
REPORT_MIN_WIDTH = 400  # le volet du rapport, quand il est ouvert
# le volet du rapport est ouvert au départ quand le Bilan a au moins cette largeur : en dessous, le tableau d'abord (à
# 1 520 px, le volet coupait ses colonnes) ; ensuite, ton choix (le bouton « Rapport ») se garde
REPORT_OPEN_WIDTH = 1700
REPORT_KEY = "recap_report"
REPORT_BUTTON_WORDS = N_("Rapport")
REPORT_BUTTON_TIP = N_(
    "Montre ou cache tes rapports personnels Powerplay et BGS, chacun dans la langue de sa destination ; "
    "rien n’est envoyé"
)
TAB_KEY = "recap_tab"
LEGEND_KEY = "recap_legend"
TABS = ("merits", "sessions", "bgs")
TAB_LABELS = {
    "merits": N_("Mérites et factions"),
    "sessions": N_("Sessions de minage"),
    "bgs": N_("Factions (BGS)"),
}
SHARE_WORDS = N_("Partager mon rapport")
LEGEND_TIP = N_("La légende du tableau et des signes : ★ ☆ et le viseur de la cible Powerplay de ta puissance")
FILTER_WORDS = N_("Filtre : travail pour {0} ✕")
FILTER_TIP = N_("Seules les lignes où tu as travaillé pour la faction suivie ; clic : toutes les lignes")
FACTION_VALUE = Nn_("+{0} cran d'influence", "+{0} crans d'influence")
COMPUTED_WORDS = N_("calculé à {0}")
NO_SQUADRON_BUTTON = N_("Renseigner mon escadron")
NO_TARGET_TEXT = N_("aucune cible d'escadron")
NO_TARGET_BUTTON = N_("Cibler un système")
REPORT_TIP = N_("Tes rapports personnels Powerplay et BGS, chacun dans la langue de sa destination ; rien n’est envoyé")


def track_view_total(shares: dict[str, Any], kind: str) -> str:
    """Format the selected period’s control point total."""
    text = tracking.total_text(shares.get(kind) or {}, i18n.interface(), control_units=True)
    return html.escape(text) if text else ""


def focus_proposals(data: dict[str, Any]) -> dict[str | None, list[tuple[str, list[str], list[str]]]]:
    """(système, jours, jours dont la preuve n'est que probable) où les compteurs proposent la cible Powerplay de ta
    puissance que tu n'as pas relevée, sur la période du Bilan (`tracking.Share.focus_proposed`, calculé par
    `contribution`)."""
    out: dict[str | None, list[tuple[str, list[str], list[str]]]] = {}
    for group in data.get("groups") or []:
        for system in group.get("systems") or []:
            share_of = (system.get("share") or {}).get("undermining") or {}
            days = share_of.get("focus_proposed") or []
            if days:
                probable = [str(day) for day in share_of.get("focus_probable") or []]
                groups = tracking.grouped_days(
                    days, share_of.get("focus_powers") or {}, share_of.get("power", data.get("power"))
                )
                for power, found in groups.items():
                    out.setdefault(power, []).append((str(system.get("name") or ""), found, probable))
    return out


def _num(value: float | int | None) -> str:
    return present.integer_text(int(round(float(value or 0))))


class SquadPage(QWidget):
    """Keep merits, mining sessions and the dedicated faction recap in one screen."""

    def __init__(self, main: MainWindow) -> None:
        super().__init__()
        self.main = main
        self.engine = main.engine
        self.data: dict[str, Any] | None = None
        self.personal_reports: dict[str, dict[str, Any]] = {}
        self.report_data: dict[str, Any] | None = None
        self.report_lang: i18n.Lang | None = None
        self.report_at: str | None = None
        self.bgs_data: dict[str, Any] | None = None
        self.report_configured: bool | None = None
        self.computed_at = 0.0
        self.stale = True
        self._recap_ticket = 0
        self._recap_cancel: threading.Event | None = None
        self._recap_context: tuple[str, int, datetime | None] | None = None
        self._known_recap_generation = self.engine.recap_generation()
        self.share_dialog: SharePreview | None = None
        self.faction_filter = False
        self._pending_select: tuple[int | None, int] | None = None  # la ligne à retrouver au retour d'une fiche
        self._manual: dict[int, int] = {}  # colonnes élargies ou resserrées à la main : leur largeur reste
        self._fitting = False
        self._split_fitted = False
        self._building_report = True  # le bouton « Rapport » posé à la construction n'est pas ton choix
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.subtabs = QTabBar()
        self.subtabs.setExpanding(False)
        for key in TABS:
            self.subtabs.addTab(tr(TAB_LABELS[key]))
        layout.addWidget(self.subtabs)
        self.pages = QStackedWidget()
        self.merits_page = QWidget()
        self._build_merits(self.merits_page)
        self.sessions = SessionsPage(main)
        self.pages.addWidget(self.merits_page)
        self.pages.addWidget(self.sessions)
        self.bgs = BgsRecapPage(self)
        self.pages.addWidget(self.bgs)
        layout.addWidget(self.pages, 1)
        stored = main._ui_state(TAB_KEY)
        index = TABS.index(stored) if stored in TABS else 0
        self.subtabs.setCurrentIndex(index)
        self.pages.setCurrentIndex(index)
        self.subtabs.currentChanged.connect(self._tab_changed)
        self._building_report = False

    # --- construction -------------------------------------------------------------------------------------------

    def _build_merits(self, page: QWidget) -> None:
        layout = QVBoxLayout(page)
        bar = FlowLayout(spacing=8, line_spacing=4)
        bar.addWidget(QLabel(tr("Période du bilan")))
        self.period_box = QComboBox()
        for key, label in contribution.PERIODS.items():
            self.period_box.addItem(tr(label), key)
        # décision 7 : la période du bilan vaut pour l'écran, sa tuile de Stratégie et le rapport personnel ; la fiche
        # de l'écran Ici a la sienne, l'onglet Sessions de minage aussi
        self.period_box.setToolTip(
            tr(
                "Aujourd'hui : depuis minuit à ton heure. Depuis le tick : le cycle Powerplay en cours"
                " (jeudi 07:00 UTC)."
            )
            + " "
            + tr(
                "Elle vaut aussi pour la tuile Bilan de Stratégie ; l'aperçu du rapport personnel la propose et peut en"
                " prendre une autre pour un message. La fiche (écran Ici) et l'onglet Sessions de minage ont la leur."
            )
        )
        stored = self.main._ui_state("squad_period")
        index = self.period_box.findData(contribution.parse_period(stored)) if stored else -1
        self.period_box.setCurrentIndex(index if index >= 0 else self.period_box.findData("tick"))
        self.period_box.currentIndexChanged.connect(self.on_period_changed)
        bar.addWidget(self.period_box)
        refresh = QPushButton(tr("Rafraîchir"))
        refresh.clicked.connect(lambda: self.refresh(force=True))
        bar.addWidget(refresh)
        publish = QToolButton()
        publish.setText(tr(SHARE_WORDS))
        publish.setToolTip(
            tr(
                "Choisis la période et la partie Powerplay ou BGS pour ce message. L’aperçu indique sa destination. "
                "Tu confirmes l’envoi dans l’aperçu."
            )
        )
        publish.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(publish)
        for scope, label in REPORT_MENU:  # le contenu de départ de l'aperçu, qui peut en changer
            action = QAction(tr(label), menu)
            action.triggered.connect(lambda _checked=False, s=scope: self.share(s))
            menu.addAction(action)
        publish.setMenu(menu)
        self.share_button = publish
        bar.addWidget(publish)
        self.report_button = QToolButton()
        self.report_button.setText(tr(REPORT_BUTTON_WORDS))
        self.report_button.setCheckable(True)
        self.report_button.setToolTip(tr(REPORT_BUTTON_TIP))
        self.report_button.toggled.connect(self.show_report_pane)
        bar.addWidget(self.report_button)
        self.legend_button = QToolButton()
        self.legend_button.setText("?")
        self.legend_button.setCheckable(True)
        self.legend_button.setToolTip(tr(LEGEND_TIP))
        self.legend_button.toggled.connect(self.show_legend)
        bar.addWidget(self.legend_button)
        # période, signature, heure du calcul ou erreur : une ligne qui dépend des données, coupée par « … » (entière en
        # infobulle) plutôt que d'élargir la fenêtre
        self.info = ElidedLabel("")
        self.info.setStyleSheet(theme.muted_style())
        bar.addWidget(self.info, 1)
        layout.addLayout(bar)
        self.origin_button = QToolButton()
        self.origin_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.origin_button.setToolTip(
            tr("Choisis le système concerné si tu le connais. Tu peux aussi laisser le gain sans attribution.")
        )
        self.origin_button.hide()
        layout.addWidget(self.origin_button)
        self.justice_button = QToolButton()
        self.justice_button.setText(tr("Justice et contrebande"))
        self.justice_button.setCheckable(True)
        self.justice_button.hide()
        layout.addWidget(self.justice_button)
        self.justice_detail = QTextBrowser()
        self.justice_detail.setAccessibleName(tr("Relevés privés de justice et de contrebande"))
        self.justice_detail.hide()
        self.justice_button.toggled.connect(self.justice_detail.setVisible)
        layout.addWidget(self.justice_detail)
        # trois tuiles (proposition 4.6) : « Mérites » porte aussi la sape, qu'une quatrième tuile répétait
        cards = FlowLayout(fill=True)
        self.card_merits = SummaryCard(
            tr("Mérites"),
            "merits",
            tr("Tes mérites Powerplay sur la période, par sorte ; clic : toutes les lignes"),
            actionable=True,
        )
        self.card_faction = SummaryCard(
            tr("BGS"),
            "faction",
            tr("Tes actions relevées pour toutes les factions ; clic : leur bilan BGS"),
            actionable=True,
        )
        self.card_targets = SummaryCard(
            tr("★ Cibles de l'escadron"),
            "targets",
            tr("Ton bilan dans les cibles d'escadron ; clic : la page Cibles de l'écran Stratégie"),
            actionable=True,
        )
        for card in (self.card_merits, self.card_faction, self.card_targets):
            card.setProperty(FLOW_SHRINK, True)
            cards.addWidget(card, 1)
        self.card_merits.clicked.connect(lambda _kind: self.set_filter(False))
        self.card_faction.clicked.connect(self.open_bgs)
        self.card_targets.clicked.connect(lambda _kind: self.open_strategy_page("targets"))
        self.invitation_text = QLabel("")
        self.invitation_text.setWordWrap(True)
        self.invitation = EmptyState("recapInvitation", self.invitation_text)
        self.invitation_button = self.invitation.add_action(
            tr(NO_SQUADRON_BUTTON), tr("Ouvrir les réglages de l’escadron"), self.main.show_squadron_settings
        )
        self.invitation.hide()
        self.invitation.setProperty(FLOW_SHRINK, True)
        cards.addWidget(self.invitation, 2)
        layout.addLayout(cards)
        self.mission_discovery = MissionDiscovery(lambda: self.bgs.open_missions(), page)
        layout.addWidget(self.mission_discovery)
        # un escadron sans cible : la tuile le dit, et un bouton mène au ciblage
        self.target_button = QPushButton(tr(NO_TARGET_BUTTON))
        self.target_button.clicked.connect(self.main.show_targeting)
        self.target_button.hide()
        # le filtre d'une tuile : une puce qui le dit et l'enlève
        self.filter_chip = QToolButton()
        self.filter_chip.setAutoRaise(True)
        self.filter_chip.setStyleSheet(theme.removable_chip_style())
        self.filter_chip.setToolTip(tr(FILTER_TIP))
        self.filter_chip.clicked.connect(lambda: self.set_filter(False))
        self.filter_chip.hide()
        chips = QHBoxLayout()
        chips.addWidget(self.target_button)
        self.followed_filter_button = QPushButton()
        self.followed_filter_button.clicked.connect(lambda: self.set_filter(True))
        self.followed_filter_button.hide()
        chips.addWidget(self.followed_filter_button)
        chips.addWidget(self.filter_chip)
        chips.addStretch(1)
        layout.addLayout(chips)
        self.table = QTableWidget(0, len(present.ACTIVITY_COLUMNS))
        self.table.setHorizontalHeaderLabels(present.activity_columns())
        for column, name in enumerate(present.activity_columns()):
            header_item = self.table.horizontalHeaderItem(column)
            if header_item is not None:
                help_text = present.activity_column_help(
                    column, self.engine.power, self.main.rules.control.counter_lag_minutes
                )
                header_item.setToolTip(help_text or name)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        # « Système » s'étire sur ce qui reste (`_fit_columns`), pas la date de la dernière action
        header.setStretchLastSection(False)
        header.sectionResized.connect(self._on_section_resized)
        # l'ordre du calcul d'abord : cibles d'escadron, ta puissance, la faction, ailleurs ; un en-tête le change
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.table.setCursor(Qt.CursorShape.PointingHandCursor)
        self.table.setToolTip(
            tr(
                "Ton bilan par système ; clic ou Entrée : la fiche du système dans l'écran Stratégie, son retour"
                " revient ici ; clic droit : le menu du système ; clic sur un en-tête : trier"
            )
        )
        self.table.cellClicked.connect(self.on_table_clicked)
        # le menu d'un système, le même dans toutes les listes ; Entrée ouvre, Ctrl+C copie
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        system_menu.install_list_keys(
            self.table,
            open_current=lambda: self.on_table_clicked(self.table.currentRow(), 0),
            copy_current=lambda: self.main._copy_name(self.row_name(self.table.currentRow())),
        )
        self.table.setItemDelegate(ElidingDelegate(self.table))  # cellule coupée : son texte entier en infobulle
        self._natural: list[int] = []
        self._has_uncertain_origins = False
        self._content: list[int] = []  # la largeur des cellules seules, sans l'en-tête
        self._column_fit_timer = QTimer(self)
        self._column_fit_timer.setSingleShot(True)
        self._column_fit_timer.timeout.connect(self._fit_columns_if_alive)
        self._table_viewport = self.table.viewport()
        self._table_viewport.installEventFilter(self)  # une autre largeur : les colonnes se réajustent
        # à droite du tableau, le rapport complet tel qu'il partirait sur Discord (la page « Ton bilan » de Stratégie
        # le montrait ; elle n'existe plus)
        self.report = QTextBrowser()
        self.report.setOpenLinks(False)
        self.report.setOpenExternalLinks(False)
        self.report.setToolTip(tr(REPORT_TIP))
        self.report_split = QSplitter(Qt.Orientation.Horizontal)
        self.report_split.addWidget(self.table)
        self.report_split.addWidget(self.report)
        self.report_split.setStretchFactor(0, 3)
        self.report_split.setStretchFactor(1, 2)
        self.report_split.setCollapsible(0, False)
        layout.addWidget(self.report_split, 1)
        # le volet se montre au bouton « Rapport » ; sans choix mémorisé, il s'ouvre au premier affichage si la place
        # le permet (`_show_report`)
        stored_report = self.main._ui_state(REPORT_KEY)
        self._report_chosen = stored_report in ("0", "1")
        self.report_button.setChecked(stored_report == "1")
        self.report.setVisible(stored_report == "1")
        # la légende du tableau et des signes, au bouton « ? » (proposition 4.6)
        self.legend = QWidget()
        legend = QVBoxLayout(self.legend)
        legend.setContentsMargins(0, 0, 0, 0)
        self.sign_legend = focus_qt.SignLegend(self.engine.power, self.main.rules.focus_bonus(self.engine.power, True))
        legend.addWidget(self.sign_legend)
        self.note = QLabel(present.activity_note(self.main.rules, self.engine.power))
        self.note.setWordWrap(True)
        theme.set_font(self.note, "caption")
        self.note.setStyleSheet(theme.muted_style())
        legend.addWidget(self.note)
        self.review_origins = QCheckBox(tr("Proposer de préciser l’origine des mérites en cas de doute"))
        self.review_origins.setChecked(self.main._ui_state("recap_review_origins") == "1")
        self.review_origins.toggled.connect(self._review_origins_changed)
        legend.addWidget(self.review_origins)
        self.glossary_button = QToolButton()
        self.glossary_button.setAutoRaise(True)
        self.glossary_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.glossary_button.setText(tr(GLOSSARY_LINK))
        self.glossary_button.clicked.connect(lambda: self.main.open_glossary())
        legend.addWidget(self.glossary_button, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.legend)
        shown = self.main._ui_state(LEGEND_KEY) == "1"
        self.legend_button.setChecked(shown)
        self.legend.setVisible(shown)
        self._clear_merits()

    # --- onglets ------------------------------------------------------------------------------------------------

    def current_tab(self) -> str:
        return TABS[self.subtabs.currentIndex()]

    def show_tab(self, key: str) -> None:
        """Show a known tab; existing merit shortcuts keep their original destination."""
        if key in TABS and self.current_tab() != key:
            self.subtabs.setCurrentIndex(TABS.index(key))

    def _tab_changed(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        self.main._persist(TAB_KEY, self.current_tab())
        if self.current_tab() == "sessions":
            self.cancel_pending_recap()
        self.check_generation()
        if self.current_tab() == "bgs":
            self.bgs.show_received()
        self.refresh_if_stale()

    def show_report_pane(self, shown: bool) -> None:
        """Le bouton « Rapport » : le volet du rapport à droite du tableau, ou le tableau seul ; ton choix se garde."""
        self.report.setVisible(shown)
        if not self._building_report:
            self._report_chosen = True
            self.main._persist(REPORT_KEY, "1" if shown else "0")
        if shown and not self._split_fitted:
            QTimer.singleShot(0, self, self._fit_report_split)

    def show_legend(self, shown: bool) -> None:
        self.legend.setVisible(shown)
        self.main._persist(LEGEND_KEY, "1" if shown else "0")

    # --- calcul -----------------------------------------------------------------------------------------------

    def period(self) -> str:
        return str(self.period_box.currentData() or "tick")

    def set_period(self, period: str) -> None:
        """Choisit la période du bilan (depuis un test, ou un autre écran)."""
        index = self.period_box.findData(contribution.parse_period(period))
        if index >= 0 and index != self.period_box.currentIndex():
            self.period_box.setCurrentIndex(index)

    def on_period_changed(self) -> None:
        self.main._persist("squad_period", self.period())
        self.stale = True
        if self.current_tab() == "sessions":
            self.invalidate_missions()
        else:
            self.refresh(force=True)
        strategy = getattr(self.main, "strategy_page", None)
        if strategy is not None:
            strategy.activity_changed()  # la tuile « Bilan » de l'écran Stratégie suit la période

    def mark_stale(self) -> None:
        self.stale = True
        self.sessions.mark_stale()

    def _clear_merits(self) -> None:
        """Discard the previous period’s rows, figures and actions without changing its filter preference."""
        self.data = None
        self._show_origins((), 0)
        self.justice_button.setChecked(False)
        self.justice_button.hide()
        self.justice_detail.clear()
        self.table.setRowCount(0)
        for widget in (
            self.card_merits,
            self.card_faction,
            self.card_targets,
            self.target_button,
            self.followed_filter_button,
            self.filter_chip,
            self.invitation,
        ):
            widget.hide()

    def _clear_reports(self) -> None:
        """Retire all interactive parts belonging to the previous receipt."""
        self.mission_discovery.clear()
        self.bgs_data = None
        self.report_configured = None
        self.personal_reports = {}
        self.report_data = None
        self.report_at = None
        self.report_lang = None
        self.report.clear()
        self.card_faction.setEnabled(False)
        self.bgs.begin_refresh()

    def invalidate_missions(self) -> None:
        """Retire access to a known invalidated snapshot without starting another reader."""
        self.cancel_pending_recap()
        self.stale = True
        self._recap_ticket += 1
        self._known_recap_generation = self.engine.recap_generation()
        self._clear_merits()
        self._clear_reports()
        status = tr("Les données ont changé. Le bilan sera recalculé à l'affichage ou avec Rafraîchir.")
        self.info.setText(status)
        self.bgs.status.setText(status)

    def check_generation(self) -> bool:
        """Compare the Engine's received context using RAM only."""
        if self._known_recap_generation == self.engine.recap_generation():
            return False
        self.invalidate_missions()
        return True

    def _current_recap_context(self) -> tuple[str, int, datetime | None]:
        period = self.period()
        return period, self.engine.recap_generation(), contribution.fixed_period_start(period, self.engine.clock())

    def refresh_if_stale(self) -> None:
        self.check_generation()
        if self.current_tab() == "sessions":
            self.sessions.refresh_if_stale()
        elif (
            self.stale
            or self._recap_context != self._current_recap_context()
            or time.monotonic() - self.computed_at > REFRESH_SECONDS
        ):
            self.refresh(force=True)

    def cancel_pending_recap(self) -> None:
        """Release the personal fact reader and let reentry request the selected period."""
        if self._recap_cancel is None:
            return
        self._recap_cancel.set()
        self._recap_cancel = None
        self._recap_ticket += 1
        self.stale = True
        if self.main.views is not None:
            self.main.views.discard("squad")

    def refresh(self, force: bool = False) -> None:
        """Le bilan de la période et son rapport, d'un seul calcul (`AppEngine.recap`), refait frais quand des
        journaux sont arrivés depuis le dernier ; l'onglet Sessions de minage a le sien."""
        if self.current_tab() == "sessions":
            self.sessions.refresh(force=True)
            return
        if not force and not self.stale:
            return
        context = self._current_recap_context()
        period, generation, start = context
        if self._recap_cancel is not None and self._recap_context == context:
            # A burst of refreshes must let the visible read finish. The next tick can pick up later events.
            self.stale = True
            return
        self.cancel_pending_recap()
        fresh = self.stale or force
        self.stale = False
        self.computed_at = time.monotonic()
        if self.data is not None:
            if (
                self.data["period"] != period
                or self._known_recap_generation != generation
                or start is not None
                and parse_timestamp(self.data["start"]) != start
            ):
                self._clear_merits()
        self.info.setText(tr("calcul…") + (" " + tr(LAST_RESULT) if self.data is not None else ""))
        self._clear_reports()
        self._recap_ticket += 1
        ticket = self._recap_ticket
        self._recap_cancel = cancel = threading.Event()
        self._recap_context = context

        def compute() -> tuple[int, str, int, Any]:
            try:
                return (
                    ticket,
                    period,
                    generation,
                    self.engine.recap_for_ui(
                        period, fresh=fresh, expected_generation=generation, cancelled=cancel.is_set
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - retain the failed request's identity
                return ticket, period, generation, exc

        self.main._request_view("squad", compute, self._receive_recap)

    def _receive_recap(self, result: Any) -> None:
        """Admit only the latest request, including failures of the same period."""
        if not (
            isinstance(result, tuple)
            and len(result) == 4
            and type(result[0]) is int
            and type(result[2]) is int
            and result[0] == self._recap_ticket
            and result[1] == self.period()
        ):
            return
        self._recap_cancel = None
        if result[2] != self.engine.recap_generation():
            self.invalidate_missions()
            return
        if self._recap_context != self._current_recap_context():
            self.invalidate_missions()
            if exposed(self.main.tabs, self) and self.current_tab() != "sessions" and not self.main.isMinimized():
                self.refresh_if_stale()
            return
        value = result[3]
        if isinstance(value, dict):
            mission = value.get("mission_factions")
            bgs = value.get("bgs_factions")
            if not isinstance(mission, dict) or not isinstance(bgs, dict):
                self.invalidate_missions()
                return
            identity = mission.get("identity")
            facts = mission.get("facts")
            if not isinstance(identity, dict) or not isinstance(facts, dict):
                self.invalidate_missions()
                return
            if identity.get("generation") != result[2] or facts.get("period") != result[1]:
                self.invalidate_missions()
                return
            if (
                bgs.get("identity") != identity
                or not isinstance(bgs.get("facts"), dict)
                or bgs["facts"].get("period") != result[1]
                or value.get("identity") != identity
            ):
                self.invalidate_missions()
                return
        self.apply(value)

    def apply(self, result: Any) -> None:
        if isinstance(result, Exception):
            status = tr("calcul impossible : {0}").format(result)
            self.info.setText(status + (" " + tr(LAST_RESULT) if self.data is not None else ""))
            self.bgs.show_error(result)
            return
        if not isinstance(result, dict) or result.get("period") != self.period():
            return  # le bilan d'une autre période, choisie entre-temps : le suivant arrive
        try:
            if set(result) != {
                "period",
                "activity",
                "computed_at",
                "identity",
                "bgs_factions",
                "mission_factions",
                "personal_reports",
            }:
                raise ValueError("Incompatible received Recap")
            data = result["activity"]
            bgs_snapshot, mission_snapshot = result["bgs_factions"], result["mission_factions"]
            bgs_factions.validate(bgs_snapshot)
            bgs_missions.overview(mission_snapshot, lang=i18n.interface())
            if not isinstance(mission_snapshot.get("report_lang"), i18n.Lang):
                raise ValueError("Missing received mission-report language")
            documents = result["personal_reports"]
            if not isinstance(documents, dict) or set(documents) != set(share.PERSONAL_KINDS):
                raise ValueError("Missing received personal parts")
            for part in share.PERSONAL_KINDS:
                personal_report_context(
                    documents[part], part=part, identity=result["identity"], computed_at=result["computed_at"]
                )
            bgs_context = documents["bgs"]
            if (
                bgs_snapshot["facts"]["period"] != self.period()
                or bgs_snapshot["identity"]["generation"] != self.engine.recap_generation()
                or bgs_snapshot["identity"] != mission_snapshot["identity"]
                or bgs_snapshot["identity"] != result["identity"]
                or any(
                    bgs_snapshot["facts"][key] != data[key]
                    or bgs_snapshot["facts"][key] != mission_snapshot["facts"][key]
                    for key in ("period", "start", "end")
                )
                or bgs_snapshot["computed_at"] != result["computed_at"]
                or bgs_snapshot["computed_at"] != mission_snapshot["computed_at"]
                or bgs_snapshot["report_lang"].code != bgs_context["report_lang"].code
                or bgs_snapshot["report_lang"].code != mission_snapshot["report_lang"].code
            ):
                raise ValueError("Incompatible received BGS context")
        except (ValueError, KeyError, TypeError):
            self.invalidate_missions()
            return
        self.data = data
        self._show_origins(data.get("private_origins", ()), result["identity"]["generation"])
        law = data.get("private_law")
        self.justice_button.setVisible(bool(law))
        if not law:
            self.justice_button.setChecked(False)
        self.justice_detail.setPlainText(justice.describe(law, i18n.interface()) if law else "")
        self.bgs_data = bgs_snapshot
        self.personal_reports = documents
        self.report_configured = bgs_context["configured"]
        self.report_data = bgs_context["payload"]
        self.report_lang = bgs_context["report_lang"]
        self.report_at = result["computed_at"]
        self._known_recap_generation = result["identity"]["generation"]
        self.mission_discovery.clear()
        self.bgs.receive(
            data,
            self.report_at,
            self.report_lang,
            mission_snapshot,
            bgs_snapshot,
            self.report_configured,
            personal_context=bgs_context,
        )
        self.card_faction.setEnabled(True)
        ui = i18n.interface()
        # les tuiles et la ligne de la période dans la langue de l'interface (le rapport Discord garde la sienne)
        start, end = parse_timestamp(str(data["start"])), parse_timestamp(str(data["end"]))
        local_start, local_end = start.astimezone(), end.astimezone()
        signature = data.get("signature")
        self.info.setText(
            tr("du {0} au {1}").format(
                ui.day_month(local_start) + f" {local_start:%H:%M}", ui.day_month(local_end) + f" {local_end:%H:%M}"
            )
            + " · "
            + (tr("signé « {0} »").format(signature) if signature else tr("rapport non signé"))
        )
        computed = result.get("computed_at")
        if computed:
            moment = parse_timestamp(str(computed)).astimezone()
            self.info.setText(self.info.text() + " · " + tr(COMPUTED_WORDS).format(f"{moment:%H:%M}"))
        totals, targets = data["totals"], data["targets"]
        merits = totals["merits"]
        parts = totals.get("share") or {}
        # « Mérites » : chaque sorte et ses points, puis tes parts des trois sortes (renfort, sape, acquisition), puis
        # les jours ciblés que les compteurs proposent (la tuile « Sape » les disait ; elle répétait le reste)
        lines = [present.merits_text(merits, totals["cp"], control_units=True) or tr("aucun sur la période")]
        for kind in ("reinforcement", "undermining", "acquisition"):
            line = track_view_total(parts, kind)
            if line:
                lines.append(line)
        proposals = focus_proposals(data)
        for power, found in proposals.items():
            warn = theme.color("warn")
            text = html.escape(focus.summary_text(found, i18n.interface(), sheet=True, power=power), quote=False)
            lines.append(f'<span style="color:{warn}">{text}</span>')
        self.card_merits.show_values(tr("Mérites"), _num(totals["total_merits"]), lines)
        # tes parts sont une estimation : la tuile le dit, avec le taux appliqué (`tracking.estimate_text`)
        estimates = track_view.share_estimates(parts)
        hint = self.card_merits.hint
        self.card_merits.setToolTip("\n".join([hint, *estimates]) if estimates else hint)
        faction = data.get("faction")
        # agents de puissance abattus dans sa juridiction : neutres ; ses vaisseaux et sa police : couleur du danger
        danger = theme.color("danger")
        work = share.work_html(totals["faction"], faction, danger, ui)
        up = totals["faction"]["influence_up"]
        if bgs_snapshot is None:
            self.card_faction.show_values(
                str(faction or tr("Faction")),
                ui.ntr(*FACTION_VALUE, up if type(up) is int else 2).format(present._direct_count_text(up))
                if up
                else "-",
                [
                    work
                    or (
                        tr("Aucune action relevée pour cette faction sur la période.")
                        if faction
                        else tr("aucune faction suivie")
                    )
                ],
            )
        if bgs_snapshot is not None:
            count = len(bgs_snapshot["facts"]["factions"])
            overview = bgs_factions.overview(bgs_snapshot, lang=ui)
            self.card_faction.show_values(
                tr("BGS"),
                ui.ntr("{0} faction", "{0} factions", count).format(bgs_recap._number(count, ui)),
                [html.escape(text) for text in (overview[1:] if len(overview) > 1 else overview)],
            )
        if hasattr(self, "followed_filter_button"):
            self.followed_filter_button.setVisible(bool(faction))
            self.followed_filter_button.setText(tr("Travail pour {0}").format(faction or ""))
        squad = next((g["systems"] for g in data["groups"] if g["key"] == "squad"), [])
        idle = data.get("idle_targets") or []
        if squad or idle:
            lines = [
                present.merits_text(targets["merits"], targets["cp"], control_units=True)
                or tr("aucun mérite dans les cibles")
            ]
            targets_work = share.work_html(targets["faction"], faction, danger, ui)
            if targets_work:
                lines.append(targets_work)
            if idle:
                lines.append(tr("sans action de ta part : ") + ", ".join(html.escape(str(t["name"])) for t in idle[:6]))
            value = tr("{0} sur {1}").format(
                present.integer_text(len(squad)), present.integer_text(len(squad) + len(idle))
            )
        else:
            lines, value = [tr(NO_TARGET_TEXT)], "-"
        self.card_targets.show_values(tr("★ Cibles de l'escadron"), value, lines)
        self._show_invitations(faction, bool(squad or idle))
        self._show_report()
        self._fill(data)

    def _review_origins_changed(self, enabled: bool) -> None:
        self.main._persist("recap_review_origins", "1" if enabled else "0")
        choices = (self.data or {}).get("private_origins", ())
        self._show_origins(choices, self._known_recap_generation)

    def _show_origins(self, choices: tuple, generation: int) -> None:
        """Keep review actions local to this received period. Never offer an unvisited system."""
        previous = self.origin_button.menu()
        if previous is not None:
            previous.close()
            self.origin_button.setMenu(None)
            previous.deleteLater()
        choices = tuple(item for item in choices if not item.automatic) if self.review_origins.isChecked() else ()
        self.origin_button.setVisible(bool(choices))
        if not choices:
            return
        pending = sum(item.selected is None and item.stored is None for item in choices)
        self.origin_button.setText(
            tr("Origine des mérites à confirmer ({0})").format(pending) if pending else tr("Origine des mérites")
        )
        menu = QMenu(self.origin_button)
        self.origin_button.setMenu(menu)
        for choice in choices:
            stamp = i18n.interface().date_time(parse_timestamp(choice.at).astimezone(), seconds=True)
            status = dict(choice.options).get(choice.selected, tr("origine incertaine"))
            amount = present._merits_total_words(choice.merits, _num(choice.merits))
            group = menu.addMenu(f"{stamp} · {amount} · {status}".replace("&", "&&"))
            options = [
                (key, tr("Gain local à {0}").format(name) if key == choice.local else name)
                for key, name in choice.options
            ]
            options.append((None, tr("Origine incertaine ou dépôt mixte")))
            for address, label in options:
                action = group.addAction(label.replace("&", "&&"))
                action.setCheckable(True)
                action.setChecked(choice.selected == address)
                action.setEnabled(choice.stored is None or choice.selected != address)
                action.triggered.connect(
                    lambda _checked, item=choice, target=address: self.engine.confirm_merit_origin(
                        item, target, generation
                    )
                )

    def _show_invitations(self, faction: str | None, has_targets: bool) -> None:
        """Explain the current profile while preserving the period’s recorded targets and BGS activity."""
        profile = self.engine.squadron() or {}
        squadron = present.default_target_kind(profile) == "squad"
        offer = not squadron and not faction and not has_targets
        self.invitation.setVisible(offer)
        if offer:
            absent = bool(profile.get("declared_absent_at"))
            self.invitation.set_heading(tr("Sans escadron") if absent else tr("Escadron non renseigné"))
            self.invitation_text.setText(
                tr(
                    "Tes mérites et tes actions BGS figurent dans ce bilan. "
                    "Une adhésion relevée dans tes journaux mettra ton profil à jour."
                )
                if absent
                else tr(
                    "Ton bilan BGS couvre aussi les factions extérieures à ton escadron. "
                    "Tu peux renseigner ton escadron pour ses cibles."
                )
            )
            self.invitation_button.setVisible(not absent)
        self.card_merits.show()
        self.card_faction.setVisible(self.bgs_data is not None or bool(faction))
        self.card_targets.setVisible(squadron or has_targets)
        self.target_button.setVisible(squadron and not has_targets)

    def _show_report(self) -> None:
        """Render both received personal parts and preserve the current reading position."""
        if not self.personal_reports:
            self.report.clear()
            return
        bar = self.report.verticalScrollBar()
        position = bar.value()
        sections = []
        for part in share.PERSONAL_KINDS:
            document = self.personal_reports[part]
            label = share.destination_label(document["kind"], i18n.interface())
            language = document["report_lang"]
            sections.append(
                "<h2>"
                + html.escape(label)
                + "</h2><p>"
                + html.escape(tr("Destination : {0}").format(label))
                + " · "
                + html.escape(tr(terms.LANGUAGE_WORDS[language.code]))
                + "</p>"
                + share.preview_html(document["payload"], now=parse_timestamp(document["computed_at"]), lang=language)
            )
        self.report.setHtml(rich("<hr>".join(sections)))
        bar.setValue(min(position, bar.maximum()))
        if not self._report_chosen and self.isVisible():
            # premier affichage sans choix mémorisé : le volet s'ouvre si le Bilan a la place (sans en faire ton choix)
            self._building_report = True
            self.report_button.setChecked(self.width() >= REPORT_OPEN_WIDTH)
            self._building_report = False
            self._report_chosen = True
        if self.report.isVisible() and not self._split_fitted:
            QTimer.singleShot(0, self, self._fit_report_split)

    def _fit_report_split(self) -> None:
        """Le volet ouvert la première fois sans partage mémorisé : le tableau prend ce qu'il demande, le rapport le
        reste (au moins REPORT_MIN_WIDTH). Ensuite, c'est ton partage qui vaut."""
        if self._split_fitted or "recap_report" in getattr(self.main, "restored_splitters", ()):
            self._split_fitted = True
            return
        total = self.report_split.width()
        if total < 200:
            return
        self._split_fitted = True
        wanted = sum(self._natural) + self.table.verticalScrollBar().sizeHint().width() + 4
        table = max(min(wanted, total - REPORT_MIN_WIDTH), total // 2)
        self.report_split.setSizes([table, total - table])

    # --- le tableau -------------------------------------------------------------------------------------------

    def open_bgs(self, _kind: str = "faction") -> None:
        """Open the population counted by the global BGS card."""
        if getattr(self, "bgs_data", None) is None:
            self.set_filter(True)  # Preserve callers supplying only the historical activity shape.
            return
        if self.check_generation():
            return
        self.show_tab("bgs")
        self.bgs.mode_box.setCurrentIndex(self.bgs.mode_box.findData("all"))
        self.bgs.all_factions.faction_box.setCurrentIndex(0)

    def set_filter(self, faction: bool) -> None:
        """Le clic sur une tuile : « Mérites », toutes les lignes ; « Faction », les seules lignes où tu as travaillé
        pour la faction suivie, avec une puce qui le dit et l'enlève (un chiffre mène à sa liste)."""
        if faction and not (self.data or {}).get("faction"):
            return
        self.faction_filter = faction
        self._apply_filter()

    def _apply_filter(self) -> None:
        faction = (self.data or {}).get("faction")
        on = self.faction_filter and bool(faction)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            worked = bool(item is not None and item.data(Qt.ItemDataRole.UserRole + 1))
            self.table.setRowHidden(row, on and not worked)
        self.filter_chip.setText(tr(FILTER_WORDS).format(faction or "") if on else "")
        self.filter_chip.setVisible(on)

    def _fill(self, data: dict[str, Any]) -> None:
        self.table.setSortingEnabled(False)
        rows = present.activity_rows(data)
        self._has_uncertain_origins = any(
            system.get("possible_origins") for group in data.get("groups") or [] for system in group["systems"]
        )
        self.table.setRowCount(len(rows))
        for row, entry in enumerate(rows):
            for column, (text, key, *more) in enumerate(entry["cells"]):
                item = SortItem(str(text), key)
                if more and more[0]:
                    item.setToolTip(str(more[0]))  # « Ta part » : chaque part en entier
                if column == 0 and entry.get("address") is not None:
                    # l'adresse voyage en texte : un id64 déborde l'entier de 32 bits des variants Qt
                    item.setData(Qt.ItemDataRole.UserRole, str(entry["address"]))
                    item.setData(Qt.ItemDataRole.UserRole + 1, bool(entry.get("faction_work")))
                if column in present.ACTIVITY_NUMERIC:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, column, item)
        self.table.setSortingEnabled(True)
        self._apply_filter()
        self._apply_pending_select()  # revenu d'une fiche pendant le calcul : la ligne d'où tu l'avais ouverte
        self._pending_select = None  # une ligne disparue du bilan n'est plus attendue
        self._fitting = True
        try:
            self.table.resizeColumnsToContents()
        finally:
            self._fitting = False
        # la largeur du contenu, pas celle qu'une colonne a prise à une autre taille de fenêtre
        header = self.table.horizontalHeader()
        self._content = [self.table.sizeHintForColumn(column) for column in range(self.table.columnCount())]
        self._natural = [
            max(self._content[column], header.sectionSizeHint(column)) for column in range(self.table.columnCount())
        ]
        self._fit_columns()

    def _on_section_resized(self, index: int, _old: int, new: int) -> None:
        """Une colonne élargie ou resserrée à la main garde ta largeur, d'un calcul à l'autre (le tableau ne la refait
        plus sous ta main)."""
        if not self._fitting and new > 0:
            self._manual[index] = new

    def _fit_columns_if_alive(self) -> None:
        """Skip deferred layout if the page, table or viewport no longer exists."""
        if not isValid(self) or not isValid(self.table):
            return
        if isValid(self._table_viewport):
            self._fit_columns()

    def _fit_columns(self) -> None:
        """Toutes les colonnes dans la largeur du tableau tant que c'est possible : les en-têtes de chiffres plus
        larges que leurs chiffres cèdent d'abord leur place, puis les colonnes de texte se resserrent, les plus larges
        d'abord (`fit.fit_widths`) ; ce qui reste va à « Système ». Une colonne réglée à la main garde ta largeur."""
        natural = list(self._natural)
        available = self.table.viewport().width()
        if not natural or len(natural) != self.table.columnCount() or available < 200:
            return
        header = self.table.horizontalHeader()
        # « Ta part » est un texte (« 23 % de la déstabilisation, ≈ 1 000 pts pas encore relevés ») ; la date, non
        last = len(natural) - 1
        text = [column not in present.ACTIVITY_NUMERIC and column != last for column in range(len(natural))]
        heads = [header.sectionSizeHint(column) for column in range(len(natural))]
        content = self._content if len(self._content) == len(natural) else natural
        caps = [min(w, max(heads[c], TEXT_WIDTH)) if text[c] else w for c, w in enumerate(natural)]
        # les chiffres ne se coupent jamais, leur en-tête si (son nom entier en infobulle)
        floors = [
            min(w, max(heads[c], TEXT_FLOOR)) if text[c] else min(w, max(content[c], NUMBER_FLOOR))
            for c, w in enumerate(natural)
        ]
        if self._has_uncertain_origins:
            # The first column holds both the amount and the candidate systems for these rows.
            floors[0] = caps[0]
        share = present.SHARE_COLUMN_INDEX
        floors[share] = min(natural[share], max(floors[share], min(content[share], SHARE_TEXT_FLOOR)))
        caps[share] = max(caps[share], floors[share])
        for column, width in self._manual.items():  # ta largeur, ni plus ni moins
            if 0 <= column < len(natural):
                natural[column] = caps[column] = floors[column] = width
        # d'abord les en-têtes de chiffres plus larges que leurs chiffres (« Reinforcement » pour « 2 278 ») : un mot
        # d'en-tête coupé, son nom en infobulle, plutôt que ta part coupée dans sa cellule
        # (par un plafond commun, les plus larges d'abord : jamais un seul en-tête coupé à trois lettres)
        over = sum(natural) - available
        numbers = [c for c in range(len(natural)) if not text[c] and c not in self._manual]
        if over > 0 and numbers:
            total = sum(natural[c] for c in numbers)
            lowered = lower_ceiling([natural[c] for c in numbers], [floors[c] for c in numbers], total - over)
            for column, width in zip(numbers, lowered, strict=True):
                natural[column] = caps[column] = width
        widths = fit_widths(natural, available, preferred=caps, minimum=floors)
        spare = available - sum(widths)
        if spare > 0 and 0 not in self._manual:
            widths[0] += spare  # « Système » prend ce qui reste
        self._fitting = True
        try:
            for column, width in enumerate(widths):
                if self.table.columnWidth(column) != width:
                    self.table.setColumnWidth(column, width)
        finally:
            self._fitting = False

    def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - API Qt
        if event.type() == QEvent.Type.Resize and watched is self._table_viewport:
            if event.size().width() != event.oldSize().width() and isValid(self._column_fit_timer):
                self._column_fit_timer.start(0)  # hors de l'événement
        return super().eventFilter(watched, event)

    def row_address(self, row: int) -> int | None:
        item = self.table.item(row, 0)
        if item is None or not item.data(Qt.ItemDataRole.UserRole):
            return None
        return int(item.data(Qt.ItemDataRole.UserRole))

    def row_name(self, row: int) -> str | None:
        """Le nom du système d'une ligne, sans la marque de cible qui le précède."""
        item = self.table.item(row, 0)
        if item is None:
            return None
        text = item.text()
        for mark in ("★", "☆"):
            text = text.removeprefix(f"{mark} ")
        return text or None

    def on_table_clicked(self, row: int, _column: int) -> None:
        """La fiche du système, dans l'écran Stratégie : la même que depuis une carte du tableau de bord (D173), par le
        seul chemin (`MainWindow.open_system`) : son retour revient ici, sur cette ligne."""
        address = self.row_address(row)
        if address is None:
            return
        self.main.open_system(address, self.row_name(row), facet="powerplay")

    def _table_menu(self, position: Any) -> None:
        """Le clic droit sur une ligne : le menu commun d'un système."""
        menu = self.table_menu(self.table.rowAt(position.y()))
        if menu is not None:
            menu.exec(self.table.viewport().mapToGlobal(position))

    def table_menu(self, row: int) -> QMenu | None:
        """Le menu commun d'une ligne (`system_menu`) ; None hors d'une ligne de système."""
        address = self.row_address(row)
        if address is None:
            return None
        self.table.selectRow(row)
        cards = self.main.strategy_page.cards_of(address)
        return system_menu.system_menu(
            self.main, address, self.row_name(row) or "", facet="powerplay", cards=cards, parent=self.table
        )

    # --- navigation ----------------------------------------------------------------------------------------------

    def location(self) -> navigation.Location:
        """L'onglet, la ligne choisie et le défilement : ce que le retour d'une fiche rétablit."""
        if self.current_tab() == "sessions":
            return self.sessions.location()
        if self.current_tab() == "bgs":
            return self.bgs.location()
        row = self.table.currentRow()
        return navigation.Location(
            "squad",
            address=self.row_address(row),
            name=self.row_name(row),
            scroll=self.table.verticalScrollBar().value(),
        )

    def restore(self, location: navigation.Location) -> None:
        """Revient à l'onglet et sur la ligne d'où tu as ouvert une fiche (par son adresse : le bilan a pu se
        recalculer)."""
        if location.page == "sessions":
            self.show_tab("sessions")
            self.sessions.restore(location)
            return
        if location.page == "bgs":
            self.show_tab("bgs")
            self.bgs.restore(location)
            return
        self.show_tab("merits")
        self._pending_select = (location.address, location.scroll)
        self._apply_pending_select()

    def _apply_pending_select(self) -> None:
        if self._pending_select is None:
            return
        address, scroll = self._pending_select
        self.table.verticalScrollBar().setValue(scroll)
        if address is None:
            self._pending_select = None
            return
        for row in range(self.table.rowCount()):
            if self.row_address(row) == address:
                self._pending_select = None
                self.table.selectRow(row)
                item = self.table.item(row, 0)
                if item is not None:
                    self.table.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)
                return

    def open_strategy_page(self, kind: str) -> None:
        """Une page du tableau de bord de l'écran Stratégie (les cibles)."""
        self.main.tabs.setCurrentWidget(self.main.strategy_page)
        self.main.strategy_page.open_table(kind)

    # --- partage ----------------------------------------------------------------------------------------------

    def share(self, scope: str) -> None:
        """L'aperçu de ton rapport personnel sur la période de l'écran, le même que depuis l'écran Stratégie : il
        choisit sa période et son contenu pour ce message seulement, sans changer celle de l'écran."""
        open_report_preview(self, self.period(), scope)


def install(window: MainWindow, add_screen: Callable[[str, QWidget], Any]) -> SquadPage:
    """Crée l'écran et l'ajoute à la fenêtre, sous le nom que lui donne `present.SCREENS`."""
    page = SquadPage(window)
    add_screen("squad", page)
    return page
