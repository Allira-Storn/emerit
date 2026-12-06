# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Les fiches épinglées dans la fenêtre.

Trois pièces et ce qui les relie : « Épingler », la bascule de l'en-tête de chaque fiche (`PinButton`, sur Ici comme
sur la fiche consultée) ; les pastilles de la barre des écrans (`PinChip`), groupées après les écrans du jeu
(`PinStrip`, posée par `nav_qt.NavBar`) : les fiches épinglées, puis la dernière fiche consultée en italique, et
« +n ▾ » pour ce que la largeur ne laisse pas montrer ; `PinnedSheets`, le modèle (`pins.Pins`) et sa mémoire (méta
`ui:pinned_systems`), branché sur la fenêtre. Un clic sur une pastille ouvre la fiche consultée de son système dans sa
dernière facette par `MainWindow.open_system` : l'endroit d'où tu viens s'empile, le retour y ramène. La pastille du
système affiché est surlignée comme le bouton d'un écran, un point y marque ta position ; ✕ au survol désépingle ; le
clic droit ouvre son menu ; on tire une pastille épinglée pour la déplacer."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QLineF, QObject, QPoint, QPointF, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QContextMenuEvent,
    QIcon,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QAbstractButton, QApplication, QMenu, QToolButton, QWidget

from emerit.app import frame_view, navigation, pins, present, system_menu, theme
from emerit.app.fit import FLOW_SHRINK, lower_ceiling
from emerit.app.tab_workspace import pages
from emerit.i18n import N_, Nn_, ntr, tr

if TYPE_CHECKING:
    from emerit.app.qt import MainWindow
    from emerit.app.system_sheet import SystemSheet

PIN_WORDS = N_("Épingler")
PINNED_WORDS = N_("Épinglée")
UNPIN_WORDS = N_("Désépingler")
LAST_WORDS = N_("Fiche : {0}")  # la pastille de la dernière fiche consultée
HERE_WORDS = N_("tu y es")  # le point d'une pastille : ta position est dans ce système
PIN_TIP = N_("Garde la fiche de {0} dans la barre des écrans : un clic y ramène, d'où que tu sois")
UNPIN_TIP = N_("La fiche de {0} est épinglée dans la barre des écrans : un clic l'en retire")
PIN_HERE_TIP = N_("Ici continue de suivre ta position : la fiche épinglée s'ouvre à part")
PIN_NOTHING_TIP = N_("Garde la fiche du système affiché dans la barre des écrans, dès qu'il y en a un")
PIN_FULL_WORDS = N_("{1} fiches épinglées au plus : désépingles-en une pour garder celle de {0}")
PIN_FULL_NOTE = Nn_(
    "{0} fiche épinglée au plus : désépingle une fiche pour libérer une place",
    "{0} fiches épinglées au plus : désépingle une fiche pour libérer une place",
)
PIN_FULL_ACTION = Nn_("Épingler — déjà {0} fiche épinglée", "Épingler — déjà {0} fiches épinglées")
CHIP_KEYS_TIP = N_("Entrée : ouvrir la fiche ; Ctrl+C : copier le nom du système ; Maj+F10 : ouvrir le menu")
CHIP_DELETE_TIP = N_("Suppr : désépingler")
DISPLAYED_WORDS = N_("fiche affichée")
PINNED_STATUS = N_("Fiche de {0} épinglée dans la barre des écrans")
UNPINNED_STATUS = N_("Fiche de {0} désépinglée")
PINNED_CHIP_TIP = N_(
    "Fiche épinglée : un clic l'ouvre dans sa dernière facette, « {0} » ; ✕ au survol la désépingle, clic droit pour"
    " le menu ; tire-la pour la déplacer"
)
LAST_CHIP_TIP = N_(
    "La dernière fiche consultée : un clic y revient, dans sa dernière facette, « {0} » ; la fiche consultée suivante"
    " la remplace, « Épingler » sur la fiche la garde"
)
MORE_WORDS = N_("+{0} ▾")
MORE_TIP = N_("Les fiches que la barre n'a pas la place de montrer : {0}")
OPEN_STRATEGY_WORDS = N_("Ouvrir dans Stratégie")
OPEN_STRATEGY_TIP = N_("La page Cibles de l'écran Stratégie, sur la ligne de ce système")
UP_WORDS = N_("Vers la gauche")
DOWN_WORDS = N_("Vers la droite")

# L'épingle, redessinée d'après le tracé de l'icône « pin » de Tabler Icons (licence MIT ; grille de 24 unités, trait
# de 2) : la tête et sa collerette en un contour fermé, l'aiguille en biais vers le bas à gauche ; on ne dessine que la
# part de la grille qu'elle occupe (`PIN_BOX`), pour qu'elle reste lisible à 12 px. Creuse : à épingler ; pleine :
# épinglée.
PIN_OUTLINE = (
    (14.75, 4.25),
    (11.0, 8.5),
    (7.0, 10.0),
    (5.5, 11.5),
    (12.5, 18.5),
    (14.0, 17.0),
    (15.5, 13.0),
    (19.75, 9.25),
)
PIN_NEEDLE = ((9.0, 15.0), (4.5, 19.5))
PIN_BOX = (3.0, 21.0)
PIN_STROKE = 2.0  # en unités de la grille
PIN_MIN_STROKE = 1.2  # en pixels
BUTTON_ICON = 14  # l'épingle de « Épingler »
# Une pastille, en pixels logiques : l'épingle et son écart au nom, les marges (celles d'un bouton d'écran pour la
# pastille sans épingle), la place du point « tu y es » et du ✕ du survol (gardée même vide : la pastille ne bouge
# pas sous la souris), le trait du surlignage. Le nom tient au plus LABEL_MAX, au moins LABEL_MIN avant « … ».
CHIP_ICON = 12
ICON_GAP = 5
ICON_PAD = 8
TEXT_PAD = 12
ZONE = 16
END_PAD = 4
UNDERLINE = 2
LABEL_MAX = 200
LABEL_MIN = 64
CHIP_GAP = 2  # l'écart des boutons de la barre
EDGE = 9  # de chaque côté du groupe, la place d'un trait qui le sépare des écrans et des outils
MORE_STYLE = "QToolButton::menu-indicator { image: none; width: 0px; }"  # « +n ▾ » porte sa flèche dans son texte


def pin_mark(size: int = BUTTON_ICON, ink: str | None = None, ratio: float = 1.0, *, filled: bool = False) -> QPixmap:
    """L'épingle dessinée par Emerit, `size` pixels logiques de côté, à la couleur d'accent du thème (`ink` pour une
    autre), à la densité de l'écran (`ratio`) ; `filled` : pleine (une fiche épinglée), sinon creuse."""
    scale = max(1.0, float(ratio))
    pixmap = QPixmap(round(size * scale), round(size * scale))
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    low, high = PIN_BOX
    unit = size / (high - low)
    color = QColor(ink or theme.color("accent"))
    pen = QPen(color)
    pen.setWidthF(max(PIN_MIN_STROKE, PIN_STROKE * unit))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(QBrush(color) if filled else Qt.BrushStyle.NoBrush)
    painter.drawPolygon(QPolygonF([QPointF((x - low) * unit, (y - low) * unit) for x, y in PIN_OUTLINE]))
    (x1, y1), (x2, y2) = PIN_NEEDLE
    painter.drawLine(QLineF((x1 - low) * unit, (y1 - low) * unit, (x2 - low) * unit, (y2 - low) * unit))
    painter.end()
    return pixmap


class PinButton(QToolButton):
    """« Épingler », dans l'en-tête de chaque fiche : une bascule, « Épinglée » une fois fait, un clic l'ôte ; son
    épingle creuse avant, pleine après. La fenêtre décide (`PinnedSheets.toggle`) et redit l'état (`show_state`)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setIconSize(QSize(BUTTON_ICON, BUTTON_ICON))
        self._icons: dict[tuple[str, bool, float], QIcon] = {}
        self._shown: tuple[Any, ...] | None = None
        self.show_state(pinned=False, name=None)

    def event(self, event: QEvent) -> bool:  # noqa: N802 - Qt API
        received = super().event(event)
        if event.type() in (QEvent.Type.DevicePixelRatioChange, QEvent.Type.PaletteChange) and getattr(
            self, "_shown", None
        ):
            self.setIcon(self._icon(self.isChecked()))
        return received

    def _icon(self, filled: bool) -> QIcon:
        key = (theme.color("accent"), filled, self.devicePixelRatioF())
        icon = self._icons.get(key)
        if icon is None:
            icon = self._icons[key] = QIcon(pin_mark(BUTTON_ICON, key[0], key[2], filled=filled))
        return icon

    def show_state(
        self, *, pinned: bool, name: str | None, here: bool = False, full: bool = False, enabled: bool = True
    ) -> None:
        """L'état du bouton : `pinned`, la fiche de `name` est épinglée ; `here`, sur Ici ; `full`, les huit places
        sont prises ; `enabled`, la fiche montre un système. Un clic a pu cocher la bascule : elle redit toujours
        l'état de la barre, même refusé."""
        self.setChecked(pinned)
        state = (pinned, name, here, full, enabled, theme.color("accent"))
        if state == self._shown:
            return
        self._shown = state
        self.setText(tr(PINNED_WORDS if pinned else PIN_WORDS))
        self.setIcon(self._icon(pinned))
        if not name:
            tip = tr(PIN_NOTHING_TIP)
        elif pinned:
            tip = tr(UNPIN_TIP).format(name)
        elif full:
            tip = tr(PIN_FULL_WORDS).format(name, pins.PIN_LIMIT)
        else:
            tip = tr(PIN_TIP).format(name)
        if here and name:
            tip += "\n" + tr(PIN_HERE_TIP)
        self.setToolTip(tip)
        self.setAccessibleDescription(tip)
        self.setEnabled(enabled and bool(name) and (pinned or not full))


@dataclass(frozen=True, slots=True)
class PinContext:
    """A captured navigation entry, revoked when its kind leaves the bar."""

    address: int
    name: str
    last: bool
    presence: int


@dataclass(frozen=True, slots=True)
class ChipEntry:
    """Ce qu'une pastille montre : sa fiche, son libellé et son infobulle (traduits), `last` pour la dernière fiche
    consultée, `here` quand ta position est dans ce système."""

    address: int
    name: str
    label: str
    tip: str
    last: bool = False
    here: bool = False
    context: PinContext | None = None
    full_note: str = ""


class PinChip(QAbstractButton):
    """Une pastille de la barre des écrans, dessinée comme ses boutons : plate, fond au survol, soulignée à la couleur
    d'accent quand sa fiche est affichée. Épinglée : l'épingle, le nom, à droite le point « tu y es » ou, au survol, ✕
    qui la désépingle ; on la tire pour la déplacer. La dernière fiche consultée : « Fiche : {nom} », en italique, sans
    épingle. Le nom se coupe par « … » dans la place que la bande lui donne, entier en infobulle."""

    close_requested = Signal()
    copy_requested = Signal()
    menu_requested = Signal(QPoint)
    dragging = Signal(QPoint)  # position globale du pointeur, la pastille tirée
    dropped = Signal(QPoint)

    def __init__(self, address: int, *, last: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.address = int(address)
        self.last = last
        self.name = ""
        self.label = ""
        self.here = False
        self.current = False
        self._help = ""
        self._context: PinContext | None = None
        self._full_note = ""
        self._press: QPoint | None = None
        self._dragging = False
        self._over_close = False
        self._mark: QPixmap | None = None
        self._mark_key: tuple[str, float] | None = None
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if last:
            font = self.font()
            font.setItalic(True)
            self.setFont(font)

    def set_entry(self, entry: ChipEntry) -> None:
        self._context = entry.context
        if (entry.name, entry.label, entry.tip, entry.here, entry.full_note) == (
            self.name,
            self.label,
            self._help,
            self.here,
            self._full_note,
        ):
            return
        self.name, self.label, self._help, self.here = entry.name, entry.label, entry.tip, entry.here
        self._full_note = entry.full_note
        self.setText(entry.label)
        self.setAccessibleName(entry.name)
        self._show_tip()
        self.updateGeometry()
        self.update()

    def set_current(self, current: bool) -> None:
        if current != self.current:
            self.current = current
            self._show_tip()
            self.update()

    def context(self) -> PinContext:
        """Keep the full name and kind when a deferred command is created."""
        return self._context or PinContext(self.address, self.name, self.last, 0)

    # --- tailles ----------------------------------------------------------------------------------------------

    def _fixed(self) -> int:
        """La largeur hors du libellé : les marges, l'épingle, la place du point et du ✕."""
        if self.last:
            return 2 * TEXT_PAD
        return ICON_PAD + CHIP_ICON + ICON_GAP + ZONE + END_PAD

    def _text_x(self) -> int:
        return TEXT_PAD if self.last else ICON_PAD + CHIP_ICON + ICON_GAP

    def _label_width(self) -> int:
        return self.fontMetrics().horizontalAdvance(self.label) + 1

    def full_width(self) -> int:
        """La largeur du libellé entier (au plus `LABEL_MAX`)."""
        return self._fixed() + min(self._label_width(), LABEL_MAX)

    def least_width(self) -> int:
        """La largeur au plus serré : le libellé coupé à `LABEL_MIN`, ou entier s'il est plus court."""
        return self._fixed() + min(self._label_width(), LABEL_MIN)

    def sizeHint(self) -> QSize:  # noqa: N802 - API Qt
        return QSize(self.full_width(), self.fontMetrics().height() + 10 + UNDERLINE)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - API Qt
        return QSize(self.least_width(), self.sizeHint().height())

    def text_room(self) -> int:
        return max(0, self.width() - self._fixed())

    def shown_label(self) -> str:
        """Le libellé tel qu'il est dessiné, coupé par « … » si la place manque."""
        return self.fontMetrics().elidedText(self.label, Qt.TextElideMode.ElideRight, self.text_room())

    def is_elided(self) -> bool:
        return self.shown_label() != self.label

    def _show_tip(self) -> None:
        """L'infobulle : le nom entier d'abord, coupé ou non (« · tu y es » quand ta position y est), puis ce que fait
        la pastille."""
        head = f"{self.name} · {tr(HERE_WORDS)}" if self.here else self.name
        tip = f"{head}\n{self._help}" if self._help else head
        if self.toolTip() != tip:
            self.setToolTip(tip)
        notes = [tip, tr(CHIP_KEYS_TIP)]
        if not self.last:
            notes.append(tr(CHIP_DELETE_TIP))
        if self.current:
            notes.append(tr(DISPLAYED_WORDS))
        if self._full_note:
            notes.append(self._full_note)
        self.setAccessibleDescription("\n".join(notes))

    # --- dessin -----------------------------------------------------------------------------------------------

    def _zone(self) -> QRect:
        """La place du point « tu y es » et du ✕, au bout d'une pastille épinglée."""
        return QRect(self.width() - END_PAD - ZONE, 0, ZONE, self.height() - UNDERLINE)

    def _in_zone(self, pos: QPoint) -> bool:
        return not self.last and self._zone().contains(pos)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - API Qt
        colors = theme.palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        hovered = self.underMouse() or self._dragging
        if hovered or self.isDown():
            painter.fillRect(rect, QColor(colors.card))
        if self.current:
            painter.fillRect(QRect(0, rect.height() - UNDERLINE, rect.width(), UNDERLINE), QColor(colors.accent))
        body = QRect(0, 0, rect.width(), rect.height() - UNDERLINE)
        if not self.last:
            painter.drawPixmap(ICON_PAD, body.top() + (body.height() - CHIP_ICON) // 2, self._pin(colors.accent))
        ink = QColor(colors.heading) if self.current else self.palette().color(QPalette.ColorRole.ButtonText)
        painter.setPen(ink)
        painter.setFont(self.font())
        flags = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        painter.drawText(QRect(self._text_x(), body.top(), self.text_room(), body.height()), flags, self.shown_label())
        if not self.last:
            zone = self._zone()
            if hovered and not self._dragging:
                self._paint_close(painter, zone, colors)
            elif self.here:
                painter.setPen(QColor(colors.accent))
                painter.drawText(zone, Qt.AlignmentFlag.AlignCenter, frame_view.POSITION_MARK)
        if self.hasFocus():
            pen = QPen(QColor(colors.border_hover))
            pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
        painter.end()

    def _pin(self, ink: str) -> QPixmap:
        """L'épingle pleine de la pastille, redessinée seulement quand la couleur ou la densité de l'écran change."""
        key = (ink, self.devicePixelRatioF())
        if key != self._mark_key or self._mark is None:
            self._mark_key, self._mark = key, pin_mark(CHIP_ICON, ink, key[1], filled=True)
        return self._mark

    def _paint_close(self, painter: QPainter, zone: QRect, colors: theme.Palette) -> None:
        """Le ✕ du survol : estompé, net sous la souris."""
        pen = QPen(QColor(colors.text if self._over_close else colors.muted))
        pen.setWidthF(1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        centre = QPointF(zone.center()) + QPointF(0.5, 0.5)
        half = 3.5
        painter.drawLine(QLineF(centre.x() - half, centre.y() - half, centre.x() + half, centre.y() + half))
        painter.drawLine(QLineF(centre.x() - half, centre.y() + half, centre.x() + half, centre.y() - half))

    # --- gestes -----------------------------------------------------------------------------------------------

    def leaveEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        self._over_close = False
        self.update()
        super().leaveEvent(event)

    def enterEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        self.update()
        super().enterEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - API Qt
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
            self._dragging = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - API Qt
        pos = event.position().toPoint()
        over = self._in_zone(pos)
        if over != self._over_close:
            self._over_close = over
            self.update()
        held = bool(event.buttons() & Qt.MouseButton.LeftButton)
        if held and self._press is not None:
            moved = (pos - self._press).manhattanLength() >= QApplication.startDragDistance()
            if not self._dragging and moved:
                self._dragging = True
                self.setDown(False)
            if self._dragging:
                self.update()
                self.dragging.emit(event.globalPosition().toPoint())
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - API Qt
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        press, self._press = self._press, None
        pos = event.position().toPoint()
        if self._dragging:
            # lâchée : la bande la pose à sa nouvelle place ; ni clic, ni ✕
            self._dragging = False
            self.setDown(False)
            super().mouseReleaseEvent(event)
            self.update()
            self.dropped.emit(event.globalPosition().toPoint())
            return
        if press is not None and self._in_zone(press) and self._in_zone(pos):
            self.setDown(False)
            super().mouseReleaseEvent(event)
            self.close_requested.emit()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802 - API Qt
        self.menu_requested.emit(event.globalPos())

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - API Qt
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Copy):
            if not event.isAutoRepeat():
                self.copy_requested.emit()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Menu or (
            event.key() == Qt.Key.Key_F10 and event.modifiers() == Qt.KeyboardModifier.ShiftModifier
        ):
            if not event.isAutoRepeat():
                self.menu_requested.emit(self.mapToGlobal(self.rect().center()))
            event.accept()
            return
        if event.key() == Qt.Key.Key_Delete and not self.last:
            if not event.isAutoRepeat():
                self.close_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt API
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Menu)
            or event.matches(QKeySequence.StandardKey.Copy)
            or (event.key() == Qt.Key.Key_F10 and event.modifiers() == Qt.KeyboardModifier.ShiftModifier)
            or (event.key() == Qt.Key.Key_Delete and not self.last)
        ):
            event.accept()
            return
        super().keyReleaseEvent(event)


class PinStrip(QWidget):
    """Le groupe des pastilles dans la barre des écrans, entre les écrans du jeu et les outils, un trait de chaque
    côté ; absent tant qu'il n'y a rien. Il se replie de lui-même dans la place que la rangée lui donne
    (`FLOW_SHRINK`) : les noms se raccourcissent d'abord (les plus longs d'abord, jamais sous `LABEL_MIN`), puis les
    dernières pastilles passent dans « +n ▾ », le menu des fiches qui ne tiennent pas, surligné quand la fiche
    affichée y est."""

    opened = Signal(object)  # Captured entry; an id64 must never use a Qt 32-bit integer.
    copy_requested = Signal(object)
    unpin_requested = Signal(object)
    moved = Signal(object, int)  # Captured entry, insertion slot before the move.
    dragged = Signal(object, QPoint)
    dropped = Signal(object, QPoint)
    menu_requested = Signal(object, QPoint)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pins")
        self.setProperty(FLOW_SHRINK, True)
        self.chips: list[PinChip] = []  # dans l'ordre de la barre : les épinglées, puis la dernière consultée
        self.hidden: list[PinChip] = []  # celles qui sont dans « +n ▾ »
        self._shown = 0
        self._current: int | None = None
        self._marker: int | None = None  # l'abscisse du repère où une pastille tirée se poserait
        self._full_note = ""
        self.more = QToolButton(self)
        self.more.setObjectName("nav")  # le style des boutons de la barre
        self.more.setAutoRaise(True)
        self.more.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_menu = QMenu(self.more)
        self.more_menu.setToolTipsVisible(True)
        self.more_menu.aboutToShow.connect(self._fill_more)
        self.more.setMenu(self.more_menu)
        self._more_style = ""
        self._style_more(False)
        self.more.hide()
        # un « +n ▾ » jamais montré, qui mesure la largeur du vrai pour un autre n sans toucher à son texte
        self._probe = QToolButton(self)
        self._probe.setObjectName("nav")
        self._probe.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._probe.setMenu(QMenu(self._probe))
        self._probe.setStyleSheet(MORE_STYLE)
        self._probe.hide()
        self.setVisible(False)

    # --- contenu ----------------------------------------------------------------------------------------------

    def set_chips(self, entries: Sequence[ChipEntry]) -> None:
        """Les pastilles, dans l'ordre de la barre ; une pastille déjà là est gardée (le clic qui la rouvre vient
        d'elle), une qui n'a plus lieu d'être s'efface."""
        known = {(chip.address, chip.last): chip for chip in self.chips}
        self._full_note = next((entry.full_note for entry in entries if entry.full_note), "")
        chips: list[PinChip] = []
        for entry in entries:
            chip = known.pop((entry.address, entry.last), None)
            if chip is None:
                chip = self._make_chip(entry)
            chip.set_entry(entry)
            chip.set_current(entry.address == self._current)
            chips.append(chip)
        for gone in known.values():
            gone.hide()
            gone.deleteLater()
        self.chips = chips
        self.setVisible(bool(chips))
        self.updateGeometry()
        self._relayout()

    def _make_chip(self, entry: ChipEntry) -> PinChip:
        chip = PinChip(entry.address, last=entry.last, parent=self)
        chip.clicked.connect(lambda _checked=False, c=chip: self.opened.emit(c.context()))
        chip.close_requested.connect(lambda c=chip: self.unpin_requested.emit(c.context()))
        chip.copy_requested.connect(lambda c=chip: self.copy_requested.emit(c.context()))
        chip.menu_requested.connect(lambda pos, c=chip: self.menu_requested.emit(c.context(), pos))
        chip.dragging.connect(lambda pos, c=chip: self._drag_to(c, pos))
        chip.dropped.connect(lambda pos, c=chip: self._drop(c, pos))
        return chip

    def chip(self, address: int, *, last: bool | None = None) -> PinChip | None:
        """La pastille d'un système (`last` : None, l'une ou l'autre sorte)."""
        return next(
            (c for c in self.chips if c.address == int(address) and (last is None or c.last == last)),
            None,
        )

    def set_current(self, address: int | None) -> None:
        """La fiche affichée : sa pastille surlignée, ou « +n ▾ » quand elle y est."""
        self._current = int(address) if address is not None else None
        for chip in self.chips:
            chip.set_current(chip.address == self._current)
        self._style_more(any(chip.current for chip in self.hidden))

    def visible_chips(self) -> list[PinChip]:
        return self.chips[: self._shown]

    # --- tailles et disposition ------------------------------------------------------------------------------

    def _height(self) -> int:
        return max([self.more.sizeHint().height(), *(chip.sizeHint().height() for chip in self.chips)])

    def _more_width(self, count: int) -> int:
        """La largeur de « +n ▾ » pour `count` fiches (mesurée sur le bouton témoin)."""
        self._probe.setText(tr(MORE_WORDS).format(count))
        return self._probe.sizeHint().width()

    @staticmethod
    def _need(widths: Sequence[int]) -> int:
        return sum(widths) + CHIP_GAP * max(0, len(widths) - 1)

    def sizeHint(self) -> QSize:  # noqa: N802 - API Qt
        """Toutes les pastilles, leurs noms entiers (au plus `LABEL_MAX`)."""
        if not self.chips:
            return QSize(0, 0)
        return QSize(2 * EDGE + self._need([chip.full_width() for chip in self.chips]), self._height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - API Qt
        """Au plus serré, toutes les pastilles dans « +n ▾ »."""
        if not self.chips:
            return QSize(0, 0)
        return QSize(2 * EDGE + self._more_width(len(self.chips)), self._height())

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        """Pose les pastilles dans la largeur reçue : toutes entières si elles tiennent ; sinon leurs noms raccourcis ;
        sinon autant que possible au plus serré, la place qui reste partagée entre elles, les autres dans « +n ▾ »."""
        chips = self.chips
        room = max(0, self.width() - 2 * EDGE)
        height = self.height()
        full = [chip.full_width() for chip in chips]
        least = [chip.least_width() for chip in chips]
        shown = len(chips)
        more = 0
        if self._need(full) <= room:
            widths = full
        elif self._need(least) <= room:
            widths = lower_ceiling(full, least, room - CHIP_GAP * max(0, shown - 1))
        else:
            shown = 0
            for count in range(len(chips) - 1, 0, -1):
                more = self._more_width(len(chips) - count)
                if self._need(least[:count]) + CHIP_GAP + more <= room:
                    shown = count
                    break
            more = self._more_width(len(chips) - shown)
            # les écarts : entre les pastilles montrées, et un avant « +n ▾ »
            widths = lower_ceiling(full[:shown], least[:shown], room - more - CHIP_GAP * shown) if shown else []
        x = EDGE
        for chip, width in zip(chips[:shown], widths, strict=True):
            chip.setGeometry(x, 0, width, height)
            chip.show()
            x += width + CHIP_GAP
        for chip in chips[shown:]:
            chip.hide()
        self._shown = shown
        self.hidden = chips[shown:]
        if self.hidden:
            self.more.setText(tr(MORE_WORDS).format(len(self.hidden)))
            self.more.setToolTip(tr(MORE_TIP).format(" · ".join(chip.name for chip in self.hidden)))
            self.more.setAccessibleDescription(
                "\n".join(part for part in (self.more.toolTip(), self._full_note) if part)
            )
            self.more.setGeometry(x, 0, more or self.more.sizeHint().width(), height)
            self.more.show()
        else:
            self.more.hide()
            self.more.setAccessibleDescription("")
        self._style_more(any(chip.current for chip in self.hidden))
        # Tab parcourt les pastilles dans l'ordre où elles sont dessinées (une pastille déplacée garde sa place)
        order = [*chips[:shown], *([self.more] if self.hidden else [])]
        for first, second in zip(order, order[1:], strict=False):
            QWidget.setTabOrder(first, second)
        self.update()

    def _style_more(self, current: bool) -> None:
        """« +n ▾ » sans l'indicateur de Qt (la flèche est dans le texte), souligné quand la fiche affichée y est."""
        style = MORE_STYLE
        if current:
            colors = theme.palette()
            style += f" QToolButton#nav {{ border-bottom: 2px solid {colors.accent}; color: {colors.heading}; }}"
        if style != self._more_style:
            self._more_style = style
            self.more.setStyleSheet(style)

    def _fill_more(self) -> None:
        """Le menu de « +n ▾ » : les fiches qui ne tiennent pas, leur nom entier, la fiche affichée cochée."""
        menu = self.more_menu
        menu.clear()
        for chip in self.hidden:
            text = f"{chip.label} · {tr(HERE_WORDS)}" if chip.here else chip.label
            action = QAction(text.replace("&", "&&"), menu)
            if chip.last:
                font = action.font()
                font.setItalic(True)
                action.setFont(font)
            else:
                action.setIcon(QIcon(pin_mark(CHIP_ICON, theme.color("accent"), self.devicePixelRatioF(), filled=True)))
            if chip.current:
                action.setCheckable(True)
                action.setChecked(True)
            action.setToolTip(chip.toolTip())
            context = chip.context()
            action.triggered.connect(lambda _checked=False, captured=context: self.opened.emit(captured))
            menu.addAction(action)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - API Qt
        """Les deux traits qui séparent le groupe des écrans et des outils ; le repère d'une pastille tirée."""
        if not self.chips:
            return
        painter = QPainter(self)
        painter.setPen(QPen(QColor(theme.color("border")), 1))
        top, bottom = 6, max(6, self.height() - 7)
        for x in (EDGE // 2, self.width() - EDGE // 2 - 1):
            painter.drawLine(x, top, x, bottom)
        if self._marker is not None:
            painter.fillRect(QRect(self._marker - 1, 3, 2, max(1, self.height() - 6)), QColor(theme.color("accent")))
        painter.end()

    # --- glisser pour réordonner ---------------------------------------------------------------------------------

    def drop_slot(self, x: int) -> tuple[int, int]:
        """Où se poserait une pastille épinglée lâchée à l'abscisse `x` : sa place parmi les épinglées (comptée dans la
        barre d'avant le déplacement) et l'abscisse du repère. Seules comptent les épinglées à l'écran (elles ouvrent
        la barre) ; au-delà de la dernière, la place qui la suit."""
        pinned = [chip for chip in self.visible_chips() if not chip.last]
        for index, chip in enumerate(pinned):
            if x < chip.geometry().center().x():
                return index, chip.geometry().left() - CHIP_GAP // 2
        if pinned:
            return len(pinned), pinned[-1].geometry().right() + 1 + CHIP_GAP // 2
        return 0, EDGE

    def _drag_to(self, chip: PinChip, global_pos: QPoint) -> None:
        """Une pastille tirée : le repère de la place où elle se poserait."""
        pos = self.mapFromGlobal(global_pos)
        self._marker = self.drop_slot(pos.x())[1] if not chip.last and self.rect().contains(pos) else None
        self.dragged.emit(chip.context(), global_pos)
        self.update()

    def _drop(self, chip: PinChip, global_pos: QPoint) -> None:
        """Une pastille lâchée : sa nouvelle place, que la fenêtre retient."""
        pos = self.mapFromGlobal(global_pos)
        self._marker = None
        self.update()
        if not chip.last and self.rect().contains(pos):
            self.moved.emit(chip.context(), self.drop_slot(pos.x())[0])
        self.dropped.emit(chip.context(), global_pos)


class PinnedSheets(QObject):
    """Les fiches épinglées de la fenêtre et sa dernière fiche consultée : le modèle (`pins.Pins`), sa mémoire (méta
    `ui:pinned_systems`, relue au lancement), les pastilles de la barre des écrans (`NavBar.pins`), le bouton
    « Épingler » des deux fiches et le menu d'une pastille. Créé une fois les écrans et la barre construits."""

    def __init__(self, main: MainWindow) -> None:
        super().__init__(main)
        self.main = main
        self.model = pins.Pins(pins.decode(main._ui_state(pins.PINNED_KEY)))
        self.position: int | None = None  # le système où tu es (le bandeau de contexte), pour le point « tu y es »
        self._presence: dict[tuple[int, bool], int] = {}
        self._presence_serial = 0
        self.strip: PinStrip = main.nav.pins
        self.strip.opened.connect(self._open_context)
        self.strip.copy_requested.connect(lambda context: self.main._copy_name(context.name))
        self.strip.unpin_requested.connect(self._unpin_context)
        self.strip.moved.connect(self._move_context)
        self.strip.menu_requested.connect(self.show_menu)
        main.tabs.currentChanged.connect(self._screen_changed)
        self.refresh()

    # --- ce que la barre montre ----------------------------------------------------------------------------------

    def shown(self) -> int | None:
        """Le système de la fiche consultée quand elle est à l'écran, None sinon (un écran de la barre)."""
        sheet = self.main.tabs.currentWidget()
        if sheet in self.main.sheets and getattr(sheet, "key", None) != "here" and sheet.followed is not None:
            return int(sheet.followed[0])
        return None

    def displayed_sheet(self, address: int) -> SystemSheet | None:
        """Find the consulted tab in either pane without opening its system again."""
        for sheet in pages(self.main.tabs):
            if sheet in self.main.sheets and sheet.key != "here" and sheet.followed and sheet.followed[0] == address:
                return sheet
        return None

    def _entry(self, pin: pins.Pin, *, last: bool) -> ChipEntry:
        facet = tr(present.FACET_LABELS.get(pin.facet, present.FACET_LABELS[pins.DEFAULT_FACET]))
        context = PinContext(pin.address, pin.name, last, self._presence[(pin.address, last)])
        full_note = ntr(*PIN_FULL_NOTE, pins.PIN_LIMIT).format(pins.PIN_LIMIT) if self.model.full else ""
        if last:
            label = tr(LAST_WORDS).format(pin.name)
            return ChipEntry(
                pin.address,
                pin.name,
                label,
                tr(LAST_CHIP_TIP).format(facet),
                last=True,
                context=context,
                full_note=full_note,
            )
        here = self.position is not None and pin.address == self.position
        return ChipEntry(
            pin.address,
            pin.name,
            pin.name,
            tr(PINNED_CHIP_TIP).format(facet),
            here=here,
            context=context,
            full_note=full_note,
        )

    def refresh(self) -> None:
        """Les pastilles, la fiche affichée surlignée, le bouton « Épingler » des deux fiches."""
        keys = {(pin.address, False) for pin in self.model.pinned}
        if self.model.last is not None:
            keys.add((self.model.last.address, True))
        self._presence = {key: serial for key, serial in self._presence.items() if key in keys}
        for key in keys - self._presence.keys():
            self._presence_serial += 1
            self._presence[key] = self._presence_serial
        entries = [self._entry(pin, last=False) for pin in self.model.pinned]
        if self.model.last is not None:
            entries.append(self._entry(self.model.last, last=True))
        self.strip.set_chips(entries)
        self.main.nav.show_sheet(self.shown())
        for sheet in self.main.sheets:
            self.sync_button(sheet)

    def _screen_changed(self, _index: int) -> None:
        self.main.nav.show_sheet(self.shown())

    def show_position(self, address: Any) -> None:
        """Ta position (le bandeau de contexte vient de la relire) : le point « tu y es » de sa pastille."""
        address = int(address) if address is not None else None
        if address != self.position:
            self.position = address
            self.refresh()

    def _save(self) -> None:
        self.main._persist(pins.PINNED_KEY, pins.encode(self.model.pinned))

    def _say(self, text: str, ms: int = 6000) -> None:
        self.main.statusBar().showMessage(text, ms)

    # --- les fiches ----------------------------------------------------------------------------------------------

    def sync_button(self, sheet: Any) -> None:
        """« Épingler » ou « Épinglée » sur une fiche, selon son système ; inactif sans système, ou pendant que la fiche
        en change (il épinglerait l'ancien)."""
        target = sheet.pin_target()
        busy = getattr(sheet, "_loading", None) is not None
        address, name = target if target is not None else (None, None)
        pinned = self.model.is_pinned(address)
        sheet.here_pin.show_state(
            pinned=pinned,
            name=name,
            here=getattr(sheet, "key", "here") == "here",
            full=self.model.full and not pinned,
            enabled=target is not None and not busy,
        )

    def sheet_shown(self, sheet: Any) -> None:
        """Une fiche affiche son système : son bouton suit, et un nom arrivé avec elle remplace l'adresse qui en tenait
        lieu."""
        target = sheet.pin_target()
        if target is not None and sheet.guide_address == target[0] and self.model.name_known(*target):
            self._save()
            self.refresh()
            return
        self.sync_button(sheet)

    def consulted(self, sheet: Any) -> None:
        """La fiche consultée passe à un système (`SystemSheet.consult`) : épinglé, sa facette suit ; sinon il devient
        la dernière fiche consultée, à la place de la précédente."""
        if sheet.followed is None:
            return
        address, name = sheet.followed
        if self.model.consulted(int(address), name, sheet.facet()):
            self._save()
        self.refresh()

    def facet_changed(self, sheet: Any) -> None:
        """Une facette choisie dans une fiche : sa pastille la retrouvera (Ici ne touche qu'aux fiches épinglées)."""
        target = sheet.pin_target()
        if target is None:
            return
        consulted = getattr(sheet, "key", "here") != "here"
        if self.model.set_facet(target[0], sheet.facet(), last=consulted):
            self._save()
            self.refresh()

    def toggle(self, sheet: Any) -> None:
        """« Épingler » d'une fiche : épingle son système, ou le désépingle ; sur Ici, sans quitter Ici."""
        target = sheet.pin_target()
        if target is None:
            self.sync_button(sheet)
            return
        address, name = target
        if self.model.is_pinned(address):
            self.unpin(address)
        else:
            self.pin(address, name, sheet.facet())

    def pin(self, address: Any, name: str | None, facet: str | None) -> bool:
        """Épingle la fiche d'un système, au bout de la barre ; au-delà de huit, la barre d'état dit pourquoi."""
        address = int(address)
        if not self.model.pin(address, name, facet):
            if self.model.full and not self.model.is_pinned(address):
                self._say(tr(PIN_FULL_WORDS).format(name or address, pins.PIN_LIMIT), 8000)
            self.refresh()
            return False
        self._save()
        self._say(tr(PINNED_STATUS).format(self.model.pinned[-1].name))
        self.refresh()
        return True

    def unpin(self, address: Any) -> None:
        """Désépingle ; la fiche affichée garde sa pastille, celle de la dernière fiche consultée."""
        removed = self.model.unpin(int(address), shown=self.shown())
        if removed is None:
            return
        self._save()
        self._say(tr(UNPINNED_STATUS).format(removed.name))
        self.refresh()

    def move(self, address: Any, index: int) -> None:
        """Une pastille lâchée à une autre place."""
        if self.model.move(int(address), index):
            self._save()
        self.refresh()

    def shift(self, address: Any, step: int) -> None:
        """Move a pinned sheet one place to the left or right."""
        if self.model.shift(int(address), step):
            self._save()
            self.refresh()

    def open(self, address: Any) -> None:
        """Le clic sur une pastille : la fiche consultée de ce système, dans sa dernière facette, par le seul chemin
        (`open_system`, qui empile l'endroit où tu es) ; sa fiche déjà à l'écran : rien ne s'empile."""
        entry = self.model.entry(int(address))
        if entry is None:
            return
        sheet = self.displayed_sheet(entry.address)
        if sheet is not None:
            self.main.tabs.setCurrentWidget(sheet)
            self.main.nav.show_sheet(entry.address)
            return
        # Pin.name historically also stores the address when no name was known.
        name = None if entry.name == str(entry.address) else entry.name
        self.main.open_system(entry.address, name, facet=entry.facet)

    def _resolve_context(self, context: PinContext) -> pins.Pin | None:
        """Resolve the same entry, keeping facet/order/position changes valid."""
        key = (context.address, context.last)
        if self._presence.get(key) != context.presence:
            return None
        if context.last:
            entry = self.model.last
            return entry if entry is not None and entry.address == context.address else None
        rank = self.model.index(context.address)
        return self.model.pinned[rank] if rank >= 0 else None

    def _open_context(self, context: PinContext) -> None:
        if self._resolve_context(context) is not None:
            self.open(context.address)

    def _unpin_context(self, context: PinContext) -> None:
        if context.last or self._resolve_context(context) is None:
            return
        rank = self.model.index(context.address)
        self.unpin(context.address)
        QTimer.singleShot(0, lambda: self._focus_entry(context, rank))

    def _move_context(self, context: PinContext, index: int) -> None:
        if not context.last and self._resolve_context(context) is not None:
            self.move(context.address, index)

    def _shift_context(self, context: PinContext, step: int) -> None:
        if not context.last and self._resolve_context(context) is not None:
            self.shift(context.address, step)

    def _pin_context(self, context: PinContext) -> None:
        entry = self._resolve_context(context)
        if not context.last or entry is None:
            return
        rank = len(self.model.pinned)
        self.pin(entry.address, entry.name, entry.facet)
        QTimer.singleShot(0, lambda: self._focus_entry(context, rank))

    def _focus_entry(self, context: PinContext, rank: int) -> None:
        """Return focus to a surviving entry, overflow, or existing navigation."""
        visible = self.strip.visible_chips()
        same = next((chip for chip in visible if chip.address == context.address), None)
        if same is not None:
            same.setFocus(Qt.FocusReason.OtherFocusReason)
        elif visible:
            visible[min(max(rank, 0), len(visible) - 1)].setFocus(Qt.FocusReason.OtherFocusReason)
        elif self.strip.more.isVisible():
            self.strip.more.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            buttons = self.main.nav.buttons
            current = getattr(self.main.tabs.currentWidget(), "key", "here")
            button = buttons.get(current) or next(iter(buttons.values()), None)
            if button is not None:
                button.setFocus(Qt.FocusReason.OtherFocusReason)

    # --- le menu d'une pastille ------------------------------------------------------------------------------------

    def is_target(self, address: int) -> bool:
        """Le système est-il une de tes cibles ★ ☆ (le dernier tableau de bord, ou la fiche qui le montre) ?"""
        if self.main.strategy_page.target_kind(address):
            return True
        return any(
            sheet.guide_address == address and getattr(sheet, "_here_target_kind", None) for sheet in self.main.sheets
        )

    def open_in_strategy(self, address: int) -> None:
        """« Ouvrir dans Stratégie » : la page Cibles de l'écran Stratégie, sur la ligne de ce système (un saut)."""
        page = self.main.strategy_page
        self.main.tabs.setCurrentWidget(page)
        page.restore(navigation.Location("strategy", "table:targets", address=int(address)))

    def menu_for(self, address: Any, parent: QWidget | None = None) -> QMenu | None:
        """Build the common system menu, then commands for the captured pin."""
        if isinstance(address, PinContext):
            context = address
        else:
            address = int(address)
            current = self.model.entry(address)
            if current is None:
                return None
            last = not self.model.is_pinned(address)
            context = PinContext(address, current.name, last, self._presence.get((address, last), 0))
        entry = self._resolve_context(context)
        if entry is None:
            return None
        address = context.address
        menu = system_menu.system_menu(
            self.main,
            address,
            context.name,
            facet=entry.facet,
            cards=self.main.strategy_page.cards_of(address),
            parent=parent or self.strip,
            open_sheet=lambda: self._open_context(context),
        )
        menu.addSeparator()
        if not context.last:
            toggle = QAction(tr(UNPIN_WORDS), menu)
            toggle.triggered.connect(lambda: self._unpin_context(context))
        else:
            text = ntr(*PIN_FULL_ACTION, pins.PIN_LIMIT).format(pins.PIN_LIMIT) if self.model.full else tr(PIN_WORDS)
            toggle = QAction(text, menu)
            toggle.triggered.connect(lambda: self._pin_context(context))
            if self.model.full:
                toggle.setEnabled(False)
                toggle.setToolTip(tr(PIN_FULL_WORDS).format(entry.name, pins.PIN_LIMIT))
        menu.addAction(toggle)
        if self.is_target(address):
            strategy = QAction(tr(OPEN_STRATEGY_WORDS), menu)
            strategy.setToolTip(tr(OPEN_STRATEGY_TIP))
            strategy.triggered.connect(
                lambda: self.open_in_strategy(address) if self._resolve_context(context) is not None else None
            )
            menu.addAction(strategy)
        if not context.last:
            menu.addSeparator()
            rank = self.model.index(address)
            up = QAction(tr(UP_WORDS), menu)
            up.setEnabled(rank > 0)
            up.triggered.connect(lambda: self._shift_context(context, -1))
            down = QAction(tr(DOWN_WORDS), menu)
            down.setEnabled(rank < len(self.model.pinned) - 1)
            down.triggered.connect(lambda: self._shift_context(context, 1))
            menu.addAction(up)
            menu.addAction(down)
        return menu

    def show_menu(self, address: Any, global_pos: QPoint) -> None:
        """Le clic droit sur une pastille : son menu, ouvert sans boucle d'évènements imbriquée (« Désépingler » efface
        la pastille qui l'a demandé : elle ne doit plus être en train de traiter son clic), oublié une fois fermé."""
        menu = self.menu_for(address)
        if menu is not None:
            menu.aboutToHide.connect(menu.deleteLater)
            chip = next((chip for chip in self.strip.chips if chip.context() == address), None)
            if chip is not None:
                context = chip.context()
                rank = self.strip.chips.index(chip)
                menu.aboutToHide.connect(lambda: QTimer.singleShot(0, lambda: self._focus_entry(context, rank)))
            menu.popup(global_pos)
