"""Le menu d'un système, le même dans toutes les listes, et les touches d'une liste.

Le menu : « Ouvrir la fiche », « Copier le nom du système », les deux sortes de cible (l'escadron lu au moment du
geste, décision 9), puis le partage des cartes Stratégie du système quand elles sont connues. Il sert aux
Destinations, aux cartes et aux tableaux de Stratégie, au Bilan ; une seule fonction le construit, pour qu'il dise
partout la même chose, dans le même ordre. Les touches : Entrée ouvre la fiche de la ligne choisie, Ctrl+C copie son
nom."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import QAbstractItemView, QMenu, QWidget

from emerit import i18n, share
from emerit.i18n import N_, tr
from emerit.msg import say

OPEN_WORDS = N_("Ouvrir la fiche")
COPY_WORDS = N_("Copier le nom du système")
ENTER_KEY = N_("Entrée")
SHARE_ONE_WORDS = N_("Partager sur Discord ({0})…")
SHARE_CARD_WORDS = N_("Partager sur Discord ({0}) : {1}…")


def _card_label(card: Mapping[str, Any], several: bool) -> str:
    kind = share.kind_label(share.card_kind(card), i18n.interface())
    if not several:
        return tr(SHARE_ONE_WORDS).format(kind)
    from emerit import terms  # la carte se dit comme l'écran la montre : langue de l'interface, termes affichés

    return tr(SHARE_CARD_WORDS).format(kind, say(card.get("headline"), i18n.interface(), terms.language()))


def system_menu(
    main: Any,
    address: int,
    name: str,
    *,
    facet: str | None,
    cards: Sequence[Mapping[str, Any]] = (),
    parent: QWidget | None = None,
    share_card: Callable[[Mapping[str, Any]], None] | None = None,
    open_sheet: Callable[[], None] | None = None,
    guard: Callable[[], bool] | None = None,
) -> QMenu:
    """Build common system commands from known cards, without computing them.

    ``open_sheet`` optionally keeps a caller's existing navigation path; the default
    opens this system with ``facet``. Sharing still uses the Strategy preview by default.
    """
    from emerit.app import strategy_qt  # le module de l'écran Stratégie importe celui-ci : pas d'import circulaire

    menu = QMenu(parent)
    menu.setToolTipsVisible(True)  # l'invitation de la décision 9 se lit au survol
    opener = QAction(f"{tr(OPEN_WORDS)}\t{tr(ENTER_KEY)}", menu)

    def allowed() -> bool:
        return guard is None or guard()

    def open_if_allowed() -> None:
        if allowed():
            (open_sheet or (lambda: main.open_system(address, name, facet=facet)))()

    opener.triggered.connect(open_if_allowed)
    copy = QAction(f"{tr(COPY_WORDS)}\t{QKeySequence(QKeySequence.StandardKey.Copy).toString()}", menu)
    copy.triggered.connect(lambda: main._copy_name(name) if allowed() else None)
    menu.addAction(opener)
    menu.addAction(copy)
    menu.addSeparator()
    page = main.strategy_page
    strategy_qt.target_actions(
        menu,
        page.target_kind(address),
        lambda kind: page.target_address(address, name, kind) if allowed() else None,
        strategy_qt.squad_tips(main.engine.squadron()),
    )
    publish = share_card or page.share_card
    if cards:
        menu.addSeparator()
        for card in cards:
            action = QAction(_card_label(card, len(cards) > 1), menu)
            action.triggered.connect(lambda _checked=False, c=card: publish(c) if allowed() else None)
            menu.addAction(action)
    return menu


def install_list_keys(
    view: QAbstractItemView, *, open_current: Callable[[], None], copy_current: Callable[[], None]
) -> tuple[QShortcut, ...]:
    """Entrée (et la touche Entrée du pavé numérique) ouvre la fiche de la ligne choisie ; Ctrl+C copie son nom.
    Les raccourcis ne valent que dans la liste et ce qu'elle contient : ailleurs, Entrée et Ctrl+C gardent leur sens."""
    made = []
    for keys, slot in (
        (QKeySequence(Qt.Key.Key_Return), open_current),
        (QKeySequence(Qt.Key.Key_Enter), open_current),
        (QKeySequence(QKeySequence.StandardKey.Copy), copy_current),
    ):
        shortcut = QShortcut(keys, view)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(slot)
        made.append(shortcut)
    return tuple(made)
