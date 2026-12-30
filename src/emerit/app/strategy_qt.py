# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Écran « Stratégie » de la fenêtre : tableau de bord en cartes et fiche d'un système (décision D150).

Le calcul vit dans `emerit.strategy` (sans Qt, testé seul) et passe par le moteur ; ce module ne fait que l'afficher :
une rangée de synthèses, puis des sections de cartes (urgent, moyen terme). Un clic sur une carte ouvre la fiche du
système — pourquoi il compte, que faire, ses courbes Powerplay et d'influence — et un bouton ramène au tableau.

La tuile « Bilan » (décision D161) montre ce que tu as fait sur la période, lu de tes journaux par
`emerit.contribution` : calculée à part, elle ne rejoint jamais ce que l'écran partage (synthèses, cartes, alertes,
rapports), et sa page « Ton bilan » montre à côté du tableau le rapport tel qu'il partirait sur le webhook Bilan.
"""

from __future__ import annotations

import copy
import html
import itertools
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QHelpEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QTableWidget,
    QTextBrowser,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from emerit import contribution, daily_report, i18n, share, strategy, strategy_follow, terms
from emerit.app import (
    card_view,
    focus_qt,
    navigation,
    navigation_trace,
    present,
    strategy_bar,
    strategy_board,
    system_menu,
    theme,
    track_view,
    units,
)
from emerit.app.card_view import CARD_AGE_WORDS
from emerit.app.charts_qt import (  # noqa: F401 - axis_ticks et axis_label : l'API de D183, gardée ici
    CHART_MIN_HEIGHT,
    HLine,
    LineChart,
    Series,
    axis_label,
    axis_ticks,
    build_series,
    sync_margins,
)
from emerit.app.engine import PublicDestination, PublicDestinationChanged, RecapSuperseded
from emerit.app.fit import (
    ElidedLabel,
    FlowLayout,
    bounded_resize,
    pair,
    rich,
)
from emerit.app.rules_qt import GLOSSARY_LINK
from emerit.app.settings_view import PREVIEW_LANGUAGE_WORDS
from emerit.app.strategy_tables import StrategyTable, TargetsTable
from emerit.app.tab_workspace import exposed
from emerit.app.tables_qt import SortItem  # noqa: F401 - la classe de tri du tableau commun, aussi pour le Bilan
from emerit.candidates import CandidateSelectionChanged
from emerit.i18n import N_, Nn_, tr
from emerit.msg import say
from emerit.powerplay import parse_timestamp
from emerit.rules import StrategyRules
from emerit.strategy import TARGET_LABELS, TARGET_MARKS

if TYPE_CHECKING:
    from emerit.app.qt import MainWindow
    from emerit.app.squad_qt import SquadPage

log = logging.getLogger(__name__)
REFRESH_SECONDS = 60.0  # le tableau se recalcule au plus une fois par minute quand l'écran est ouvert
PUBLIC_DESTINATION_CHANGED = N_("Rouvre l’aperçu pour confirmer le salon {0} et sa langue avant d’envoyer.")
# les tuiles de la faction et des cibles, dans la langue de la fenêtre
FACTION_PRESENT_WORDS = N_("présente dans {0} systèmes, en contrôle {1}")
FACTION_CONFLICTS_WORDS = N_("conflits : {0} en cours ({1}–{2} jours), {3} en attente")
FACTION_RISKS_WORDS = N_("risques de retrait {0} · sources d’expansion possibles {1}")
FACTION_MEAN_WORDS = N_("influence moyenne : {0}")
FACTION_HISTORY_WORDS = N_("historique : {0} j")
FACTION_NO_HISTORY_WORDS = N_("historique en cours de constitution")
URGENCIES_WORDS = Nn_("{0} urgence", "{0} urgences")
NOTHING_URGENT_WORDS = N_("rien d'urgent")
NO_FACTION_WORDS = N_("Renseigne la faction de ton escadron ({0}) ou tape-la ici en haut.")
# sans cible, la rangée « Tes cibles » dit comment en poser une : « + Cible… » de la barre (le champ d'avant D214), ou
# « ★ ▾ » d'une carte
NO_TARGET_WORDS = N_("Cible un système : « + Cible… », ou « ★ ▾ » sur une carte.")
# la rangée « Tes cibles » de Maintenant
TARGETS_ROW_WORDS = N_("Tes cibles ★ ☆")
TARGETS_ALL_WORDS = N_("Toutes ({0}) ›")
TARGET_YOU_WORDS = N_("toi, {0} : {1}")
TARGET_YOU_NOTHING_WORDS = N_("toi, {0} : rien ici")
# la carte (ses lignes : `card_view`) : un relevé passe pour ancien au-delà de `stale_hours`, celui
# du fichier de règles que l'écran lui donne (le défaut des règles sinon) ; ses deux boutons et l'air après la priorité
STALE_HOURS = StrategyRules().stale_hours
PRIORITY_GAP = 8
MENU_BUTTON_WORDS = "★ ▾"
MENU_TIP = N_("Le menu du système : cible d'escadron ★ ou perso ☆, copier le nom, partager sur Discord")
COPY_TIP = N_("copie le nom du système, à coller dans la carte de la galaxie")
CARD_TIP = N_("Clic : fiche du système. Clic droit : le menu du système (cible, copier, partager).")


def _say(value: Any) -> str:
    """Un texte de Stratégie (un message de carte, de page) dans la langue de la fenêtre et ses termes d'affichage."""
    return say(value, units.control_units(i18n.interface()), terms.language())


def _merits_words(system: dict[str, Any]) -> str:
    """Format merits and control points for the chosen recap period."""
    ui = i18n.interface()
    return share.merits_line(
        system.get("merits") or {}, system.get("cp") or {}, ui, display=True, numbers=ui, control_units=True
    )


# les rayons proposés (AL) ; None : partout. Ils vivent dans `strategy` (sans Qt), que les envois Discord partagent ;
# leurs libellés se traduisent (`radius_label`)
RADIUS_CHOICES = strategy.RADIUS_CHOICES
ALL_POWERS_WORDS = N_("toutes")
# décision 8 : les filtres de l'écran ne gouvernent plus ce qui part ; leurs infobulles le disent
DISCORD_OWN_WORDS = N_("Les alertes et rapports Discord ont leur propre réglage ({0}).")
# décision 9 : l'invitation quand aucun escadron n'est reconnu (ni dans tes journaux ni saisi dans Réglages ›
# Escadron), aux menus des cibles et sur « ★ Escadron » ; la barre d'état la répète après une Entrée
NO_SQUADRON_TIP = N_(
    "Aucun escadron reconnu : renseigne-le dans {0} ; une cible d'escadron n'a de sens que partagée"
    " dans les messages Discord Powerplay"
)
SQUAD_TIP = N_("Cible d'escadron : partagée dans les messages Discord Powerplay")
# l'infobulle de la tuile Cycle quand le périmètre Discord diffère de celui de l'écran (décision 8)
DISCORD_SCOPE_TIP = N_("Alertes et rapports Discord : {0} · rythme de la déstabilisation mesuré sur {1} h ({2}).")
PERSONAL_BY_DEFAULT_WORDS = N_(
    "{0} est une cible perso (☆). Renseigne ton escadron dans {1} pour créer des cibles ★ par défaut."
)
POWERS_COUNT_WORDS = N_("{0} puissances")
# la barre
PERIMETER_TIP = N_(
    "Le périmètre de l'écran : la faction mineure suivie (BGS, celle de ton escadron par défaut) et les adversaires"
    " dont les listes d'attaque montrent les systèmes (aucun coché : tous). Clic : l'encart, rien ne change avant"
    " « Appliquer »."
)
LOOKING_TIP = N_("Il change ce que l'écran calcule, jamais ce qui part sur Discord ({0}).")
PACE_LABEL_WORDS = N_("Rythme mesuré sur")
ADD_TARGET_WORDS = N_("+ Cible…")
ADD_TARGET_TIP = N_(
    "Une cible est toujours montrée, relevée en priorité auprès de Spansh et suivie par l'historique des factions, où"
    " qu'elle soit. Cible d'escadron (★) : partagée dans les messages Discord Powerplay. Cible perso (☆) : jamais"
    " partagée."
)
DIGEST_WORDS = N_("Point de situation {0}…")
REPORT_WORDS = N_("Ton rapport personnel…")
COMPUTED_WORDS = N_("calculé {0}")  # « calculé il y a 3 min »
# les sous-onglets de l'écran, mémorisés d'un lancement à l'autre ; l'écran d'ouverture choisit
# Maintenant (décision 14)
SUBTABS = ("now", "plan", "targets", "tick", "power", "faction")
BOARD_TABS = ("now", "plan")
SUBTAB_KEY = "strategy_tab"
SUBTAB_LABELS = {
    "now": N_("Maintenant"),
    "plan": N_("Plan"),
    "targets": N_("Cibles"),
    "tick": N_("Au tick"),
    "power": N_("Puissance"),
    "faction": N_("Faction"),
}
SUBTAB_TIPS = {
    "now": N_("Ce qui presse avant le tick du jeudi : à défendre, à vérifier sur place, à faire tomber, à acquérir"),
    "plan": N_("Ce qui se prépare : à consolider, les attaques à préparer, la faction à consolider ou à étendre"),
    "targets": N_("Tes cibles d'escadron ★ et perso ☆, la plus grave d'abord"),
    "tick": N_("Ce qui changerait jeudi au rythme actuel"),
    "power": N_("Tous les systèmes de ta puissance relevés depuis le tick"),
    "faction": N_("Tous les systèmes de la faction suivie"),
}
COUNTED_TAB_WORDS = N_("{0} {1}")  # « Cibles 5 », « Au tick 23 »
# la ligne d'état de Maintenant (← la tuile Cycle)
STATUS_TICK_WORDS = N_("Cycle {0} · tick PP jeudi {1} UTC ({2} chez toi), dans {3}")
DATA_WORDS = N_("données : {0} systèmes sur {1} observés ce cycle, {2} depuis 24 h")
DATA_NONE_WORDS = N_("données : {0} systèmes sur {1} observés ce cycle, aucun depuis 24 h")
DISTANCES_WORDS = N_("distances depuis {0}")
# le libellé d'action des tuiles réduites : la page qu'elles ouvrent
ALL_MINE_WORDS = N_("Tous tes systèmes ›")
POWER_UNSET = N_("Puissance non renseignée")
CHOOSE_POWER = N_("Choisir ma puissance")
ALL_FACTION_WORDS = N_("Tous ses systèmes ›")
SEE_RECAP_WORDS = N_("Ton bilan ›")
# page « Ton bilan » : l'aperçu du rapport garde au moins cette largeur quand le tableau prend celle qu'il demande
REPORT_MIN_WIDTH = 400
FACTION_EDIT_MIN = 180  # le champ de la faction suivie, même quand son texte d'aide est court
HELP_TEXT = N_(
    "Tableau de bord Powerplay et BGS : ce qui presse avant le tick du jeudi (07:00 UTC), puis ce qui se prépare."
    " Clique une carte pour sa fiche. Les seuils sont des hypothèses de travail tirées des sources communautaires,"
    " dans [powerplay.control] et [strategy] du fichier de règles."
)


class ClickableFrame(QFrame):
    """Un cadre qui réagit au clic gauche où qu'il tombe : ses étiquettes laissent passer la souris, et c'est le cadre
    qui prend l'appui puis le relâchement (un texte riche pouvait sinon garder le relâchement pour lui). Ses boutons,
    eux, reçoivent leurs clics (⧉, « ★ ▾ », « + n raisons » n'ouvrent pas la fiche)."""

    def _let_clicks_through(self) -> None:
        for label in self.findChildren(QLabel):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def tip_at(self, position: QPoint) -> str:
        """L'infobulle de l'étiquette sous le pointeur, ou rien. Transparente à la souris pour laisser passer le clic,
        une étiquette ne reçoit plus l'évènement d'infobulle : le cadre la montre pour elle (l'explication d'un
        avertissement, le terme de l'autre client sur les pastilles), sinon la sienne."""
        for label in self.findChildren(QLabel):
            if label.isVisible() and label.toolTip() and label.rect().contains(label.mapFrom(self, position)):
                return label.toolTip()
        return ""

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ToolTip and isinstance(event, QHelpEvent):
            tip = self.tip_at(event.pos())
            if tip:
                QToolTip.showText(event.globalPos(), tip, self)
                return True
        return super().event(event)

    def activate(self) -> None:  # redéfinie par chaque cadre
        pass

    def activate_at(self, _position: QPoint) -> None:
        """Le clic, là où il tombe dans le cadre ; redéfinie par un cadre qui a des zones (les nombres d'une tuile)."""
        self.activate()

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        position = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(position):
            event.accept()
            self.activate_at(position)
            return
        super().mouseReleaseEvent(event)


class CardWidget(ClickableFrame):
    """Une carte de Stratégie (ses sept lignes : `card_view`) : la pastille de priorité, ★ ou ☆ et
    le nom, ⧉ et « ★ ▾ » (le menu commun d'un système), la distance ; le constat et l'âge du relevé ; l'effort,
    toujours ; la première consigne ; les avertissements, jamais coupés ; le contexte en gris ; « + n raisons »,
    dépliées sur place, le pied calé en bas. Un clic hors des boutons ouvre la fiche, le clic droit le menu du système.
    `compact` : les lignes 1 à 4 seules, et `you` (ta part dans le système) entre l'effort et la consigne : la carte de
    la rangée « Tes cibles » (`TargetCard`)."""

    clicked = Signal(object)  # adresse du système : un id64 dépasse l'entier Qt de 32 bits (16 064 654 091 697)
    target_requested = Signal(object, str, object)  # adresse, nom, sorte de cible (« squad », « perso », None)
    copy_requested = Signal(str)
    share_requested = Signal(object)  # la carte (dict), partagée sur le webhook de son sujet
    unfolded_changed = Signal(str, bool)  # la clé de la carte, ses autres raisons dépliées ou repliées

    def __init__(
        self,
        card: dict[str, Any],
        parent: QWidget | None = None,
        *,
        tips: Callable[[], dict[str, str]] | None = None,
        stale_hours: float = STALE_HOURS,
        compact: bool = False,
        you: str | None = None,
        unfolded: bool = False,
    ) -> None:
        super().__init__(parent)
        self.card = card
        self.retired = False
        self.source_revision = 0
        self.stale_hours = stale_hours
        # les infobulles des sortes de cible, selon l'escadron lu au geste (décision 9, `squad_tips`)
        self.tips = tips
        # le menu que l'écran donne (le menu commun d'un système), au clic droit et sur « ★ ▾ » ; sans lui, celui de
        # la carte
        self.menu_builder: Callable[[], QMenu] | None = None
        self.open_menu: QMenu | None = None  # le dernier menu ouvert par « ★ ▾ »
        self.address = int(card["address"])
        self.key = str(card.get("key") or self.address)
        self.lines = card_view.card_lines(card, stale_hours=stale_hours)
        self.unfolded = False
        color = theme.severity(self.lines.severity)
        self.setObjectName("card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(theme.frame_style("card", color))
        # jamais plus bas que son contenu : la zone défilante doit défiler, pas écraser les cartes ; dans une rangée de
        # cartes plus longues, elle prend leur hauteur et son pied reste en bas
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 8, 6)
        layout.setSpacing(2)
        layout.addLayout(self._head(color))
        layout.addLayout(self._finding())
        self.effort_label = self._effort()
        if self.effort_label is not None:
            layout.addWidget(self.effort_label)
        self.you_label = _plain(you, theme.muted_style()) if you else None
        if self.you_label is not None:
            theme.set_font(self.you_label, "caption")
            layout.addWidget(self.you_label)
        self.action_label = _plain(f"→ {self.lines.action}") if self.lines.action else None
        if self.action_label is not None:
            layout.addWidget(self.action_label)
        self.warning_labels: list[QLabel] = []
        self.context_label: QLabel | None = None
        self.more_button: QToolButton | None = None
        self.reasons_label: QLabel | None = None
        if compact:
            layout.addStretch(1)
        else:
            self._details(layout)
        self.setToolTip(tr(CARD_TIP))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self._let_clicks_through()
        self.set_unfolded(unfolded)

    def refresh_card(self, card: dict[str, Any]) -> bool | None:
        """Update a preview's source and age. Return None when its other visible content needs replacing."""
        if self.address != card["address"] or self.key != str(card.get("key") or card["address"]):
            return None
        lines = card_view.card_lines(card, stale_hours=self.stale_hours)
        if (
            replace(lines, age=self.lines.age, stale=self.lines.stale) != self.lines
            or card.get("state") != self.card.get("state")
            or card.get("jurisdiction_help") != self.card.get("jurisdiction_help")
        ):
            return None
        if self.card != card:
            self.source_revision += 1
            if self.open_menu is not None:
                self.open_menu.close()
                self.open_menu = None
        self.card = card
        changed = lines.age != self.lines.age or lines.stale != self.lines.stale
        self.lines = lines
        if changed:
            self._show_age_label()
        return changed

    def retire_card(self) -> None:
        """Invalidate outstanding gestures before removing this preview from the grid."""
        self.retired = True
        if self.open_menu is not None:
            self.open_menu.close()
            self.open_menu = None

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        # Returning to a card cannot revive a pending gesture from a previous visit.
        self.source_revision += 1
        super().hideEvent(event)

    # --- les lignes -------------------------------------------------------------------------------------------------

    def _head(self, color: str) -> QHBoxLayout:
        """Ligne 1 : la pastille de priorité (son mot sur la couleur de gravité), 8 px, ★ ou ☆ et le nom, ⧉, « ★ ▾ »,
        la distance à droite. Un nom trop long se coupe par « … », entier en infobulle ; jamais les boutons."""
        top = QHBoxLayout()
        top.setSpacing(0)
        self.priority_label = QLabel(self.lines.priority)
        self.priority_label.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_font(self.priority_label, "caption", bold=True)
        self.priority_label.setStyleSheet(
            f"background: {color}; color: {theme.ink_on(color)}; border-radius: 3px; padding: 0px 5px;"
        )
        self.priority_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        top.addWidget(self.priority_label, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addSpacing(PRIORITY_GAP)
        mark = f"{self.lines.mark} " if self.lines.mark else ""
        self.name_label = ElidedLabel(mark + self.lines.name)
        theme.set_font(self.name_label, 10, weight=QFont.Weight.Bold)
        top.addWidget(self.name_label)
        top.addSpacing(4)
        self.copy_button = _tool_button("⧉", tr(COPY_TIP))
        self.copy_button.clicked.connect(lambda: self.copy_requested.emit(str(self.card["name"])))
        top.addWidget(self.copy_button)
        self.menu_button = _tool_button(MENU_BUTTON_WORDS, tr(MENU_TIP))
        self.menu_button.clicked.connect(self.show_menu)
        top.addWidget(self.menu_button)
        top.addStretch(1)
        self.distance_label = QLabel(self.lines.distance)
        self.distance_label.setTextFormat(Qt.TextFormat.PlainText)
        self.distance_label.setStyleSheet(theme.muted_style())
        self.distance_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        top.addSpacing(8)
        top.addWidget(self.distance_label)
        return top

    def _finding(self) -> QHBoxLayout:
        """Ligne 2 : le constat en demi-gras ; à droite l'âge du relevé, en couleur d'avertissement au-delà de
        `stale_hours` (la déstabilisation récente ne s'y mesure plus)."""
        row = QHBoxLayout()
        row.setSpacing(8)
        self.headline_label = _plain(self.lines.headline, "font-weight: 600;")
        row.addWidget(self.headline_label, 1)
        self.age_label = QLabel()
        self.age_label.setTextFormat(Qt.TextFormat.PlainText)
        self._show_age_label()
        self.age_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        row.addWidget(self.age_label, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        return row

    def _show_age_label(self) -> None:
        self.age_label.setText(self.lines.age)
        theme.set_font(self.age_label, "caption", bold=bool(self.lines.stale))
        if self.lines.stale:
            self.age_label.setStyleSheet(f"color: {theme.color('warn')};")
        else:
            self.age_label.setStyleSheet(theme.muted_style())

    def _effort(self) -> QLabel | None:
        """Ligne 3 : l'effort, toujours, selon la sorte de la carte (`card_view`), ses libellés en gris ; absente sans
        aucun de ses chiffres."""
        if not self.lines.effort:
            return None
        muted = theme.color("muted")

        def label(text: str) -> str:
            return f"<span style='color:{muted}'>{html.escape(text)}</span>"

        rows = [card_view.row_text(row, label=label, value=html.escape) for row in self.lines.effort]
        effort = QLabel(rich("<br>".join(rows)))
        effort.setTextFormat(Qt.TextFormat.RichText)
        effort.setWordWrap(True)
        return effort

    def _details(self, layout: QVBoxLayout) -> None:
        """Lignes 5 à 7 : les avertissements, jamais coupés (l'explication de la juridiction en infobulle) ; le contexte
        en gris ; le pied calé en bas : « + n raisons », qui déplie les autres raisons sous lui."""
        help_text = _say(self.card["jurisdiction_help"]) if self.card.get("jurisdiction_help") else ""
        for text, kind in zip(self.lines.warnings, self.lines.warning_kinds, strict=True):
            warning = _plain(text, f"color: {theme.color('warn')};")
            theme.set_font(warning, "caption", bold=True)
            if help_text and kind in (card_view.JURISDICTION, "avoided"):
                warning.setToolTip(help_text)
            layout.addWidget(warning)
            self.warning_labels.append(warning)
        if self.lines.context:
            self.context_label = _plain(card_view.SEPARATOR.join(self.lines.context), theme.muted_style())
            theme.set_font(self.context_label, "caption")
            if self.card.get("state"):  # l'état Powerplay des pastilles, dans les termes de l'autre client
                self.context_label.setToolTip(terms.tip("pp_state", self.card["state"]))
            layout.addWidget(self.context_label)
        layout.addStretch(1)
        if not self.lines.reasons:
            return
        self.more_button = _tool_button("", "\n".join(f"· {reason}" for reason in self.lines.reasons))
        theme.set_font(self.more_button, "caption")
        self.more_button.setStyleSheet(f"QToolButton {{ color: {theme.color('accent')}; }}")
        self.more_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_button.clicked.connect(self._toggle)
        layout.addWidget(self.more_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.reasons_label = QLabel(rich("<br>".join(f"· {html.escape(reason)}" for reason in self.lines.reasons)))
        self.reasons_label.setTextFormat(Qt.TextFormat.RichText)
        self.reasons_label.setWordWrap(True)
        theme.set_font(self.reasons_label, "caption")
        self.reasons_label.setStyleSheet(theme.muted_style())
        layout.addWidget(self.reasons_label)

    # --- les gestes -------------------------------------------------------------------------------------------------

    def set_unfolded(self, unfolded: bool) -> None:
        """Les autres raisons dépliées sous « + n raisons », ou repliées ; le bouton dit lequel."""
        if self.more_button is None or self.reasons_label is None:
            return
        self.unfolded = bool(unfolded)
        count = len(self.lines.reasons)
        words = card_view.FEWER_REASONS_WORDS if self.unfolded else card_view.MORE_REASONS_WORDS
        self.more_button.setText(i18n.interface().ntr(*words, count).format(_count(count)))
        self.reasons_label.setVisible(self.unfolded)

    def _toggle(self) -> None:
        self.set_unfolded(not self.unfolded)
        self.unfolded_changed.emit(self.key, self.unfolded)

    def activate(self) -> None:
        self.clicked.emit(self.address)

    def _menu(self, position: Any) -> None:
        self.open_menu = self.menu()
        self.open_menu.exec(self.mapToGlobal(position))

    def show_menu(self) -> QMenu:
        """« ★ ▾ » : le menu du système sous le bouton, sans bloquer la fenêtre ; il se ferme comme tout menu."""
        if self.open_menu is not None:
            self.open_menu.deleteLater()
        self.open_menu = self.menu()
        self.open_menu.popup(self.menu_button.mapToGlobal(QPoint(0, self.menu_button.height())))
        return self.open_menu

    def menu(self) -> QMenu:
        """Le menu du clic droit et de « ★ ▾ » : celui que l'écran donne (le menu commun d'un système,
        `system_menu`), sinon les sortes de cible, l'escadron lu à ce moment (décision 9), copier, partager."""
        if self.menu_builder is not None:
            return self.menu_builder()
        menu = QMenu(self)
        menu.setToolTipsVisible(True)  # l'invitation de la décision 9 se lit au survol
        name = str(self.card["name"])
        target_actions(
            menu,
            self.card.get("target"),
            lambda kind: self.target_requested.emit(self.address, name, kind),
            self.tips() if self.tips is not None else None,
        )
        menu.addSeparator()
        copy = QAction(tr("Copier le nom du système"), menu)
        copy.triggered.connect(lambda: self.copy_requested.emit(str(self.card["name"])))
        label = share.kind_label(share.card_kind(self.card), i18n.interface())
        publish = QAction(tr("Partager sur Discord ({0})…").format(label), menu)
        publish.triggered.connect(lambda: self.share_requested.emit(self.card))
        menu.addAction(copy)
        menu.addAction(publish)
        return menu


def _plain(text: str, style: str = "") -> QLabel:
    """Une ligne de carte en texte simple qui passe à la ligne (un nom de système ne se lit jamais comme du HTML)."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if style:
        label.setStyleSheet(style)
    return label


def _tool_button(text: str, tip: str) -> QToolButton:
    """Un bouton plat de carte : il reçoit son clic, la carte ne s'ouvre pas."""
    button = QToolButton()
    button.setText(text)
    button.setAutoRaise(True)
    button.setToolTip(tip)
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return button


def target_actions(
    menu: QMenu, current: str | None, choose: Callable[[str | None], None], tips: dict[str, str] | None = None
) -> None:
    """« ★ Cible d'escadron » et « ☆ Cible perso », cochées selon la sorte actuelle : en choisir une remplace l'autre,
    décocher celle qui l'est retire la cible (décision D157). `tips` remplace l'infobulle d'une sorte (l'invitation de
    la décision 9 quand aucun escadron n'est reconnu)."""
    for kind in ("squad", "perso"):
        action = QAction(f"{TARGET_MARKS[kind]} {tr(TARGET_LABELS[kind])}", menu)
        action.setCheckable(True)
        action.setChecked(current == kind)
        default = (
            tr("Partagée avec l'escadron dans les messages Discord Powerplay")
            if kind == "squad"
            else tr("Suivie par Emerit, jamais partagée")
        )
        action.setToolTip((tips or {}).get(kind) or default)
        action.triggered.connect(lambda checked, k=kind: choose(k if checked else None))
        menu.addAction(action)


def _age_text(hours: float) -> str:
    """Pied d'une carte : comme `_hours`, l'arrondi se fait avant le découpage (« relevé il y a 1 h » à 59,7 min,
    « relevé il y a 2 j » à 47,6 h)."""
    return tr(CARD_AGE_WORDS).format(track_view.age(hours))


def _add_instruction_action(menu, main, source, instruction, faction, current):
    if not instruction:
        return
    label = (
        tr("Suivre cette consigne jusqu’au tick BGS")
        if source.get("kind") == "bgs"
        else tr("Suivre cette consigne jusqu’au tick Powerplay")
    )
    owner = (getattr(main, "_context", None) or {}).get("tracking_owner")

    def follow():
        if current():
            main.engine.follow_instruction(source, owner, instruction, faction)

    menu.addAction(label).triggered.connect(follow)


class TargetCard(CardWidget):
    """Une carte compacte de « Tes cibles » (Maintenant) : les lignes 1 à 4 de la carte la
    plus grave du système (`card_view.target_card`) — la priorité, ★ ou ☆ et le nom, ⧉ et « ★ ▾ », la distance ; le
    constat et l'âge du relevé ; l'effort ; la première consigne — et, entre l'effort et la consigne, ta part sur la
    période du bilan (« toi, depuis le tick : déstabilisation 8 373 », la source de la tuile Bilan). Un clic ouvre sa
    fiche, le clic droit et « ★ ▾ » le menu commun d'un système."""

    def __init__(
        self,
        target: dict[str, Any],
        you: str,
        parent: QWidget | None = None,
        *,
        card: dict[str, Any] | None = None,
        stale_hours: float = STALE_HOURS,
    ) -> None:
        super().__init__(card_view.target_card(target, card), parent, stale_hours=stale_hours, compact=True, you=you)
        self.target = target
        self.display_inputs: tuple[Any, ...] | None = None


class _SummaryPart(QAbstractButton):
    """A focusable summary count that opens its existing section."""

    def __init__(self, parent: SummaryCard) -> None:
        super().__init__(parent)
        self._pressed_key: int | None = None
        self._mouse_pressed = False
        self._key = ""
        self.setFont(parent.value.font())
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if parent._actionable else Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor if parent._actionable else Qt.CursorShape.ArrowCursor)
        self.label = QLabel("", self)
        self.label.setFont(parent.value.font())
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.label)
        self.clicked.connect(lambda _checked=False: parent._activate_part(self))

    def set_part(self, text: str, key: str, description: str) -> None:
        """Cancel any pending press before replacing the part's text, key and description."""
        self.cancel_press()
        replaced_focus = self.hasFocus() and self._key != key
        self._key = key
        self.label.setText(text)
        self.setAccessibleName(text)
        self.setAccessibleDescription(description)
        owner = self.parentWidget()
        if replaced_focus and owner._actionable and owner.isEnabled() and owner.isVisible():
            owner.setFocus()

    def cancel_press(self) -> None:
        """Cancel pending keyboard and mouse presses without activation."""
        self._pressed_key = None
        self._mouse_pressed = False
        self.setDown(False)

    def text(self) -> str:
        return self.label.text()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return self.label.sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return self.label.minimumSizeHint()

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.cancel_press()
            event.accept()
            return
        if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            owner = self.parentWidget()
            if owner._actionable and self.isEnabled() and self.isVisible() and self.hasFocus():
                if not event.isAutoRepeat():
                    self._pressed_key = key
                    self.setDown(True)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        key = event.key()
        if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                armed = self._pressed_key == key
                self.cancel_press()
                owner = self.parentWidget()
                if armed and owner._actionable and self.isEnabled() and self.isVisible() and self.hasFocus():
                    self.click()
            event.accept()
            return
        super().keyReleaseEvent(event)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            owner = self.parentWidget()
            if not owner._actionable or not self.isEnabled() or not self.isVisible():
                self.cancel_press()
                event.accept()
                return
            self._mouse_pressed = True
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if event.buttons() & Qt.MouseButton.LeftButton and not self._mouse_pressed:
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            armed, self._mouse_pressed = self._mouse_pressed, False
            owner = self.parentWidget()
            if not armed or not owner._actionable or not self.isEnabled() or not self.isVisible():
                self.cancel_press()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def focusOutEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self.cancel_press()
        super().focusOutEvent(event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self.cancel_press()
        super().hideEvent(event)

    def changeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self.cancel_press()
        super().changeEvent(event)

    def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        owner = self.parentWidget()
        if self.hasFocus() and owner._actionable and self.isEnabled():
            painter = QPainter(self)
            try:
                painter.setPen(QPen(QColor(theme.color("accent")), 1, Qt.PenStyle.SolidLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))
            finally:
                painter.end()


class SummaryCard(ClickableFrame):
    """Une synthèse en tête du tableau : un titre, un chiffre clé, quelques lignes ; un clic ouvre sa page. Le chiffre
    clé peut se faire de plusieurs nombres (`show_parts`) : un clic sur l'un ouvre la liste qu'il compte."""

    clicked = Signal(str)
    part_clicked = Signal(str)  # la clé de la section que compte le nombre cliqué

    def __init__(
        self, title: str, kind: str, hint: str, parent: QWidget | None = None, *, actionable: bool = False
    ) -> None:
        super().__init__(parent)
        self.kind = kind
        self.hint = hint  # l'infobulle de départ, que la tuile complète au besoin (l'estimation de tes parts)
        self._actionable = False
        self._pressed_key: int | None = None
        self.setObjectName("summary")
        self.setToolTip(hint)
        self.setAccessibleName(title)
        self.setAccessibleDescription(hint)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(2)
        self.title = QLabel(title)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setStyleSheet(f"color: {theme.color('heading')}; font-weight: bold;")
        self.value = QLabel("")
        theme.set_font(self.value, 14, weight=QFont.Weight.Bold)
        # les nombres cliquables, côte à côte ; si la tuile est étroite (1536 px), le dernier passe entier à la ligne
        # suivante, à la marge gauche, au lieu de se couper au milieu de sa phrase
        self.parts_row = FlowLayout(spacing=0, line_spacing=0)
        self.parts: list[tuple[_SummaryPart, str]] = []
        self.lines = QLabel("")
        self.lines.setTextFormat(Qt.TextFormat.RichText)
        self.lines.setWordWrap(True)
        theme.set_font(self.lines, "caption")
        layout.addWidget(self.title)
        layout.addWidget(self.value)
        layout.addLayout(self.parts_row)
        layout.addWidget(self.lines)
        layout.addStretch(1)
        self._let_clicks_through()
        self.set_actionable(actionable)

    def set_actionable(self, actionable: bool) -> None:
        """Declare an existing body action without inferring it from signal observers."""
        self._pressed_key = None
        self._actionable = bool(actionable)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if self._actionable else Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._actionable else Qt.CursorShape.ArrowCursor)
        style = theme.frame_style("summary", hover=self._actionable)
        if self._actionable:
            style += f" QFrame#summary:focus {{ border-color: {theme.color('accent')}; }}"
        else:
            self.clearFocus()
        self.setStyleSheet(style)
        previous: QWidget = self
        for part, _key in self.parts:
            part.cancel_press()
            part.setFocusPolicy(Qt.FocusPolicy.StrongFocus if self._actionable else Qt.FocusPolicy.NoFocus)
            part.setCursor(Qt.CursorShape.PointingHandCursor if self._actionable else Qt.CursorShape.ArrowCursor)
            if not self._actionable:
                part.clearFocus()
            if self._actionable and part.isVisibleTo(self):
                QWidget.setTabOrder(previous, part)
                previous = part

    def _activate_part(self, part: _SummaryPart) -> None:
        """Activate a current, available part through its section key."""
        if not self._actionable or not self.isEnabled() or not self.isVisible():
            return
        for current, key in self.parts:
            if current is part:
                if part.isEnabled() and part.isVisible():
                    self.part_clicked.emit(key)
                return

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        key = event.key()
        if key == Qt.Key.Key_Escape and self._pressed_key is not None:
            self._pressed_key = None
            event.accept()
            return
        if (
            key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and self._actionable
            and self.isEnabled()
            and self.isVisible()
            and self.hasFocus()
        ):
            if not event.isAutoRepeat():
                self._pressed_key = key
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        key = event.key()
        if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            armed = self._pressed_key == key and not event.isAutoRepeat()
            if not event.isAutoRepeat():
                self._pressed_key = None
            if self._actionable and self.isEnabled() and self.isVisible() and self.hasFocus():
                event.accept()
                if armed:
                    self.activate()
                return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._pressed_key = None
        super().focusOutEvent(event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._pressed_key = None
        super().hideEvent(event)

    def changeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self._pressed_key = None
        super().changeEvent(event)

    def activate(self) -> None:
        if self._actionable and self.isEnabled():
            self.clicked.emit(self.kind)

    def activate_at(self, position: QPoint) -> None:
        if not self._actionable or not self.isEnabled():
            return
        for label, key in self.parts:
            if label.isVisible() and label.geometry().contains(position):
                self.part_clicked.emit(key)
                return
        self.activate()

    def show_values(self, title: str, value: str, lines: Sequence[str]) -> None:
        focused_part = any(part.hasFocus() for part, _key in self.parts)
        for part, _key in self.parts:
            part.cancel_press()
        self.title.setText(title)
        self.setAccessibleName(title)
        self.setAccessibleDescription(self.hint)
        self.value.setText(value)
        self.value.show()
        for label, _key in self.parts:
            label.hide()
        if focused_part and self._actionable and self.isEnabled() and self.isVisible():
            self.setFocus()
        self.lines.setText(rich("<br>".join(lines)))

    def show_parts(self, title: str, parts: Sequence[tuple[str, str]], lines: Sequence[str]) -> None:
        """Le chiffre clé en nombres séparés par « · », chacun avec la clé de la liste qu'il compte."""
        for part, _key in self.parts:
            part.cancel_press()
        self.title.setText(title)
        self.setAccessibleName(title)
        self.setAccessibleDescription(self.hint)
        self.value.hide()
        while len(self.parts) < len(parts):
            label = _SummaryPart(self)
            self.parts_row.addWidget(label)
            self.parts.append((label, ""))
        for index, (label, _key) in enumerate(self.parts):
            if index >= len(parts):
                focused_part = label.hasFocus()
                label.hide()
                if focused_part and self._actionable and self.isEnabled() and self.isVisible():
                    self.setFocus()
                continue
            text, key = parts[index]
            last = index == len(parts) - 1
            # chaque nombre d'un bloc, jamais coupé : la rangée passe à la ligne entre deux nombres (la tuile grandit
            # avec elle, sa hauteur suit sa largeur)
            label.set_part(text if last else f"{text} · ", key, self.hint)
            label.show()
            self.parts[index] = (label, key)
        if self._actionable:
            previous: QWidget = self
            for part, _key in self.parts[: len(parts)]:
                QWidget.setTabOrder(previous, part)
                previous = part
        self.lines.setText(rich("<br>".join(lines)))

    def value_text(self) -> str:
        """Le chiffre clé tel qu'il se lit, qu'il soit d'un bloc ou fait de nombres."""
        if self.value.isVisibleTo(self) or not any(label.isVisibleTo(self) for label, _key in self.parts):
            return self.value.text()
        return "".join(label.text() for label, _key in self.parts if label.isVisibleTo(self))


@dataclass(frozen=True)
class _StrategyReply:
    engine: Any
    context: tuple[Any, ...]
    receipt: int
    value: Any


def _trace_board(page: Any, *, painted: QWidget | None = None, accepted: int | None = None) -> None:
    """Date the active board separately from a background dashboard or a retained model."""
    main = page.main
    visit = getattr(main, "_navigation_visit", None)
    if (
        visit is None
        or visit.screen != "strategy"
        or visit.facet not in BOARD_TABS
        or not exposed(main.tabs, page)
        or page.view is None
    ):
        return
    board = page.boards[visit.facet]
    if board is not page.stack.currentWidget() or board.stale:
        return
    if painted is not None and (
        painted not in (board.widget(), board.viewport())
        or not painted.isVisible()
        or painted.visibleRegion().isEmpty()
    ):
        return
    displayed = visit.available
    version = board.render_revision
    if displayed is not None and displayed[1] == version:
        state = displayed[0]
        if accepted is not None:
            visit.note(
                "verified",
                board.key,
                "already_displayed" if visit.painted == displayed else "awaiting_paint",
                request=accepted,
            )
    elif getattr(page, "_trace_strategy_withdrawn", False):
        state = "previous"
    elif accepted is not None:
        state = "received"
        page._trace_strategy_request = accepted
    else:
        state = "cache"
    request = getattr(page, "_trace_strategy_request", 0) if state == "received" else 0
    visit.content(state, version, request, painted=painted is not None, component=board.key)


# The final context field is the page's own request generation.
_STRATEGY_INPUTS = (
    "ranking",
    "ships",
    "language",
    "origin",
    "power",
    "activities",
    "methods",
    "pad",
    "capacity",
    "markets",
)


def _strategy_context(page: Any) -> tuple[Any, ...] | None:
    """Capture only native RAM owners, without reading SQL on the UI thread."""
    engine = page.engine
    if getattr(page.main, "engine", engine) is not engine:
        return None
    try:
        epoch = engine.ranking_epoch()
        role = engine.role_context_stamp()
        prose = engine.ranking_prose().key
        if not isinstance(epoch, str) or not epoch or not isinstance(role, tuple) or not role or not prose:
            return None
        return (
            epoch,
            role,
            prose,
            engine.reference_system,
            engine.power,
            tuple(sorted(engine.activities)),
            tuple(sorted(engine.mining_methods)),
            engine.settings.required_pad,
            engine.mining_capacity,
            getattr(page.main, "_market_selection_stamp", None),
            getattr(page, "_strategy_generation", 0),
        )
    except (AttributeError, TypeError, ValueError):
        return None


def _ranking_efforts_present(view: Mapping[str, Any]) -> bool:
    """Find only the ranking-derived metrics and mining instruction owned by strategy."""

    def plan(value: Any) -> bool:
        return getattr(value, "template", None) == strategy.MINING_PLAN_WORDS

    for section in view.get("sections") or ():
        for card in section.get("cards") or ():
            for metric in card.get("metrics") or ():
                key = metric.get("key") if isinstance(metric, Mapping) else getattr(metric, "key", None)
                if key is None and isinstance(metric, (tuple, list)) and metric:
                    key = metric[0]
                if key == "effort":
                    return True
            if "effort" in (card.get("raw") or {}) or any(plan(item) for item in card.get("private_actions") or ()):
                return True
    return any(plan(target.get("action")) for target in view.get("targets") or ())


def _ranking_photo_time(view: Mapping[str, Any]) -> datetime | None:
    """Require a received timezone-aware capture, never a dashboard or commit date."""
    stamp = view.get("ranking_snapshot_at")
    if view.get("ranking_state") != "current" or not present.valid_snapshot_time(stamp):
        return None
    return parse_timestamp(stamp).astimezone(UTC)


def _strategy_photo_view(view: dict[str, Any]) -> dict[str, Any]:
    """Never expose unqualified ranking advice; prefer the producer's independent photo."""
    if not _ranking_efforts_present(view) or _ranking_photo_time(view) is not None:
        return view
    independent = view.get("independent")
    if (
        isinstance(independent, dict)
        and isinstance(view.get("market_selection_stamp"), str)
        and bool(view.get("market_selection_stamp"))
        and isinstance(view.get("ranking_epoch"), str)
        and bool(view.get("ranking_epoch"))
        and present.valid_snapshot_time(view.get("generated_at"))
        and independent.get("market_selection_stamp") == view.get("market_selection_stamp")
        and independent.get("generated_at") == view.get("generated_at")
        and independent.get("ranking_epoch") == view.get("ranking_epoch")
        and independent.get("ranking_state") == "unavailable"
        and not _ranking_efforts_present(independent)
    ):
        return {**independent, "ranking_effort_unavailable": True}
    # A malformed packet has not supplied the independent Powerplay cards.
    # Keep only unaffected BGS cards and their BGS targets, without guessing
    # which other nested instructions came from the missing ranking source.
    sections = []
    bgs_keys = set()
    for section in view.get("sections") or ():
        cards = [
            card
            for card in section.get("cards") or ()
            if card.get("kind") == "bgs" and not _ranking_efforts_present({"sections": [{"cards": [card]}]})
        ]
        if cards:
            sections.append({**section, "cards": cards})
            bgs_keys.update(card.get("key") for card in cards if card.get("key") is not None)
    targets = [
        target
        for target in view.get("targets") or ()
        if target.get("card") in bgs_keys and not _ranking_efforts_present({"targets": [target]})
    ]
    return {
        **view,
        "sections": sections,
        "targets": targets,
        "ranking_state": "unavailable",
        "independent": None,
        "ranking_effort_unavailable": True,
    }


class StrategyPage(QWidget):
    """L'écran : barre de filtres, sous-onglets et leurs pages :
    Maintenant et Plan (`strategy_board.Board`), Cibles, Au tick, Puissance et Faction (`strategy_tables.StrategyTable`,
    un tableau chacune), et la page « Tout voir » d'une section ; la fiche d'un système est la fiche consultée de la
    fenêtre."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.main = window
        self.faction_value = ""
        self.engine = window.engine
        self.rules = window.rules
        self.view: dict[str, Any] | None = None
        self.shown_section: str | None = None  # la section où mène le dernier nombre de tuile cliqué
        self.section_origin = "now"  # le sous-onglet d'où vient la page de section affichée
        self.last_request: float = 0.0
        self._signature: str | None = None
        self._layout_pending = False
        self._window_suspended = False
        self._strategy_request_seq = 0
        self._strategy_inflight_context: tuple[Any, ...] | None = None
        self._strategy_generation = 0
        self._strategy_context_received: tuple[Any, ...] | None = None
        self._strategy_context_floor = 0
        self._strategy_admitted_seq = 0
        self._strategy_retry_pending = False
        self._strategy_retry_used = False
        self._names_loaded = False
        self._activity_request: object | None = None
        self._activity_context: tuple[str, datetime | None] | None = None
        self._activity_surface: tuple[str, str, str] | None = None
        self._tick_rows: tuple[Any, int] | None = None  # le cycle et le nombre de lignes de la dernière page du tick
        self.share_dialog: SharePreview | None = None  # le dernier aperçu ouvert (synthèse, carte, rapport personnel)
        # les cartes dont tu as déplié les raisons (leur clé) : elles le restent quand le tableau de bord se recalcule
        self.unfolded: set[str] = set()
        self._building = True
        layout = QVBoxLayout(self)
        layout.addLayout(self._filters())
        self.instruction_label = QLabel()
        self._instruction_owner = None
        self.instruction_label.setWordWrap(True)
        self.instruction_label.setTextFormat(Qt.TextFormat.PlainText)
        self.instruction_end = QPushButton(tr("Terminer le suivi"))
        self.instruction_end.clicked.connect(lambda: self.engine.follow_instruction(None, self._instruction_owner))
        tracked = QHBoxLayout()
        tracked.addWidget(self.instruction_label, 1)
        tracked.addWidget(self.instruction_end)
        layout.addLayout(tracked)
        self.instruction_label.hide()
        self.instruction_end.hide()
        self.ranking_photo_label = QLabel("")
        self.ranking_photo_label.setWordWrap(True)
        self.ranking_photo_label.setTextFormat(Qt.TextFormat.PlainText)
        self.ranking_photo_label.setStyleSheet(theme.muted_style())
        self.ranking_photo_label.hide()
        layout.addWidget(self.ranking_photo_label)
        # les sous-onglets, sous la barre : le compte de « Cibles » et de « Au tick » est celui de leur liste
        self.subtabs = QTabBar()
        self.subtabs.setDocumentMode(True)
        self.subtabs.setExpanding(False)
        self.subtabs.setDrawBase(False)
        for key in SUBTABS:
            index = self.subtabs.addTab(tr(SUBTAB_LABELS[key]))
            self.subtabs.setTabToolTip(index, tr(SUBTAB_TIPS[key]))
        layout.addWidget(self.subtabs, 0, Qt.AlignmentFlag.AlignLeft)
        self.stack = QStackedWidget()
        self.boards: dict[str, strategy_board.Board] = {key: self._board(key) for key in BOARD_TABS}
        self.now_board, self.plan_board = self.boards["now"], self.boards["plan"]
        self.scroll = self.now_board  # le défilement de Maintenant (le tableau de bord d'avant)
        self.sections_host = self.now_board.sections_host
        self._build_now_head()
        self.tables: dict[str, StrategyTable] = {}
        for key in SUBTABS:
            self.stack.addWidget(self.boards[key] if key in self.boards else self._table(key))
        layout.addWidget(self.stack, 1)
        stored = self.main._ui_state(SUBTAB_KEY)
        self.subtabs.setCurrentIndex(SUBTABS.index(stored) if stored in SUBTABS else 0)
        self.stack.setCurrentIndex(self.subtabs.currentIndex())
        self.subtabs.currentChanged.connect(self.on_subtab_changed)
        self._building = False
        for board in self.boards.values():
            board.widget().installEventFilter(self)
            board.viewport().installEventFilter(self)
        self.summary_activity.value.installEventFilter(self)

    def eventFilter(self, watched: Any, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.Paint:
            if watched is self.summary_activity.value:
                self._trace_activity(painted=True)
            else:
                _trace_board(self, painted=watched)
        return super().eventFilter(watched, event)

    def trace_visible_board(self) -> None:
        """Present the latest background receipt when navigation returns to Strategy."""
        if self._window_suspended:
            return
        if self._layout_pending and self.view is not None:
            self._render_dashboard(self.view)
        _trace_board(self)

    # --- construction ------------------------------------------------------------------------------------

    def _filters(self) -> FlowLayout:
        """La barre en trois groupes, qui passe à la ligne quand la
        fenêtre se resserre (décision 12) : le périmètre (une puce qui ouvre son encart), ce que tu regardes (rayon,
        rythme), les actions (l'âge du calcul, « Rafraîchir », « + Cible… », « Partager ▾ », « ? »)."""
        bar = FlowLayout()
        # le périmètre : la faction suivie et les adversaires suivis, changés dans un encart (rien ne part avant
        # « Appliquer ») ; les noms des factions connues pour la complétion de son champ
        self.faction_model = QStringListModel()
        self.perimeter_button = QToolButton()
        self.perimeter_button.setToolTip(
            tr(PERIMETER_TIP) + " " + tr(DISCORD_OWN_WORDS).format(present.settings_path("discord"))
        )
        self.perimeter_button.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        self.perimeter_button.clicked.connect(self.open_perimeter)
        self.perimeter: strategy_bar.PerimeterEditor | None = None
        bar.addWidget(self.perimeter_button)
        bar.addWidget(QLabel(" "))  # un peu d'air entre les groupes
        # ce que tu regardes : ce que l'écran calcule, jamais ce qui part sur Discord (décision 8)
        self.radius_box = QComboBox()
        for value in RADIUS_CHOICES:
            self.radius_box.addItem(radius_label(value), value)
        self.radius_box.setToolTip(
            tr(
                "Distance maximale au lieu de départ (« Départ des distances », dans « Ce que j'évalue » de l'écran"
                " Destinations, sinon ta position). Tes cibles, d'escadron ou perso, restent toujours affichées."
            )
            + " "
            + tr(LOOKING_TIP).format(present.settings_path("discord"))
        )
        bar.addWidget(pair(QLabel(tr("Rayon")), self.radius_box))
        self.window_box = QComboBox()
        for hours in self.rules.strategy.windows_hours:
            self.window_box.addItem(tr("{0} h").format(hours), hours)
        self.window_box.setToolTip(
            tr(
                "Fenêtre qui mesure la déstabilisation et le renforcement récents, et le rythme dont Emerit tire ses"
                " projections"
            )
            + ". "
            + tr(LOOKING_TIP).format(present.settings_path("discord"))
        )
        bar.addWidget(pair(QLabel(tr(PACE_LABEL_WORDS)), self.window_box))
        bar.addWidget(QLabel(" "))
        # les actions
        self.info = ElidedLabel("")
        self.info.setStyleSheet(theme.muted_style())
        bar.addWidget(self.info)
        refresh = QPushButton(tr("Rafraîchir"))
        refresh.setToolTip(tr("Recalcule le tableau de bord maintenant (F5)"))
        refresh.clicked.connect(lambda: self.refresh(force=True))
        bar.addWidget(refresh)
        self.add_target_button = QPushButton(tr(ADD_TARGET_WORDS))
        self.add_target_button.setToolTip(tr(ADD_TARGET_TIP))
        self.add_target_button.clicked.connect(self.open_add_target)
        self.target_dialog: strategy_bar.TargetDialog | None = None
        bar.addWidget(self.add_target_button)
        publish = QToolButton()
        publish.setText(tr("Partager") + " ▾")
        publish.setToolTip(
            tr(
                "Partage une synthèse sur le webhook Discord de ton escadron (écran Réglages), après un aperçu ;"
                " une carte se partage depuis son menu (clic droit) ou sa fiche"
            )
        )
        publish.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        publish.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        publish_menu = QMenu(publish)
        # un QMenu tait les infobulles de ses actions par défaut : celle du rapport personnel dit où se choisit sa
        # période (relecture du 01/10/2026 : 1,8 s de survol, aucune infobulle)
        publish_menu.setToolTipsVisible(True)
        for kind in share.KINDS:
            action = QAction(tr(DIGEST_WORDS).format(share.kind_label(kind, i18n.interface())), publish_menu)
            action.triggered.connect(lambda _checked=False, k=kind: self.share_digest(k))
            publish_menu.addAction(action)
        publish_menu.addSeparator()
        # ton rapport personnel : l'aperçu part de la période de l'écran Bilan, et en choisit une autre pour ce message
        mine = QAction(tr(REPORT_WORDS), publish_menu)
        mine.setToolTip(
            tr(
                "L’aperçu reprend la période de l’écran Bilan. Tu peux modifier la période "
                "et le contenu pour ce message seulement, puis confirmer l’envoi."
            )
        )
        mine.triggered.connect(lambda: self.share_activity("all"))
        publish_menu.addAction(mine)
        self.report_action = mine
        publish.setMenu(publish_menu)
        bar.addWidget(publish)
        # « ? » : l'aide de l'écran et la légende des signes, au survol ou au clic
        self.help_button = QToolButton()
        self.help_button.setText("?")
        self.help_button.setAutoRaise(True)
        self.help_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.help_button.setToolTip(self.help_text())
        help_menu = QMenu(self.help_button)
        self.help_button.setMenu(help_menu)
        self.help_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        help_body = _plain("")
        help_body.setFixedWidth(390)
        help_body.setContentsMargins(10, 6, 10, 6)
        help_item = QWidgetAction(help_menu)
        help_item.setDefaultWidget(help_body)
        help_menu.addAction(help_item)
        help_menu.addSeparator()
        glossary = help_menu.addAction(tr(GLOSSARY_LINK))
        glossary.triggered.connect(lambda: self.main.open_glossary())

        def prepare_help() -> None:
            help_body.setText(self.help_text())
            help_menu.setActiveAction(glossary)

        help_menu.aboutToShow.connect(prepare_help)
        self.help_button.clicked.connect(
            lambda: help_menu.popup(self.help_button.mapToGlobal(QPoint(0, self.help_button.height())))
        )
        bar.addWidget(self.help_button)
        self._restore_filters()
        self.radius_box.currentIndexChanged.connect(self.on_filters_changed)
        self.window_box.currentIndexChanged.connect(self.on_filters_changed)
        self._show_perimeter({})
        return bar

    def help_text(self) -> str:
        """L'infobulle de « ? » : l'aide de l'écran, puis la légende des signes des cibles."""
        power = self._my_power()
        legend = [
            tr(focus_qt.LEGEND_SQUAD) + " : " + tr(focus_qt.LEGEND_SQUAD_TIP),
            tr(focus_qt.LEGEND_PERSO) + " : " + tr(focus_qt.LEGEND_PERSO_TIP),
            "⌖ " + focus_qt.focus_name(power, tr),
        ]
        return tr(HELP_TEXT) + "\n\n" + "\n".join(legend)

    def _restore_filters(self) -> None:
        stored = self.main._ui_state("strategy_filters")
        radius: float | None = None
        hours = self.rules.strategy.default_window_hours
        if stored:
            try:
                data = json.loads(stored)
                radius = data.get("radius_ly")
                hours = int(data.get("window_hours") or hours)
            except (ValueError, TypeError, AttributeError):
                pass
        index = self.radius_box.findData(radius) if radius else 0
        self.radius_box.setCurrentIndex(max(index, 0))
        self.window_box.setCurrentIndex(max(self.window_box.findData(hours), 0))
        self.faction_value = self.main._ui_state("strategy_faction") or ""

    def _board(self, key: str) -> strategy_board.Board:
        return strategy_board.Board(
            key,
            make_card=self._make_card,
            see_all=self.open_section,
            title=lambda section: strategy.section_title(section, (self.view or {}).get("faction"), tr),
            stale_hours=lambda: self.rules.strategy.stale_hours,
        )

    def _build_now_head(self) -> None:
        """La tête de Maintenant, dans l'ordre de décision avant le tick : la ligne d'état (← la tuile Cycle), les
        tuiles réduites (leur chiffre de tête et un libellé d'action ; leurs autres lignes en tête de la page qu'elles
        ouvrent), puis, entre l'index et les sections, « Tes cibles ★ ☆ » ; la légende des signes est dans « ? »."""
        head = self.now_board.head
        self.status_line = QLabel(tr("Calcul du tableau de bord…"))
        self.status_line.setTextFormat(Qt.TextFormat.RichText)
        self.status_line.setWordWrap(True)
        self.status_line.setToolTip(tr(HELP_TEXT))
        head.addWidget(self.status_line)
        summaries = QHBoxLayout()
        self.summary_power = SummaryCard(
            tr("Puissance"),
            "power",
            tr(
                "Chaque nombre ouvre sa section, plus bas : « à défendre » ou « à vérifier sur place ». La tuile"
                " elle-même ouvre tous tes systèmes relevés depuis le tick (sous-onglet Puissance)."
            ),
            actionable=True,
        )
        self.summary_power.part_clicked.connect(self.show_section)
        self.summary_faction = SummaryCard(
            tr("Faction"),
            "faction",
            tr("Clic : tous les systèmes de la faction suivie (sous-onglet Faction)"),
            actionable=True,
        )
        self.summary_activity = SummaryCard(
            tr("Bilan"),
            "activity",
            tr("Clic : l'écran Bilan, ton bilan système par système et le rapport à partager (tes journaux)"),
            actionable=True,
        )
        self.summary_activity.show_values(tr("Bilan"), "…", [tr("calcul de ton bilan")])
        for card in (self.summary_power, self.summary_faction, self.summary_activity):
            card.clicked.connect(self.open_table)
            summaries.addWidget(card, 1)
        head.addLayout(summaries)
        self._build_targets_row()

    def _build_targets_row(self) -> None:
        """« Tes cibles ★ ☆ », entre l'index et les sections de Maintenant : une rangée de cartes compactes, autant que
        de colonnes, et « Toutes (n) › » vers le sous-onglet Cibles ; sans cible, comment en poser une."""
        self._activity: dict[str, Any] | None = None  # le bilan de la tuile Bilan : ta part dans chaque cible
        # la dernière page « Cibles » arrivée, avant sa colonne « Toi »
        self._targets_page: dict[str, Any] | None = None
        self.targets_box = QWidget()
        box = QVBoxLayout(self.targets_box)
        box.setContentsMargins(0, 6, 0, 0)
        header = QHBoxLayout()
        title = QLabel(tr(TARGETS_ROW_WORDS))
        theme.set_font(title, 11, weight=QFont.Weight.Bold)
        self.targets_all = QPushButton("")
        self.targets_all.setFlat(True)
        self.targets_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.targets_all.setStyleSheet(
            f"QPushButton {{ color: {theme.color('accent')}; border: none; padding: 0 4px; }}"
        )
        self.targets_all.setToolTip(tr("Le sous-onglet Cibles : toutes tes cibles en tableau"))
        self.targets_all.clicked.connect(lambda: self.show_subtab("targets"))
        header.addWidget(title)
        header.addWidget(self.targets_all)
        header.addStretch(1)
        box.addLayout(header)
        self.targets_host = QWidget()
        self.targets_grid = QGridLayout(self.targets_host)
        self.targets_grid.setContentsMargins(0, 0, 0, 0)
        self.targets_grid.setSpacing(strategy_board.CARD_SPACING)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.targets_host)
        row.addStretch(1)
        box.addLayout(row)
        self.targets_empty = QLabel(tr(NO_TARGET_WORDS))
        self.targets_empty.setStyleSheet(theme.muted_style())
        box.addWidget(self.targets_empty)
        self.targets_cards: list[TargetCard] = []
        self.now_board.lead.addWidget(self.targets_box)
        self.now_board.extra_grids.append(self.targets_host)
        self.now_board.columns_changed = lambda _columns: self._show_targets_row()

    def _show_targets_row(self) -> bool:
        """Les cartes de « Tes cibles » : ★ puis ☆, la plus grave d'abord, autant que de colonnes de la grille."""
        order = {severity: index for index, severity in enumerate(strategy.SEVERITIES)}
        targets = sorted(
            (t for t in (self.view or {}).get("targets") or [] if t.get("address") is not None),
            key=lambda t: (t.get("kind") != "squad", order.get(str(t.get("severity")), len(order))),
        )
        changed = False
        self.targets_all.setText(tr(TARGETS_ALL_WORDS).format(_count(len(targets))))
        self.targets_all.setVisible(bool(targets))
        self.targets_empty.setVisible(not targets)
        columns = max(self.now_board.columns, 1)
        previous = self.targets_cards
        visible = []
        appearance = (i18n.interface().code, terms.language(), theme.is_dark(), self.rules.strategy.stale_hours)
        for index, target in enumerate(targets[:columns]):
            address = int(target["address"])
            source = self._card_by_key(target.get("card"))
            inputs = (appearance, target, source, self.cards_of(address))
            you = self._your_part(address)
            if index < len(previous) and previous[index].display_inputs == inputs:
                card = previous[index]
                if card.you_label is not None and card.you_label.text() != you:
                    card.you_label.setText(you)
                    changed = True
                visible.append(card)
                continue
            card = TargetCard(target, you, card=source, stale_hours=self.rules.strategy.stale_hours)
            card.display_inputs = copy.deepcopy(inputs)
            card.clicked.connect(
                lambda address, t=target: self.main.open_system(address, str(t["name"]), facet="powerplay")
            )
            card.copy_requested.connect(self.main._copy_name)
            card.menu_builder = lambda c=card: self._target_menu(c)
            self.targets_grid.addWidget(card, 0, index)
            visible.append(card)
        self.targets_cards = visible
        for old in previous:
            if old not in visible:
                self.targets_grid.removeWidget(old)
                if old.open_menu is not None:
                    old.open_menu.close()
                old.hide()
                old.deleteLater()
        # les colonnes de la grille d'avant (trois à 1 920 px) gardaient leur étirement : remis pour celles-ci seules
        used = len(self.targets_cards)
        for column in range(max(self.targets_grid.columnCount(), columns)):
            self.targets_grid.setColumnStretch(column, 1 if column < used else 0)
        self.targets_host.columns_used = max(used, 1)  # type: ignore[attr-defined]
        self.now_board._fit_grids()
        return changed or previous != visible

    def _target_menu(self, card: TargetCard) -> QMenu:
        revision = card.source_revision

        def current() -> bool:
            return card in self.targets_cards and card.source_revision == revision

        cards = self.cards_of(card.address)
        menu = system_menu.system_menu(
            self.main,
            card.address,
            str(card.target["name"]),
            facet="powerplay",
            cards=cards,
            parent=card,
            guard=current,
            share_card=lambda selected: self.share_card(selected, guard=current),
        )
        if key := card.target.get("card"):
            source = next((c for c in cards if c.get("key") == key), None)
            if source is not None:
                _add_instruction_action(
                    menu, self.main, source, card.lines.action, (self.view or {}).get("faction"), current
                )
        return menu

    def _your_merits(self, address: int) -> dict[str, Any] | None:
        """Ce que tu as fait dans un système sur la période du bilan (le calcul de la tuile Bilan), ou None."""
        for group in (self._activity or {}).get("groups") or []:
            for system in group.get("systems") or []:
                if system.get("address") == address and system.get("merits"):
                    return dict(system)
        return None

    def _your_part(self, address: int) -> str:
        """Ta part dans un système sur la période du bilan (le calcul de la tuile Bilan) : « toi, depuis le tick :
        déstabilisation 8 373 » ; rien sur la période : « toi, depuis le tick : rien ici »."""
        data = self._activity or {}
        period = present.period_words(data) if data else tr("calcul de ton bilan")
        system = self._your_merits(address)
        if system is not None:
            return tr(TARGET_YOU_WORDS).format(period, _merits_words(system))
        return tr(TARGET_YOU_NOTHING_WORDS).format(period) if data else period

    def _with_your_part(self, data: dict[str, Any]) -> dict[str, Any]:
        """La page « Cibles » avec sa colonne « Toi » : tes mérites dans chaque cible sur la période
        du bilan, la source de la tuile Bilan et de la rangée « Tes cibles » ; « - » sans rien sur la période, « … »
        tant que le bilan se calcule ; la phrase entière en infobulle (« toi, depuis le tick : … »)."""
        column = data.get("you_column")
        if not isinstance(column, int):
            return data
        rows: list[dict[str, Any]] = []
        for row in data.get("rows") or []:
            cells = list(row.get("cells") or [])
            if column < len(cells) and row.get("address") is not None:
                address = int(row["address"])
                system = self._your_merits(address)
                if self._activity is None:
                    cell: list[Any] = ["…", None, tr("calcul de ton bilan")]
                elif system is None:
                    cell = ["-", None, self._your_part(address)]
                else:
                    cell = [_merits_words(system), float(system.get("total_merits") or 0), self._your_part(address)]
                cells[column] = cell
            rows.append({**row, "cells": cells})
        return {**data, "rows": rows}

    def _table(self, kind: str) -> StrategyTable:
        if kind == "targets":
            table: StrategyTable = TargetsTable(
                self.main,
                kind,
                say=_say,
                cards_of=self.cards_of,
                add_target=self.open_add_target,
                set_target=self.target_address,
                squad_tip=lambda: squad_tips(self.engine.squadron()).get("squad") or tr(SQUAD_TIP),
            )
        else:
            table = StrategyTable(self.main, kind, say=_say, cards_of=self.cards_of)
        self.tables[kind] = table
        return table

    def _card_by_key(self, key: Any) -> dict[str, Any] | None:
        """Une carte du dernier tableau de bord, par sa clé (« pp:… », « bgs:… ») ; aucune sans tableau de bord."""
        if key is None:
            return None
        for section in (self.view or {}).get("sections") or []:
            for card in section.get("cards") or []:
                if card.get("key") == key:
                    return card
        return None

    def _make_card(self, card: dict[str, Any]) -> CardWidget:
        """Une carte et ses gestes : un clic hors de ses boutons ouvre la fiche consultée, facette « Powerplay et
        BGS » ; le clic droit et « ★ ▾ », le menu commun d'un système ; ses raisons restent dépliées d'un calcul à
        l'autre."""
        widget = CardWidget(
            card,
            tips=lambda: squad_tips(self.engine.squadron()),
            stale_hours=self.rules.strategy.stale_hours,
            unfolded=str(card.get("key")) in self.unfolded,
        )
        widget.unfolded_changed.connect(self._card_unfolded)
        widget.clicked.connect(
            lambda address: self.main.open_system(address, str(widget.card["name"]), facet="powerplay")
        )
        widget.menu_builder = lambda: self._preview_card_menu(widget)
        widget.target_requested.connect(self.target_address)
        widget.copy_requested.connect(self.main._copy_name)
        widget.share_requested.connect(self.share_card)
        return widget

    def _preview_card_menu(self, widget: CardWidget) -> QMenu:
        source = widget.card
        revision = widget.source_revision

        def current() -> bool:
            return not widget.retired and revision == widget.source_revision and source in self.cards_of(widget.address)

        menu = system_menu.system_menu(
            self.main,
            widget.address,
            str(source["name"]),
            facet="powerplay",
            cards=[source],
            parent=widget,
            guard=current,
            share_card=lambda card: self.share_card(card, guard=current),
        )
        _add_instruction_action(menu, self.main, source, widget.lines.action, (self.view or {}).get("faction"), current)
        return menu

    def refresh_instruction(self):
        receipt = object()
        self._instruction_request = receipt
        engine = self.engine
        owner = (self.main._context or {}).get("tracking_owner")
        if not owner:
            self._instruction_owner = None
            self.instruction_label.hide()
            self.instruction_end.hide()
            return

        def receive(reply):
            if (
                not isinstance(reply, tuple)
                or reply[0] is not self._instruction_request
                or owner != (self.main._context or {}).get("tracking_owner")
            ):
                return
            plan = reply[1]
            if plan and plan.get("owner") != owner:
                plan = None
            self._instruction_owner = owner
            self.instruction_label.setText(strategy_follow.describe(plan, i18n.interface()) if plan else "")
            self.instruction_label.setVisible(bool(plan))
            self.instruction_end.setText(
                tr("Fermer le suivi") if plan and plan["finished"] else tr("Terminer le suivi")
            )
            self.instruction_end.setVisible(bool(plan))

        self.main._request_view("strategy_instruction", lambda: (receipt, engine.instruction_progress()), receive)

    def _card_unfolded(self, key: str, unfolded: bool) -> None:
        """« + n raisons » d'une carte : dépliées, elles le restent quand le tableau de bord refait ses cartes."""
        if unfolded:
            self.unfolded.add(key)
        else:
            self.unfolded.discard(key)

    # --- sous-onglets et pages ------------------------------------------------------------------------------

    def current_key(self) -> str:
        """Le sous-onglet coché : « now », « plan », « targets », « tick », « power » ou « faction » (une page de
        section garde le sien coché)."""
        return SUBTABS[max(self.subtabs.currentIndex(), 0)]

    def current_table(self) -> StrategyTable | None:
        """La page en tableau affichée (un sous-onglet ou une page de section), ou None sur Maintenant et Plan."""
        widget = self.stack.currentWidget()
        return widget if isinstance(widget, StrategyTable) else None

    @property
    def table(self) -> QTableWidget:
        """Le tableau de la page affichée (celui de « Cibles » sur Maintenant et Plan)."""
        return (self.current_table() or self.tables["targets"]).table

    @property
    def table_kind(self) -> str | None:
        """Le genre de la page en tableau affichée (`strategy.table`), ou None."""
        current = self.current_table()
        return current.kind if current is not None else None

    def table_menu(self, row: int) -> QMenu | None:
        current = self.current_table()
        return current.table_menu(row) if current is not None else None

    def on_table_clicked(self, row: int, column: int) -> None:
        current = self.current_table()
        if current is not None:
            current.on_clicked(row, column)

    def show_subtab(self, key: str) -> None:
        """Montre un sous-onglet et sa page (depuis une page de section, son sous-onglet coché y revient)."""
        index = SUBTABS.index(key)
        if self.subtabs.currentIndex() != index:
            self.subtabs.setCurrentIndex(index)  # `on_subtab_changed`
        else:
            self.on_subtab_changed(index, persist=False)

    def on_subtab_changed(self, index: int, *, persist: bool = True) -> None:
        """Un sous-onglet choisi : sa page, retenue d'un lancement à l'autre ; seul le sous-onglet affiché construit ses
        cartes ou demande sa page."""
        key = SUBTABS[index]
        self.stack.setCurrentWidget(self.boards[key] if key in self.boards else self.tables[key])
        if not self._building and exposed(self.main.tabs, self):
            self.main._trace_screen_selection()
        if persist and not self._building:
            self.main._persist(SUBTAB_KEY, key)
        board = self.boards.get(key)
        if board is not None:
            if board.stale and self.view is not None:
                board.show_sections(self._sections_of(key))
            _trace_board(self)
            return
        self._request_table(key)

    def _sections_of(self, key: str) -> list[dict[str, Any]]:
        """Les sections d'un sous-onglet, dans l'ordre de `strategy.SECTIONS` : Maintenant, celles d'horizon « urgent »
        et « avant le tick » ; Plan, celles de « moyen terme »."""
        return [s for s in (self.view or {}).get("sections") or [] if _board_of(str(s.get("horizon"))) == key]

    def show_section(self, key: str) -> None:
        """Mène à une section (un nombre de la tuile de ta puissance) : son sous-onglet, défilé jusqu'à elle."""
        origin = _board_of(_horizon(key))
        self.show_subtab(origin)
        self.shown_section = key
        board = self.boards[origin]
        if self.view is not None and board.stale:
            board.show_sections(self._sections_of(origin))
        board.shown_section = key
        # la géométrie des sections refaites n'est connue qu'au tour suivant de la boucle
        QTimer.singleShot(0, self, lambda: board.scroll_to(key))

    def section_page(self, key: str) -> StrategyTable:
        """La page « Tout voir » d'une section, faite à sa première ouverture ; son retour mène à son sous-onglet."""
        kind = f"section:{key}"
        table = self.tables.get(kind)
        if table is None:
            origin = _board_of(_horizon(key))
            table = StrategyTable(
                self.main,
                kind,
                say=_say,
                cards_of=self.cards_of,
                back=tr("← {0}").format(tr(SUBTAB_LABELS[origin])),
                on_back=lambda o=origin: self.show_subtab(o),
            )
            self.tables[kind] = table
            self.stack.addWidget(table)
        return table

    def open_section(self, key: str) -> None:
        """« Tout voir (n) › » : la page de la section, toutes ses cartes en tableau, faite du tableau de bord en
        mémoire (aucun calcul de plus) ; son sous-onglet reste coché."""
        table = self.section_page(key)
        origin = _board_of(_horizon(key))
        self.section_origin = origin
        self.subtabs.blockSignals(True)
        self.subtabs.setCurrentIndex(SUBTABS.index(origin))
        self.subtabs.blockSignals(False)
        self.stack.setCurrentWidget(table)
        if exposed(self.main.tabs, self):
            self.main._trace_screen_selection()
        self._fill_section(key)

    def _fill_section(self, key: str) -> None:
        table = self.tables[f"section:{key}"]
        if self.view is None:
            table.source = None
            table.show_failure(tr("Calcul du tableau de bord…"))
            return
        inputs = (
            i18n.interface().code,
            terms.language(),
            theme.is_dark(),
            self.view.get("reference"),
            self.view.get("faction"),
            _section(self.view, key),
        )
        if inputs != table.source:
            table.apply(strategy.section_table(self.view, key))
            table.source = inputs

    def back(self) -> None:
        """Le retour d'une page : une page de section revient à son sous-onglet, un autre sous-onglet à Maintenant."""
        current = self.current_table()
        if current is not None and current.kind.startswith("section:"):
            self.show_subtab(self.section_origin)
        else:
            self.show_subtab("now")

    def location(self) -> navigation.Location:
        """Où en est l'écran : une page en tableau et sa ligne choisie, ou Maintenant, ou Plan ; et le défilement."""
        current = self.current_table()
        if current is not None:
            found = current.chosen()
            title = None
            if current.kind.startswith("section:"):
                title = strategy.section_title(current.kind.split(":", 1)[1], (self.view or {}).get("faction"), tr)
            return navigation.Location(
                "strategy",
                f"table:{current.kind}",
                address=found[0] if found else None,
                name=found[1] if found else None,
                scroll=current.table.verticalScrollBar().value(),
                title=title,
            )
        key = self.current_key()
        board = self.boards[key if key in self.boards else "now"]
        return navigation.Location("strategy", None if key == "now" else key, scroll=board.verticalScrollBar().value())

    def restore(self, location: navigation.Location) -> None:
        """Revient à un endroit noté : une page et sa ligne (retrouvée par son adresse : la page a pu se recalculer),
        Maintenant ou Plan et leur défilement."""
        page = location.page or ""
        if page.startswith("table:"):
            kind = page.split(":", 1)[1]
            if kind.startswith("section:"):
                self.open_section(kind.split(":", 1)[1])
            else:
                self.tables[kind].select_later(location.address, location.scroll)
                self.show_subtab(kind)
                return
            self.tables[kind].select_later(location.address, location.scroll)
            return
        key = page if page in self.boards else "now"
        self.show_subtab(key)
        self.boards[key].verticalScrollBar().setValue(location.scroll)

    def target_kind(self, address: int) -> str | None:
        """La sorte de cible d'un système d'après le dernier tableau de bord (« squad », « perso »), ou None."""
        return next(
            (t.get("kind") for t in (self.view or {}).get("targets") or [] if t.get("address") == address), None
        )

    def cards_of(self, address: int) -> list[dict[str, Any]]:
        """Les cartes d'un système dans le dernier tableau de bord, une fois chacune, dans l'ordre des sections :
        celles que le menu commun propose de partager. Aucun calcul : sans tableau de bord, aucune."""
        seen: set[str] = set()
        found: list[dict[str, Any]] = []
        for section in (self.view or {}).get("sections") or []:
            for card in section.get("cards") or []:
                key = str(card.get("key"))
                if card.get("address") == address and key not in seen:
                    seen.add(key)
                    found.append(card)
        return found

    # --- calcul et affichage ---------------------------------------------------------------------------------

    def _retire_board_reads(self) -> None:
        visit = getattr(self.main, "_navigation_visit", None)
        if isinstance(visit, navigation_trace.Visit) and visit.is_strategy_board:
            visit.supersede_board_reads()

    def mark_stale(self) -> None:
        self._retire_board_reads()
        self.last_request = 0.0
        self._strategy_generation = getattr(self, "_strategy_generation", 0) + 1
        self._strategy_retry_used = False

    def window_visibility_changed(self, visible: bool) -> None:
        """Retain the displayed cards and suspend view requests until the window returns."""
        if self._window_suspended == (not visible):
            return
        self._window_suspended = not visible
        if visible:
            QTimer.singleShot(0, self, self._resume_window)
        elif self._strategy_inflight_context is not None:
            self.mark_stale()
            self._strategy_inflight_context = None

    def _resume_window(self) -> None:
        if (
            not self._window_suspended
            and self.main.isVisible()
            and not self.main.isMinimized()
            and not self.main.quitting
            and exposed(self.main.tabs, self)
        ):
            self.trace_visible_board()
            self.refresh_if_stale()

    def refresh_if_stale(self) -> None:
        if self._window_suspended:
            return
        self._show_age()  # l'horloge de la fenêtre : l'âge du calcul avance sans rien recalculer
        if time.monotonic() - self.last_request >= REFRESH_SECONDS:
            self.refresh(join_pending=True)
        elif self._activity_context != self._current_activity_context():
            self.refresh_activity()
        elif self._activity_request is None:
            self._retry_visible_activity()

    def _show_age(self) -> None:
        """« calculé il y a 3 min » : l'âge du tableau de bord affiché, l'heure du calcul en infobulle."""
        stamp = (self.view or {}).get("generated_at")
        photo = _ranking_photo_time(self.view or {}) if _ranking_efforts_present(self.view or {}) else None
        try:
            hours = (self.engine.clock() - parse_timestamp(str(stamp))).total_seconds() / 3600
        except (TypeError, ValueError):
            hours = None
        photo_label = getattr(self, "ranking_photo_label", None)
        if photo_label is not None:
            qualification = (
                tr("Efforts : classement du {0} à {1} UTC · actualité non garantie").format(
                    i18n.interface().date(photo), photo.strftime("%H:%M")
                )
                if photo is not None
                else tr("Efforts du classement indisponibles : date ou source non confirmée.")
                if (self.view or {}).get("ranking_effort_unavailable") is True
                else ""
            )
            photo_label.setText(qualification)
            photo_label.setVisible(bool(qualification))
        if hours is None and photo is None:
            return
        text = tr(COMPUTED_WORDS).format(track_view.age(max(hours, 0.0))) if hours is not None else ""
        if (self.view or {}).get("market_selection_pending"):
            text = (
                tr("Calcul local non actualisé")
                if (self.view or {}).get("candidate_run_id") is not None
                else tr("aucun classement calculé")
            )
        self.info.setText(text)
        tip = tr("calculé à {0}").format(_clock(stamp, local=True)) if hours is not None else ""
        if (self.view or {}).get("market_selection_pending") and (self.view or {}).get("candidate_run_id") is not None:
            tip = tr("classement avant le choix de marché") + (" · " + tip if tip else "")
        self.info.setToolTip(tip)

    def refresh(self, force: bool = False, *, dashboard_only: bool = False, join_pending: bool = False) -> None:
        if getattr(self, "_window_suspended", False):
            if force:
                self.mark_stale()
            else:
                self.last_request = 0.0
            return
        if not dashboard_only:
            self.last_request = time.monotonic()
        if force:
            self._signature = None
            self._strategy_generation = getattr(self, "_strategy_generation", 0) + 1
            self._strategy_retry_used = False
        context = _strategy_context(self)
        if context is None:
            self._retire_board_reads()
        elif not (join_pending and context == getattr(self, "_strategy_inflight_context", None)):
            self._strategy_request_seq = getattr(self, "_strategy_request_seq", 0) + 1
            receipt = self._strategy_request_seq
            self._strategy_inflight_context = context
            if getattr(self, "_strategy_context_received", None) != context:
                self._strategy_context_received = context
                self._strategy_context_floor = receipt
                self._retire_board_reads()
            engine = self.engine

            def compute() -> _StrategyReply:
                try:
                    value = engine.strategy()
                except Exception as exc:  # noqa: BLE001 - the failure belongs to this exact request
                    value = exc
                return _StrategyReply(engine, context, receipt, value)

            self.main._request_view("strategy", compute, self.apply_view)
        if dashboard_only:
            return
        self.refresh_activity()
        self.refresh_instruction()
        if not self._names_loaded:
            self._names_loaded = True
            self.main._request_view("strategy_factions", self.engine.strategy_faction_names, self._apply_names)
        current = self.current_table()
        if current is not None and not current.kind.startswith("section:"):
            self._request_table(current.kind)  # la page affichée se recalcule, ses lignes restent jusque-là

    def _apply_names(self, names: Any) -> None:
        if isinstance(names, list):
            self.faction_model.setStringList([str(n) for n in names])
            navigation_trace.admitted("strategy_factions")

    def _retry_strategy(self) -> None:
        """Coalesce a mismatched reply into one later worker request."""
        if getattr(self, "_window_suspended", False):
            self.last_request = 0.0
            return
        if getattr(self, "_strategy_retry_pending", False) or getattr(self, "_strategy_retry_used", False):
            return
        self._strategy_retry_pending = True
        self._strategy_retry_used = True

        def retry() -> None:
            self._strategy_retry_pending = False
            self.refresh(dashboard_only=True)

        QTimer.singleShot(0, retry)

    def apply_view(self, reply: Any) -> None:
        """Accept only a correlated worker reply; bare historical calls are not proof."""
        if not isinstance(reply, _StrategyReply):
            return
        if reply.engine is self.engine and reply.receipt == getattr(self, "_strategy_request_seq", 0):
            self._strategy_inflight_context = None

        def retry_once() -> None:
            self.last_request = time.monotonic() if getattr(self, "_strategy_retry_used", False) else 0.0
            self._strategy_generation = getattr(self, "_strategy_generation", 0) + 1
            self._retry_strategy()

        context = _strategy_context(self)
        floor = getattr(self, "_strategy_context_floor", 0)
        admitted = getattr(self, "_strategy_admitted_seq", 0)
        if (
            context is None
            or reply.engine is not self.engine
            or reply.context != context
            or reply.context != getattr(self, "_strategy_context_received", None)
            or reply.receipt < floor
            or reply.receipt <= admitted
        ):
            changed = (
                [key for key, sent, live in zip(_STRATEGY_INPUTS, reply.context, context, strict=False) if sent != live]
                if context is not None and reply.engine is self.engine
                else []
            )
            navigation_trace.refused("strategy_context_" + "+".join(changed) if changed else "strategy_context")
            if context is not None and reply.receipt >= floor and reply.receipt > admitted:
                tabs = getattr(self.main, "tabs", None)
                if (
                    changed
                    and self.view is None
                    and reply.receipt == self._strategy_request_seq
                    and tabs is not None
                    and exposed(tabs, self)
                ):
                    # A newly observed external input gets its own first read while the board is empty.
                    self._strategy_retry_used = False
                retry_once()
            return
        view = reply.value
        if isinstance(view, navigation_trace.ReadCancelled):
            navigation_trace.refused(view.reason)
            return
        if isinstance(view, CandidateSelectionChanged):
            navigation_trace.refused("market_selection")
            retry_once()
            return
        if isinstance(view, Exception):
            navigation_trace.refused("calculation_error")
            self._strategy_admitted_seq = reply.receipt
            self.info.setText(tr("tableau de bord impossible : {0}").format(view))
            retry_once()
            return
        if not isinstance(view, dict):
            return
        stamp = view.get("market_selection_stamp")
        expected = context[-2]
        if not isinstance(stamp, str) or not stamp or (expected is not None and stamp != expected):
            navigation_trace.refused("market_selection")
            retry_once()
            return
        if view.get("ranking_epoch") != context[0]:
            navigation_trace.refused("ranking_revision")
            retry_once()
            return
        # A first worker snapshot can initialize the Main RAM stamp. Every
        # later result is checked against that actual received choice.
        if expected is None:
            if not self.main._receive_market_selection_stamp(stamp):
                retry_once()
                return
        self._strategy_admitted_seq = reply.receipt
        self._strategy_retry_used = False
        self._trace_strategy_withdrawn = False
        self._paint_view(view)
        _trace_board(self, accepted=navigation_trace.admitted("strategy"))

    def _paint_view(self, view: dict[str, Any]) -> None:
        """Render a worker-admitted or explicitly local independent projection."""
        view = _strategy_photo_view(view)
        show = getattr(self.main, "show_strategy_badge", None)
        if show is not None:
            show(view)  # the badge receives the same admitted view as the cards
        self.view = view
        # les consignes de « Quoi faire » viennent de ce tableau de bord : Ici et la fiche consultée, qui a pu le
        # demander (seule Ici les reprenait, la fiche consultée attendait son prochain calcul)
        for sheet in getattr(self.main, "sheets", ()):
            sheet.dashboard_changed()
        for board in self.boards.values():
            board.stale = True
        if self.boards and (self._window_suspended or not exposed(self.main.tabs, self)):
            self._layout_pending = True
            return
        self._render_dashboard(view)

    def _render_dashboard(self, view: dict[str, Any]) -> None:
        """Render the selected board or section from the admitted view already in memory."""
        self._layout_pending = False
        self._show_perimeter(view)
        self._show_age()
        header_changed = self._show_summaries(view)
        if header_changed and "now" in self.boards:
            self.boards["now"].render_revision += 1
        self._show_counts()
        # seul le sous-onglet affiché refait ses cartes ; les autres à leur affichage
        current = self.stack.currentWidget()
        if isinstance(current, strategy_board.Board):
            bar = current.verticalScrollBar()
            position = bar.value()
            current.show_sections(self._sections_of(current.key))
            bar.setValue(min(position, bar.maximum()))
        table = self.current_table()
        if table is not None and table.kind.startswith("section:"):
            self._fill_section(table.kind.split(":", 1)[1])

    def market_selection_changed(self, facts: dict[str, Any]) -> None:
        """Withdraw stale personal figures while retaining public cards and their order."""
        self.mark_stale()
        stamp = facts.get("stamp")
        if self.view is not None and isinstance(stamp, str) and stamp:
            source = self.view.get("independent")
            if source is None and not _ranking_efforts_present(self.view):
                source = self.view
            if isinstance(source, dict) and not _ranking_efforts_present(source):
                # The old independent facts are a retained calculation, not a
                # new ranking or a claim that they were computed for this choice.
                self._trace_strategy_withdrawn = True
                self._paint_view({**source, "market_selection_stamp": stamp, "market_selection_pending": True})
                _trace_board(self)

    def _show_perimeter(self, view: dict[str, Any]) -> None:
        """La puce du périmètre : la faction suivie (son nom exact) et les adversaires suivis (« tous les
        adversaires », un ou deux noms, ou leur nombre)."""
        faction = view.get("faction") or self.faction_value or tr(strategy_bar.NO_FACTION_CHIP_WORDS)
        targeted = sorted(view.get("target_powers") or [])
        if not targeted:
            rivals = tr(strategy_bar.ALL_RIVALS_WORDS)
        elif len(targeted) <= 2:
            rivals = ", ".join(targeted)
        else:
            rivals = tr(strategy_bar.RIVALS_COUNT_WORDS).format(_count(len(targeted)))
        self.perimeter_button.setText(tr(strategy_bar.PERIMETER_WORDS).format(faction, rivals))

    def _show_counts(self) -> None:
        """Le compte des sous-onglets : « Cibles n », tes cibles ; « Au tick n », les lignes de la dernière page du tick
        calculée ce cycle, rien avant (la calculer pour l'onglet coûterait un contexte entier)."""
        view = self.view or {}
        targets = len(view.get("targets") or [])
        self.subtabs.setTabText(
            SUBTABS.index("targets"), tr(COUNTED_TAB_WORDS).format(tr(SUBTAB_LABELS["targets"]), _count(targets))
        )
        cycle = (view.get("cycle") or {}).get("cycle")
        rows = self._tick_rows[1] if self._tick_rows is not None and self._tick_rows[0] == cycle else None
        label = tr(SUBTAB_LABELS["tick"])
        self.subtabs.setTabText(
            SUBTABS.index("tick"), tr(COUNTED_TAB_WORDS).format(label, _count(rows)) if rows is not None else label
        )

    def _show_status(self, view: dict[str, Any]) -> None:
        """La ligne d'état de Maintenant (← la tuile Cycle) : le cycle et son tick (UTC et chez toi), les données
        (systèmes de ta puissance observés ce cycle, et depuis 24 h, en couleur d'avertissement si aucun), d'où partent
        les distances. L'infobulle garde le périmètre Discord quand il diffère de celui de l'écran (décision 8)."""
        cycle = view["cycle"]
        power = view["power_summary"]
        tick = cycle.get("tick_at")
        when = tr(STATUS_TICK_WORDS).format(
            cycle["cycle"],
            _clock(tick, with_date=True),
            _clock(tick, "%H:%M", local=True),
            track_view.duration(float(cycle["hours_to_tick"])),
        )
        recent = int(power.get("recent") or 0)
        observed, systems = _num(power.get("observed")), _num(power.get("systems"))
        if not view.get("power"):
            data = html.escape(tr(POWER_UNSET))
        elif recent:
            data = html.escape(tr(DATA_WORDS).format(observed, systems, _num(recent)))
        else:
            words = html.escape(tr(DATA_NONE_WORDS).format(observed, systems))
            data = f"<span style='color:{theme.color('warn')}'>{words}</span>"
        distances = html.escape(tr(DISTANCES_WORDS).format(view.get("reference") or "?"))
        self.status_line.setText(rich(" · ".join((html.escape(when), data, distances))))
        tip = tr(HELP_TEXT)
        scope = view.get("discord_scope") or {}
        if scope and (scope.get("pp_controlled_only") or not _same_scope(scope, view)):
            reach, warning = present.discord_scope_reach(scope)
            tip += "\n\n" + tr(DISCORD_SCOPE_TIP).format(
                reach, scope.get("window_hours"), present.settings_path("discord")
            )
            if scope.get("pp_controlled_only"):
                tip += " " + present.powerplay_territory_text(scope)
            if warning:
                tip += f" {warning}."
        self.status_line.setToolTip(tip)

    def _show_power_summary(self, view: dict[str, Any], accent: str) -> None:
        """Show the power behind the guidance, or open the profile when it is missing."""
        chosen = view.get("power")
        card = self.summary_power
        action = "power" if chosen else "profile_power"
        if card.kind != action:
            card.kind = action
            card.set_actionable(True)
        if not chosen:
            choose = tr(CHOOSE_POWER)
            card.show_values(
                tr("Puissance"), tr("non renseignée"), [f"<span style='color:{accent}'>{html.escape(choose)}</span>"]
            )
            card.setToolTip(choose)
            card.setAccessibleDescription(choose)
            self.tables["power"].show_head([tr(POWER_UNSET)])
            return
        card.setToolTip(card.hint)
        power = view["power_summary"]
        # chaque nombre est le compte de la section du même nom, plus bas : un clic dessus y mène (décision 5)
        self.summary_power.show_parts(
            str(chosen),
            [
                (tr(strategy.DEFEND_WORDS).format(_count(len(_section(view, "defend_now")))), "defend_now"),
                (tr(strategy.VERIFY_WORDS).format(_count(len(_section(view, "verify_now")))), "verify_now"),
            ],
            [f"<span style='color:{accent}'>{html.escape(tr(ALL_MINE_WORDS))}</span>"],
        )
        self.tables["power"].show_head(
            [
                strategy.systems_text(power["systems"], power["by_state"], i18n.interface(), terms.language()),
                tr("relevés ce cycle : {0} ; angles morts : {1}").format(
                    _count(power["observed"]), _count(power["blind"])
                ),
                html.escape(strategy.undermined_text(power, view.get("window_hours"), i18n.interface())),
                tr("cycle : {0}").format(strategy.totals_text(power, units.control_units(i18n.interface()))),
                tr("acquisitions en jeu : {0}, acquises si l'avance tient : {1}").format(
                    _count(power["acquisitions"]), _count(power["acquired"])
                ),
            ]
        )

    def _show_summaries(self, view: dict[str, Any]) -> bool:
        """Show the cycle, power and faction in the dashboard and the corresponding tables."""
        # Only the summaries use this comparison. A board inspects its own headers and visible cards.
        cycle = view.get("cycle") or {}
        signature = json.dumps(
            [
                i18n.interface().code,
                terms.language(),
                theme.is_dark(),
                view.get("power"),
                view.get("power_summary"),
                view.get("faction_summary"),
                view.get("reference"),
                view.get("window_hours"),
                view.get("radius_ly"),
                view.get("discord_scope"),
                cycle.get("cycle"),
                cycle.get("tick_at"),
                track_view.duration(float(cycle.get("hours_to_tick") or 0)),
                len(view.get("targets") or []),
                [
                    (s["key"], len(s.get("cards") or []))
                    for s in view.get("sections") or []
                    if s.get("key") in ("defend_now", "verify_now", "faction_now")
                ],
            ],
            sort_keys=True,
            default=str,
        )
        if self._signature == signature:
            return self._show_targets_row()
        self._signature = signature
        self._show_status(view)
        accent = theme.color("accent")
        self._show_power_summary(view, accent)
        faction = view.get("faction_summary")
        ui = i18n.interface()
        if faction:
            lines = [
                tr(FACTION_PRESENT_WORDS).format(_count(faction["present"]), _count(faction["controlled"])),
                tr(FACTION_CONFLICTS_WORDS).format(
                    _count(faction["conflicts"]),
                    "?" if faction["days_won"] is None else _count(faction["days_won"]),
                    "?" if faction["days_lost"] is None else _count(faction["days_lost"]),
                    _count(faction["pending_conflicts"]),
                ),
                tr(FACTION_RISKS_WORDS).format(_count(faction["retreat_risk"]), _count(faction["expansion_sources"])),
            ]
            if faction.get("mean_influence") is not None:
                lines.append(tr(FACTION_MEAN_WORDS).format(ui.pct(faction["mean_influence"])))
            lines.append(
                tr(FACTION_HISTORY_WORDS).format(ui.decimal(float(faction["history_days"])))
                if faction.get("history_days")
                else tr(FACTION_NO_HISTORY_WORDS)
            )
            urgent = len(_section(view, "faction_now"))
            self.summary_faction.show_values(
                str(faction["faction"]),
                ui.ntr(*URGENCIES_WORDS, urgent).format(_count(urgent)) if urgent else tr(NOTHING_URGENT_WORDS),
                [f"<span style='color:{accent}'>{html.escape(tr(ALL_FACTION_WORDS))}</span>"],
            )
            self.tables["faction"].show_head(lines)
        else:
            self.summary_faction.show_values(
                tr("Faction"), tr("aucune"), [tr(NO_FACTION_WORDS).format(present.settings_path("squadron"))]
            )
            self.tables["faction"].show_head([tr(NO_FACTION_WORDS).format(present.settings_path("squadron"))])
        self._show_targets_row()
        return True

    def focus_changed(self, _address: Any) -> None:
        """Un jour ciblé relevé, confirmé ou refusé : le tableau de bord se recalcule au prochain passage (l'effort des
        cartes en mérites) ; la fiche du système est la fiche consultée, qui suit l'évènement elle-même."""
        self.mark_stale()

    def _my_power(self) -> str | None:
        return str(getattr(self.engine, "power", None) or (self.view or {}).get("power") or "") or None

    def show_dashboard(self) -> None:
        """Maintenant (l'écran d'ouverture « Stratégie › Maintenant », Alt+Gauche depuis un sous-onglet) : un saut,
        l'historique de retour de la fenêtre s'oublie."""
        self.show_subtab("now")
        history = getattr(self.main, "history", None)
        if history:
            history.clear()
        show = getattr(self.main, "_show_back_buttons", None)
        if show is not None:
            show()

    # --- pages en tableau ------------------------------------------------------------------------------------

    def open_table(self, kind: str) -> None:
        """Une page : « activity », l'écran Bilan ; « section:{clé} », la page d'une section ; sinon son sous-onglet."""
        if kind == "profile_power":
            self.main.open_profile_editor(anchor=self.summary_power)
            self.main.profile_editor.power_box.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        if kind == "activity":
            self.main.show_recap()  # la tuile « Bilan » : l'écran Bilan, où vivent le tableau et le rapport
            return
        if kind.startswith("section:"):
            self.open_section(kind.split(":", 1)[1])
            return
        self.show_subtab(kind)

    def _request_table(self, kind: str) -> None:
        """Le calcul d'une page de sous-onglet, au fil des vues sous un nom à elle : une page demandée n'en remplace pas
        une autre ; ses lignes restent à l'écran jusqu'aux nouvelles."""
        if self._window_suspended:
            self.last_request = 0.0
            return
        table = self.tables[kind]
        if not table.loaded:
            table.legend.setText(tr("calcul de la page"))
        self.main._request_view(
            f"strategy_table:{kind}",
            lambda: self.engine.strategy_table(kind),
            lambda data, k=kind: self._apply_table(k, data),
        )

    def apply_table(self, data: Any) -> None:
        """Une page arrivée (`strategy.table`), rangée par son genre."""
        if isinstance(data, dict) and data.get("kind") in self.tables:
            self._apply_table(str(data["kind"]), data)

    def _apply_table(self, kind: str, data: Any) -> None:
        expected = getattr(self.main, "_market_selection_stamp", None)
        if isinstance(data, dict) and expected is not None and data.get("market_selection_stamp") != expected:
            self.mark_stale()
            return
        table = self.tables[kind]
        if isinstance(data, Exception):
            table.show_failure(tr("page impossible : {0}").format(data))
            return
        if not isinstance(data, dict) or data.get("kind") != kind:
            return
        # les pages de Stratégie arrivent en messages (C2) : chacune se rend ici ; « Cibles » prend ici sa colonne
        # « Toi », du bilan de la tuile Bilan, et se refait quand il arrive (`_apply_activity`)
        if kind == "targets":
            self._targets_page = data
            data = self._with_your_part(data)
        table.apply(data)
        if kind == "tick":
            self._tick_rows = (((self.view or {}).get("cycle") or {}).get("cycle"), len(data["rows"]))
            self._show_counts()

    # --- partage Discord --------------------------------------------------------------------------------------

    def share_digest(self, kind: str) -> None:
        """Synthèse calculée comme les rapports (sans tes cibles perso, cibles d'escadron marquées ★ ou dans leur
        section, puissances visées des réglages Discord), hors de l'interface : une à trois secondes."""
        engine = self.engine
        destination = engine.public_destination(kind)
        self.main.statusBar().showMessage(
            tr("synthèse {0} en calcul…").format(share.kind_label(kind, i18n.interface()))
        )

        def show(data: Any) -> None:
            if isinstance(data, Exception):
                self.main.statusBar().showMessage(tr("synthèse impossible : {0}").format(data), 10000)
                return
            self.main.statusBar().clearMessage()
            # l'aperçu s'ouvre sur la phrase du périmètre Discord, celle de l'écran Réglages (décision 8)
            scope = present.discord_scope_html(data["scope"], kind, theme.color("warn"))
            self._open_preview(destination, data["payload"], scope, lang=share.channel_lang(kind, data["language"]))

        self.main._request_public_preview(
            kind, lambda selected: engine.digest_preview(selected, language=destination.language), show
        )

    def share_card(self, card: Any, detail: Any = None, *, guard: Callable[[], bool] | None = None) -> None:
        """Partage une carte ; une carte BGS emporte le tableau d'influence de sa fiche, calculée au besoin."""
        click = object()
        self._card_share_click = click
        engine = self.engine
        kind = share.card_kind(card)
        destination = engine.public_destination(kind)
        language = share.channel_lang(kind, destination.language)
        if detail is not None or kind != "bgs":
            # une carte calculée par la fenêtre, rendue dans la langue du salon, sans recalcul (C2, C3)
            self._open_preview(destination, share.card_message(card, detail, lang=language))
            return
        address = int(card["address"])

        def read() -> tuple[object, Any]:
            try:
                return click, engine.strategy_detail(address)
            except Exception:  # noqa: BLE001 - the selected card still has its own public facts
                log.exception("Unable to read the BGS detail for the selected card")
                return click, None

        def show(reply: Any) -> None:
            if self._card_share_click is not click or not isinstance(reply, tuple) or len(reply) != 2:
                return
            request, detail = reply
            if request is not click or self.engine is not engine or guard is not None and not guard():
                return
            if detail is not None and (not isinstance(detail, dict) or detail.get("address") != address):
                return
            self._open_preview(destination, share.card_message(card, detail, lang=language))

        self.main._request_view("share_detail", read, show)

    # --- ton bilan (décision D161) -----------------------------------------------------------------------------

    def _activity_period(self) -> str:
        """La période de l'écran Bilan, qui fait foi pour les deux écrans."""
        squad = getattr(self.main, "squad_page", None)
        if squad is not None:
            return str(squad.period())
        return contribution.parse_period(self.main._ui_state("squad_period"))

    def _current_activity_context(self) -> tuple[str, datetime | None]:
        period = self._activity_period()
        return period, contribution.fixed_period_start(period, self.engine.clock())

    def _show_activity_targets(self) -> None:
        self._show_targets_row()
        if self._targets_page is not None:
            self.tables["targets"].apply(self._with_your_part(self._targets_page))

    def _clear_activity_period(self) -> None:
        self._activity = None
        self._activity_surface = None
        self.summary_activity.show_values(tr("Bilan"), "…", [tr("calcul de ton bilan")])
        self._show_activity_targets()

    def _retry_visible_activity(self) -> None:
        if (
            self._activity_request is None
            and exposed(self.main.tabs, self)
            and not self.main.quitting
            and not self.main._merits_stopping
        ):
            self.refresh_activity()

    def _trace_activity(self, *, painted: bool = False) -> None:
        visit = getattr(self.main, "_navigation_visit", None)
        if (
            self._activity_surface is None
            or visit is None
            or visit.screen != "strategy"
            or visit.facet != "now"
            or not exposed(self.main.tabs, self)
        ):
            return
        request = navigation_trace.current_request(visit)
        visit.prepare_surface("strategy_activity", self._activity_surface, "received" if request else "cache", request)
        value = self.summary_activity.value
        if painted and value.isVisible() and not value.visibleRegion().isEmpty():
            visit.paint_surface("strategy_activity")

    def refresh_activity(self) -> None:
        """La tuile « Bilan », calculée à part du tableau de bord (elle n'entre jamais dans ce qui se partage) : le même
        calcul que l'écran Bilan sur sa période (`AppEngine.recap`, gardé une minute), pas un second."""
        if self._window_suspended:
            self._activity_request = None
            return
        context = self._current_activity_context()
        period, _start = context
        if self._activity_context is not None and self._activity_context != context:
            self._clear_activity_period()
        self._activity_context = context
        engine = self.engine
        generation = engine.recap_generation()
        request = self._activity_request = object()

        def compute():
            try:
                return request, engine.recap_for_ui(period, expected_generation=generation)
            except Exception as exc:  # The failure belongs to the same request as a successful result.
                return request, exc

        def receive(reply):
            if (
                not isinstance(reply, tuple)
                or len(reply) != 2
                or reply[0] is not request
                or self._activity_request is not request
                or self.engine is not engine
                or self._activity_period() != period
            ):
                navigation_trace.refused("recap_context")
                return
            if self._current_activity_context() != context:
                navigation_trace.refused("recap_context")
                self._activity_context = None
                self._activity_request = None
                self._clear_activity_period()
                if exposed(self.main.tabs, self):
                    QTimer.singleShot(0, self, self._retry_visible_activity)
                return
            if engine.recap_generation() != generation:
                navigation_trace.refused("recap_generation")
                self._activity_request = None
                if exposed(self.main.tabs, self):
                    QTimer.singleShot(0, self, self._retry_visible_activity)
                return
            value = reply[1]
            if isinstance(value, dict):
                identity = value.get("identity")
                if (
                    value.get("period") != period
                    or not isinstance(identity, dict)
                    or identity.get("generation") != generation
                ):
                    navigation_trace.refused("recap_context")
                    return
            self._apply_activity(value)

        self.main._request_view("strategy_activity", compute, receive)

    def _apply_activity(self, result: Any) -> None:
        if isinstance(result, Exception):
            self._activity_surface = None
            self.summary_activity.show_values(
                tr("Bilan"), "?", [html.escape(tr("calcul impossible : {0}").format(result))]
            )
            return
        if isinstance(result, dict) and isinstance(result.get("activity"), dict):
            self._activity = result["activity"]
            self._show_activity_targets()
            # le chiffre de tête et le libellé d'action : les autres lignes sont celles de l'écran Bilan qu'elle ouvre
            title, value, _lines = present.activity_card(result["activity"], theme.color("danger"))
            action = f"<span style='color:{theme.color('accent')}'>{html.escape(tr(SEE_RECAP_WORDS))}</span>"
            self.summary_activity.show_values(title, value, [action])
            self._activity_surface = title, value, action
            navigation_trace.admitted("strategy_activity")
            self._trace_activity()

    def activity_changed(self) -> None:
        """La période du bilan ou la signature a changé : la tuile « Bilan » suit."""
        self.refresh_activity()

    def share_activity(self, scope: str) -> None:
        """Aperçu de ton rapport personnel (complet ou cibles d'escadron seules), sur la période de l'écran Bilan :
        l'aperçu en choisit d'autres pour ce message seulement, et l'envoi part de lui (`ReportPreview`)."""
        open_report_preview(self, self._activity_period(), scope)

    def _open_preview(
        self, destination: PublicDestination, payload: dict[str, Any], scope: str = "", *, lang: i18n.Lang | None = None
    ) -> None:
        self.share_dialog = SharePreview(
            self,
            destination.kind,
            payload,
            destination.configured,
            scope=scope,
            lang=lang,
            public_destination=destination,
        )
        self.share_dialog.open()

    # --- actions ---------------------------------------------------------------------------------------------

    def open_add_target(self) -> strategy_bar.TargetDialog:
        """« + Cible… » : le dialogue, la sorte par défaut cochée (décision 9 : d'escadron si un escadron est reconnu,
        perso sinon ; l'escadron lu à l'ouverture, les journaux l'écrivent sans prévenir la fenêtre)."""
        squadron = self.engine.squadron()
        bar = getattr(self.main, "context_bar", None)
        index = getattr(bar, "index", None)
        dialog = strategy_bar.TargetDialog(
            self,
            hits=lambda text: list(index.hits(text)) if index is not None else [],
            target=self._add_target,
            default_kind=present.default_target_kind(squadron),
            squad_tip=squad_tips(squadron).get("squad") or tr(SQUAD_TIP),
        )
        self.target_dialog = dialog
        dialog.open()
        dialog.field.setFocus(Qt.FocusReason.OtherFocusReason)
        return dialog

    def _add_target(self, name: str, address: int | None, kind: str, explicit_kind: bool = False) -> str | None:
        """Cible le système du dialogue ; None, ou la raison du refus. Une cible perso faute d'escadron se dit avec
        l'invitation de la décision 9."""
        try:
            _address, label = self.engine.target_system(name, kind, address=address)
        except Exception as exc:  # noqa: BLE001 - le dialogue dit pourquoi
            return tr("cible impossible : {0}").format(i18n.reason(exc))
        if kind == "perso" and not explicit_kind and present.squadron_unknown(self.engine.squadron()):
            message = tr(PERSONAL_BY_DEFAULT_WORDS).format(label, present.settings_path("squadron"))
        else:
            message = tr("{0} : {1}, relevée en priorité et suivie par l'historique").format(
                label, tr(TARGET_LABELS[kind]).lower()
            )
        self.main.statusBar().showMessage(message, 10000)
        self.refresh(force=True)
        return None

    def target_address(self, address: int, name: str, kind: str | None) -> None:
        try:
            self.engine.target_system(name, kind, address=address)
        except Exception as exc:  # noqa: BLE001
            self.main.statusBar().showMessage(tr("cible impossible : {0}").format(i18n.reason(exc)), 8000)
            return
        said = tr(TARGET_LABELS[kind]).lower() if kind else tr("retiré des cibles")
        self.main.statusBar().showMessage(f"{name} : {said}", 6000)
        self.refresh(force=True)

    def open_perimeter(self) -> strategy_bar.PerimeterEditor:
        """L'encart du périmètre, sous sa puce : relu dans le dernier tableau de bord à chaque ouverture (ce que tu
        avais changé sans appliquer est oublié)."""
        if self.perimeter is None:
            self.perimeter = strategy_bar.PerimeterEditor(
                self, sorted(self.rules.headquarters), self.apply_perimeter, self.faction_model
            )
        view = self.view or {}
        typed = str(view.get("faction_typed") or "")
        faction = view.get("faction")
        if faction and faction != (self.faction_value or typed):
            resolved = f"→ {faction}"
        else:
            resolved = "" if faction else tr("faction inconnue localement")
        self.perimeter.load(
            self.faction_value,
            tr("celle de ton escadron ({0})").format(typed) if typed else tr("celle de ton escadron"),
            resolved,
            set(view.get("target_powers") or []),
            set(view.get("tracked_powers") or []),
            self._my_power(),
            int(self.engine.settings.archive_days),
        )
        self.perimeter.open_below(self.perimeter_button)
        return self.perimeter

    def apply_perimeter(self, values: dict[str, Any]) -> str | None:
        """« Appliquer » de l'encart : la faction suivie, puis chaque adversaire coché ou décoché (l'historique de sa
        zone suivi si tu l'as demandé) ; un seul recalcul. None, ou la raison du refus (l'encart la dit)."""
        view = self.view or {}
        faction = str(values.get("faction") or "")
        targeted = set(view.get("target_powers") or [])
        tracked = set(view.get("tracked_powers") or [])
        wanted = set(values.get("powers") or set())
        try:
            if faction != self.faction_value:
                self.engine.set_strategy_faction(faction)
                self.faction_value = faction
            for power in sorted(wanted - targeted):
                self.engine.target_power(power, True, track=bool(values.get("track")) and power not in tracked)
            for power in sorted(targeted - wanted):
                self.engine.target_power(power, False)
        except Exception as exc:  # noqa: BLE001 - l'encart dit pourquoi
            return tr("périmètre non changé : {0}").format(exc)
        self.main.statusBar().showMessage(tr("périmètre appliqué ; tableau de bord en calcul"), 8000)
        self.refresh(force=True)
        return None

    def on_filters_changed(self, *_args: object) -> None:
        if self._building:
            return
        radius = self.radius_box.currentData()
        hours = int(self.window_box.currentData())
        try:
            self.engine.set_strategy_filters(radius, hours)
        except Exception as exc:  # noqa: BLE001
            self.main.statusBar().showMessage(tr("filtres non enregistrés : {0}").format(exc), 8000)
            return
        self.refresh(force=True)


# chaque envoi d'un aperçu passe par le fil des vues sous un nom à lui (« share_send:7 ») : le fil ne garde qu'une
# demande par nom et livre au dernier qui l'a faite. Sous un nom commun, un aperçu fermé pendant son envoi, puis un
# autre envoyé, perdaient le premier message encore en attente, ou rendaient au second l'erreur du premier : « Envoyer »
# réactivé pendant son propre envoi, et un nouveau clic publiait deux fois (relecture du 01/10/2026)
SEND_VIEW = "share_send"
_SEND_TICKETS = itertools.count(1)


PERSONAL_DOCUMENT_FIELDS = {
    "kind",
    "part",
    "configured",
    "report_lang",
    "payload",
    "computed_at",
    "identity",
    "route_revision",
}


def personal_report_context(
    value: Any, *, part: str | None = None, identity: Any = None, computed_at: str | None = None
) -> dict[str, Any]:
    """Validate a received personal document without acquiring facts or settings."""
    if (
        not isinstance(value, dict)
        or set(value) - {"address_revision"} != PERSONAL_DOCUMENT_FIELDS
        or value.get("part") not in share.PERSONAL_KINDS
        or value.get("kind") != share.PERSONAL_KINDS[value["part"]]
        or (part is not None and value["part"] != part)
        or type(value.get("configured")) is not bool
        or not isinstance(value.get("report_lang"), i18n.Lang)
        or value["report_lang"].code not in terms.LANGUAGE_WORDS
        or not isinstance(value.get("payload"), dict)
        or type(value.get("computed_at")) is not str
        or type(value.get("identity")) is not dict
        or set(value["identity"]) != {"generation", "snapshot_id"}
        or type(value["identity"]["generation"]) is not int
        or type(value["identity"]["snapshot_id"]) is not int
        or value["identity"]["snapshot_id"] <= 0
        or (identity is not None and value["identity"] != identity)
        or (computed_at is not None and value["computed_at"] != computed_at)
        or (
            "address_revision" in value
            and (
                type(value["address_revision"]) is not str
                or len(value["address_revision"]) != (64 if value["configured"] else 0)
                or any(char not in "0123456789abcdef" for char in value["address_revision"])
            )
        )
        or type(value.get("route_revision")) is not str
        or len(value["route_revision"]) != 64
        or any(char not in "0123456789abcdef" for char in value["route_revision"])
    ):
        raise ValueError("Incompatible received personal-report context")
    parse_timestamp(value["computed_at"])
    return value


class SharePreview(QDialog):
    """Aperçu d'un message Discord avant envoi : « Envoyer » le publie sur le webhook de son sujet, « Copier pour
    Discord » le met au presse-papiers en texte ordinaire, sans rien envoyer. Les deux ne valent que pour le message
    affiché (`payload`) : sans message (un rapport en calcul, `ReportPreview`), ils sont grisés."""

    def __init__(
        self,
        page: StrategyPage | SquadPage,
        kind: str,
        payload: dict[str, Any] | None,
        configured: bool | None,
        *,
        scope: str = "",
        lang: i18n.Lang | None = None,
        now: datetime | None = None,
        personal_context: dict[str, Any] | None = None,
        public_destination: PublicDestination | None = None,
    ) -> None:
        """`scope` : la phrase du périmètre Discord (texte riche) d'une synthèse, en tête de l'aperçu."""
        super().__init__(page)
        self.page = page
        self.kind = kind
        self.payload = payload
        self.configured = configured
        self.sending = False
        self.publication: daily_report.Plan | None = None
        self._daily_blocked = False
        self._confirmed_send_receipt: share.ManualSendReceipt | None = None
        self._confirmed_send_identities: list[tuple[Any, ...]] = []
        self.personal_context = copy.deepcopy(personal_context)
        self.personal_engine = page.engine
        if kind in share.KINDS and payload is not None and public_destination is None:
            public_destination = page.engine.public_destination(kind)
        self.public_destination = public_destination
        self._public_changed = False
        if public_destination is not None:
            configured = self.configured = public_destination.configured
            if lang is None:
                lang = share.channel_lang(kind, public_destination.language)
        if personal_context is not None:
            received = personal_report_context(personal_context)
            if kind != received["kind"] or configured is not received["configured"]:
                raise ValueError("Incompatible personal destination")
            lang = received["report_lang"]
        # la langue du salon (C3) ; pas encore relié, celle de l'interface : on ne la choisit pas pour un message
        self.lang = lang if lang is not None else page.engine.channel_lang(kind)
        label = share.destination_label(kind, i18n.interface())
        self.setWindowTitle(tr("Partager sur Discord — webhook {0}").format(label))
        bounded_resize(self, 720, 640)  # jamais plus grand que l'écran qui l'accueille (1536 × 824 à 125 %)
        layout = QVBoxLayout(self)
        self.note = QLabel(
            tr("Aperçu du message pour le webhook {0}. Rien ne part avant « Envoyer ».").format(label)
            if configured
            else tr(
                "Aucun webhook {0} : renseigne-le dans l'écran Réglages, ou copie le message pour le coller."
            ).format(label)
        )
        self.note.setWordWrap(True)
        if configured is None:
            self.note.setText(tr("État du lien indisponible."))
        layout.addWidget(self.note)
        self.destination = QLabel(tr("Destination : {0}").format(label))
        self.destination.setWordWrap(True)
        self.destination.setVisible(kind in share.PERSONAL_KINDS.values())
        layout.addWidget(self.destination)
        self.part_note = QLabel(tr("Seule la partie affichée est envoyée ou copiée."))
        self.part_note.setWordWrap(True)
        self.part_note.setVisible(kind in share.PERSONAL_KINDS.values())
        layout.addWidget(self.part_note)
        self.language = QLabel(tr(PREVIEW_LANGUAGE_WORDS).format(tr(terms.LANGUAGE_WORDS[self.lang.code])))
        self.language.setStyleSheet(theme.muted_style())
        self.language.setVisible(
            configured or kind in share.PERSONAL_KINDS.values()
        )  # sans salon relié, la note le dit ; l'aperçu suit l'interface
        layout.addWidget(self.language)
        self.scope = QLabel(rich(scope) if scope else "")
        self.scope.setTextFormat(Qt.TextFormat.RichText)
        self.scope.setWordWrap(True)
        self.scope.setStyleSheet(theme.muted_style())
        self.scope.setVisible(bool(scope))
        layout.addWidget(self.scope)
        self.preview = QTextBrowser()
        self.preview.setOpenLinks(False)
        self.preview.setOpenExternalLinks(False)
        if payload is not None:
            self.preview.setHtml(rich(share.preview_html(payload, lang=self.lang, now=now)))
        layout.addWidget(self.preview, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.send_button = QPushButton(tr("Envoyer sur le webhook {0}").format(label))
        self.send_button.clicked.connect(self.send)
        self.copy_button = QPushButton(tr("Copier pour Discord"))
        self.copy_button.setToolTip(tr("Met le message au presse-papiers en texte Discord, sans rien envoyer"))
        self.copy_button.clicked.connect(self.copy)
        self.link_button = QPushButton(tr("Relier un salon"))
        self.link_button.clicked.connect(self._open_destination_settings)
        close = QPushButton(tr("Fermer"))
        close.clicked.connect(self.reject)
        # aucun bouton par défaut : Entrée dans la liste de la période envoyait le message (« Envoyer », premier bouton
        # d'un QDialog, relevé hors écran le 01/10/2026) ; rien ne part sans un clic sur lui. Échap ferme toujours
        for button in (self.send_button, self.copy_button, self.link_button, close):
            button.setAutoDefault(False)
        buttons.addWidget(self.send_button)
        buttons.addWidget(self.copy_button)
        buttons.addWidget(self.link_button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.button_row = buttons
        if kind in share.PERSONAL_KINDS.values():
            self._sync_destination()
        if public_destination is not None and (
            public_destination.language != self.lang.code or public_destination != page.engine.public_destination(kind)
        ):
            self._public_link_changed()
        self._sync_buttons()

    def _public_link_changed(self) -> None:
        self._public_changed = True
        self.note.setText(tr(PUBLIC_DESTINATION_CHANGED).format(share.destination_label(self.kind, i18n.interface())))
        self._sync_buttons()

    def _sync_destination(self) -> None:
        label = share.destination_label(self.kind, i18n.interface())
        self.setWindowTitle(tr("Partager sur Discord — webhook {0}").format(label))
        self.destination.setText(tr("Destination : {0}").format(label))
        self.send_button.setText(tr("Envoyer vers {0}").format(label))
        self.note.setText(
            tr("Aperçu du message pour le webhook {0}. Rien ne part avant « Envoyer ».").format(label)
            if self.personal_context is None or self.configured
            else tr(
                "Aucun webhook {0} : renseigne-le dans l'écran Réglages, ou copie le message pour le coller."
            ).format(label)
        )

    def _personal_current(self) -> bool:
        if self.kind not in share.PERSONAL_KINDS.values():
            return True
        current = (
            self.personal_context is not None
            and self.personal_engine is self.page.engine
            and self.personal_context["identity"]["generation"] == self.page.engine.recap_generation()
        )
        if not current:
            self.payload = None
            self.status.setText(tr("Le bilan a changé. Réouvre l'aperçu pour recalculer."))
            self._sync_buttons()
        return current

    def _current_send_confirmed(self) -> bool:
        return any(
            kind == self.kind
            and payload is self.payload
            and context is self.personal_context
            and engine is self.personal_engine
            for kind, payload, context, engine in self._confirmed_send_identities
        )

    def _sync_buttons(self) -> None:
        """« Envoyer » : un message affiché et aucun envoi en cours ; « Copier pour Discord » : un message affiché."""
        self.send_button.setEnabled(
            self.configured is True
            and self.payload is not None
            and not self.sending
            and not self._public_changed
            and not self._current_send_confirmed()
        )
        self.copy_button.setEnabled(self.payload is not None)
        missing = (
            self.payload is not None
            and self.configured is False
            and self.kind in share.CURRENT_WEBHOOK_KINDS
            and not self._public_changed
        )
        self.link_button.setVisible(missing)
        theme.set_font(self.copy_button, "body", bold=missing)
        self.send_button.setToolTip(self.note.text() if self.payload is not None and not self.configured else "")

    def _open_destination_settings(self) -> None:
        """Open the displayed destination’s settings without reusing the current preview for a new route."""
        if (
            self.payload is None
            or self.configured is not False
            or self._public_changed
            or self.kind not in share.CURRENT_WEBHOOK_KINDS
            or not self._personal_current()
        ):
            return
        self.reject()
        self.page.main.show_settings("discord", self.kind)

    def send(self) -> None:
        self._send(separate=False)

    def _send(self, *, separate: bool) -> None:
        if self.payload is None or self.sending or self._current_send_confirmed() or not self._personal_current():
            return  # rien d'affiché : rien ne part
        if self._public_changed:
            return
        if (
            self.publication is not None
            and not separate
            and (self._daily_blocked or not self.publication.receipt.allowed)
        ):
            return
        if not self.configured:
            self.status.setText(
                tr("État du lien indisponible.")
                if self.configured is None
                else tr("Aucun webhook pour ce sujet : {0}.").format(present.settings_path("discord"))
            )
            return
        if self.kind in share.KINDS and (
            self.public_destination is None or self.public_destination.owner != id(self.page.engine)
        ):
            self._public_link_changed()
            return
        self.sending = True  # un seul envoi à la fois : pas de doublon sur un double clic
        self._sync_buttons()
        self.status.setText(tr("envoi…"))
        kind, payload, engine = self.kind, self.payload, self.page.engine
        # un nom de vue à cet envoi seul : jamais remplacé par un autre envoi encore en attente, et son résultat revient
        # à cet aperçu, pas au dernier ouvert
        ticket = next(_SEND_TICKETS)
        name = f"{SEND_VIEW}:{ticket}"
        guards = (
            {
                "expected_generation": self.personal_context["identity"]["generation"],
                "expected_route_revision": self.personal_context["route_revision"],
            }
            if self.personal_context is not None
            else {}
        )
        if self.publication is not None:
            guards.update(expected_report=self.publication, separate=separate)
        if self.public_destination is not None:
            guards["expected_public_destination"] = self.public_destination
        sent_identity = (kind, payload, self.personal_context, self.personal_engine)

        def publish():
            if self.page.engine is not engine or getattr(main, "engine", engine) is not engine:
                return PublicDestinationChanged()
            try:
                return engine.share_send(kind, payload, **guards)
            except PublicDestinationChanged as changed:
                return changed

        destination = self.public_destination
        if self.personal_context is not None and (address_revision := self.personal_context.get("address_revision")):
            destination = PublicDestination(id(engine), kind, address_revision, self.lang.code, True)
        main = self.page.main

        def completed(result: Any) -> None:
            try:
                if "expected_report" in guards:
                    self.sent(result, sent_identity, daily=not separate)
                else:
                    self.sent(result, sent_identity)
            finally:
                remember = getattr(main, "record_manual_share", None)
                if destination is not None and remember is not None:
                    remember(destination, ticket, result)

        main._request_once(name, publish, completed)

    def sent(self, result: Any, sent_identity: tuple[Any, ...] | None = None, *, daily: bool = False) -> None:
        """Le résultat de l'envoi de CET aperçu, même fermé entre-temps : la barre d'état dit alors ce qu'il advient du
        message, la boîte n'étant plus là pour le dire."""
        if isinstance(result, share.ManualSendReceipt):
            self._confirmed_send_receipt = result
        self.sending = False
        kind, payload, context, engine = sent_identity or (
            self.kind,
            self.payload,
            self.personal_context,
            self.personal_engine,
        )
        if isinstance(result, share.ManualSendReceipt):
            self._confirmed_send_identities.append((kind, payload, context, engine))
        if engine is not self.page.engine or getattr(self.page.main, "engine", engine) is not engine:
            if engine is self.personal_engine:
                self.payload = None
                self._sync_buttons()
            return
        current = (
            kind == self.kind
            and payload is self.payload
            and context is self.personal_context
            and engine is self.personal_engine
        )
        if isinstance(result, Exception):
            if isinstance(result, PublicDestinationChanged):
                if current:
                    self._public_link_changed()
                    self.status.setText(tr("Message non envoyé."))
                if not self.isVisible() or not current:
                    self.page.main.statusBar().showMessage(
                        tr("Message non envoyé.")
                        + " "
                        + tr(PUBLIC_DESTINATION_CHANGED).format(share.destination_label(kind, i18n.interface())),
                        10000,
                    )
                return
            superseded = isinstance(result, RecapSuperseded) and kind in share.PERSONAL_KINDS.values()
            if daily and current and isinstance(result, (share.ManualSendUnconfirmed, share.MessageGone)):
                self._daily_blocked = True
            if superseded and current:
                self.payload = None
                self.personal_context = None
            if not self.isVisible() or not current:
                words = (
                    tr("Envoi non effectué ({0}) : le bilan a changé. Réouvre l'aperçu.")
                    if superseded
                    else tr("Message non envoyé.") + " " + tr("Destination : {0}")
                    if isinstance(result, share.ShareError) and not isinstance(result, share.ManualSendUnconfirmed)
                    else tr("Envoi non confirmé ({0}). Vérifie dans Discord avant de renvoyer.")
                )
                self.page.main.statusBar().showMessage(
                    words.format(share.destination_label(kind, i18n.interface())), 10000
                )
                self._sync_buttons()
                return
            if superseded:
                reason = tr("Le bilan a changé. Réouvre l'aperçu pour recalculer.")
            elif isinstance(result, daily_report.ReceiptNotSaved):
                reason = i18n.reason(result)
            elif isinstance(result, share.ManualSendUnconfirmed):
                reason = (
                    tr("Mise à jour non confirmée. Vérifie le salon avant de rouvrir l’aperçu.")
                    if daily and self.publication and self.publication.receipt.message_id
                    else tr("Le message a peut-être été publié. Vérifie dans Discord avant de renvoyer.")
                )
            else:
                reason = i18n.reason(result)
            self.status.setText(f"<span style='color:{theme.color('danger')}'>{html.escape(reason)}</span>")
            self._sync_buttons()
            return
        if isinstance(result, share.ManualSendReceipt):
            try:
                label = share.destination_label(kind, i18n.interface())
                words = (
                    tr("Discord a confirmé la mise à jour du rapport du jour « {0} ».")
                    if daily and current and self.publication and self.publication.receipt.message_id
                    else tr("Discord a confirmé l’envoi depuis l’aperçu « {0} ».")
                )
                self.page.main.statusBar().showMessage(words.format(label), 8000)
            except Exception:  # noqa: BLE001 - display cannot undo or repeat a confirmed send
                pass
            try:
                self._sync_buttons()
                if current:
                    self.accept()
            except Exception:  # noqa: BLE001 - closing cannot undo or repeat a confirmed send
                pass
            return
        self.page.main.statusBar().showMessage(str(result), 8000)
        if current:
            self.accept()
        else:
            self._sync_buttons()

    def copy(self) -> None:
        if self.payload is None or not self._personal_current():
            return
        QApplication.clipboard().setText(share.to_markdown(self.payload, lang=self.lang))
        self.status.setText(tr("Message copié : colle-le dans Discord."))


# Preview period and contents belong to this personal report alone. Compute them on the views worker.
REPORT_VIEW = "share_report"
REPORT_SCOPES: dict[str, str] = {
    "all": N_("Toutes les données"),
    "targets": N_("cibles de l'escadron seulement"),
}
REPORT_PARTS = {"powerplay": N_("Powerplay seulement"), "bgs": N_("BGS seulement")}
# les menus « Partager » de l'écran Bilan et de la page « Ton bilan » : le contenu de départ de l'aperçu
REPORT_MENU: tuple[tuple[str, str], ...] = (
    ("all", N_("Aperçu des rapports personnels…")),
    ("targets", N_("Aperçu : cibles de l'escadron seulement…")),
    ("bgs", N_("Aperçu du rapport personnel BGS…")),
    ("powerplay", N_("Aperçu du rapport personnel Powerplay…")),
)
# la barre qui tourne pendant le calcul, à côté des boutons, et la marge au-dessus du texte de l'aperçu sans message
BUSY_WIDTH, BUSY_HEIGHT = 120, 8
PLACEHOLDER_MARGIN = 120
# chaque calcul demandé par un aperçu porte un numéro : un résultat qui n'est pas celui du dernier choix est ignoré,
# même livré à un aperçu ouvert après (les vues se regroupent par nom, mais un calcul déjà parti livre quand même)
_REPORT_TICKETS = itertools.count(1)


class ReportPreview(SharePreview):
    """Aperçu du rapport personnel (webhook Bilan), le même depuis l'écran Bilan, la page « Ton bilan », le menu
    « Partager » du tableau de bord et « Aperçu… » des Réglages. Sa période et son contenu se choisissent en haut
    de la boîte, partent de la période de l'écran Bilan et du contenu pris au menu, et ne valent que pour ce message :
    ni l'écran Bilan, ni la tuile, ni la page « Ton bilan » ne changent (décision 7). Chaque choix recalcule le
    message hors du fil de l'interface ; pendant le calcul, rien ne s'envoie ni ne se copie."""

    def __init__(self, page: StrategyPage | SquadPage, period: str, scope: str, configured: bool) -> None:
        part = scope if scope in share.PERSONAL_KINDS else "powerplay"
        scope = scope if scope in REPORT_SCOPES else "all"
        super().__init__(page, share.PERSONAL_KINDS[part], None, configured, lang=i18n.lang(i18n.current()))
        self.ticket = 0
        self.computing = False
        self.period_box = QComboBox()
        for key, label in contribution.PERIODS.items():
            self.period_box.addItem(tr(label), key)
        self.period_box.setCurrentIndex(max(self.period_box.findData(contribution.parse_period(period)), 0))
        self.period_box.setToolTip(tr("La période de ce message seulement : celle de l'écran Bilan ne change pas"))
        self.scope_box = QComboBox()
        for key, label in REPORT_SCOPES.items():
            self.scope_box.addItem(tr(label), key)
        self.scope_box.setCurrentIndex(max(self.scope_box.findData(scope), 0))
        self.scope_box.setToolTip(tr("Seule la partie affichée est envoyée ou copiée."))
        self.part_box = QComboBox()
        for key, label in REPORT_PARTS.items():
            self.part_box.addItem(tr(label), key)
        self.part_box.setCurrentIndex(self.part_box.findData(part))
        # à côté des choix, ce qu'ils touchent : ce message, rien d'autre (une ligne, avec ou sans webhook relié)
        self.choice_hint = QLabel(tr("pour ce message seulement"))
        self.choice_hint.setStyleSheet(theme.muted_style())
        self.choice_hint.setToolTip(
            tr("L'écran Bilan, sa tuile dans Stratégie et la page « Ton bilan » gardent leur période")
        )
        choices = FlowLayout(spacing=12, line_spacing=4)
        choices.addWidget(pair(QLabel(tr("Période")), self.period_box))
        choices.addWidget(pair(QLabel(tr("Contenu")), self.scope_box))
        choices.addWidget(pair(QLabel(tr("Partie affichée")), self.part_box))
        choices.addWidget(self.choice_hint)
        layout = self.layout()
        if isinstance(layout, QVBoxLayout):
            layout.insertLayout(0, choices)
        # le calcul attend son tour dans le fil des vues, parfois quelques secondes derrière le tableau de bord (2,2 à
        # 3,0 s relevées juste après « Rafraîchir », 01/10/2026) : une barre qui tourne à côté des boutons grisés le
        # montre, pendant le calcul comme pendant l'envoi, centrée dans la rangée (la boîte ne change pas de taille)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setFixedSize(BUSY_WIDTH, BUSY_HEIGHT)
        self.separate_box = QCheckBox(tr("Créer un message séparé"))
        self.separate_box.setToolTip(tr("Crée un autre message sans modifier le rapport du jour."))
        self.separate_box.toggled.connect(self._change_send_mode)
        actions = FlowLayout(spacing=8, line_spacing=4)
        for button in (self.separate_box, self.send_button, self.copy_button, self.link_button, self.busy):
            self.button_row.removeWidget(button)
            actions.addWidget(button)
        self.button_row.insertLayout(0, actions, 1)
        self.button_row.setStretch(1, 0)
        order = (
            self.period_box,
            self.scope_box,
            self.part_box,
            self.preview,
            self.separate_box,
            self.send_button,
            self.copy_button,
            self.link_button,
        )
        for before, after in itertools.pairwise(order):
            QWidget.setTabOrder(before, after)
        self._expiry = QTimer(self)
        self._expiry.setInterval(1000)
        self._expiry.timeout.connect(self._expire)
        self.period_box.currentIndexChanged.connect(self.recompute)
        self.scope_box.currentIndexChanged.connect(self.recompute)
        self.part_box.currentIndexChanged.connect(self.recompute)
        self.recompute()

    def choice(self) -> tuple[str, str, str]:
        """Return the period, data filter and displayed part."""
        return (
            str(self.period_box.currentData() or "tick"),
            str(self.scope_box.currentData() or "all"),
            str(self.part_box.currentData() or "powerplay"),
        )

    def showEvent(self, event) -> None:  # noqa: N802 - Qt
        super().showEvent(event)
        self._expiry.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt
        self._expiry.stop()
        super().hideEvent(event)

    def _expire(self) -> None:
        if not self.sending and self.payload is not None:
            self._personal_current()

    def _personal_current(self) -> bool:
        if not super()._personal_current():
            return False
        if self.configured and (self.publication is None or not self.publication.current(self.page.engine.clock())):
            self.payload = None
            self.status.setText(tr("Le bilan a changé. Réouvre l'aperçu pour recalculer."))
            self._sync_buttons()
            return False
        return True

    def send(self) -> None:
        self._send(separate=self.separate_box.isChecked())

    def _change_send_mode(self) -> None:
        # A press begun on one action must not dispatch the other on release.
        self.send_button.setDown(False)
        self._sync_buttons()

    def _show_publication(self, plan: daily_report.Plan) -> None:
        def suffix(number: str) -> str:
            return "…" + number[-4:] if len(number) > 4 else number

        webhook, _, thread = plan.destination.partition("?thread_id=")
        self.destination.setText(
            self.destination.text()
            + " · "
            + tr("webhook n° {0}").format(suffix(webhook))
            + (" · " + tr("fil n° {0}").format(suffix(thread)) if thread else "")
        )

    def _sync_publication(self, plan: daily_report.Plan) -> None:
        receipt = plan.receipt
        separate = self.separate_box.isChecked()
        action = tr("Mettre à jour") if receipt.message_id else tr("Publier")
        self.send_button.setText(tr("Envoyer séparément") if separate else action)
        day = plan.day.strftime("%d/%m")
        if self._daily_blocked or self.payload is None:
            text = ""  # The action no longer matches the original receipt. Keep the error visible.
        elif receipt.state in ("pending", "invalid"):
            text = tr("Envoi du jour en cours ou non confirmé. Vérifie le salon avant tout envoi séparé.")
        elif separate:
            text = tr("Cet envoi crée un message séparé. Les mises à jour du rapport du jour ne le modifieront pas.")
            if receipt.message_id:
                local = parse_timestamp(receipt.confirmed).astimezone()
                text = tr("Le message confirmé le {0} à {1} (heure locale) restera intact.").format(
                    day, local.strftime("%H:%M")
                )
        elif receipt.state == "unknown":
            text = tr(
                "Commandant non identifié. Coche « Créer un message séparé », "
                "puis clique sur « Envoyer séparément », ou copie ce bilan."
            )
        elif receipt.state in ("new", "gone"):
            text = tr(
                "Après publication, tu pourras mettre à jour ce même message Discord jusqu’à minuit (heure locale)."
            )
            if receipt.state == "gone":
                text = tr("Le message publié le {0} a été supprimé.").format(day) + " " + text
        else:
            local = parse_timestamp(receipt.confirmed).astimezone()
            text = tr(
                "« Mettre à jour » remplace le message confirmé le {0} à {1} (heure locale) par cet aperçu."
            ).format(day, local.strftime("%H:%M"))
        if text and receipt.state == "uncertain":
            text += " " + tr("La dernière modification reste incertaine. Vérifie le salon.")
        self.note.setText(text)
        self.send_button.setAccessibleDescription(self.destination.text() + " " + text)

    def _sync_buttons(self) -> None:
        super()._sync_buttons()
        if hasattr(self, "busy"):
            available = self.send_button.isEnabled() and self.publication is not None
            self.separate_box.setVisible(self.publication is not None)
            self.separate_box.setEnabled(available)
            if self.publication is not None:
                self._sync_publication(self.publication)
                daily = self.publication.receipt.allowed and not self._daily_blocked
                self.send_button.setEnabled(available and (daily or self.separate_box.isChecked()))
            else:
                self.send_button.setEnabled(False)
            # pendant un envoi, le message affiché est celui qui part : ses choix ne bougent plus
            self.period_box.setEnabled(not self.sending)
            self.scope_box.setEnabled(not self.sending)
            self.part_box.setEnabled(not self.sending)
            self.busy.setVisible(self.computing or self.sending)
            busy = (
                tr("Calcul du message en cours. Tu pourras envoyer ou copier le message quand l’aperçu sera prêt.")
                if self.computing
                else tr("Envoi du message en cours")
            )
            self.busy.setToolTip(busy)
            self.busy.setAccessibleName(busy)

    def recompute(self, *_args: object) -> None:
        """Le message des choix de la boîte, calculé hors du fil de l'interface : le message affiché s'efface, et
        « Envoyer » comme « Copier pour Discord » attendent le nouveau."""
        period, scope, part = self.choice()
        for key, word in (("tick", N_("ce cycle Powerplay")), ("previous", N_("cycle Powerplay précédent"))):
            self.period_box.setItemText(
                self.period_box.findData(key), tr(word if part == "bgs" else contribution.PERIODS[key])
            )
        first = self.ticket == 0
        self.ticket = ticket = next(_REPORT_TICKETS)
        self.computing = True
        self.publication = None
        self._daily_blocked = False
        if self.kind != share.PERSONAL_KINDS[part]:
            self.separate_box.setChecked(False)
        self.payload = None
        self.personal_context = None
        self.personal_engine = self.page.engine
        self.kind = share.PERSONAL_KINDS[part]
        self.configured = False
        self._sync_destination()
        self._sync_buttons()
        self.status.clear()
        words = tr("Calcul du rapport : {0}, {1}…") if first else tr("Recalcul du rapport : {0}, {1}…")
        text = words.format(self.period_box.currentText(), tr(REPORT_SCOPES.get(scope, REPORT_SCOPES["all"])))
        self._placeholder(text)
        engine = self.page.engine
        generation = engine.recap_generation()

        def compute() -> tuple[int, str, str, str, int, Any]:
            try:
                document = engine.recap_part_report(period, part, scope, expected_generation=generation)
                return (
                    ticket,
                    period,
                    scope,
                    part,
                    generation,
                    {**document, "publication": engine.recap_publication(document)},
                )
            except Exception as exc:  # noqa: BLE001 - retain the exact request identity
                log.exception("personal report preview failed")
                return ticket, period, scope, part, generation, exc

        self.page.main._request_view(REPORT_VIEW, compute, self.apply_report)

    def _placeholder(self, text: str) -> None:
        """Ce que dit l'aperçu sans message (en calcul, ou rien à montrer) : au milieu et en plus grand, une ligne grise
        en haut à gauche se manquait (relecture du 01/10/2026)."""
        # Qt ignore la marge haute du premier paragraphe d'un document : un paragraphe vide la porte
        self.preview.setHtml(
            "<p style='margin:0; font-size:1pt'>&nbsp;</p>"
            f"<p align='center' style='margin-top:{PLACEHOLDER_MARGIN}px; font-size:large;"
            f" color:{theme.color('muted')}'>{html.escape(text)}</p>"
        )

    def apply_report(self, result: Any) -> None:
        """Admit only the current period, scope, part, engine and generation."""
        if not (
            isinstance(result, tuple)
            and len(result) == 6
            and type(result[0]) is int
            and result[:4] == (self.ticket, *self.choice())
        ):
            return
        received = result[5]
        self.computing = False
        stale = tr("Le bilan a changé. Réouvre l'aperçu pour recalculer.")
        if (
            self.personal_engine is not self.page.engine
            or type(result[4]) is not int
            or result[4] != self.page.engine.recap_generation()
        ):
            self.payload = None
            self._placeholder(stale)
            self.status.setText(stale)
        elif isinstance(received, RecapSuperseded):
            self.payload = None
            self._placeholder(stale)
            self.status.setText(stale)
        elif isinstance(received, Exception):
            self.payload = None
            self._placeholder(tr("Aucun message pour ce choix."))
            reason = tr("rapport impossible : {0}").format(received)
            self.status.setText(f"<span style='color:{theme.color('danger')}'>{html.escape(reason)}</span>")
        else:
            try:
                if (
                    not isinstance(received, dict)
                    or set(received) - {"address_revision"}
                    != PERSONAL_DOCUMENT_FIELDS | {"period", "scope", "publication"}
                    or (received["period"], received["scope"], received["part"]) != self.choice()
                ):
                    raise ValueError("Incompatible received personal report")
                context = {
                    key: value for key, value in received.items() if key not in ("period", "scope", "publication")
                }
                personal_report_context(context, part=self.choice()[2])
                plan = received["publication"]
                if not context["configured"] and plan is not None:
                    raise ValueError("Unexpected daily preview")
                if context["configured"] and (
                    not isinstance(plan, daily_report.Plan)
                    or plan.engine != id(self.personal_engine)
                    or plan.generation != result[4]
                    or plan.snapshot_id != context["identity"]["snapshot_id"]
                    or plan.period != received["period"]
                    or plan.scope != received["scope"]
                    or plan.kind != context["kind"]
                    or plan.route_revision != context["route_revision"]
                    or plan.payload_digest != daily_report.digest(context["payload"])
                    or not plan.current(self.page.engine.clock())
                ):
                    raise ValueError("Incompatible daily preview")
                if context["identity"]["generation"] != result[4]:
                    raise ValueError("Stale received personal report")
                moment = parse_timestamp(context["computed_at"])
            except (ValueError, TypeError, KeyError):
                self.payload = None
                self._placeholder(stale)
                self.status.setText(stale)
            else:
                self.personal_context = copy.deepcopy(context)
                self.kind = context["kind"]
                self.configured = context["configured"]
                self.lang = context["report_lang"]
                self.language.setText(tr(PREVIEW_LANGUAGE_WORDS).format(tr(terms.LANGUAGE_WORDS[self.lang.code])))
                self._sync_destination()
                self.publication = plan
                if plan is not None:
                    self._show_publication(plan)
                self.payload = context["payload"]
                self.preview.setHtml(rich(share.preview_html(self.payload, lang=self.lang, now=moment)))
        self._sync_buttons()


def webhook_configured(engine: Any, kind: str) -> bool | None:
    """Return the received link state, or None when the destination cannot be read."""
    try:
        state = engine.webhooks()[kind]
        configured = state["configured"]
        return configured if type(configured) is bool and state.get("error") is None else None
    except Exception:  # noqa: BLE001
        log.debug("état des webhooks illisible", exc_info=True)
        return None


def open_report_preview(page: StrategyPage | SquadPage, period: str, scope: str) -> ReportPreview:
    """Ouvre l'aperçu du rapport personnel sur `period` et `scope` (les quatre points d'entrée passent par ici) ; il
    se calcule lui-même, et reste celui de la page (`share_dialog`)."""
    dialog = ReportPreview(page, period, scope, False)
    page.share_dialog = dialog
    dialog.open()
    return dialog


def _horizon(key: str) -> str:
    """L'horizon d'une section (`strategy.SECTIONS`) : « urgent », « avant le tick » ou « moyen terme »."""
    return next((horizon for section, _title, horizon in strategy.SECTIONS if section == key), "moyen terme")


def _board_of(horizon: str) -> str:
    """Le sous-onglet d'un horizon : Maintenant pour « urgent » et « avant le tick », Plan pour « moyen terme »."""
    return "now" if horizon in ("urgent", "avant le tick") else "plan"


def _section(view: dict[str, Any], key: str) -> list[dict[str, Any]]:
    for section in view.get("sections") or []:
        if section.get("key") == key:
            return list(section.get("cards") or [])
    return []


def _num(value: Any) -> str:
    try:
        text = f"{int(round(float(value))):,}"
        return text.replace(",", i18n.THIN_SPACE) if i18n.interface().source else text
    except (TypeError, ValueError):
        return "?"


def _count(value: int) -> str:
    """Group an exact integer count without applying the historical float conversion of `_num`."""
    text = f"{value:,}"
    return text.replace(",", i18n.THIN_SPACE) if i18n.interface().source else text


def radius_label(value: float | None) -> str:
    """« partout », « 50 AL » : un rayon de la barre, dans la langue de l'interface."""
    return strategy.radius_text(value, tr)


def _same_scope(scope: dict[str, Any], view: dict[str, Any]) -> bool:
    """Le périmètre Discord (`alerts.Scope.info`) couvre-t-il ce que montre l'écran : même rayon, même fenêtre, et
    avec un rayon, le même centre ?"""
    if scope.get("radius_ly") != view.get("radius_ly") or scope.get("window_hours") != view.get("window_hours"):
        return False
    if not scope.get("radius_ly"):
        return True
    return str(scope.get("center") or "").casefold() == str(view.get("reference") or "").casefold()


def squad_tips(squadron: dict[str, Any] | None) -> dict[str, str]:
    """Offer squadron setup only when neither membership nor an absence declaration is known."""
    if present.squadron_unknown(squadron):
        return {"squad": tr(NO_SQUADRON_TIP).format(present.settings_path("squadron"))}
    return {}


def _hours(value: float) -> str:
    """Durée courte : « 45 min », « 6 h », « 2 j 14 h ». L'arrondi se fait avant le découpage et reporte sur
    l'unité du dessus : « 1 h » et « 4 j », jamais « 60 min » ni « 3 j 24 h »."""
    minutes = round(max(value, 0.0) * 60)
    if minutes < 60:
        return f"{minutes} min"
    hours = round(value)
    if hours < 48:
        return f"{hours} h"
    days, rest = divmod(hours, 24)
    return f"{days} j {rest} h" if rest else f"{days} j"


def _clock(stamp: Any, pattern: str = "%H:%M", *, local: bool = False, with_date: bool = False) -> str:
    """Render the existing UTC or local clock, optionally prefixed with the interface day and month."""
    if not isinstance(stamp, str) or not stamp:
        return "?"
    try:
        moment = parse_timestamp(stamp)
    except ValueError:
        return "?"
    moment = moment.astimezone() if local else moment
    clock = moment.strftime(pattern)
    return f"{i18n.interface().day_month(moment)} {clock}" if with_date else clock


def install(window: MainWindow, add_screen: Callable[[str, QWidget], Any]) -> StrategyPage:
    """Crée l'écran et l'ajoute à la fenêtre, sous le nom que lui donne `present.SCREENS`."""
    page = StrategyPage(window)
    add_screen("strategy", page)
    return page
