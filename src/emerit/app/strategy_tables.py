# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Les pages en tableau de l'écran Stratégie.

Chacune a son tableau, le tableau commun (`tables_qt.DataTable`), donc son tri, ses largeurs, ses colonnes et son
défilement : « Cibles », « Au tick », « Puissance » et « Faction » sous leurs sous-onglets, leur sous-titre en ligne de
légende, les lignes de leur tuile en tête ; la page « Tout voir » d'une section, toutes ses cartes, son retour vers
Maintenant ou Plan. Sur la ligne de la légende, « Filtrer » et « Colonnes ▾ » ; l'aide de chaque en-tête, dans la
langue de la fenêtre ; une colonne entièrement vide masquée, réaffichable et gardée pour la page. Le « Changement » de
la page « Au tick » prend sa couleur ici, de ses codes ; la page « Cibles » a ses boutons (« + Cible… », « Retirer »,
« Passer en ★ / ☆ »). Une page recalculée garde ses lignes à l'écran jusqu'aux nouvelles, son tri, tes largeurs, tes
colonnes, ton filtre et la ligne choisie.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from emerit.app import system_menu, tables_view, theme
from emerit.app.fit import ElidedLabel, FlowLayout, rich
from emerit.app.tables_qt import DataTable, TableTools
from emerit.i18n import N_, tr

COLUMNS_KEY = "table_columns"  # la mémoire des colonnes d'une page : `ui:table_columns:{genre}`
TABLE_TIP = N_(
    "Clic ou Entrée : la fiche du système ; Ctrl+C : copier son nom ; clic droit : le menu du système ; clic sur un"
    " en-tête : trier ; clic droit sur un en-tête : les colonnes"
)
TARGETS_TABLE_TIP = N_(
    "Clic : sélectionner une cible ; double-clic ou Entrée : ouvrir la fiche du système ; Ctrl+C : copier son nom ;"
    " clic droit : le menu du système ; clic sur un en-tête : trier ; clic droit sur un en-tête : les colonnes"
)
OPEN_TARGET_TIP = N_("Ouvre la fiche du système de la cible sélectionnée (aussi : double-clic ou Entrée sur la ligne).")
# la page « Cibles » : ses boutons, actifs selon la ligne choisie
REMOVE_WORDS = N_("Retirer")
REMOVE_TIP = N_(
    "Retire la cible choisie : elle n'est plus relevée en priorité ni suivie partout, et une cible d'escadron n'est"
    " plus partagée"
)
SWITCH_WORDS = N_("Passer en ★ / ☆")
TO_SQUAD_WORDS = N_("Passer en ★")
TO_PERSO_WORDS = N_("Passer en ☆")
SWITCH_TIP = N_("Choisis une cible : elle passe de l'escadron (★) au perso (☆), ou l'inverse")
TO_PERSO_TIP = N_("Elle devient ta cible perso : suivie par Emerit, jamais partagée")


class StrategyTable(QWidget):
    """Show one Strategy table with its retained selection and optional section back.

    Opening defaults to a single click. Target management explicitly keeps that
    click for selection while retaining the shared deliberate opening actions.
    """

    def __init__(
        self,
        main: Any,
        kind: str,
        *,
        say: Callable[[Any], str],
        cards_of: Callable[[int], list[dict[str, Any]]],
        back: str | None = None,
        on_back: Callable[[], None] | None = None,
        open_on_single_click: bool = True,
    ) -> None:
        super().__init__()
        self.main = main
        self.kind = kind
        self.say = say
        self.cards_of = cards_of
        self.loaded = False  # la page a reçu ses lignes au moins une fois
        self.source: Any = None  # ce dont la page a été faite (une page de section : les cartes de sa section)
        # la ligne à retrouver quand la page revient (son adresse) et le défilement d'avant
        self._pending_select: tuple[int | None, int] | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        self.back_button: QPushButton | None = None
        self.title: ElidedLabel | None = None
        if back is not None:
            top = QHBoxLayout()
            self.back_button = QPushButton(back)
            if on_back is not None:
                self.back_button.clicked.connect(lambda _checked=False: on_back())
            self.title = ElidedLabel("")
            theme.set_font(self.title, 15, weight=QFont.Weight.Bold)
            top.addWidget(self.back_button)
            top.addWidget(self.title, 1)
            layout.addLayout(top)
        # le tableau commun : son tri, ses largeurs (la place qui reste aux colonnes coupées, puis à la dernière
        # colonne de texte), ses colonnes gardées pour la page
        self.table = DataTable(
            main,
            facet="powerplay",
            say=say,
            cards_of=cards_of,
            columns_key=f"{COLUMNS_KEY}:{kind}",
            readable_keys=frozenset({N_("Rivale")}) if kind == "faction" else frozenset(),
            text_sort=True,
            open_on_single_click=open_on_single_click,
        )
        self.table.setToolTip(tr(TABLE_TIP))
        self.tools = TableTools(self.table)
        # la ligne de la légende : le sous-titre de la page, coupé par « … », entier en infobulle (SP-I-02), puis les
        # boutons de la page, « Filtrer » et « Colonnes ▾ » ; elle passe à la ligne quand la fenêtre se resserre
        bar = FlowLayout(spacing=8, line_spacing=4)
        self.legend = ElidedLabel(tr("calcul de la page"))
        self.legend.setStyleSheet(theme.muted_style())
        bar.addWidget(self.legend, 1)
        self._add_actions(bar)
        bar.addWidget(self.tools.filter_edit)
        bar.addWidget(self.tools.count_label)
        bar.addWidget(self.tools.columns_button)
        layout.addLayout(bar)
        # les lignes de la tuile qui ouvre la page (Puissance, Faction), lues ici plutôt que sur la tuile
        self.head = QLabel("")
        self.head.setTextFormat(Qt.TextFormat.RichText)
        self.head.setWordWrap(True)
        theme.set_font(self.head, "caption")
        self.head.setVisible(False)
        layout.addWidget(self.head)
        # une cellule coupée par « … » montre son texte entier en infobulle ; les largeurs suivent la table, sauf celles
        # des colonnes que tu as élargies ou resserrées à la main, gardées pour cette page (`DataTable.fit_columns`)
        layout.addWidget(self.table, 1)

    def _add_actions(self, bar: FlowLayout) -> None:
        """Les boutons propres à une page, avant « Filtrer » ; aucun par défaut."""

    # --- contenu -----------------------------------------------------------------------------------------------

    def show_head(self, lines: list[str]) -> None:
        """Les lignes de la tuile en tête de la page (texte riche, échappé) ; aucune : rien."""
        self.head.setText(rich("<br>".join(lines)))
        self.head.setVisible(bool(lines))

    def show_failure(self, text: str) -> None:
        self.legend.setText(text)

    def decorate(self, data: dict[str, Any]) -> dict[str, Any]:
        """Ce que la fenêtre ajoute aux lignes de la page avant de les montrer : la couleur du « Changement » de la
        page « Au tick », d'après ses codes (le moteur ne change pas)."""
        return tables_view.with_change_tones(data) if self.kind == "tick" else data

    def apply(self, data: dict[str, Any]) -> None:
        """Les lignes de la page (`strategy.table`) : rendues dans la langue de la fenêtre, leur tri d'avant gardé,
        les largeurs refaites sauf celles que tu as posées, la ligne d'où tu avais ouvert une fiche retrouvée."""
        if self.title is not None:
            self.title.setText(self.say(data["title"]))
        subtitle = self.say(data["subtitle"])
        self.legend.setText(subtitle)
        self.legend.setToolTip(f"{self.say(data['title'])}\n{subtitle}")
        shown = self.decorate(data)
        table = self.table
        bar = table.verticalScrollBar()
        position = bar.value()
        chosen = self.row_system(table.currentRow()) if self.loaded else None
        table.fill(shown["columns"], shown["rows"], set(shown.get("numeric") or []), shown.get("column_help") or {})
        self.loaded = True
        if self._pending_select is None and chosen is not None:
            self._pending_select = (chosen[0], position)  # la page recalculée : ta ligne et ton défilement restent
        elif self._pending_select is None:
            bar.setValue(min(position, bar.maximum()))
        self.apply_pending_select()

    # --- largeurs -----------------------------------------------------------------------------------------------

    def fit_columns(self) -> None:
        """Les largeurs du tableau refaites à la largeur de sa vue (`DataTable.fit_columns`), les tiennes gardées."""
        self.table.fit_columns()

    # --- lignes -------------------------------------------------------------------------------------------------

    def row_system(self, row: int) -> tuple[int, str] | None:
        """Le système d'une ligne (adresse, nom sans sa marque de cible), ou None."""
        return self.table.row_system(row)

    def on_clicked(self, row: int, _column: int) -> None:
        self.table.open_row(row)

    def copy_current_row(self) -> None:
        self.table.copy_current()

    def table_menu(self, row: int) -> QMenu | None:
        """Le menu d'une ligne : le menu commun d'un système (`system_menu`) ; None hors d'une ligne."""
        return self.table.menu_at(row)

    def chosen(self) -> tuple[int, str] | None:
        """Le système de la ligne choisie, ou None."""
        return self.row_system(self.table.currentRow())

    def select_later(self, address: int | None, scroll: int) -> None:
        """La ligne à retrouver (par son adresse) et le défilement, dès que la page a ses lignes."""
        self._pending_select = (address, scroll)
        if self.loaded:
            self.apply_pending_select()

    def apply_pending_select(self) -> None:
        """La ligne d'une page retrouvée par son adresse (la page a pu se recalculer), puis le défilement d'avant."""
        if self._pending_select is None:
            return
        address, scroll = self._pending_select
        self._pending_select = None
        self.table.verticalScrollBar().setValue(scroll)
        if address is None:
            return
        for row in range(self.table.rowCount()):
            found = self.row_system(row)
            if found is not None and found[0] == address:
                self.table.selectRow(row)
                item = self.table.item(row, 0)
                if item is not None:
                    self.table.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)
                return


class TargetsTable(StrategyTable):
    """Select a target before opening, removing or changing its existing category.

    Target mutations keep their supplied writer callback. Opening delegates to
    the shared table owner after rechecking the visible selected system.
    """

    def __init__(
        self,
        main: Any,
        kind: str,
        *,
        say: Callable[[Any], str],
        cards_of: Callable[[int], list[dict[str, Any]]],
        add_target: Callable[[], Any],
        set_target: Callable[[int, str, str | None], None],
        squad_tip: Callable[[], str],
    ) -> None:
        super().__init__(main, kind, say=say, cards_of=cards_of, open_on_single_click=False)
        self.table.setToolTip(tr(TARGETS_TABLE_TIP))
        self._add_target = add_target
        self._set_target = set_target
        self._squad_tip = squad_tip
        self.kinds: dict[int, str] = {}  # la sorte de chaque cible de la page, par adresse
        self.table.itemSelectionChanged.connect(self.sync_buttons)
        self.sync_buttons()

    def _add_actions(self, bar: FlowLayout) -> None:
        from emerit.app import strategy_qt  # l'écran importe ce module : ses mots se lisent à l'appel

        self.add_button = QPushButton(tr(strategy_qt.ADD_TARGET_WORDS))
        self.add_button.setToolTip(tr(strategy_qt.ADD_TARGET_TIP))
        self.add_button.clicked.connect(lambda _checked=False: self._add_target())
        self.open_button = QPushButton(tr(system_menu.OPEN_WORDS))
        self.open_button.setToolTip(tr(OPEN_TARGET_TIP))
        self.open_button.clicked.connect(lambda _checked=False: self.open_selected())
        self.remove_button = QPushButton(tr(REMOVE_WORDS))
        self.remove_button.setToolTip(tr(REMOVE_TIP))
        self.remove_button.clicked.connect(lambda _checked=False: self.remove())
        self.switch_button = QPushButton(tr(SWITCH_WORDS))
        self.switch_button.clicked.connect(lambda _checked=False: self.switch())
        for button in (self.add_button, self.open_button, self.remove_button, self.switch_button):
            bar.addWidget(button)

    def apply(self, data: dict[str, Any]) -> None:
        self.kinds = {
            int(row["address"]): str(row.get("target") or "perso")
            for row in data.get("rows") or []
            if row.get("address") is not None
        }
        super().apply(data)
        self.sync_buttons()

    def selected(self) -> tuple[int, str, str] | None:
        """La cible de la ligne choisie : (adresse, nom, sorte), ou None sans ligne choisie."""
        if not self.table.selectionModel() or not self.table.selectionModel().hasSelection():
            return None
        found = self.chosen()
        if found is None or self.table.isRowHidden(self.table.currentRow()):
            return None
        return found[0], found[1], self.kinds.get(found[0], "perso")

    def sync_buttons(self) -> None:
        """« Retirer » et « Passer en … » suivent la ligne choisie : grisés sans elle ; le second dit la sorte où il
        mène, et son infobulle ce que cela change."""
        chosen = self.selected()
        self.open_button.setEnabled(chosen is not None)
        self.remove_button.setEnabled(chosen is not None)
        self.switch_button.setEnabled(chosen is not None)
        if chosen is None:
            self.switch_button.setText(tr(SWITCH_WORDS))
            self.switch_button.setToolTip(tr(SWITCH_TIP))
        elif chosen[2] == "squad":
            self.switch_button.setText(tr(TO_PERSO_WORDS))
            self.switch_button.setToolTip(tr(TO_PERSO_TIP))
        else:
            self.switch_button.setText(tr(TO_SQUAD_WORDS))
            self.switch_button.setToolTip(self._squad_tip())

    def open_selected(self) -> None:
        """Open the current target only while its visible row is still selected."""
        if self.selected() is not None:
            self.table.open_row(self.table.currentRow())

    def remove(self) -> None:
        """« Retirer » : la cible choisie n'en est plus une (écrit en base ; le bandeau et la page suivent)."""
        chosen = self.selected()
        if chosen is not None:
            self._set_target(chosen[0], chosen[1], None)

    def switch(self) -> None:
        """« Passer en ★ / ☆ » : la cible choisie change de sorte."""
        chosen = self.selected()
        if chosen is not None:
            self._set_target(chosen[0], chosen[1], "perso" if chosen[2] == "squad" else "squad")
