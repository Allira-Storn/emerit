# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Un tableau de données, le même pour les listes de systèmes.

Chaque ligne arrive en `{"address", "name", "cells": [[texte, clé de tri, infobulle, couleur], …]}` : le format des
pages de Stratégie, dont l'infobulle et la couleur sont facultatives. Le tableau rend chaque texte par son `say` (un
message de Stratégie dans la langue de la fenêtre, l'aide de chaque en-tête comprise), trie sur la clé (le texte plié à
défaut), aligne les chiffres à droite, peint une cellule de sa couleur (`danger`, `warn`, `success`, `muted`), garde le
texte entier d'une cellule coupée en infobulle, et porte l'adresse du système sur la première colonne (en texte : un
id64 déborde l'entier de 32 bits des variants Qt). Un clic ouvre la fiche du système par le seul chemin
(`MainWindow.open_system`), Entrée aussi ; Ctrl+C copie son nom ; le clic droit ouvre le menu commun d'un système
(`system_menu`). Le tri choisi reste d'un remplissage à l'autre.

Avec une mémoire de colonnes (`columns_key`, les pages de Stratégie), une colonne entièrement vide se
masque d'elle-même ; « Colonnes ▾ » (`TableTools`, et le clic droit sur un en-tête) masque ou réaffiche chacune, et ce
choix se garde pour la page (`ui:table_columns:{genre}`). « Filtrer » ne garde que les lignes dont le nom contient le
texte saisi, sans égard aux accents ni à la casse (`setRowHidden`).

Les largeurs (D228, tranché par délégation) : toutes les colonnes dans la largeur du tableau tant
que c'est possible, une colonne de texte resserrée d'abord à son plafond, puis jusqu'à son plancher ; un chiffre ne se
coupe pas (une colonne de chiffres plus large que le plancher, qui dit aussi des mots, se resserre comme un texte). Si
tout tient, la place qui reste va d'abord aux colonnes coupées, jusqu'à leur texte entier, puis à la dernière colonne
de texte, jamais à une colonne de chiffres (`tables_view.share_room`) ; une colonne réglée à la main garde ta
largeur."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QLabel,
    QLineEdit,
    QMenu,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QWidget,
)

from emerit.app import system_menu, tables_view, theme
from emerit.app.fit import ElidingDelegate, fit_widths, show_placeholder
from emerit.i18n import N_, tr

# une colonne de texte ne dépasse pas cette largeur tant que le tableau ne tient pas en entier ; au-delà, la cellule
# se coupe par « … » et garde son texte entier en infobulle
TEXT_CAP = 380
TEXT_FLOOR = 160  # une colonne de texte ne se resserre pas en dessous (ou de son en-tête s'il est plus large)
NAME_ROLE = int(Qt.ItemDataRole.UserRole) + 1
KEY_ROLE = int(Qt.ItemDataRole.UserRole) + 2  # la clé de la ligne (`row["key"]`), quand l'adresse ne suffit pas
# la couleur facultative d'une cellule (son quatrième élément) : le rôle de la palette qui la peint
CELL_TONES = {"danger": "danger", "warn": "warn", "success": "ok", "muted": "muted"}
COLUMNS_WORDS = N_("Colonnes")
COLUMNS_TIP = N_(
    "Les colonnes de cette page : décoche pour en masquer une, coche pour la réafficher ; une colonne entièrement vide"
    " se masque d'elle-même. Ton choix est gardé pour cette page. Aussi au clic droit sur un en-tête."
)
EMPTY_COLUMN_WORDS = N_("{0} (vide)")
DEFAULT_COLUMNS_WORDS = N_("Colonnes par défaut")
FILTER_WORDS = N_("Filtrer")
FILTER_TIP = N_(
    "Ne garde que les systèmes dont le nom contient ce texte, sans égard aux accents ni à la casse. Entrée ou flèche"
    " vers le bas : la première ligne ; Échap efface."
)
FILTER_COUNT_WORDS = N_("{0} sur {1}")  # « 3 sur 25 » : les lignes que le filtre garde
FILTER_MIN_WIDTH = 150


def _text(value: Any) -> str:
    return "" if value is None else str(value)


class SortItem(QTableWidgetItem):
    """Une cellule triée sur sa clé (un nombre, un horodatage, un texte plié), pas sur le texte affiché."""

    def __init__(self, text: str, key: Any) -> None:
        super().__init__(text)
        self.key = key

    def __lt__(self, other: QTableWidgetItem) -> bool:
        mine, theirs = self.key, getattr(other, "key", None)
        if mine is None or theirs is None:
            return (mine is None) > (theirs is None)  # les cellules sans valeur en dernier
        try:
            return bool(mine < theirs)
        except TypeError:
            # un nombre contre un texte (« - » d'une valeur absente) : le nombre d'abord, le texte comme une cellule
            # sans valeur ; deux autres sortes, sur leur texte
            numbers = isinstance(mine, int | float), isinstance(theirs, int | float)
            if numbers[0] != numbers[1]:
                return numbers[0]
            return str(mine) < str(theirs)


class DataTable(QTableWidget):
    """Render sortable system rows with shared navigation, menus and clipboard keys.

    Row actions open on a single click by default. An explicit opt-in separates
    selection from opening on double-click, without changing menus or keyboard
    actions. Disabling row actions still disables all those actions together.
    """

    columns_changed = Signal()  # une colonne masquée ou réaffichée : les largeurs se refont
    filtered = Signal(int, int)  # les lignes que « Filtrer » garde, et toutes

    def __init__(
        self,
        main: Any,
        *,
        facet: str,
        parent: QWidget | None = None,
        say: Callable[[Any], str] | None = None,
        cards_of: Callable[[int], list[dict[str, Any]]] | None = None,
        columns_key: str | None = None,
        readable_keys: frozenset[str] = frozenset(),
        sizing: bool = True,
        text_sort: bool = False,
        row_actions: bool = True,
        open_on_single_click: bool = True,
    ) -> None:
        super().__init__(0, 0, parent)
        self._metric_measure_ready = False
        self._metric_measure_pending = False
        self.main = main
        self.facet = facet
        self.say = say or _text
        self.cards_of = cards_of
        self.columns_key = columns_key
        self.readable_keys = readable_keys
        self.sizing = sizing
        self.text_sort = text_sort
        self.keys: list[str] = []  # la clé de chaque colonne (le gabarit français de son en-tête)
        self.labels: list[str] = []  # son en-tête, dans la langue de la fenêtre
        self.helps: list[str] = []  # son aide
        self.empty: set[int] = set()  # les colonnes entièrement vides du dernier remplissage
        self.numeric: frozenset[int] = frozenset()  # les colonnes de chiffres du dernier remplissage
        stored = main._ui_state(columns_key) if columns_key and hasattr(main, "_ui_state") else None
        self.choices = tables_view.read_choices(stored)  # tes choix de colonnes : clé → montrée
        self.required_columns = frozenset({0})
        self.needle = ""  # ce que « Filtrer » cherche, plié
        # les largeurs : celle du contenu de chaque colonne montrée, son plafond et son plancher (`_measure`), et celles
        # que tu as posées à la souris, gardées pour ce tableau
        self._natural: list[int] = []
        self._caps: list[int] = []
        self._floors: list[int] = []
        self._manual: dict[int, int] = {}
        self._fitting = False  # vrai pendant qu'Emerit pose les largeurs : ces changements ne sont pas les tiens
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.setWordWrap(False)
        self.setItemDelegate(ElidingDelegate(self))
        # la place qui reste va à une colonne choisie (`fit_columns`), pas d'office à la dernière
        self.horizontalHeader().setStretchLastSection(not sizing)
        if sizing:
            self.horizontalHeader().sectionResized.connect(self._on_section_resized)
            self.viewport().installEventFilter(self)
            self.horizontalHeader().installEventFilter(self)
            self.columns_changed.connect(self._columns_changed)
        if row_actions:
            self.setCursor(Qt.CursorShape.PointingHandCursor if open_on_single_click else Qt.CursorShape.ArrowCursor)
            activation = self.cellClicked if open_on_single_click else self.cellDoubleClicked
            activation.connect(lambda row, _column: self.open_row(row))
            self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.customContextMenuRequested.connect(self._menu)
        if columns_key:
            header = self.horizontalHeader()
            header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            header.customContextMenuRequested.connect(
                lambda position: self.columns_menu(self).exec(header.mapToGlobal(position))
            )
        # Entrée, Entrée du pavé numérique, Ctrl+C
        self.list_keys = (
            system_menu.install_list_keys(
                self, open_current=lambda: self.open_row(self.currentRow()), copy_current=self.copy_current
            )
            if row_actions
            else []
        )
        self._filled = False
        self._metric_measure_ready = True

    # --- remplissage --------------------------------------------------------------------------------------------

    def fill(
        self,
        columns: Sequence[Any],
        rows: Sequence[Mapping[str, Any]],
        numeric: frozenset[int] | set[int] = frozenset(),
        column_help: Mapping[Any, Any] | None = None,
    ) -> None:
        """Remplit le tableau ; le tri choisi par un en-tête est gardé, le filtre et tes colonnes aussi ; les largeurs
        se refont sur le nouveau contenu, sauf celles que tu as posées à la main (une colonne que tu as élargie ne se
        refait pas sous ta main)."""
        header = self.horizontalHeader()
        sorting = self.isSortingEnabled()
        order = (header.sortIndicatorSection(), header.sortIndicatorOrder()) if sorting else None
        updates = self.updatesEnabled()
        fitting, self._fitting = self._fitting, True  # les largeurs que Qt pose en remplissant ne sont pas les tiennes
        self.setSortingEnabled(False)
        self.setUpdatesEnabled(False)
        try:
            labels = [self.say(column) for column in columns]
            self.numeric = frozenset(int(index) for index in numeric)
            helps = {int(index): tip for index, tip in (column_help or {}).items()}
            self.keys = [tables_view.column_key(column) for column in columns]
            self.labels = labels
            self.helps = [self.say(helps.get(index)) for index in range(len(labels))]
            self.setRowCount(0)
            self.setColumnCount(len(labels))
            self.setHorizontalHeaderLabels(labels)
            for index, tip in enumerate(self.helps):
                item = self.horizontalHeaderItem(index)
                if item is not None and tip:
                    item.setToolTip(tip)
            self.setRowCount(len(rows))
            texts: list[list[str]] = []
            for r, row in enumerate(rows):
                shown_row: list[str] = []
                for c, cell in enumerate(row.get("cells") or []):
                    text, key, tip, tone = (list(cell) + [None] * 4)[:4]
                    shown = self.say(text)
                    # sans clé : un chiffre absent se range en dernier, un texte sur ses lettres pliées (les pages de
                    # Stratégie : tout texte, chiffres compris, dans la langue de la fenêtre)
                    fallback = shown.casefold() if self.text_sort or c not in numeric else None
                    item = SortItem(shown, key if key is not None and key != "" else fallback)
                    if tip:
                        item.setToolTip(self.say(tip))
                    if tone in CELL_TONES:
                        item.setForeground(QBrush(QColor(theme.color(CELL_TONES[str(tone)]))))
                    if c == 0 and row.get("address") is not None:
                        item.setData(Qt.ItemDataRole.UserRole, str(row["address"]))
                        item.setData(NAME_ROLE, str(row.get("name") or tables_view.bare_name(shown)))
                    if c == 0 and row.get("key") is not None:
                        item.setData(KEY_ROLE, str(row["key"]))
                    if c in numeric:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    self.setItem(r, c, item)
                    shown_row.append(shown)
                texts.append(shown_row)
            self.empty = tables_view.empty_columns(texts, len(labels)) if self.columns_key else set()
            self._show_columns()
            if self.sizing:
                self._measure()
            self._filled = True
        finally:
            self._fitting = fitting
            self.setUpdatesEnabled(updates)
        self.setSortingEnabled(True)
        if order is not None and 0 <= order[0] < len(labels):
            self.sortItems(order[0], order[1])
        else:
            header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self._apply_filter()

    # --- colonnes -----------------------------------------------------------------------------------------------

    def column_shown(self, index: int) -> bool:
        """La colonne se montre-t-elle : ton choix s'il y en a un, sinon tant qu'elle n'est pas entièrement vide."""
        if index in self.required_columns:
            return True
        key = self.keys[index] if 0 <= index < len(self.keys) else ""
        return tables_view.visible(index, key, index in self.empty, self.choices)

    def _show_columns(self) -> None:
        for column in range(self.columnCount()):
            hidden = not self.column_shown(column)
            if self.isColumnHidden(column) != hidden:
                self.setColumnHidden(column, hidden)

    def set_column_shown(self, index: int, shown: bool) -> None:
        """Coche ou décoche une colonne dans « Colonnes ▾ » ; le choix se garde pour la page, sauf s'il revient à ce
        que la colonne ferait d'elle-même."""
        if not 0 < index < len(self.keys) or index in self.required_columns:
            return  # la première colonne, le système, reste
        self.choices = tables_view.choose(self.choices, self.keys[index], shown, index in self.empty)
        self._remember()
        self._show_columns()
        self.columns_changed.emit()

    def reset_columns(self) -> None:
        """« Colonnes par défaut » : tes choix oubliés pour cette page, chaque colonne vide se masque de nouveau."""
        self.choices = {}
        self._remember()
        self._show_columns()
        self.columns_changed.emit()

    def _remember(self) -> None:
        if self.columns_key and hasattr(self.main, "_persist"):
            self.main._persist(self.columns_key, tables_view.write_choices(self.choices))

    def columns_menu(self, parent: QWidget | None = None) -> QMenu:
        """« Colonnes ▾ » : une case par colonne, dans l'ordre du tableau (la première, le système, toujours cochée),
        « (vide) » après une colonne entièrement vide, son aide en infobulle ; puis « Colonnes par défaut »."""
        menu = QMenu(parent or self)
        menu.setToolTipsVisible(True)
        for index, label in enumerate(self.labels):
            text = tr(EMPTY_COLUMN_WORDS).format(label) if index in self.empty else label
            action = QAction(text, menu)
            action.setCheckable(True)
            action.setChecked(not self.isColumnHidden(index))
            action.setEnabled(index not in self.required_columns)
            if index < len(self.helps) and self.helps[index]:
                action.setToolTip(self.helps[index])
            action.toggled.connect(lambda checked, column=index: self.set_column_shown(column, checked))
            menu.addAction(action)
        menu.addSeparator()
        reset = QAction(tr(DEFAULT_COLUMNS_WORDS), menu)
        reset.setEnabled(bool(self.choices))
        reset.triggered.connect(self.reset_columns)
        menu.addAction(reset)
        return menu

    # --- largeurs -----------------------------------------------------------------------------------------------

    def _measure(self) -> None:
        """La largeur de contenu de chaque colonne montrée (une colonne masquée ne compte pour rien), ses bornes, puis
        l'ajustement à la largeur du tableau. Une colonne plus large que TEXT_FLOOR porte du texte (le constat, la
        rivale, les phases d'une boucle) : elle seule se resserre ; les chiffres restent entiers. Une colonne de
        chiffres qui en dépasse (« Au tick » d'une page de section, son changement en mots) se resserre comme un texte
        quand la place manque ; elle ne s'élargit jamais au-delà de son contenu (`tables_view.share_room`)."""
        header = self.horizontalHeader()
        count = self.columnCount()
        fitting, self._fitting = self._fitting, True
        try:
            self.resizeColumnsToContents()
        finally:
            self._fitting = fitting
        heads = [header.sectionSizeHint(c) for c in range(count)]
        self._natural = [0 if self.isColumnHidden(c) else self.columnWidth(c) for c in range(count)]
        self._floors = [min(width, max(heads[c], TEXT_FLOOR)) for c, width in enumerate(self._natural)]
        self._caps = [min(width, max(heads[c], TEXT_CAP)) for c, width in enumerate(self._natural)]
        # Keep selected text columns readable without letting one exceptionally long name dominate the table.
        readable_width = self.fontMetrics().horizontalAdvance("W" * 24)
        for c, key in enumerate(self.keys):
            if key in self.readable_keys:
                self._floors[c] = max(self._floors[c], min(self._caps[c], readable_width))
        self.fit_columns()

    def _columns_changed(self) -> None:
        """Une colonne masquée ou réaffichée : les largeurs se refont, les tiennes gardées."""
        self._measure()

    def _on_section_resized(self, index: int, old: int, new: int) -> None:
        """Une colonne élargie ou resserrée à la souris garde ta largeur ; les ajustements d'Emerit ne comptent pas."""
        if not self._fitting and old > 0 and new > 0:
            self._manual[index] = int(new)

    def fit_columns(self) -> None:
        """Toutes les colonnes montrées dans la largeur du tableau tant que c'est possible : chaque texte à son plafond
        (TEXT_CAP), puis, s'il le faut, jusqu'à son plancher (TEXT_FLOOR, ou son en-tête), les plus larges d'abord ;
        un chiffre ne se coupe pas (`_measure`). Si même cela ne tient pas, le tableau défile. Si tout tient, la place
        qui reste va d'abord aux colonnes coupées, jusqu'à leur texte entier, au prorata de ce qui leur manque, puis à
        la dernière colonne de texte (`tables_view.share_room`, D228 tranché par délégation : une colonne de chiffres
        garde la largeur de son contenu). Une colonne réglée à la main garde ta largeur."""
        natural = list(self._natural)
        if not natural or len(natural) != self.columnCount():
            return
        available = self.viewport().width()
        if available < 200:
            return  # pas encore à sa taille : l'ajustement suivra l'affichage
        caps, floors = list(self._caps), list(self._floors)
        manual = {c for c in self._manual if 0 <= c < len(natural) and not self.isColumnHidden(c)}
        for column in manual:
            natural[column] = caps[column] = floors[column] = self._manual[column]
        # d'abord chaque texte à son plafond : il ne se resserre plus que si ces plafonds ne tiennent pas
        widths = fit_widths(caps, available, preferred=caps, minimum=floors)
        widths = tables_view.share_room(widths, natural, available, numeric=self.numeric, fixed=manual)
        fitting, self._fitting = self._fitting, True
        try:
            for column, width in enumerate(widths):
                if not self.isColumnHidden(column) and self.columnWidth(column) != width:
                    self.setColumnWidth(column, width)
        finally:
            self._fitting = fitting

    def _schedule_metric_measure(self) -> None:
        """Queue a column measurement unless one is already pending."""
        if not getattr(self, "_metric_measure_ready", False) or not self.sizing:
            return
        if self._metric_measure_pending:
            return
        self._metric_measure_pending = True
        QTimer.singleShot(0, self, self._remeasure_metrics)

    def _remeasure_metrics(self) -> None:
        """Consume a pending request with the current override and restore scroll values within the new ranges."""
        if not getattr(self, "_metric_measure_pending", False):
            return
        self._metric_measure_pending = False
        if not getattr(self, "_metric_measure_ready", False) or not self.sizing or not self.columnCount():
            return
        horizontal, vertical = self.horizontalScrollBar(), self.verticalScrollBar()
        horizontal_value, vertical_value = horizontal.value(), vertical.value()
        self._measure()
        horizontal.setValue(horizontal_value)
        vertical.setValue(vertical_value)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange, QEvent.Type.StyleChange):
            self._schedule_metric_measure()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if getattr(self, "_metric_measure_ready", False) and self.sizing and self._metric_measure_pending:
            self._remeasure_metrics()

    def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - API Qt
        if event.type() == QEvent.Type.Resize and watched is self.viewport():
            # une autre largeur seulement : la barre de défilement horizontale qui apparaît sous une colonne élargie à
            # la main ne change que la hauteur, et ne doit pas défaire ce geste
            if event.size().width() != event.oldSize().width():
                QTimer.singleShot(0, self, self.fit_columns)  # hors de l'événement, rien après la fermeture
        if (
            getattr(self, "_metric_measure_ready", False)
            and self.sizing
            and event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange, QEvent.Type.StyleChange)
            and watched is self.horizontalHeader()
        ):
            self._schedule_metric_measure()
        return super().eventFilter(watched, event)

    # --- filtre -------------------------------------------------------------------------------------------------

    def set_filter(self, text: str) -> None:
        """« Filtrer » : seules restent les lignes dont le nom contient `text`, accents et casse pliés."""
        self.needle = tables_view.fold(text)
        self._apply_filter()

    def _apply_filter(self) -> None:
        shown = 0
        for row in range(self.rowCount()):
            item = self.item(row, 0)
            name = (item.data(NAME_ROLE) or item.text()) if item is not None else ""
            hidden = not tables_view.matches(name, self.needle)
            if self.isRowHidden(row) != hidden:
                self.setRowHidden(row, hidden)
            shown += not hidden
        current = self.currentRow()
        if current >= 0 and self.isRowHidden(current):
            self.clearSelection()
            self.setCurrentItem(None)  # une ligne masquée ne s'ouvre ni ne se copie plus à Entrée et Ctrl+C
        self.filtered.emit(shown, self.rowCount())

    def first_shown(self) -> int:
        """La première ligne que le filtre garde, dans l'ordre affiché ; -1 sans ligne."""
        return next((row for row in range(self.rowCount()) if not self.isRowHidden(row)), -1)

    # --- lignes -------------------------------------------------------------------------------------------------

    def row_system(self, row: int) -> tuple[int, str] | None:
        """Le système d'une ligne (adresse, nom), ou None hors d'une ligne de système."""
        item = self.item(row, 0)
        if item is None or not item.data(Qt.ItemDataRole.UserRole):
            return None
        return int(item.data(Qt.ItemDataRole.UserRole)), str(item.data(NAME_ROLE) or "")

    def row_key(self, row: int) -> str | None:
        """La clé d'une ligne (une session, une vente), ou None."""
        item = self.item(row, 0)
        value = item.data(KEY_ROLE) if item is not None else None
        return str(value) if value else None

    def open_row(self, row: int) -> None:
        found = self.row_system(row)
        if found is not None:
            self.main.open_system(found[0], found[1] or None, facet=self.facet)

    def copy_current(self) -> None:
        found = self.row_system(self.currentRow())
        self.main._copy_name(found[1] if found else None)

    def menu_at(self, row: int) -> Any:
        """Le menu commun d'une ligne (`system_menu`) ; None hors d'une ligne de système."""
        found = self.row_system(row)
        if found is None:
            return None
        self.selectRow(row)
        address, name = found
        cards = self.cards_of(address) if self.cards_of is not None else self.main.strategy_page.cards_of(address)
        return system_menu.system_menu(self.main, address, name, facet=self.facet, cards=cards, parent=self)

    def _menu(self, position: Any) -> None:
        menu = self.menu_at(self.rowAt(position.y()))
        if menu is not None:
            menu.exec(self.viewport().mapToGlobal(position))

    def select_address(self, address: int | None, scroll: int = 0, key: str | None = None) -> bool:
        """Retrouve une ligne par sa clé, sinon par son adresse (le tableau a pu se remplir de nouveau : elle a pu
        changer de rang), et rétablit le défilement."""
        self.verticalScrollBar().setValue(scroll)
        if address is None and key is None:
            return False
        rows = range(self.rowCount())
        wanted = [row for row in rows if key is not None and self.row_key(row) == key]
        if not wanted:
            wanted = [row for row in rows if (found := self.row_system(row)) is not None and found[0] == address]
        if not wanted:
            return False
        row = wanted[0]
        self.selectRow(row)
        item = self.item(row, 0)
        if item is not None:
            self.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)
        return True


class ColumnTools:
    """Expose the shared column menu without adding a filter or row navigation."""

    def __init__(self, table: DataTable) -> None:
        self.table = table
        self.columns_button = QToolButton()
        self.columns_button.setText(tr(COLUMNS_WORDS) + " ▾")
        self.columns_button.setToolTip(tr(COLUMNS_TIP))
        self.columns_button.clicked.connect(self.open_columns)
        self.open_menu: QMenu | None = None

    def open_columns(self) -> QMenu:
        """Open the common menu below its button without blocking the window."""
        if self.open_menu is not None:
            self.open_menu.deleteLater()
        self.open_menu = self.table.columns_menu(self.columns_button)
        self.open_menu.popup(self.columns_button.mapToGlobal(QPoint(0, self.columns_button.height())))
        return self.open_menu


class TableTools(ColumnTools):
    """« Filtrer » et « Colonnes ▾ » d'un tableau commun, à poser dans la rangée de sa page : le
    champ (Entrée ou flèche vers le bas : la première ligne gardée ; Échap l'efface), le compte des lignes gardées
    pendant qu'il filtre (« 3 sur 25 »), et le bouton du menu des colonnes."""

    def __init__(self, table: DataTable) -> None:
        super().__init__(table)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(tr(FILTER_WORDS))
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setToolTip(tr(FILTER_TIP))
        show_placeholder(self.filter_edit, FILTER_MIN_WIDTH)
        self.filter_edit.textChanged.connect(table.set_filter)
        self.filter_edit.returnPressed.connect(self.go_to_rows)
        self.clear_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.filter_edit)
        self.clear_shortcut.activated.connect(self.filter_edit.clear)
        self.down_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Down), self.filter_edit)
        self.down_shortcut.activated.connect(self.go_to_rows)
        for shortcut in (self.clear_shortcut, self.down_shortcut):
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)  # dans le champ seulement
        self.count_label = QLabel("")
        self.count_label.setStyleSheet(theme.muted_style())
        self.count_label.hide()
        table.filtered.connect(self._show_count)

    def _show_count(self, shown: int, total: int) -> None:
        self.count_label.setText(tr(FILTER_COUNT_WORDS).format(shown, total))
        self.count_label.setVisible(bool(self.table.needle))

    def go_to_rows(self) -> None:
        """Du champ au tableau : la première ligne gardée choisie, Entrée l'ouvrira."""
        row = self.table.first_shown()
        if row < 0:
            return
        self.table.selectRow(row)
        self.table.setFocus(Qt.FocusReason.OtherFocusReason)
