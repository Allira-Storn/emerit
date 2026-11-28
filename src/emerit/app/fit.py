# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Tenir à l'écran (décision 12) : tout tient à 1920 px à 100 %, rien ne se perd jusqu'à 1536 px, la largeur utile
d'un écran 1080p réglé à 125 %.

Trois pièces pour y arriver sans rien retirer : une rangée de contrôles qui passe à la ligne (`FlowLayout`), une
ligne de texte qui se coupe par « … » en gardant le texte entier en infobulle (`ElidedLabel`, et `ElidingDelegate`
pour les cellules des tableaux), et des largeurs de colonnes ajustées au contenu puis bornées (`fit_widths`). Le
reste place la fenêtre : taille minimale, taille initiale, géométrie ramenée sur un écran présent (`fit_rect`).
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import QEvent, QMargins, QObject, QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QFontMetrics, QGuiApplication, QTextCursor
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTextBrowser,
    QToolTip,
    QWidget,
    QWidgetItem,
)

from emerit import terms
from emerit.bgs import state_key, state_label

# Décision 12 : 1536 px logiques de fenêtre, cadre Windows compris (environ 16 px), laissent 1520 px de zone client.
# Jusque-là rien ne se perd. Ce n'est pas un minimum imposé : la fenêtre descend jusqu'à ce que son contenu demande
# (environ 950 px), pour s'ancrer sur une moitié d'un écran de 1920 ; les rangées s'y replient davantage et la table
# des Destinations y défile. Le mode compact reste une option.
NO_LOSS_WIDTH = 1520


class WrappingWidget(QWidget):
    """Reserve a wrapped layout's real height, including when it lives inside a scroll area."""

    def _fit_height(self) -> None:
        layout = self.layout()
        if layout is not None:
            wanted = max(0, layout.heightForWidth(self.width()))
            if self.minimumHeight() != wanted:
                self.setMinimumHeight(wanted)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._fit_height()

    def event(self, event: QEvent) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest:
            self._fit_height()
        return result


# Taille initiale sans géométrie mémorisée : cette part de la zone utile de l'écran, centrée, jamais sous le minimum
# ni au-delà de la taille pour laquelle l'écran est conçu (1920 × 1080, décision 12 ; un écran ultra-large n'y gagne
# que du vide)
INITIAL_SHARE = 0.9
INITIAL_MAX = QSize(1920, 1080)
# Une ligne coupée garde au moins ces caractères avant « … »
ELIDED_MIN_CHARS = 6
# Dans une rangée qui passe à la ligne, un texte coupable garde au moins cette part de sa largeur avant que la rangée
# ne passe à la ligne suivante
ELIDE_KEEP = 0.5
# Un dialogue ne prend jamais plus que cette part de l'écran qui l'accueille (1536 × 824 à 125 %)
DIALOG_SHARE = 0.9
# Format de `QWidget.saveGeometry` (QDataStream gros-boutien) : nombre magique, version majeure et mineure, puis les
# rectangles ; taille complète du flux selon la version majeure (Qt 6 écrit la 3 : 66 octets)
GEOMETRY_HEAD = ">IHH"
GEOMETRY_MAGIC = 0x1D9D0CB
GEOMETRY_SIZES = {1: 46, 2: 50, 3: 66}
GEOMETRY_MIN_SIDE = 100  # une géométrie normale plus petite ne vient pas d'Emerit (sa hauteur minimale passe 600 px)
PLACEHOLDER_SLACK = 4  # un texte d'aide juste à sa largeur se couperait à l'arrondi près
# La propriété d'un contrôle qui se replie de lui-même dans une `FlowLayout` (les pastilles de la barre des écrans,
# D221) : il reste sur sa ligne tant que son minimum y tient, et rend la place qui manque avant tout autre
FLOW_SHRINK = "flow_shrink"


def bounded_resize(widget: QWidget, width: int, height: int, share: float = DIALOG_SHARE) -> None:
    """La taille voulue d'un dialogue, bornée à une part de la zone utile de l'écran qui l'accueille."""
    anchor = widget.parentWidget() or widget
    screen = anchor.screen() or QGuiApplication.primaryScreen()
    if screen is None:
        widget.resize(width, height)
        return
    area = screen.availableGeometry()
    widget.resize(min(width, int(area.width() * share)), min(height, int(area.height() * share)))


def show_placeholder(edit: QLineEdit, floor: int = 0) -> None:
    """Un champ assez large pour montrer son texte d'aide en entier (au moins `floor` px) ; à rappeler quand le texte
    d'aide change. Le supplément autour du texte est pris sur la largeur naturelle du champ, faite pour 17 « x »."""
    metrics = edit.fontMetrics()
    overhead = edit.sizeHint().width() - metrics.horizontalAdvance("x") * 17
    needed = overhead + metrics.horizontalAdvance(edit.placeholderText()) + PLACEHOLDER_SLACK
    edit.setMinimumWidth(max(floor, needed))


def pair(*widgets: QWidget, spacing: int = 4) -> QWidget:
    """Des contrôles qui vont ensemble (un libellé et son champ) : ils passent à la ligne d'un bloc."""
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(spacing)
    for widget in widgets:
        row.addWidget(widget)
    return holder


class FlowLayout(QLayout):
    """Une rangée de contrôles qui passe à la ligne quand la largeur manque, au lieu d'imposer sa largeur.

    Chaque élément garde sa largeur naturelle, jamais plus large que la rangée (un `ElidedLabel` s'y coupe) ; la
    place qui reste sur une ligne va aux éléments ajoutés avec un `stretch`. La hauteur suit la largeur
    (`heightForWidth`) : une barre sur deux lignes pousse ce qui est dessous au lieu de le recouvrir. Avec `fill`, les
    éléments d'une ligne prennent tous la hauteur de la ligne (des cadres côte à côte, de même hauteur) ; sinon chacun
    garde la sienne, centré sur la ligne. Un contrôle qui porte la propriété `FLOW_SHRINK` descend jusqu'à sa largeur
    minimale avant que la rangée ne passe à la ligne (il se replie lui-même dans la place reçue)."""

    def __init__(
        self, parent: QWidget | None = None, *, spacing: int = -1, line_spacing: int = -1, fill: bool = False
    ) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._stretches: list[int] = []
        self._h_space = spacing
        self._v_space = line_spacing
        self._fill = fill
        self._cache: tuple[int, int] | None = None  # (largeur, hauteur) du dernier calcul de heightForWidth
        self.setContentsMargins(0, 0, 0, 0)

    # --- éléments -----------------------------------------------------------------------------------------

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802 - API Qt
        self._items.append(item)
        self._stretches.append(0)
        self.invalidate()

    def addWidget(self, widget: QWidget, stretch: int = 0) -> None:  # noqa: N802 - API Qt
        """Ajoute un contrôle ; `stretch` > 0 : il prend la place qui reste sur sa ligne."""
        self.addChildWidget(widget)
        self._items.append(QWidgetItem(widget))
        self._stretches.append(max(0, int(stretch)))
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 - API Qt
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 - API Qt
        if not 0 <= index < len(self._items):
            return None
        self._stretches.pop(index)
        item = self._items.pop(index)
        self.invalidate()
        return item

    def invalidate(self) -> None:
        self._cache = None
        super().invalidate()

    # --- tailles ------------------------------------------------------------------------------------------

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802 - API Qt
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - API Qt
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - API Qt
        if self._cache is not None and self._cache[0] == width:
            return self._cache[1]
        height = self._arrange(QRect(0, 0, width, 0), apply=False)
        self._cache = (width, height)
        return height

    def sizeHint(self) -> QSize:  # noqa: N802 - API Qt
        """Tout sur une ligne : la largeur que la rangée prendrait si elle avait la place."""
        shown = self._shown()
        margins = self.contentsMargins()
        width = sum(item.sizeHint().width() for item, _stretch in shown)
        width += self._horizontal_spacing() * max(0, len(shown) - 1)
        height = max((item.sizeHint().height() for item, _stretch in shown), default=0)
        return QSize(width + margins.left() + margins.right(), height + margins.top() + margins.bottom())

    def minimumSize(self) -> QSize:  # noqa: N802 - API Qt
        """Le plus large élément à lui seul : en dessous, même une ligne par élément ne suffit plus."""
        margins = self.contentsMargins()
        size = QSize(0, 0)
        for item, _stretch in self._shown():
            size = size.expandedTo(item.minimumSize())
        return QSize(size.width() + margins.left() + margins.right(), size.height() + margins.top() + margins.bottom())

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 - API Qt
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    # --- disposition --------------------------------------------------------------------------------------

    def _shown(self) -> list[tuple[QLayoutItem, int]]:
        pairs = zip(self._items, self._stretches, strict=True)
        return [(item, stretch) for item, stretch in pairs if not item.isEmpty()]

    def _spacing(self, pixel_metric: QStyle.PixelMetric, own: int) -> int:
        if own >= 0:
            return own
        parent = self.parent()
        if isinstance(parent, QWidget):
            return max(0, parent.style().pixelMetric(pixel_metric, None, parent))
        if isinstance(parent, QLayout):
            return max(0, parent.spacing())
        style = QApplication.style()
        return max(0, style.pixelMetric(pixel_metric)) if style is not None else 6

    def _horizontal_spacing(self) -> int:
        return self._spacing(QStyle.PixelMetric.PM_LayoutHorizontalSpacing, self._h_space)

    def _vertical_spacing(self) -> int:
        return self._spacing(QStyle.PixelMetric.PM_LayoutVerticalSpacing, self._v_space)

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        """Place les éléments ligne par ligne dans `rect` (ou les compte seulement) ; renvoie la hauteur prise.

        Une ligne se remplit tant que ses éléments tiennent, un `ElidedLabel` comptant pour la part de sa largeur
        qu'il garde au plus serré (`ELIDE_KEEP`) : à la largeur près, la rangée reste sur une ligne en coupant un peu
        un texte long plutôt que de renvoyer un bouton seul à la ligne suivante."""
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        room = max(0, area.width())
        gap = self._horizontal_spacing()
        lines: list[list[tuple[QLayoutItem, int, int, int]]] = []
        line: list[tuple[QLayoutItem, int, int, int]] = []
        used = 0
        for item, stretch in self._shown():
            least = item.minimumSize().width()
            hint = min(max(item.sizeHint().width(), least), max(room, least))
            low = hint
            widget = item.widget()
            if isinstance(widget, ElidedLabel):
                low = min(hint, max(least, int(hint * ELIDE_KEEP)))
            elif widget is not None and widget.property(FLOW_SHRINK):
                low = min(hint, least)
            if line and used + gap + low > room:
                lines.append(line)
                line, used = [], 0
            used += (gap if line else 0) + low
            line.append((item, hint, low, stretch))
        if line:
            lines.append(line)
        y = area.y()
        line_gap = self._vertical_spacing()
        for number, placed in enumerate(lines):
            widths = self._line_widths(placed, room, gap)
            heights = [
                item.heightForWidth(width) if item.hasHeightForWidth() else item.sizeHint().height()
                for (item, _h, _l, _s), width in zip(placed, widths, strict=True)
            ]
            line_height = max(heights, default=0)
            x = area.x()
            if apply:
                for (item, _h, _l, _s), width, height in zip(placed, widths, heights, strict=True):
                    height = min(max(height, item.minimumSize().height()), line_height)
                    if self._fill:
                        height = max(height, min(line_height, item.maximumSize().height()))
                    item.setGeometry(QRect(QPoint(x, y + (line_height - height) // 2), QSize(width, height)))
                    x += width + gap
            y += line_height + (line_gap if number < len(lines) - 1 else 0)
        return y - area.y() + margins.top() + margins.bottom()

    @staticmethod
    def _line_widths(line: list[tuple[QLayoutItem, int, int, int]], room: int, gap: int) -> list[int]:
        """Largeurs d'une ligne : chacun sa largeur naturelle ; s'il en manque, les textes coupables les plus longs
        rendent d'abord ce qu'il faut (au plus jusqu'à leur largeur serrée), un nom court restant entier à côté d'une
        longue phrase ; s'il en reste, elle va aux éléments étirables."""
        widths = [hint for _item, hint, _low, _stretch in line]
        spare = room - sum(widths) - gap * max(0, len(line) - 1)
        if spare < 0:
            return lower_ceiling(widths, [low for _item, _hint, low, _stretch in line], sum(widths) + spare)
        total = sum(stretch for _item, _hint, _low, stretch in line)
        if spare == 0 or not total:
            return widths
        for index, (item, hint, _low, stretch) in enumerate(line):
            if stretch:
                extra = spare * stretch // total
                widths[index] = min(hint + extra, max(hint, item.maximumSize().width()))
        return widths


class ScrollBody(QWidget):
    """Le contenu d'une `QScrollArea` redimensionnable dont la hauteur suit la largeur (cartes et textes qui passent à
    la ligne).

    La zone donne à son contenu la plus grande de deux hauteurs : celle que demande la largeur visible
    (`heightForWidth`) et sa hauteur minimale, calculée à la largeur minimale, où tout passe à la ligne ; il restait un
    grand vide sous la dernière carte. Ici la hauteur minimale est nulle, seule compte celle de la largeur visible ; la
    disposition du contenu est à poser en `QLayout.SizeConstraint.SetNoConstraint`, pour qu'elle n'impose pas la
    sienne."""

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - API Qt
        layout = self.layout()
        return QSize(layout.totalMinimumSize().width() if layout is not None else 0, 0)


class WrapLabel(QLabel):
    """Un texte qui passe à la ligne dans un formulaire (`QFormLayout`) : sa hauteur suit la largeur qu'il reçoit.
    Le formulaire lui donnait la hauteur de sa largeur naturelle, bien plus étroite, et laissait un grand vide
    au-dessus et au-dessous de la phrase (cartes Discord des Réglages, relevé à 1520 px le 01/10/2026)."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setWordWrap(True)
        self._width = 0  # la dernière largeur reçue ; 0 : pas encore disposé

    def sizeHint(self) -> QSize:  # noqa: N802 - API Qt
        hint = super().sizeHint()
        return QSize(hint.width(), self.heightForWidth(self._width)) if self._width > 0 else hint

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - API Qt
        hint = super().minimumSizeHint()
        return QSize(hint.width(), self.heightForWidth(self._width)) if self._width > 0 else hint

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        if event.size().width() != self._width:
            self._width = event.size().width()
            self.updateGeometry()  # la hauteur demandée suit : le formulaire se redispose une fois

    def setText(self, text: str) -> None:  # noqa: N802 - API Qt
        super().setText(text)
        self.updateGeometry()


def clamp_lines(text: str, metrics: QFontMetrics, width: int, lines: int) -> tuple[str, bool]:
    """Un texte sur `lines` lignes au plus, à cette largeur : il passe à la ligne entre deux mots (à une espace
    ordinaire : une espace insécable tient ses deux mots ensemble) et la dernière ligne se coupe par « … » quand il en
    faudrait plus. Rend le texte montré, ses lignes séparées par « \n », et s'il est coupé."""
    if width <= 0 or metrics.horizontalAdvance(text) <= width:
        return text, False
    rows: list[str] = []
    current = ""
    for word in text.split(" "):
        trial = f"{current} {word}" if current else word
        if not current or metrics.horizontalAdvance(trial) <= width:
            current = trial
        else:
            rows.append(current)
            current = word
    rows.append(current)
    cut = len(rows) > lines
    if cut:
        rows = [*rows[: max(1, lines) - 1], " ".join(rows[max(1, lines) - 1 :])]
    shown = []
    for row in rows:
        if metrics.horizontalAdvance(row) > width:
            row = metrics.elidedText(row, Qt.TextElideMode.ElideRight, width)
            cut = True
        shown.append(row)
    return "\n".join(shown), cut


class ElidedLabel(QLabel):
    """Une ligne de texte simple qui se coupe par « … » quand la place manque, texte entier en infobulle.

    `text()` rend toujours le texte entier ; l'infobulle posée par `setToolTip` suit le texte entier quand il est
    coupé. Sa largeur naturelle est celle du texte entier, sa largeur minimale quelques caractères : une rangée ne
    s'élargit plus pour un nom de système ou une phrase qui dépend des données. `lines` : au plus tant de lignes (2,
    la phrase du verdict d'Ici : décision 51) ; le texte passe à la ligne quand la place manque (`clamp_lines`), et la
    hauteur suit."""

    def __init__(
        self, text: str = "", parent: QWidget | None = None, *, lines: int = 1, reserve_lines: bool = False
    ) -> None:
        super().__init__(parent)
        self._full = ""
        self._help = ""
        self._elided = False
        self._lines = max(1, int(lines))
        self._reserve_lines = reserve_lines
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - API Qt
        self._full = str(text or "")
        self._refresh()
        self.updateGeometry()

    def text(self) -> str:
        return self._full

    def setToolTip(self, text: str) -> None:  # noqa: N802 - API Qt
        self._help = str(text or "")
        self._refresh_tip()

    def is_elided(self) -> bool:
        return self._elided

    def sizeHint(self) -> QSize:  # noqa: N802 - API Qt
        margins = self.contentsMargins()
        extra = margins.left() + margins.right() + 2 * self.margin()
        height = max(super().sizeHint().height(), self._reserved_height())
        return QSize(self.fontMetrics().horizontalAdvance(self._full) + extra + 1, height)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - API Qt
        margins = self.contentsMargins()
        extra = margins.left() + margins.right() + 2 * self.margin()
        metrics = self.fontMetrics()
        short = self._full if len(self._full) <= ELIDED_MIN_CHARS else self._full[:ELIDED_MIN_CHARS] + "…"
        return QSize(
            min(metrics.horizontalAdvance(short), metrics.horizontalAdvance(self._full)) + extra + 1,
            max(super().minimumSizeHint().height(), self._reserved_height()),
        )

    def _reserved_height(self) -> int:
        """Keep live instructions from moving the content below when their text changes."""
        if not self._reserve_lines:
            return 0
        metrics = self.fontMetrics()
        margins = self.contentsMargins()
        return (
            metrics.height()
            + (self._lines - 1) * metrics.lineSpacing()
            + margins.top()
            + margins.bottom()
            + 2 * self.margin()
        )

    def resizeEvent(self, event: QEvent) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self) -> None:
        width = self.contentsRect().width() - 2 * self.margin()
        if self._lines > 1:
            shown, self._elided = clamp_lines(self._full, self.fontMetrics(), width, self._lines)
        else:
            shown = self._full
            if width > 0 and self.fontMetrics().horizontalAdvance(self._full) > width:
                shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, width)
            self._elided = shown != self._full
        if super().text() != shown:
            rows = super().text().count("\n")
            super().setText(shown)
            if shown.count("\n") != rows:
                self.updateGeometry()  # une ligne de plus ou de moins : la hauteur demandée suit
        self._refresh_tip()

    def shown_text(self) -> str:
        """Ce que l'étiquette montre : ses lignes, coupées ou non."""
        return super().text()

    def _refresh_tip(self) -> None:
        if self._elided:
            tip = self._full if not self._help else f"{self._full}\n\n{self._help}"
        else:
            tip = self._help
        if super().toolTip() != tip:
            super().setToolTip(tip)


def elided_tip(text: str, tip: str | None) -> str:
    """L'infobulle d'une cellule coupée : son texte entier d'abord, puis l'infobulle qu'elle avait."""
    tip = tip or ""
    if not text or text in tip:
        return tip or text
    return f"{text}\n\n{tip}" if tip else text


class TextTips(QObject):
    """Les infobulles d'un document (`QTextBrowser`) : Qt range l'attribut `title` d'un fragment dans son format de
    caractères, sans jamais le montrer. Le survol lit le fragment sous la souris et montre son infobulle (les termes du
    jeu des fiches, décision 3) ; `install_text_tips` le pose sur la zone d'affichage du document."""

    def __init__(self, browser: QTextBrowser) -> None:
        super().__init__(browser)
        self.browser = browser

    def tip_at(self, pos: QPoint) -> str:
        """L'infobulle du fragment sous le point `pos` de la zone d'affichage ; « » hors d'un fragment qui en porte
        une. Seul un caractère que le point touche compte : le blanc au bout d'une ligne courte n'est pas le premier
        mot du paragraphe suivant (le curseur le plus proche, lui, y tomberait)."""
        layout = self.browser.document().documentLayout()
        scroll = QPoint(self.browser.horizontalScrollBar().value(), self.browser.verticalScrollBar().value())
        position = layout.hitTest(QPointF(pos + scroll), Qt.HitTestAccuracy.ExactHit)
        if position < 0:
            return ""
        # la position touchée est entre deux caractères : celui d'après (moitié gauche d'une lettre), sinon celui
        # d'avant (moitié droite) ; le format d'une position est celui du caractère qui la précède
        cursor = QTextCursor(self.browser.document())
        for start in (position, position - 1):
            if start < 0:
                continue
            cursor.setPosition(start)
            if not cursor.movePosition(QTextCursor.MoveOperation.NextCharacter, QTextCursor.MoveMode.KeepAnchor):
                continue
            tip = cursor.charFormat().toolTip()
            if tip:
                return tip
        return ""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - API Qt
        if event.type() == QEvent.Type.ToolTip:
            tip = self.tip_at(event.pos())  # type: ignore[attr-defined]
            if tip:
                QToolTip.showText(event.globalPos(), tip, self.browser.viewport())  # type: ignore[attr-defined]
                return True
            # hors d'un terme, l'infobulle du document lui-même, s'il en a une
        return super().eventFilter(watched, event)


def install_text_tips(browser: QTextBrowser) -> TextTips:
    """Pose `TextTips` sur un document ; rend le filtre (gardé par le document, son parent)."""
    tips = TextTips(browser)
    browser.viewport().installEventFilter(tips)
    browser.setProperty("text_tips", True)
    return tips


HAIRLINE_PX = 2  # un débordement horizontal de si peu n'est qu'un arrondi de bordure de table, pas du contenu caché


def hide_hairline_scroll(view: QAbstractScrollArea, tolerance: int = HAIRLINE_PX) -> None:
    """Pas de barre de défilement horizontale pour un débordement d'un ou deux pixels : Qt arrondit la bordure d'une
    table poussée à pleine largeur, et la barre recouvrait la dernière ligne visible (relevé à 1 520 px, 28/09/2026).
    Un vrai débordement (une ligne trop longue pour être coupée) remet la barre ; les bornes du défilement se
    recalculent quelle que soit sa politique."""
    bar = view.horizontalScrollBar()

    def follow(_low: int, high: int) -> None:
        wanted = Qt.ScrollBarPolicy.ScrollBarAlwaysOff if high <= tolerance else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        if view.horizontalScrollBarPolicy() != wanted:
            view.setHorizontalScrollBarPolicy(wanted)

    bar.rangeChanged.connect(follow)


def rich(text: str) -> str:
    """Un texte riche (HTML) prêt pour Qt : l'analyseur HTML de Qt change l'espace fine insécable des milliers
    (U+202F) en espace ordinaire, et « 6 853 » se coupait en « 6 » et « 853 » sur deux lignes dans une tuile étroite
    (relevé à 1536 px, 28/09/2026) ; l'espace insécable (U+00A0) survit et tient le nombre d'un bloc. « ≈ » reste
    collé au nombre qui le suit (« (≈ » seul en fin de ligne dans une tuile du Bilan à 944 px, 29/09/2026)."""
    return text.replace(" ", " ").replace("≈ ", "≈ ")


class ElidingDelegate(QStyledItemDelegate):
    """Cellules des tableaux : une cellule coupée par « … » montre son texte entier en tête de son infobulle."""

    def helpEvent(self, event, view, option, index) -> bool:  # noqa: N802 - API Qt
        if event is not None and event.type() == QEvent.Type.ToolTip and index.isValid():
            text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
            if text and "\n" not in text:
                shown = QStyleOptionViewItem(option)
                self.initStyleOption(shown, index)
                style = view.style() if view is not None else QApplication.style()
                area = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, shown, view)
                margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, view) + 1
                if shown.fontMetrics.horizontalAdvance(text) > area.width() - 2 * margin:
                    tip = elided_tip(text, index.data(Qt.ItemDataRole.ToolTipRole))
                    # bornée à la cellule, comme l'infobulle ordinaire : elle se ferme quand la souris la quitte
                    QToolTip.showText(event.globalPos(), tip, view.viewport(), view.visualRect(index))
                    return True
        return super().helpEvent(event, view, option, index)


def lower_ceiling(widths: Sequence[int], floors: Sequence[int], total: int) -> list[int]:
    """Des largeurs ramenées à `total` par un plafond commun, abaissé sur les plus larges d'abord.

    Chacune prend min(largeur, max(plancher, plafond)), avec le plus haut plafond qui fait tenir le tout : une largeur
    sous le plafond ne bouge pas, un texte court reste donc entier tant qu'un plus long peut rendre la place. Si même
    les planchers ne tiennent pas, chacune descend à son plancher (jamais au-delà de sa largeur)."""
    widths = [max(0, int(width)) for width in widths]
    lows = [min(width, max(0, int(floor))) for width, floor in zip(widths, floors, strict=True)]
    if sum(widths) <= total:
        return widths
    if sum(lows) >= total:
        return lows

    def size(level: int) -> int:
        return sum(min(width, max(low, level)) for width, low in zip(widths, lows, strict=True))

    bottom, top = 0, max(widths)
    while bottom < top:  # le plus haut plafond qui tient
        middle = (bottom + top + 1) // 2
        if size(middle) <= total:
            bottom = middle
        else:
            top = middle - 1
    result = [min(width, max(low, bottom)) for width, low in zip(widths, lows, strict=True)]
    # les quelques pixels qui restent (moins d'un par largeur au plafond) vont aux premières largeurs au plafond
    spare = total - sum(result)
    for index, (width, placed) in enumerate(zip(widths, result, strict=True)):
        if spare <= 0:
            break
        if placed == bottom < width:
            result[index] += 1
            spare -= 1
    return result


def fit_widths(
    natural: Sequence[int],
    available: int,
    *,
    preferred: Sequence[int] | None = None,
    minimum: Sequence[int] | None = None,
    filler: int | None = None,
) -> list[int]:
    """Largeurs de colonnes ajustées au contenu et bornées, pour tenir dans `available` sans rien perdre.

    `natural` : la largeur du contenu de chaque colonne (0 : colonne cachée, laissée à 0). Quand tout ne tient pas,
    `filler` (la colonne des notes) rend d'abord sa place jusqu'à sa largeur `preferred` ; puis les autres descendent
    vers leur `preferred` (une largeur qui montre encore en entier la plupart des cellules), puis vers leur `minimum`
    (l'en-tête), chaque fois par un plafond commun abaissé sur les plus larges d'abord (`lower_ceiling`) : une colonne
    courte ne se coupe pas tant qu'une plus large peut rendre la place. Si même les minimums ne tiennent pas, le
    tableau défile, du moins possible. Une largeur disponible plus grande ne rend jamais une colonne plus étroite. Une
    colonne dont les trois largeurs sont égales ne se coupe jamais ; une cellule coupée garde son texte entier en
    infobulle (`ElidingDelegate`). Quand tout tient, `filler` prend la place qui reste."""
    widths = [max(0, int(n)) for n in natural]
    count = len(widths)
    preferred = list(preferred) if preferred is not None else list(widths)
    minimum = list(minimum) if minimum is not None else list(preferred)
    fill = filler if filler is not None and 0 <= filler < count and widths[filler] > 0 else None
    if fill is not None and sum(widths) > available:
        floor = min(widths[fill], max(0, preferred[fill]))
        widths[fill] = max(floor, widths[fill] - (sum(widths) - available))
    for floors in (preferred, minimum):
        if sum(widths) <= available:
            break
        widths = lower_ceiling(widths, floors, available)
    if fill is not None and sum(widths) < available:
        widths[fill] += available - sum(widths)
    return widths


def fit_rect(rect: QRect, areas: Sequence[QRect], minimum: QSize | None = None, frame: QMargins | None = None) -> QRect:
    """La fenêtre ramenée entière sur un écran présent, cadre compris.

    `rect` est la zone client (`QWidget.geometry()`), `frame` le cadre que le système met autour (la barre de titre
    surtout) : c'est la fenêtre entière, cadre compris, qui doit tenir, sinon la barre de titre passe au-dessus de
    l'écran et la fenêtre ne se saisit plus. L'écran retenu est celui qui montre la plus grande part de `rect`, sinon le
    premier de `areas` (l'écran principal) : une géométrie venue d'un second écran débranché revient sur celui qui
    reste. La taille est bornée à la zone utile de l'écran (jamais sous `minimum` tant que l'écran le permet), puis la
    fenêtre glisse pour y tenir entière."""
    if not areas:
        return QRect(rect)
    area = client_area(screen_for(rect, areas), frame)
    width, height = rect.width(), rect.height()
    if minimum is not None:
        width, height = max(width, minimum.width()), max(height, minimum.height())
    width, height = min(width, area.width()), min(height, area.height())
    x = min(max(rect.x(), area.left()), area.left() + area.width() - width)
    y = min(max(rect.y(), area.top()), area.top() + area.height() - height)
    return QRect(x, y, width, height)


def initial_rect(
    area: QRect, minimum: QSize | None = None, share: float = INITIAL_SHARE, frame: QMargins | None = None
) -> QRect:
    """Sans géométrie connue : une part de la zone utile de l'écran (au plus `INITIAL_MAX`), centrée, bornée à cette
    zone, cadre compris (`frame`, voir `fit_rect`). Le rectangle rendu est la zone client."""
    area = client_area(area, frame)
    width = min(int(area.width() * share), INITIAL_MAX.width())
    height = min(int(area.height() * share), INITIAL_MAX.height())
    if minimum is not None:
        width, height = max(width, minimum.width()), max(height, minimum.height())
    width, height = min(width, area.width()), min(height, area.height())
    return QRect(area.left() + (area.width() - width) // 2, area.top() + (area.height() - height) // 2, width, height)


def screen_for(rect: QRect, areas: Sequence[QRect]) -> QRect:
    """La zone de l'écran qui montre la plus grande part de `rect`, sinon la première (l'écran principal)."""
    best = max(areas, key=lambda area: _overlap(rect, area))
    return best if _overlap(rect, best) > 0 else areas[0]


def client_area(area: QRect, frame: QMargins | None) -> QRect:
    """Ce que laisse une zone d'écran à la zone client d'une fenêtre, une fois son cadre posé autour."""
    return QRect(area) if frame is None else area.marginsRemoved(frame)


def geometry_blob_ok(data: bytes) -> bool:
    """Une géométrie mémorisée (`QWidget.saveGeometry`) entière et vraisemblable.

    `restoreGeometry` accepte un flux tronqué dès que son en-tête est bon et pose alors une fenêtre de 1 px de haut :
    ici, le flux doit contenir tout ce que sa version annonce, et sa géométrie normale une vraie taille."""
    head = struct.calcsize(GEOMETRY_HEAD)
    if len(data) < head:
        return False
    magic, major, _minor = struct.unpack_from(GEOMETRY_HEAD, data)
    if magic != GEOMETRY_MAGIC or not 1 <= major <= 3:
        return False
    if len(data) < GEOMETRY_SIZES[major]:
        return False
    # après l'en-tête : le rectangle du cadre, puis la géométrie normale, chacun en (gauche, haut, droite, bas)
    left, top, right, bottom = struct.unpack_from(">4i", data, head + 16)
    return right - left + 1 >= GEOMETRY_MIN_SIDE and bottom - top + 1 >= GEOMETRY_MIN_SIDE


def _overlap(first: QRect, second: QRect) -> int:
    shared = first.intersected(second)
    return shared.width() * shared.height() if shared.isValid() else 0


# --- listes déroulantes -----------------------------------------------------------------------------------------


def term_tips(combo: QComboBox, family: str, *, short: bool = False) -> None:
    """Les entrées d'une liste dont la donnée est une clé du jeu (état, niveau de pénalité, niveau de RES) : leur
    libellé dans les termes affichés (`short` : leur forme courte, le nom entier en infobulle), et le terme de l'autre
    client en infobulle (décision 3). Les données restent les clés."""
    for index in range(combo.count()):
        key = combo.itemData(index)
        if not isinstance(key, str) or not key or terms.entry(family, key) is None:
            continue
        if short:
            combo.setItemText(index, terms.term(family, key, short=True))
            combo.setItemData(index, terms.tip(family, key, short=True) or None, Qt.ItemDataRole.ToolTipRole)
            continue
        if family == "bgs_state" and state_key(key) == "None":
            # « aucun état » : une phrase d'Emerit (`bgs.NO_STATE_WORDS`), pas le terme du client
            combo.setItemText(index, state_label(key, None))
            combo.setItemData(index, None, Qt.ItemDataRole.ToolTipRole)
            continue
        if family == "bgs_state":
            combo.setItemText(index, state_label(key, None))
        else:
            combo.setItemText(index, terms.term(family, key))
        combo.setItemData(index, terms.tip(family, key) or None, Qt.ItemDataRole.ToolTipRole)


def fit_contents(combo: QComboBox, minimum_chars: int = 0) -> QComboBox:
    """Largeur suivant les libellés, même remplis après l'ouverture de la fenêtre.

    Qt fige par défaut la largeur d'une liste déroulante au premier affichage : celles que l'application
    remplit plus tard (anneaux du système évalué, valeurs présentes dans la table des candidats) restaient à
    la largeur qu'elles avaient vides et tronquaient leur texte, y compris dans le menu ouvert.
    """
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    if minimum_chars:
        combo.setMinimumContentsLength(minimum_chars)  # plancher : le layout ne peut plus le comprimer
    return combo
