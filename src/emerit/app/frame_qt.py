# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Le cadre commun de la fenêtre (proposition, sections 3.1 et 4.1) : le bandeau de contexte au-dessus des onglets,
la bannière d'avertissement sous lui, la santé permanente à droite de la barre d'état.

Ces widgets n'ont aucun accès au moteur : la fenêtre leur donne ce que `frame_view` a mis en mots (`context_view`,
`banners`, `health_view`) et reçoit leurs clics. La hauteur du bandeau ne dépend que de la largeur de la fenêtre : son
bloc de gauche (système, tick, mérites) a une largeur nominale fixe, un nom de système long s'y coupe par « … » avec
son infobulle au lieu de faire passer la recherche à la ligne (contrôle de la proposition, contradiction 20).
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit.app import frame_view, theme
from emerit.app.fit import ElidedLabel, FlowLayout
from emerit.app.focus_qt import FocusMark
from emerit.i18n import N_, tr

ACTIONS_WORDS = N_("Actions")
ACTIONS_TIP = N_("Actions disponibles depuis tous les écrans")

# Le bloc de gauche du bandeau (système, tick, mérites) : sa largeur nominale, la même quel que soit le système. La
# recherche tient à sa droite dès 908 px de fenêtre (une moitié d'écran de 1920 en fait 944) ; plus étroit, elle passe
# dessous. Le nom du système prend ce que le tick et les mérites laissent, et se coupe au-delà.
CONTEXT_LEFT_WIDTH = 640
# sa largeur minimale, fixe elle aussi : celle que demanderait son contenu dépend du nom (un nom court se coupe moins)
CONTEXT_LEFT_MIN = 360
SEARCH_WIDTH = 240  # le champ de recherche (proposition, section 4.1)
CONTEXT_MARGINS = (10, 2, 10, 2)
FOCUS_MARK_SIZE = 14
NOTE_MAX_WIDTH = 380  # le message en ligne sous le champ de recherche : borné, il passe à la ligne
PROGRESS_WIDTH = 80  # la barre de progression d'une tâche en cours (proposition, section 4.1)
PROGRESS_HEIGHT = 10
# la santé ne prend jamais plus que cette part de la barre d'état (au moins HEALTH_MIN_WIDTH) : les messages passagers
# de gauche gardent le reste ; son texte se coupe au-delà, l'infobulle dit tout
HEALTH_SHARE = 0.35
HEALTH_MIN_WIDTH = 240
BANNER_TINT = 0.14  # part de la couleur du ton dans le fond d'une bannière
BANNER_MARKS = {"danger": "⚠", "warn": "⚠", "info": "↑"}  # « ↑ » : une version plus récente, pas une alerte
BANNER_INKS = {"danger": "danger", "warn": "warn", "info": "accent"}


_BEFORE_SIGN = re.compile(r" ([:;!?»])")


NBSP = "\u00a0"


def keep_together(text: str) -> str:
    """Une phrase qui passe à la ligne sans laisser « : » ou « » » en tête de ligne : l'espace qui les précède (et
    celle qui suit « « ») devient insécable, comme le veut la typographie française ; un texte anglais n'en a pas."""
    joined = _BEFORE_SIGN.sub(lambda found: NBSP + found.group(1), str(text))
    return joined.replace("« ", "«" + NBSP)


def tint(name: str, share: float = BANNER_TINT) -> str:
    """Une couleur de la palette fondue dans le fond des cartes : le fond teinté d'une bannière, en clair comme en
    sombre."""
    ink, card = QColor(theme.color(name)), QColor(theme.color("card"))
    mixed = [round(c * (1 - share) + i * share) for c, i in zip(card.getRgb()[:3], ink.getRgb()[:3], strict=True)]
    return QColor(*mixed).name()


class ClickRow(QFrame):
    """Un cadre qui réagit au clic comme un bouton (souris, Entrée ou Espace) ; ses libellés laissent passer la
    souris, son infobulle est celle du cadre."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def pass_clicks(self, *widgets: QWidget) -> None:
        for widget in widgets:
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - API Qt
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - API Qt
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _NominalWidth(QWidget):
    """Un bloc dont la largeur demandée est fixe, quel que soit son contenu : la rangée qui le porte passe à la ligne
    à la même largeur de fenêtre pour tous les systèmes."""

    def __init__(self, width: int, minimum: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._nominal = width
        self._least = minimum

    def sizeHint(self) -> QSize:  # noqa: N802 - API Qt
        return QSize(self._nominal, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - API Qt
        return QSize(self._least, super().minimumSizeHint().height())


def _separator() -> QFrame:
    line = QFrame()
    line.setFixedSize(1, 14)
    line.setStyleSheet(f"background: {theme.color('border')};")
    return line


class ContextBar(QFrame):
    """Le bandeau de contexte : le système où tu es (son état Powerplay, à qui il est, ★ ou ☆ s'il est ciblé, le viseur
    s'il est la cible Powerplay de ta puissance aujourd'hui), le tick, tes mérites du cycle, et la recherche d'un
    système avec complétion. Chaque élément mène à son écran d'un clic."""

    system_clicked = Signal()
    tick_clicked = Signal()
    merits_clicked = Signal()
    # Entrée dans la recherche, ou une ligne choisie dans la liste : le nom et, quand la liste l'a donnée, l'adresse
    # du système à ouvrir (None : ce qui est saisi, à résoudre)
    submitted = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("contextBar")
        self.setStyleSheet(
            f"QFrame#contextBar {{ background: {theme.color('card')};"
            f" border: none; border-bottom: 1px solid {theme.color('border')}; }}"
            f" QFrame#contextSystem {{ border: none; border-radius: 4px; }}"
            f" QFrame#contextSystem:hover {{ background: {theme.color('table_head')}; }}"
        )
        self.index = frame_view.SystemIndex()
        self.power: str | None = None  # ta puissance : elle distingue les homonymes de la liste (« ta puissance »)
        self._hits: dict[str, frame_view.Hit] = {}  # chaque libellé de la liste et le système qu'il ouvre
        self.view: dict[str, Any] | None = None
        flow = FlowLayout(self, spacing=8, line_spacing=2)
        flow.setContentsMargins(*CONTEXT_MARGINS)
        left = _NominalWidth(CONTEXT_LEFT_WIDTH, CONTEXT_LEFT_MIN)
        row = QHBoxLayout(left)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        # le système courant
        self.system = ClickRow()
        self.system.setObjectName("contextSystem")
        self.system.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        inner = QHBoxLayout(self.system)
        inner.setContentsMargins(4, 1, 6, 1)
        inner.setSpacing(5)
        self.position_mark = QLabel(frame_view.POSITION_MARK)
        self.position_mark.setStyleSheet(f"color: {theme.color('accent')};")
        self.system_name = ElidedLabel("")
        theme.set_font(self.system_name, "body", bold=True)
        self.system_detail = ElidedLabel("")
        self.system_detail.setStyleSheet(theme.muted_style())
        self.system_marks = QLabel("")  # ★ d'escadron, ☆ perso, dans la couleur des titres (lisible en clair)
        self.system_marks.setStyleSheet(f"color: {theme.color('heading')};")
        self.focus_mark = FocusMark(FOCUS_MARK_SIZE)
        for widget in (self.position_mark, self.system_name, self.system_detail, self.system_marks, self.focus_mark):
            inner.addWidget(widget)
        self.system.pass_clicks(
            self.position_mark, self.system_name, self.system_detail, self.system_marks, self.focus_mark
        )
        self.system.clicked.connect(self.system_clicked)
        # le tick et les mérites du cycle
        self.tick = self._button(self.tick_clicked)
        self.merits = self._button(self.merits_clicked)
        row.addWidget(self.system)
        row.addWidget(_separator())
        row.addWidget(self.tick)
        row.addWidget(_separator())
        row.addWidget(self.merits)
        self.actions_button = QToolButton()
        self.actions_button.setAutoRaise(True)
        self.actions_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.actions_menu = QMenu(self.actions_button)
        self.actions_button.setMenu(self.actions_menu)
        row.addWidget(self.actions_button)
        self.split = QToolButton()
        self.split.setText(tr("Côte à côte"))
        self.split.setToolTip(
            tr("Choisis un onglet à afficher à droite, ou fais-le glisser vers un côté de la fenêtre.")
        )
        self.split.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.split.setMenu(QMenu(self.split))
        self.split.setAutoRaise(True)
        row.addWidget(self.split)
        row.addStretch(1)
        self.left = left
        flow.addWidget(left, 1)
        # la recherche globale : complétion sur les systèmes connus, sans égard à la casse ni aux accents
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr(frame_view.SEARCH_PLACEHOLDER))
        self.search.setToolTip(tr(frame_view.SEARCH_TIP))
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(SEARCH_WIDTH)
        # une seule hauteur pour les boutons et le champ, celle d'un bouton de texte : ni le champ, ni un bouton encore
        # vide ne font la hauteur de la rangée à eux seuls
        self.tick.setText("0")
        self._fit_control_height()
        self.names_model = QStringListModel(self)
        self.completer = QCompleter(self.names_model, self)
        # la liste est déjà celle qui convient (`SystemIndex.matches`, accents et casse pliés) : Qt ne la refiltre pas,
        # et le champ ne la connaît pas (`setWidget`, pas `setCompleter`) : c'est le bandeau qui l'ouvre à chaque
        # frappe, sa première ligne surlignée ; Entrée ouvre la ligne surlignée, les flèches en changent
        self.completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.completer.setMaxVisibleItems(frame_view.SEARCH_LIMIT)
        self.completer.setWidget(self.search)
        self.search.textEdited.connect(self._on_edited)
        self.search.returnPressed.connect(self._on_return)
        self.completer.activated[str].connect(self._on_chosen)
        self.search.installEventFilter(self)
        flow.addWidget(self.search)
        self.note: QLabel | None = None  # le message en ligne sous le champ, créé à son premier usage
        self._note_text = ""
        # le premier clic dans la fenêtre efface le message : un filtre posé sur l'application tant qu'il est affiché
        self._presses = _PressWatcher(self, self.hide_message)
        self.show_context(None)

    def _fit_control_height(self) -> None:
        height = self.tick.sizeHint().height()
        for widget in (self.tick, self.merits, self.actions_button, self.split, self.search):
            widget.setFixedHeight(height)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange) and hasattr(self, "search"):
            # Child size hints change after the parent receives the font event.
            QTimer.singleShot(0, self, self._fit_control_height)

    def _button(self, signal: Any) -> QToolButton:
        button = QToolButton()
        button.setAutoRaise(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(signal)
        return button

    # --- affichage ------------------------------------------------------------------------------------------

    def show_context(self, view: dict[str, Any] | None) -> None:
        """Pose les textes de `frame_view.context_view` ; rien ne bouge quand rien ne change."""
        self.actions_button.setText(tr(ACTIONS_WORDS))
        self.actions_button.setToolTip(tr(ACTIONS_TIP))
        if view is None:
            view = {
                "system": {"name": tr(frame_view.WAITING), "detail": "", "marks": "", "focused": False, "tip": ""},
                "tick": {"text": "…", "tip": ""},
                "merits": {"text": tr(frame_view.MERITS_PENDING), "tip": ""},
            }
        if view == self.view:
            return
        self.view = view
        system = view["system"]
        self.system_name.setText(str(system["name"]))
        detail = str(system.get("detail") or "")
        self.system_detail.setText(f"· {detail}" if detail else "")
        self.system_detail.setVisible(bool(detail))
        marks = str(system.get("marks") or "")
        self.system_marks.setText(marks)
        self.system_marks.setVisible(bool(marks))
        self.focus_mark.setVisible(bool(system.get("focused")))
        self.position_mark.setVisible(bool(system.get("known")))
        self.system.setToolTip(str(system.get("tip") or ""))
        self.system.setAccessibleName(str(system.get("text") or system["name"]))
        for button, part in ((self.tick, view["tick"]), (self.merits, view["merits"])):
            button.setText(str(part["text"]))
            button.setToolTip(str(part["tip"]))

    def system_text(self) -> str:
        """Ce que dit l'élément du système, en entier (le nom et son état, même coupés à l'écran)."""
        return " ".join(
            part for part in (self.system_name.text(), self.system_detail.text(), self.system_marks.text()) if part
        )

    # --- recherche ------------------------------------------------------------------------------------------

    def set_index(self, index: frame_view.SystemIndex) -> None:
        self.index = index

    def focus_search(self) -> None:
        """Ctrl+K : le curseur dans le champ, son texte sélectionné."""
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def suggestions(self) -> list[str]:
        return list(self.names_model.stringList())

    def _on_edited(self, text: str) -> None:
        self.hide_message()
        self.show_suggestions(text)

    def show_suggestions(self, text: str | None = None) -> bool:
        """Ouvre sous le champ la liste des systèmes qui correspondent à ce qui est saisi, sa première ligne
        surlignée : Entrée l'ouvre. Faux, et la liste fermée, quand aucun ne correspond."""
        hits = self.index.hits(self.search.text() if text is None else text)
        names = frame_view.suggestion_labels(self.index, hits, self.power)
        self._hits = dict(zip(names, hits, strict=True))
        self.names_model.setStringList(names)
        if not names:
            self.hide_suggestions()
            return False
        self.completer.complete()
        popup = self.completer.popup()
        # Qt rend la première ligne courante sans la surligner : sélectionnée, elle dit ce qu'Entrée ouvrira
        popup.setCurrentIndex(self.completer.completionModel().index(0, 0))
        return True

    def hide_suggestions(self) -> None:
        popup = self.completer.popup()
        if popup is not None and popup.isVisible():
            popup.hide()

    def _on_return(self) -> None:
        popup = self.completer.popup()
        if popup is not None and popup.isVisible() and popup.currentIndex().isValid():
            return  # la liste est ouverte : sa ligne surlignée s'ouvre, `activated` la donne juste après
        self.submitted.emit(self.search.text(), None)  # la liste fermée : ce qui est saisi

    def _on_chosen(self, label: str) -> None:
        name, address = self._hits.get(str(label), (str(label), None))
        self.submitted.emit(name, address)

    def clear_search(self) -> None:
        self.search.clear()
        self.hide_suggestions()
        self.names_model.setStringList([])
        self._hits = {}
        self.hide_message()

    def show_message(self, text: str) -> None:
        """Le message en ligne sous le champ, marqué de la couleur d'avertissement (nom inconnu) : ni boîte modale, ni
        place prise dans le bandeau, dont la hauteur ne bouge pas. Il laisse passer les clics vers ce qu'il recouvre,
        et s'efface à la frappe suivante, à Échap, quand le champ perd le curseur, au premier clic dans la fenêtre ou
        au changement d'écran."""
        self.hide_suggestions()
        window = self.window()
        warn = theme.color("warn")
        if self.note is None or self.note.parentWidget() is not window:
            self.note = QLabel(window)
            self.note.setObjectName("searchNote")
            self.note.setWordWrap(True)
            self.note.setTextFormat(Qt.TextFormat.RichText)
            self.note.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            # le texte dans la couleur du texte (lisible sur le fond teinté, en clair comme en sombre), la couleur
            # d'avertissement sur le signe et la bordure
            self.note.setStyleSheet(
                f"QLabel#searchNote {{ color: {theme.color('text')}; background: {tint('warn')};"
                f" border: 1px solid {warn}; border-left: 4px solid {warn}; border-radius: 4px; padding: 3px 8px; }}"
            )
        self._note_text = text
        said = html.escape(keep_together(text), quote=False)
        self.note.setText(f'<span style="color:{warn}"><b>⚠</b></span>&nbsp;{said}')
        self._place_note()
        self.note.show()
        self.note.raise_()
        self._presses.watch(True)

    def _place_note(self) -> None:
        note, window = self.note, self.window()
        if note is None:
            return
        width = min(NOTE_MAX_WIDTH, max(window.width() - 16, SEARCH_WIDTH))
        note.setFixedWidth(width)
        note.setFixedHeight(note.heightForWidth(width))
        below = self.search.mapTo(window, QPoint(0, self.search.height() + 2))
        x = min(max(below.x() + self.search.width() - width, 8), max(window.width() - width - 8, 0))
        note.move(x, below.y())

    def hide_message(self) -> None:
        if self.note is not None:
            self.note.hide()
        self._presses.watch(False)

    def message(self) -> str:
        """Le message affiché sous le champ, ou vide."""
        return self._note_text if self.note is not None and not self.note.isHidden() else ""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - API Qt
        if watched is self.search:
            popup = self.completer.popup()
            listed = popup is not None and popup.isVisible()
            if event.type() == QEvent.Type.FocusOut and not listed:
                self.hide_message()  # le curseur parti ailleurs (pas vers la liste, qui s'ouvre sous le champ)
            elif event.type() == QEvent.Type.KeyPress:
                key = event.key()  # type: ignore[attr-defined]
                if key == Qt.Key.Key_Escape:
                    self.hide_message()
                elif key == Qt.Key.Key_Down and not listed and self.show_suggestions():
                    return True  # flèche bas, liste fermée : elle revient
        return super().eventFilter(watched, event)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        if self.note is not None and not self.note.isHidden():
            self._place_note()


class _PressWatcher(QObject):
    """Prévient au premier appui de souris dans la fenêtre de `owner`, le temps qu'on le lui demande (`watch`) : le
    message sous la recherche s'efface ainsi au clic sur un onglet ou sur un bouton qu'il recouvre, et le clic fait ce
    qu'il devait faire."""

    def __init__(self, owner: QWidget, pressed: Any) -> None:
        super().__init__(owner)
        self._owner = owner
        self._pressed = pressed
        self._on = False

    def watch(self, on: bool) -> None:
        app = QApplication.instance()
        if app is None or on == self._on:
            return
        if on:
            app.installEventFilter(self)
        else:
            app.removeEventFilter(self)
        self._on = on

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - API Qt
        if event.type() == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget):
            if watched.window() is self._owner.window():
                self._pressed()
        return False


class BannerStack(QWidget):
    """Les avertissements à tenir sous les yeux (`frame_view.banners`), un cadre teinté par avertissement, sous le
    bandeau de contexte : masquée sans objet, sans croix de fermeture (chacun reste jusqu'à ce que sa cause
    disparaisse), avec le bouton qui y remédie quand il y en a un."""

    action = Signal(str)
    job_action = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(8, 4, 8, 0)
        self.column.setSpacing(3)
        self.shown: list[dict[str, Any]] = []
        self.rows: list[QFrame] = []
        self._pass = 0
        self._routes_provided = False
        self.setVisible(False)

    def show_banners(self, banners: Sequence[dict[str, Any]], *, job_routes: Mapping[str, Any] | None = None) -> None:
        """Pose les bannières ; les mêmes avertissements dont seul le texte change (le compte à rebours d'un nouvel
        essai) gardent leurs cadres : le texte se met à jour en place, sans perdre le curseur sur un bouton ni une
        sélection faite à la souris."""
        wanted = [dict(banner) for banner in banners]
        if wanted == self.shown and job_routes is None and not self._routes_provided:
            return
        self._pass += 1
        generation = self._pass
        self._routes_provided = job_routes is not None
        shape = [_shape(banner) for banner in wanted]
        if shape and shape == [_shape(banner) for banner in self.shown] and len(self.rows) == len(wanted):
            for frame, banner in zip(self.rows, wanted, strict=True):
                if generation != self._pass:
                    return
                label = frame.findChild(QLabel, "warningText")
                text = str(banner.get("text") or "")
                if label is not None and label.text() != keep_together(text):
                    label.setText(keep_together(text))
                if generation != self._pass:
                    return
                self._bind_action(frame, banner, job_routes, generation)
            if generation != self._pass:
                return
            self.shown = wanted
            return
        self.shown = wanted
        while self.column.count():
            item = self.column.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.rows = []
        for banner in wanted:
            if generation != self._pass:
                return
            self.rows.append(self._row(banner, job_routes=job_routes, generation=generation))
            self.column.addWidget(self.rows[-1])
        self.setVisible(bool(wanted))

    def _row(
        self, banner: dict[str, Any], *, job_routes: Mapping[str, Any] | None = None, generation: int | None = None
    ) -> QFrame:
        tone = str(banner.get("tone") or "warn")
        ink = theme.color(BANNER_INKS.get(tone, "warn"))
        frame = QFrame()
        frame.setObjectName("warningBanner")
        frame.setProperty("tone", tone)
        frame.setProperty("key", str(banner.get("key") or ""))
        frame.setStyleSheet(
            f"QFrame#warningBanner {{ background: {tint(BANNER_INKS.get(tone, 'warn'))}; border: 1px solid {ink};"
            f" border-left: 5px solid {ink}; border-radius: 4px; }}"
        )
        row = QHBoxLayout(frame)
        row.setContentsMargins(8, 3, 6, 3)
        row.setSpacing(8)
        mark = QLabel(BANNER_MARKS.get(tone, "⚠"))
        theme.set_font(mark, 11, bold=True)
        mark.setStyleSheet(f"color: {ink};")
        text = QLabel(keep_together(str(banner.get("text") or "")))
        text.setObjectName("warningText")
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(mark, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(text, 1)
        label = str(banner.get("action_label") or "")
        if banner.get("action") and label:
            button = QPushButton(label)
            button.setObjectName("warningAction")
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
            self._bind_action(frame, banner, job_routes, self._pass if generation is None else generation)
        return frame

    def _bind_action(
        self, frame: QFrame, banner: dict[str, Any], job_routes: Mapping[str, Any] | None, generation: int
    ) -> None:
        button = frame.findChild(QPushButton, "warningAction")
        if button is None or generation != self._pass:
            return
        previous = getattr(button, "_banner_callback", None)
        if previous is not None:
            button.clicked.disconnect(previous)
        if generation != self._pass:
            return
        name = banner.get("job_name")
        if job_routes is not None and type(name) is str:
            route = job_routes.get(name)

            def callback(_checked: bool = False, receipt: Any = route) -> None:
                if generation == self._pass:
                    self.job_action.emit(receipt)
        else:
            action = str(banner.get("action") or "")

            def callback(_checked: bool = False, target: str = action) -> None:
                self.action.emit(target)

        button._banner_callback = callback
        button.clicked.connect(callback)

    def texts(self) -> list[str]:
        return [str(banner.get("text") or "") for banner in self.shown]

    def button(self, key: str) -> QPushButton | None:
        """Le bouton de la bannière de cette clé, s'il y en a un."""
        for frame in self.rows:
            if frame.property("key") == key:
                return frame.findChild(QPushButton, "warningAction")
        return None


def _shape(banner: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """Ce qui fait le cadre d'une bannière, hors son texte : sa clé, son ton et son bouton."""
    return (
        str(banner.get("key") or ""),
        str(banner.get("tone") or ""),
        str(banner.get("action") or ""),
        str(banner.get("action_label") or ""),
        str(banner.get("job_name") or ""),
    )


class HealthIndicator(ClickRow):
    """La santé de la collecte, à droite de la barre d'état (`frame_view.health_view`) : une pastille verte, orange ou
    rouge, un texte court qui dit la cause (jamais la couleur seule), l'infobulle détaillée, une petite barre de
    progression quand une tâche tourne ; un clic ouvre l'écran Collecte."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("health")
        # jamais plus large que ce qu'elle dit : la barre d'état laisse le reste aux messages passagers
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 0, 6, 0)
        row.setSpacing(5)
        self.dot = QLabel("●")
        self.text = ElidedLabel("")  # borné à sa part de la barre d'état (`fit_room`) : coupé, l'infobulle dit tout
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)  # indéterminée : une tâche dit qu'elle tourne, pas où elle en est
        self.progress.setTextVisible(False)
        self.progress.setFixedSize(PROGRESS_WIDTH, PROGRESS_HEIGHT)
        self.progress.setVisible(False)
        for widget in (self.dot, self.text, self.progress):
            row.addWidget(widget)
        self.pass_clicks(self.dot, self.text, self.progress)
        self.level = ""
        self.view: dict[str, Any] | None = None
        self._room = 0  # la largeur permise, 0 tant que la fenêtre ne l'a pas donnée

    def fit_room(self, bar_width: int) -> None:
        """La part de la barre d'état permise à la santé, d'après sa largeur : `HEALTH_SHARE`, au moins
        `HEALTH_MIN_WIDTH` ; les messages passagers de gauche gardent le reste."""
        self._room = max(HEALTH_MIN_WIDTH, round(bar_width * HEALTH_SHARE))
        self._apply_room()

    def _apply_room(self) -> None:
        if not self._room:
            return
        row = self.layout()
        margins = row.contentsMargins()
        used = margins.left() + margins.right() + self.dot.sizeHint().width() + row.spacing()
        if not self.progress.isHidden():
            used += PROGRESS_WIDTH + row.spacing()
        self.text.setMaximumWidth(max(self._room - used, 60))

    def show_health(self, view: dict[str, Any]) -> None:
        if view == self.view:
            return
        self.view = view
        level = str(view.get("level") or "ok")
        if level != self.level:
            self.level = level
            self.dot.setStyleSheet(f"color: {theme.color(level)};")
        text = str(view.get("text") or "")
        self.text.setText(text)
        self.setToolTip(str(view.get("tip") or ""))
        self.setAccessibleName(text)
        running = bool(view.get("running"))
        if running != (not self.progress.isHidden()):
            self.progress.setVisible(running)
            self._apply_room()
