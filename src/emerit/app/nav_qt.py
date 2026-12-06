"""La barre de navigation en deux groupes.

Les écrans du jeu à gauche (Ici, Destinations, Stratégie, Bilan…), un ressort, ceux des outils à droite (Règles,
Collecte, Réglages) : des boutons cochables, un seul à la fois. Le `QTabWidget` de la fenêtre reste la pile des écrans,
barre d'onglets cachée : un clic ici change son écran courant, son changement coche le bouton (quel que soit le chemin :
raccourci, bandeau de contexte, écran d'ouverture). Un bouton peut porter une pastille (« Stratégie •3 »).

Entre les écrans du jeu et le ressort, les fiches épinglées et la dernière fiche consultée (D221, `pins_qt.PinStrip`) :
quand la fiche consultée est à l'écran, sa pastille est surlignée et aucun bouton d'écran n'est coché.

Et le bouton « précédent » de la souris, qui vaut le retour de la fenêtre : un filtre posé sur l'application, qui ne
regarde que les appuis de souris."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QAbstractButton, QApplication, QButtonGroup, QTabWidget, QToolButton, QWidget

from emerit.app import pins_qt, present, theme
from emerit.app.fit import FlowLayout
from emerit.i18n import N_, tr

UTILITY_SCREENS = ("rules", "activity", "settings")  # le groupe de droite : ce qu'on ouvre rarement
BACK_TEXT_WIDTH = 220  # un retour nommé d'après un long nom de système se coupe par « … » au-delà, entier en infobulle
BADGE_WORDS = N_("{0} •{1}")
SHORTCUT_TIP = N_("{0} (Ctrl+{1})")


class _ScreenButton(QToolButton):
    dragged = Signal(QPoint)
    dropped = Signal(QPoint)

    def mousePressEvent(self, event):  # noqa: N802
        self._pressed = event.position().toPoint()
        self._dragging = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton and getattr(self, "_pressed", None) is not None:
            if (event.position().toPoint() - self._pressed).manhattanLength() >= QApplication.startDragDistance():
                self._dragging = True
            if self._dragging:
                self.setDown(False)
                self.dragged.emit(event.globalPosition().toPoint())
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._pressed = None
        if getattr(self, "_dragging", False) and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.setDown(False)
            self.dropped.emit(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)


class NavBar(QWidget):
    """Un bouton par écran, dans l'ordre de la pile ; `jumped` dit un clic de ta main (la fenêtre oublie alors son
    historique de retour), jamais un changement d'écran fait par le code."""

    jumped = Signal(int)
    dragged = Signal(object, QPoint)
    dropped = Signal(object, QPoint)

    def __init__(self, tabs: QTabWidget, keys: Sequence[str]) -> None:
        super().__init__()
        self.tabs = tabs
        self.keys = tuple(keys)
        self.setObjectName("navbar")
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QToolButton] = {}
        self._badges: dict[str, tuple[int, str]] = {}
        # une rangée qui passe à la ligne quand la largeur manque (demi-écran, police plus grande) : le groupe des
        # outils va alors sous celui du jeu, au lieu d'imposer sa largeur à la fenêtre
        row = FlowLayout(self, spacing=2, line_spacing=0)
        row.setContentsMargins(6, 2, 6, 0)
        game = [key for key in self.keys if key not in UTILITY_SCREENS]
        tools = [key for key in self.keys if key in UTILITY_SCREENS]
        for key in game:
            row.addWidget(self._button(key))
        # les fiches épinglées et la dernière fiche consultée (D221) : leurs noms se raccourcissent, puis passent dans
        # « +n ▾ », plutôt que de renvoyer les outils à la ligne ; absentes, elles ne prennent aucune place
        self.pins = pins_qt.PinStrip(self)
        self.pins.dragged.connect(self.dragged)
        self.pins.dropped.connect(self.dropped)
        row.addWidget(self.pins)
        row.addWidget(QWidget(), 1)  # le ressort : sur une ligne, les outils à droite
        for key in tools:
            row.addWidget(self._button(key))
        self.setStyleSheet(theme.nav_style())
        tabs.currentChanged.connect(self.sync)
        self.sync(tabs.currentIndex())

    def _button(self, key: str) -> QToolButton:
        index = self.keys.index(key)
        button = _ScreenButton()
        button.dragged.connect(lambda point: self.dragged.emit(index, point))
        button.dropped.connect(lambda point: self.dropped.emit(index, point))
        button.setObjectName("nav")
        button.setCheckable(True)
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        title, tip = present.screen(key)
        button.setText(title)
        button.setToolTip(tr(SHORTCUT_TIP).format(tip, index + 1) if index < 9 else tip)
        button.clicked.connect(lambda _checked=False, i=index: self._clicked(i))
        self.group.addButton(button, index)
        self.buttons[key] = button
        return button

    def _clicked(self, index: int) -> None:
        focus_visible = (
            getattr(self.tabs, "split_active", False) and self.tabs.widget(index) in self.tabs.visible_pages()
        )
        self.tabs.setCurrentIndex(index)
        if not focus_visible:
            self.jumped.emit(index)

    def sync(self, index: int) -> None:
        """Coche le bouton de l'écran affiché ; un écran hors de la barre (la fiche consultée) ne décoche rien : sa
        pastille le fait (`show_sheet`)."""
        button = self.group.button(index)
        if button is not None and not button.isChecked():
            button.setChecked(True)

    def show_sheet(self, address: int | None) -> None:
        """La fiche consultée de ce système est à l'écran : sa pastille surlignée, aucun bouton d'écran coché (un seul
        à la fois) ; None : plus de pastille surlignée, le bouton de l'écran affiché coché."""
        self.pins.set_current(address)
        if address is None:
            self.sync(self.tabs.currentIndex())
            return
        checked = self.group.checkedButton()
        if checked is not None:
            self.group.setExclusive(False)  # un groupe exclusif ne laisse pas décocher son dernier bouton
            checked.setChecked(False)
            self.group.setExclusive(True)

    def set_badge(self, key: str, count: int | None, tip: str = "") -> None:
        """La pastille d'un bouton : « Stratégie •3 » et son infobulle ; rien à 0 ni sans compte."""
        button = self.buttons.get(key)
        if button is None:
            return
        title, base_tip = present.screen(key)
        index = self.keys.index(key)
        plain_tip = tr(SHORTCUT_TIP).format(base_tip, index + 1) if index < 9 else base_tip
        if count:
            self._badges[key] = (int(count), tip)
            button.setText(tr(BADGE_WORDS).format(title, present.integer_text(int(count))))
            button.setToolTip(f"{plain_tip}\n{tip}" if tip else plain_tip)
        else:
            self._badges.pop(key, None)
            button.setText(title)
            button.setToolTip(plain_tip)

    def badge(self, key: str) -> int | None:
        found = self._badges.get(key)
        return found[0] if found else None


def set_back_text(button: QAbstractButton, text: str, tip: str) -> None:
    """Fit the back button to BACK_TEXT_WIDTH. Put the full destination at the start of the tooltip when its label
    is elided.
    """
    shown = button.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, BACK_TEXT_WIDTH)
    button.setText(shown)
    button.setToolTip(tip if shown == text or not text else f"{text}\n{tip}")


class BackButtonFilter(QObject):
    """Le bouton « précédent » de la souris, appuyé n'importe où dans `window` : le retour de la fenêtre. Seuls les
    appuis de souris sont regardés ; tout le reste passe sans délai."""

    def __init__(self, window: QWidget, back: Callable[[], None]) -> None:
        super().__init__(window)
        self.window = window
        self.back = back

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - API Qt
        if event.type() != QEvent.Type.MouseButtonPress:
            return False
        if not isinstance(event, QMouseEvent) or event.button() != Qt.MouseButton.BackButton:
            return False
        if not isinstance(watched, QWidget) or watched.window() is not self.window:
            return False
        self.back()
        return True
