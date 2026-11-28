# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Écran Ici, zone E et états vides : « À faire ici », en trois groupes comptés, et ce que l'écran dit quand il n'a
aucun système à montrer.

Le contenu vient de `present.here_todo` et de `present.here_empty`, calculés sans Qt ; ce module ne fait que les
afficher. Chaque ligne tient sur deux lignes de texte qui passent à la ligne : son glyphe et son libellé, avec qui agit
à droite (toi, Emerit, fait), puis son détail en petit (les mesures en direct, la consigne). Rien ne se coupe : la
colonne est étroite (environ 340 px), le texte descend."""

from __future__ import annotations

import html
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QTextDocument
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QLayout,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit.app import present, theme
from emerit.app.empty_qt import EmptyState
from emerit.app.fit import ScrollBody, rich
from emerit.i18n import tr

FOLD_CLOSED, FOLD_OPEN = "▸ {0}", "▾ {0}"  # le bloc des manques, replié ou déplié (comme la ligne « Relevés »)
GLYPH_WIDTH = 16  # la colonne des glyphes : ✓ ☐ … ✗ ·
UNBOUNDED = 16777215  # QWIDGETSIZE_MAX : pas de largeur maximale


def _task_count_text(value: Any) -> Any:
    """Group native counts and leave other values in their original format slot."""
    return present.integer_text(value) if type(value) is int else value


def _wrapping_policy() -> QSizePolicy:
    """La hauteur d'un texte qui passe à la ligne suit sa largeur (`heightForWidth`) : sans cela, la disposition lui
    donnait la hauteur de sa largeur naturelle, plus étroite, et laissait un vide sous chaque ligne."""
    policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
    policy.setHeightForWidth(True)
    return policy


def _label(text: str, *, role: str = "body", bold: bool = False, muted: bool = False, wrap: bool = True) -> QLabel:
    """Un texte simple (jamais du HTML : une phrase des données peut contenir « < »), qui passe à la ligne."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    theme.set_font(label, role, bold=bold)
    if muted:
        label.setStyleSheet(theme.muted_style())
    label.setSizePolicy(_wrapping_policy())
    return label


def _clear(layout: QLayout) -> None:
    """Retire et détruit tout ce que contient une disposition."""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget() if item is not None else None
        if widget is not None:
            # Keep retired widgets owned and hidden until deferred deletion; detaching
            # them can let a queued show event turn old content into a separate window.
            widget.hide()
            widget.deleteLater()


class ChipCombo(QComboBox):
    """Une liste en forme de puce (la période de « Ton bilan ici ») : bord arrondi, et sa flèche « ▾ » dessinée dans la
    puce. La feuille de style d'une liste fait perdre à Qt sa flèche native, ou la dessine dans un carré encadré qui
    coupe le bord arrondi (relecture de l'écran Ici, 28/09/2026)."""

    ARROW = "▾"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.restyle()

    def restyle(self) -> None:
        self.setStyleSheet(
            f"QComboBox {{ border: 1px solid {theme.color('border')}; border-radius: 9px;"
            " padding: 0px 18px 0px 8px; background: transparent; }"
            " QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 16px;"
            " border: none; background: transparent; }"
            " QComboBox::down-arrow { image: none; width: 0px; height: 0px; }"
        )

    def paintEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(QColor(theme.color("muted")))
        area = self.rect().adjusted(0, 0, -7, 0)
        painter.drawText(area, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), self.ARROW)
        painter.end()


class WidthWatcher(QWidget):
    """Un conteneur qui prévient quand sa largeur change : les documents de l'écran Ici se disposent d'après la place
    qu'ils reçoivent vraiment (côte à côte, ou un seul à la fois), pas d'après la seule fenêtre."""

    def __init__(self, changed: Callable[[], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._changed = changed

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._changed()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().showEvent(event)
        self._changed()


class BusyBar(QWidget):
    """Une barre d'attente fine : un segment à la couleur d'accent glisse d'un bord à l'autre tant qu'elle est à
    l'écran (la barre du style, pleine et figée selon la plateforme, se lisait comme un trait de séparation). Sa place
    reste prise cachée : rien ne bouge quand elle paraît ou s'en va."""

    SEGMENT = 0.22  # la part de la largeur que couvre le segment
    PERIOD = 1.4  # secondes pour traverser la barre
    FRAME_MS = 30

    def __init__(self, height: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(height)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        policy.setRetainSizeWhenHidden(True)
        self.setSizePolicy(policy)
        self._started = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(self.FRAME_MS)
        self._timer.timeout.connect(self.update)

    def phase(self) -> float:
        """Où en est le segment, de 0 (entrant à gauche) à 1 (sorti à droite)."""
        return ((time.monotonic() - self._started) % self.PERIOD) / self.PERIOD

    def showEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().showEvent(event)
        self._started = time.monotonic()
        self._timer.start()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().hideEvent(event)
        self._timer.stop()  # cachée, ou sa fiche derrière un autre écran : plus rien ne se redessine

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - API Qt
        painter = QPainter(self)
        width = self.width()
        segment = max(int(width * self.SEGMENT), 24)
        left = int(-segment + (width + segment) * self.phase())
        painter.fillRect(left, 0, segment, self.height(), QColor(theme.color("accent")))
        painter.end()


class TaskList(QScrollArea):
    """Zone E de l'écran Ici, « À faire ici » : « À faire par toi, sur place », « En attente de données (automatique) »,
    « Fait », chacun compté ; en pied, le bloc repliable « Ce qui manque pour chiffrer ce système (n) », chaque phrase
    avec le geste qui la comble. La liste n'est réécrite que si son contenu change (l'écran se rafraîchit toutes les
    cinq secondes) ; le bloc des manques garde ton choix, déplié ou replié."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = ScrollBody()
        # le fond des documents voisins (celui d'un texte), pas celui de la fenêtre : E se lit comme eux
        body.setAutoFillBackground(True)
        body.setBackgroundRole(QPalette.ColorRole.Base)
        self.viewport().setBackgroundRole(QPalette.ColorRole.Base)
        column = QVBoxLayout(body)
        column.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        column.setContentsMargins(10, 8, 10, 8)
        column.setSpacing(4)
        self.title = _label(tr("À faire ici"), role="subtitle", wrap=False)
        self.title.setToolTip(
            tr(
                "Ce qu'il reste à faire dans ce système, d'après tes journaux et l'évaluation : ce que tu fais sur"
                " place, ce qu'Emerit obtient seul, ce qui est fait. La colonne de droite dit qui agit."
            )
        )
        column.addWidget(self.title)
        self.groups_box = QWidget()
        self.groups = QVBoxLayout(self.groups_box)
        self.groups.setContentsMargins(0, 0, 0, 0)
        self.groups.setSpacing(3)
        column.addWidget(self.groups_box)
        self.gaps_toggle = QToolButton()
        self.gaps_toggle.setCheckable(True)
        self.gaps_toggle.setAutoRaise(True)
        self.gaps_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.gaps_toggle.setStyleSheet(
            "QToolButton { border: none; background: transparent; padding: 2px 0px; font-weight: 600; }"
        )
        self.gaps_toggle.setToolTip(
            tr(
                "Ce qu'aucune donnée ne dit encore de ce système, et qui manque pour chiffrer ce qu'il rapporte :"
                " chaque phrase avec le geste qui la comble."
            )
        )
        self.gaps_toggle.toggled.connect(self._show_gaps)
        column.addWidget(self.gaps_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        self.gaps_body = QWidget()
        self.gaps = QVBoxLayout(self.gaps_body)
        self.gaps.setContentsMargins(14, 0, 0, 0)
        self.gaps.setSpacing(3)
        self.gaps_body.setVisible(False)
        column.addWidget(self.gaps_body)
        column.addStretch(1)
        self.setWidget(body)
        self.view: dict[str, Any] | None = None  # ce que la liste montre (`present.here_todo`)
        self.rows: list[dict[str, Any]] = []  # les lignes affichées : libellé, qui agit, détail, et leur texte
        # un lien dans une ligne (« ➤ emplacement 3, le plus proche à exploiter », D220) : qui le suit
        self.on_link: Callable[[dict[str, Any]], None] | None = None
        self.group_titles: list[QLabel] = []
        self.gap_rows: list[tuple[QLabel, QLabel]] = []
        self._gap_count = 0
        self.on_content: Callable[[], None] | None = None  # prévenu quand la hauteur du contenu change
        self._task_links: dict[QLabel, dict[str, dict[str, Any]]] = {}
        self._anchor_indices: dict[QLabel, int] = {}

    def show_todo(self, view: dict[str, Any] | None) -> None:
        """Affiche les groupes et les manques de `present.here_todo` ; rien n'est réécrit quand rien n'a changé."""
        if view == self.view:
            return
        self.view = view
        self._task_links.clear()
        self._anchor_indices.clear()
        _clear(self.groups)
        _clear(self.gaps)
        self.rows, self.group_titles, self.gap_rows = [], [], []
        view = view or {"groups": [], "empty": "", "gaps": []}
        for group in view.get("groups") or []:
            if not group["tasks"] and group["key"] != "todo":
                continue  # un groupe vide ne se montre pas, sauf le tien, qui dit pourquoi il l'est
            title = _label(f"{group['title']} ({_task_count_text(group['count'])})", role="caption", bold=True)
            # un titre de groupe se lit avant ses lignes : capitales, graisse 600, couleur des titres (échelle 5.2),
            # et de l'air au-dessus de chaque groupe après le premier
            heading = title.font()
            heading.setCapitalization(QFont.Capitalization.AllUppercase)
            heading.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 104)
            title.setFont(heading)
            title.setStyleSheet(
                f"color: {theme.color('heading')};"
                + (" margin-top: 8px;" if self.group_titles else " margin-top: 2px;")
            )
            self.groups.addWidget(title)
            self.group_titles.append(title)
            if not group["tasks"]:
                empty = _label(str(view.get("empty") or ""), muted=True)
                self.groups.addWidget(empty)
            for task in group["tasks"]:
                self.groups.addWidget(self._task_row(task))
        gaps = view.get("gaps") or []
        self._gap_count = len(gaps)
        for gap in gaps:
            phrase = _label(str(gap["phrase"]))
            said = str(gap.get("gesture") or "")
            # un système écarté garde la phrase, sans geste : rien à combler ici pour tes mérites
            gesture = _label("→ " + said if said else "", role="caption", muted=True)
            for widget in (phrase, gesture):
                widget.setToolTip(str(gap.get("tip") or ""))
            self.gaps.addWidget(phrase)
            self.gaps.addWidget(gesture)
            # rangé d'abord, montré ensuite : un libellé sans parent qu'on rend visible devient une fenêtre à part
            # (sur la plateforme windows, une fenêtre native qui prend l'activation, le temps d'un éclair)
            gesture.setVisible(bool(said))
            self.gap_rows.append((phrase, gesture))
        self.gaps_toggle.setVisible(bool(gaps))
        self._show_gaps(self.gaps_toggle.isChecked())

    def show_waiting(self, text: str) -> None:
        """La fiche change de système : une ligne d'attente à la place de la liste de l'ancien ; la sienne la remplace
        à son arrivée (`show_todo`)."""
        waiting = {"waiting": text}
        if self.view == waiting:
            return
        self.view = waiting
        self._task_links.clear()
        self._anchor_indices.clear()
        _clear(self.groups)
        _clear(self.gaps)
        self.rows, self.group_titles, self.gap_rows = [], [], []
        self._gap_count = 0
        self.groups.addWidget(_label(text, muted=True))
        self.gaps_toggle.setVisible(False)
        self._show_gaps(self.gaps_toggle.isChecked())

    def _task_row(self, task: dict[str, Any]) -> QLabel:
        """Une ligne, en un seul texte riche qui passe à la ligne : le glyphe coloré, le libellé en gras et qui agit à
        droite ; le détail dessous, en petit. Son infobulle dit l'état, qui agit et ce que la ligne couvre."""
        muted, ink = theme.color("muted"), theme.color(str(task.get("tone") or "text"))
        e = html.escape
        detail = str(task.get("detail") or "")
        rows = (
            f'<tr><td width="{GLYPH_WIDTH}" valign="top" style="color:{ink}"><b>{e(str(task["glyph"]))}</b></td>'
            f'<td valign="top"><b>{e(str(task["label"]))}</b></td>'
            f'<td align="right" valign="top" style="color:{muted}; font-size:small">{e(str(task["who"]))}</td>'
            "</tr>"
        )
        if detail:
            rows += f'<tr><td></td><td colspan="2" style="color:{muted}; font-size:small">{e(detail)}</td></tr>'
        choices = [dict(link) for link in task.get("links") or []]
        notice = str(task.get("notice") or "")
        if notice:
            rows += f'<tr><td></td><td colspan="2" style="color:{muted}; font-size:small">{e(notice)}</td></tr>'
        if task.get("link"):
            choices.append(dict(task["link"]))
        links: dict[str, dict[str, Any]] = {}
        for index, link in enumerate(choices):
            enabled = link.get("action") != "open_ground" or link.get("system_address") is not None
            accent = theme.color("accent")
            href = "guide" if not link.get("action") else f"task:{index}"
            text = e(str(link["text"]))
            if enabled:
                links[href] = link
                text = f'<a href="{href}" style="color:{accent}; text-decoration:none">{text}</a>'
            else:
                text = f'<span style="color:{muted}">{text}</span>'
            if link.get("context"):
                text += f'<br><span style="color:{muted}; font-size:small">{e(str(link["context"]))}</span>'
            rows += f'<tr><td></td><td colspan="2">{text}</td></tr>'
        row = QLabel(rich(f'<table width="100%" cellspacing="0" cellpadding="0">{rows}</table>'))
        row.setTextFormat(Qt.TextFormat.RichText)
        row.setWordWrap(True)
        theme.set_font(row, "body")
        row.setSizePolicy(_wrapping_policy())
        row.setToolTip(str(task.get("tip") or ""))
        if links:
            row.setTextInteractionFlags(
                Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
            )
            self._task_links[row] = links
            row.installEventFilter(self)
            row.linkActivated.connect(lambda href, chosen=links: self.follow(chosen[href]) if href in chosen else None)
            tips = [str(link.get("tip") or "") for link in links.values()]
            row.setToolTip("\n".join(part for part in (row.toolTip(), *tips) if part))
        self.rows.append(
            {
                "label": str(task["label"]),
                "who": str(task["who"]),
                "detail": detail,
                "notice": notice,
                "link": task.get("link"),
                "links": choices,
                "widget": row,
            }
        )
        return row

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        """Reveal the actual native link line when keyboard focus enters or moves within a task."""
        if watched in getattr(self, "_task_links", {}):
            count = len(self._task_links[watched])
            if event.type() == QEvent.Type.FocusIn:
                if event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason):
                    backwards = event.reason() == Qt.FocusReason.BacktabFocusReason
                    self._anchor_indices[watched] = count if backwards else -1
                    QTimer.singleShot(0, self, lambda row=watched: self._reveal_task_link(row))
            elif event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                backwards = event.key() == Qt.Key.Key_Backtab or bool(
                    event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                )
                index = self._anchor_indices.get(watched, count if backwards else -1)
                self._anchor_indices[watched] = index + (-1 if backwards else 1)
                QTimer.singleShot(0, self, lambda row=watched: self._reveal_task_link(row))
        return super().eventFilter(watched, event)

    def _reveal_task_link(self, row: QLabel) -> None:
        """Locate the anchor in the rendered HTML table rather than centring a potentially taller row."""
        if row not in self._task_links or not row.hasFocus():
            return
        hrefs = list(self._task_links[row])
        index = min(max(0, self._anchor_indices.get(row, 0)), len(hrefs) - 1)
        document = QTextDocument()
        document.setDefaultFont(row.font())
        document.setDocumentMargin(row.margin())
        document.setHtml(row.text())
        document.setTextWidth(row.contentsRect().width())
        document.documentLayout().documentSize()
        block = document.begin()
        while block.isValid():
            fragments = block.begin()
            while not fragments.atEnd():
                fragment = fragments.fragment()
                if fragment.isValid() and fragment.charFormat().anchorHref() == hrefs[index]:
                    line = block.layout().lineForTextPosition(fragment.position() - block.position())
                    if line.isValid():
                        bounds = document.documentLayout().blockBoundingRect(block)
                        top = bounds.top() + line.y()
                        height = line.height()
                        # The adjacent destination belongs to this action's block. Show it with the
                        # anchor when both fit; a longer destination never pushes the anchor away.
                        context_height = bounds.bottom() - top
                        if context_height + 4 <= self.viewport().height():
                            height = max(height, context_height)
                        top += row.mapTo(self.widget(), QPoint()).y()
                        self.ensureVisible(0, int(top + height / 2), 0, int(height / 2 + 2))
                    return
                fragments += 1
            block = block.next()

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        for row in getattr(self, "_task_links", {}):
            if row.hasFocus():
                QTimer.singleShot(0, self, lambda chosen=row: self._reveal_task_link(chosen))
                break

    def follow(self, link: dict[str, Any]) -> None:
        """Dispatch a captured task action to the owning sheet without interpreting its words."""
        if self.on_link is not None:
            self.on_link(link)

    def _show_gaps(self, checked: bool) -> None:
        text = tr("Ce qui manque pour chiffrer ce système ({0})").format(_task_count_text(self._gap_count))
        self.gaps_toggle.setText((FOLD_OPEN if checked else FOLD_CLOSED).format(text))
        self.gaps_body.setVisible(checked and self._gap_count > 0)
        self._content_changed()

    def set_bounded(self, width: int | None) -> None:
        """Au-dessus des documents (fenêtre étroite), les lignes restent bornées à `width` : « qui agit » reste près
        de son libellé au lieu de partir à l'autre bout de l'écran ; None : la largeur de la colonne."""
        self.widget().setMaximumWidth(width or UNBOUNDED)

    def content_height(self, width: int) -> int:
        """La hauteur que demande le contenu à cette largeur (bornée comme les lignes), cadre compris : la fenêtre
        étroite donne à E cette hauteur-là, au plus sa part."""
        body = self.widget()
        inner = min(max(1, width - 2 * self.frameWidth()), body.maximumWidth())
        layout = body.layout()
        height = layout.totalHeightForWidth(inner) if layout.hasHeightForWidth() else layout.totalSizeHint().height()
        return height + 2 * self.frameWidth()

    def _content_changed(self) -> None:
        """Le contenu a changé de hauteur : la fenêtre (`on_content`) peut réajuster E en fenêtre étroite."""
        if self.on_content is not None:
            self.on_content()


class EmptyHere(EmptyState):
    """Offer navigation before the first position, with orientation on the first visit."""

    def __init__(self, search: Callable[[], None], destinations: Callable[[], None]) -> None:
        body = QWidget()
        super().__init__("hereEmpty", body)
        self.lines_box = body
        self.lines = QVBoxLayout(self.lines_box)
        self.lines.setContentsMargins(0, 2, 0, 2)
        self.lines.setSpacing(2)
        self.search_button = self.add_action(
            tr("Chercher un système"),
            tr("La recherche du bandeau, en haut de la fenêtre : un système connu d'Emerit"),
            search,
        )
        self.destinations_button = self.add_action(
            tr("Voir les destinations"), tr("L'écran Destinations : où aller gagner des mérites"), destinations
        )
        self.view: dict[str, Any] | None = None

    def show_empty(self, view: dict[str, Any]) -> None:
        if view == self.view:
            return
        self.view = view
        self.set_heading(str(view.get("title") or ""))
        _clear(self.lines)
        lines = [str(line) for line in view.get("lines") or []]
        for line in lines:
            self.lines.addWidget(_label(line, muted=True))
        self.lines_box.setVisible(bool(lines))
