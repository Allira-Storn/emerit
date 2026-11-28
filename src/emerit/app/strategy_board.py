# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Now and Plan boards for the Strategy screen.

Each board holds its header, section index and up to two rows per section.
The grid has one column below 900 px, two through 1,500 px and three above.
An empty section occupies only its heading. The full model retains the order
from ``strategy.build``; the Powerplay and BGS emergency previews show critical
cards first.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import i18n, strategy, terms
from emerit.app import present, theme
from emerit.app.fit import FlowLayout, ScrollBody
from emerit.i18n import N_, Nn_, tr

CARD_MAX_WIDTH = 560  # une carte ne s'étire pas au-delà : ses lignes restent lisibles d'un coup d'œil
CARD_SPACING = 8
CARD_ROWS = 2  # les rangées de cartes d'une section ; le reste est sur sa page « Tout voir »
ONE_COLUMN_BELOW = 900  # une colonne sous cette largeur de zone, deux jusqu'à TWO_COLUMNS_UPTO, trois au-delà
TWO_COLUMNS_UPTO = 1500
SECTION_COUNT_WORDS = Nn_("{0} système", "{0} systèmes")
SEE_ALL_WORDS = N_("Tout voir ({0}) ›")
HIDDEN_CRITICAL_WORDS = Nn_("Voir {0} carte critique hors aperçu", "Voir {0} cartes critiques hors aperçu")
NOTHING_WORDS = N_("rien à signaler ✓")
CHIP_WORDS = N_("{0} {1}")  # une puce de l'index : le titre de la section, son compte


def columns_for(width: int) -> int:
    """Le nombre de colonnes de cartes pour une zone de cette largeur."""
    if width < ONE_COLUMN_BELOW:
        return 1
    return 2 if width <= TWO_COLUMNS_UPTO else 3


def preview_cards(
    board: str, section: str, cards: Sequence[dict[str, Any]], capacity: int
) -> tuple[list[dict[str, Any]], int]:
    """Prioritize critical cards only in the two current emergency previews."""
    limit = max(capacity, 0)
    if board != "now" or section not in ("defend_now", "faction_now"):
        return list(cards[:limit]), 0
    critical = [card for card in cards if card.get("severity") == "critique"]
    other = [card for card in cards if card.get("severity") != "critique"]
    return (critical + other)[:limit], max(len(critical) - limit, 0)


def worst_severity(cards: Sequence[dict[str, Any]]) -> str | None:
    """La gravité de la carte la plus grave d'une liste (l'ordre de `strategy.SEVERITIES`), None sans carte."""
    order = {severity: index for index, severity in enumerate(strategy.SEVERITIES)}
    found = [str(card.get("severity") or "") for card in cards]
    return min(found, key=lambda s: order.get(s, len(order))) if found else None


def dot_icon(ink: str, size: int = 10) -> QIcon:
    """Un point plein de cette couleur : la gravité d'une puce de l'index, jamais seule (le compte l'accompagne)."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(ink))
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pixmap)


class Board(QScrollArea):
    """Maintenant ou Plan. `make_card(card)` fait le widget d'une carte (l'écran le relie à ses gestes) ;
    `see_all(key)` ouvre la page « Tout voir » d'une section ; `title(key)` : son titre traduit."""

    def __init__(
        self,
        key: str,
        *,
        make_card: Callable[[dict[str, Any]], QWidget],
        see_all: Callable[[str], None],
        title: Callable[[str], str],
        stale_hours: Callable[[], float] | None = None,
    ) -> None:
        super().__init__()
        self.key = key
        self.make_card = make_card
        self.see_all = see_all
        self.title = title
        self.stale_hours = stale_hours
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        # la hauteur du contenu suit la largeur visible : plus de page entière de vide sous la dernière carte
        body = ScrollBody()
        self.body_layout = QVBoxLayout(body)
        self.body_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.body_layout.setSpacing(8)
        self.head = QVBoxLayout()  # ce que l'écran pose en tête (Maintenant : ligne d'état, tuiles, signes)
        self.head.setSpacing(8)
        self.body_layout.addLayout(self.head)
        self.index_row = FlowLayout(spacing=6, line_spacing=4)
        self.body_layout.addLayout(self.index_row)
        self.lead = QVBoxLayout()  # entre l'index et les sections (Maintenant : la rangée « Tes cibles »)
        self.body_layout.addLayout(self.lead)
        self.sections_host = QVBoxLayout()
        self.body_layout.addLayout(self.sections_host)
        self.body_layout.addStretch(1)
        self.setWidget(body)
        self.empty_label = QLabel(tr("Calcul du tableau de bord…"))
        self.sections_host.addWidget(self.empty_label)
        self.sections: list[dict[str, Any]] = []
        self.section_boxes: dict[str, QWidget] = {}
        self.grids: list[QWidget] = []  # la grille de chaque section, à la largeur de ses colonnes (`_fit_grids`)
        self.extra_grids: list[QWidget] = []  # celles que l'écran pose ailleurs (la rangée « Tes cibles »)
        self.columns_changed: Callable[[int], None] | None = None  # prévenu quand la grille change de colonnes
        self.chips: dict[str, QToolButton] = {}
        self.columns = 0
        self.stale = True  # un tableau de bord est arrivé pendant qu'un autre sous-onglet était affiché
        self.shown_section: str | None = None
        self.render_revision = 0
        self._layout_inputs: tuple[Any, ...] | None = None
        self._card_widgets: list[QWidget] = []

    def _preview(self) -> tuple[tuple[Any, ...], list[dict[str, Any]]]:
        """Describe section headers and collect just the cards that fit in the current grid."""
        headers = []
        shown = []
        for section in self.sections:
            key = str(section["key"])
            cards = section.get("cards") or []
            preview, hidden = preview_cards(self.key, key, cards, CARD_ROWS * max(self.columns, 1))
            headers.append((key, self.title(key), section.get("horizon"), len(cards), worst_severity(cards), hidden))
            shown.extend(preview)
        threshold = self.stale_hours() if self.stale_hours is not None else None
        return (self.columns, i18n.interface().code, terms.language(), theme.is_dark(), threshold, headers), shown

    def show_sections(self, sections: Sequence[dict[str, Any]]) -> None:
        """Keep the full section sources for navigation and refresh the cards in the preview."""
        self.sections = list(sections)
        self.stale = False
        previous_columns = self.columns
        self.columns = columns_for(self.viewport().width())
        layout_inputs, cards = self._preview()
        if layout_inputs != self._layout_inputs:
            self._show_index()
            self._show_boxes(layout_inputs)
            if self.columns != previous_columns and self.columns_changed is not None:
                self.columns_changed(self.columns)
            return
        changed = False
        for index, (widget, card) in enumerate(zip(self._card_widgets, cards, strict=True)):
            refresh = getattr(widget, "refresh_card", None)
            updated = refresh(card) if refresh is not None else None
            if updated is None:
                replacement = self.make_card(card)
                widget.parentWidget().layout().replaceWidget(widget, replacement)
                self._card_widgets[index] = replacement
                self._retire_card(widget)
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
                changed = True
            elif updated:
                changed = True
        if changed:
            self.render_revision += 1

    @staticmethod
    def _retire_card(widget: QWidget) -> None:
        retire = getattr(widget, "retire_card", None)
        if retire is not None:
            retire()

    def _show_index(self) -> None:
        while self.index_row.count():
            item = self.index_row.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.chips = {}
        for section in self.sections:
            key = str(section["key"])
            cards = list(section.get("cards") or [])
            chip = QToolButton()
            chip.setAutoRaise(True)
            chip.setStyleSheet(theme.command_chip_style())
            chip.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            worst = worst_severity(cards)
            chip.setIcon(dot_icon(theme.severity(worst) if worst else theme.color("faint")))
            chip.setText(tr(CHIP_WORDS).format(self.title(key), present.integer_text(len(cards))))
            chip.setToolTip(tr("Mène à la section « {0} », plus bas").format(self.title(key)))
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _checked=False, k=key: self.scroll_to(k))
            self.index_row.addWidget(chip)
            self.chips[key] = chip

    def _show_boxes(self, layout_inputs: tuple[Any, ...] | None = None) -> None:
        self._layout_inputs = layout_inputs if layout_inputs is not None else self._preview()[0]
        for card in self._card_widgets:
            self._retire_card(card)
        self._card_widgets.clear()
        while self.sections_host.count():
            item = self.sections_host.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # détachée tout de suite : `deleteLater` n'agit qu'au prochain tour de boucle, et l'ancienne section
                # restait dessinée sous la nouvelle entre-temps
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.section_boxes = {}
        self.grids = []
        for section in self.sections:
            box = self._section_box(section)
            self.section_boxes[str(section["key"])] = box
            self.sections_host.addWidget(box)
        self._fit_grids()
        self.render_revision += 1

    def _fit_grids(self) -> None:
        """Chaque grille prend la largeur des colonnes qu'elle remplit (`columns_used`, posé à sa construction), des
        cartes de CARD_MAX_WIDTH au plus, et se cale à gauche sous le titre de sa section : une carte seule fait une
        colonne, jamais toute la largeur."""
        margins = self.body_layout.contentsMargins()
        available = max(self.viewport().width() - margins.left() - margins.right(), 1)
        columns = max(self.columns, 1)
        card = max(min(CARD_MAX_WIDTH, (available - CARD_SPACING * (columns - 1)) // columns), 1)
        for grid in self.grids + self.extra_grids:
            used = max(min(int(getattr(grid, "columns_used", columns)), columns), 1)
            grid.setFixedWidth(card * used + CARD_SPACING * (used - 1))

    def _section_box(self, section: dict[str, Any]) -> QWidget:
        key = str(section["key"])
        cards = list(section.get("cards") or [])
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 6, 0, 0)
        header = QHBoxLayout()
        title = QLabel(html.escape(self.title(key)))
        theme.set_font(title, 11, weight=QFont.Weight.Bold)
        header.addWidget(title)
        if not cards:
            # une section vide tient sur sa ligne de titre
            nothing = QLabel(tr(NOTHING_WORDS))
            nothing.setStyleSheet(f"color: {theme.color('ok')};")
            header.addWidget(nothing)
            header.addStretch(1)
            layout.addLayout(header)
            return box
        count = QLabel(i18n.interface().ntr(*SECTION_COUNT_WORDS, len(cards)).format(present.integer_text(len(cards))))
        count.setStyleSheet(theme.muted_style())
        header.addWidget(count)
        horizon_key = str(section.get("horizon") or "")
        horizon = QLabel(
            tr(strategy.HORIZON_LABELS[horizon_key]) if horizon_key in strategy.HORIZON_LABELS else horizon_key
        )
        # « urgent » en rouge ; « avant le tick » et « moyen terme » en pastille neutre
        ink = theme.color("danger") if horizon_key == "urgent" else theme.color("muted")
        horizon.setObjectName("sectionHorizon")
        theme.set_font(horizon, "caption")
        horizon.setStyleSheet(theme.chip_style(ink))
        header.addWidget(horizon)
        shown, hidden_critical = preview_cards(self.key, key, cards, CARD_ROWS * max(self.columns, 1))
        if len(cards) > len(shown):
            more = QPushButton(tr(SEE_ALL_WORDS).format(present.integer_text(len(cards))))
            more.setFlat(True)
            more.setCursor(Qt.CursorShape.PointingHandCursor)
            more.setStyleSheet(f"QPushButton {{ color: {theme.color('accent')}; border: none; padding: 0 4px; }}")
            more.setToolTip(tr("Ouvre la page de la section : toutes ses cartes en tableau, triables"))
            more.clicked.connect(lambda _checked=False, k=key: self.see_all(k))
            header.addWidget(more)
        header.addStretch(1)
        layout.addLayout(header)
        if hidden_critical:
            hidden = QPushButton(
                i18n.interface()
                .ntr(*HIDDEN_CRITICAL_WORDS, hidden_critical)
                .format(present.integer_text(hidden_critical))
            )
            hidden.setFlat(True)
            hidden.setCursor(Qt.CursorShape.PointingHandCursor)
            hidden.setStyleSheet(f"QPushButton {{ color: {theme.color('accent')}; border: none; padding: 0 4px; }}")
            hidden.setToolTip(tr("Ouvre la page de la section : toutes ses cartes en tableau, triables"))
            hidden.clicked.connect(lambda _checked=False, k=key: self.see_all(k))
            action_row = QHBoxLayout()
            action_row.addWidget(hidden)
            action_row.addStretch(1)
            layout.addLayout(action_row)
        host = QWidget()
        grid = QGridLayout(host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(CARD_SPACING)
        columns = max(self.columns, 1)
        for index, card in enumerate(shown):
            widget = self.make_card(card)
            self._card_widgets.append(widget)
            grid.addWidget(widget, index // columns, index % columns)
        host.columns_used = min(len(shown), columns)  # type: ignore[attr-defined]
        for column in range(host.columns_used):  # type: ignore[attr-defined]
            grid.setColumnStretch(column, 1)
        # dans une rangée qui lui donne sa largeur : la hauteur des cartes se calcule à leur largeur (calée seule à
        # gauche dans la colonne, la grille recevait la hauteur de la largeur entière, et les cartes se rognaient)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(host)
        row.addStretch(1)
        layout.addLayout(row)
        self.grids.append(host)
        return box

    def scroll_to(self, key: str) -> None:
        """Fait défiler jusqu'à la section `key` (une puce de l'index, un nombre de tuile)."""
        self.shown_section = key
        box = self.section_boxes.get(key)
        body = self.widget()
        if box is None or body is None:
            return
        if body.layout() is not None:
            body.layout().activate()
        self.verticalScrollBar().setValue(box.mapTo(body, QPoint(0, 0)).y())

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        columns = columns_for(self.viewport().width())
        if self.sections and not self.stale and columns != self.columns:
            self.columns = columns
            self._show_boxes()  # autant de cartes que deux rangées de la nouvelle grille
            if self.columns_changed is not None:
                self.columns_changed(columns)
        else:
            self._fit_grids()
