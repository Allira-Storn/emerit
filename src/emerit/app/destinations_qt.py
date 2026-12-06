# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Écran Destinations (proposition, section 4.4) : les pièces qui ne sont qu'à lui.

Zone A, « Ce que j'évalue » : l'éditeur non modal qu'ouvre « Modifier ▾ ». La fenêtre réunit ce que le classement
calcule : ta puissance, les activités que tu pratiques, tes méthodes de minage,
ta soute de minage, le pad de ton vaisseau, et d'où partent les distances. Rien ne part avant
« Appliquer » : un seul enregistrement et un seul recalcul pour tous les changements (`AppEngine.set_profile`) ; fermer
l'encart (Échap, fermeture explicite ou « Annuler ») les oublie. La perte de focus conserve la fenêtre et le brouillon.
Un refus (départ inconnu, par exemple) s'écrit dans l'encart, qui reste ouvert.

« Ce que j'affiche » : le menu « Activité en tête » (`LeadActivityButton`, chaque activité avec ce qu'elle rapporte),
un groupe du panneau des filtres avancés (`FilterGroup`, l'étiquette au-dessus du champ), ses champs de nombres écrits
comme leurs puces (`AmountBox`, `DecimalBox`), une puce de filtre ou de tri (`chip`), et ce que dit l'écran à la place
d'une table vide (`EmptyDestinations`).

La table et ce qui l'entoure : « Colonnes ▾ » (`ColumnsMenu`,
cinq groupes et quatre préréglages, le même au clic droit sur un en-tête), ⧉ dessiné dans sa cellule plutôt qu'un
bouton par ligne (`CopyDelegate`), le panneau de détail sous la table (`DetailPanel`) et le menu des vues
(`views_menu`)."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QModelIndex, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QGuiApplication, QKeyEvent, QPainter, QPalette, QValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyleOptionToolButton,
    QStyleOptionViewItem,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from shiboken6 import isValid

from emerit import ship_roles
from emerit import terms as terms
from emerit.app import activity_choices_qt, destinations_view, present, theme
from emerit.app.empty_qt import EmptyState
from emerit.app.fit import ElidedLabel, ElidingDelegate, ScrollBody, rich, show_placeholder
from emerit.app.ship_roles_qt import ShipChoice, ShipRolesForm, VehicleChoice
from emerit.candidates import SCOREABLE_ACTIVITIES as SCOREABLE_ACTIVITIES
from emerit.catalog import PAD_RANK
from emerit.i18n import N_, SOURCE_LANGUAGE, tr
from emerit.i18n import current as i18n_current
from emerit.rules import METHODS as METHODS
from emerit.rules import MINING_ACTIVITY, GameRules

ACTIVITY_COLUMNS = activity_choices_qt.ACTIVITY_COLUMNS
CAPACITY_MAX = 2000  # la soute la plus grande qu'on puisse régler, en tonnes (pas de 8, comme les soutes du jeu)
EDITOR_MIN_WIDTH = 420  # l'encart assez large pour ses trois colonnes de cases et le champ du départ
PAD_BOX_MAX_WIDTH = 72  # la liste du pad : une lettre (S, M, L), pas la largeur d'une puissance
# « Tout effacer » : ce que le bouton remet, dans la barre des filtres rapides comme dans l'écran sans résultat
CLEAR_HELP = N_(
    "Remet les filtres rapides et avancés par défaut (500 AL, non écartés) et le tri au classement conseillé :"
    " il ne reste aucune puce"
)


def _caption(text: str, tip: str = "") -> QLabel:
    """L'étiquette d'un champ, au-dessus de lui : permanente, la valeur est dans le champ."""
    label = QLabel(text)
    theme.set_font(label, "body", bold=True)
    if tip:
        label.setToolTip(tip)
    return label


class ProfileEditor(QFrame):
    """L'encart de « Modifier ▾ ». `apply(values)` enregistre et renvoie None, ou la raison du refus (l'encart reste
    alors ouvert et la dit) ; `values` : `power`, `activities`, `methods` (None : inchangées), `capacity` (0 : le
    vaisseau actuel), `pad`, `reference` (vide : ta position)."""

    profile_committed = Signal(object)
    editor_closed = Signal()
    roles_retry_requested = Signal()

    def __init__(
        self,
        parent: QWidget,
        powers: Sequence[str],
        rules: GameRules,
        apply: Callable[[dict[str, Any]], Any],
    ) -> None:
        super().__init__(parent, Qt.WindowType.Dialog)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle(tr("Modifier le profil et les vaisseaux…"))
        self._apply = apply
        self._baseline: dict[str, Any] | None = None
        self._discarded = True
        self._roles_context: dict[str, Any] | None = None
        self._pending_handle: Any = None
        self._pending_document: ship_roles.RoleDocument | None = None
        self._role_finish: Any = None
        self._submission_result: Any = None
        self._roles_loading = False
        self._roles_received = False
        self._roles_problem = ""
        self._restoring = False
        self._return_focus: QWidget | None = None
        self.setObjectName("profileEditor")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumWidth(EDITOR_MIN_WIDTH)
        self.setMaximumSize(760, 740)
        root = QVBoxLayout(self)
        self.pages = QTabWidget()
        root.addWidget(self.pages, 1)
        global_page = ScrollBody()
        grid = QGridLayout(global_page)
        grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        global_scroll = QScrollArea()
        global_scroll.setWidgetResizable(True)
        global_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        global_scroll.setWidget(global_page)
        self.pages.addTab(global_scroll, tr("Profil général"))
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        # ta puissance et le départ des distances : ici tant que les Réglages et le bandeau de contexte ne les portent
        # pas (tranches suivantes)
        self.power_box = QComboBox()
        for power in powers:
            self.power_box.addItem(power)
        # aucune puissance choisie (accueil reporté) : la liste le dit, et « Appliquer » n'en impose aucune
        self.power_box.setPlaceholderText(tr("à choisir"))
        theme.readable_placeholder(self.power_box)
        self.power_box.setCurrentIndex(-1)
        self.power_box.setToolTip(
            tr(
                "Puissance pour laquelle tu joues : systèmes amis écartés, effet Powerplay et bonus, ligne de front."
                " Mémorisée ; le changement relance les tables dérivées et le calcul des destinations."
            )
        )
        self.reference_edit = QLineEdit()
        self.reference_edit.setPlaceholderText(tr("vide : ta position"))
        theme.readable_placeholder(self.reference_edit)
        self.reference_edit.setToolTip(tr(present.REFERENCE_HELP))
        show_placeholder(self.reference_edit, 200)  # Entrée applique (`keyPressEvent`), comme dans tout l'encart
        grid.addWidget(_caption(tr("Ta puissance")), 0, 0)
        grid.addWidget(self.power_box, 1, 0)
        grid.addWidget(_caption(tr("Point de départ"), tr(present.REFERENCE_HELP)), 0, 1, 1, 2)
        grid.addWidget(self.reference_edit, 1, 1, 1, 2)
        self.activity_choices = activity_choices_qt.ActivityChoices(rules, context="profile")
        self.activity_boxes = self.activity_choices.activity_boxes
        self.method_boxes = self.activity_choices.method_boxes
        self.methods_caption = self.activity_choices.methods_caption
        self.activity_choices.changed.connect(self._sync)
        grid.addWidget(self.activity_choices, 2, 0, 4, 3)
        self.capacity_caption = _caption(tr("Soute de référence"))
        grid.addWidget(self.capacity_caption, 6, 0)
        grid.addWidget(_caption(tr("Pad de référence"), tr(present.SHIP_PAD_HELP)), 6, 1)
        self.capacity_box = QSpinBox()
        self.capacity_box.setRange(0, CAPACITY_MAX)
        self.capacity_box.setSingleStep(8)
        self.capacity_box.setSuffix(" t")
        # 0 : la soute de ton dernier vaisseau de minage, à défaut celle du vaisseau actuel (D195)
        self.capacity_box.setSpecialValueText(tr("vaisseau de minage"))
        grid.addWidget(self.capacity_box, 7, 0)
        self.pad_box = QComboBox()
        for pad in PAD_RANK:
            self.pad_box.addItem(pad, pad)
        self.pad_box.setToolTip(tr(present.SHIP_PAD_HELP))
        self.pad_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.pad_box.setMaximumWidth(PAD_BOX_MAX_WIDTH)
        # le pad reste réglable sans le minage : toute activité qui passe par une station le suit
        grid.addWidget(self.pad_box, 7, 1, Qt.AlignmentFlag.AlignLeft)
        # ce qui empêche d'appliquer, ou la raison d'un refus
        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setVisible(False)
        root.addWidget(self.message)
        buttons = QHBoxLayout()
        self.roles_retry_button = QPushButton(tr("Réessayer la lecture"))
        self.roles_retry_button.setVisible(False)
        self.roles_retry_button.clicked.connect(self.roles_retry_requested.emit)
        buttons.addWidget(self.roles_retry_button)
        buttons.addStretch(1)
        self.cancel_button = QPushButton(tr("Annuler"))
        self.cancel_button.setToolTip(tr("Ferme sans rien changer"))
        self.cancel_button.clicked.connect(self.cancel)
        self.apply_button = QPushButton(tr("Appliquer"))
        self.apply_button.setObjectName("applyProfile")
        self.apply_button.setDefault(True)  # l'action principale de l'encart (Entrée, `keyPressEvent`)
        self.apply_button.setToolTip(
            tr("Enregistre ce que tu évalues et relance le classement une seule fois, pour tous tes changements")
        )
        self.apply_button.clicked.connect(self.apply)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.apply_button)
        root.addLayout(buttons)
        self.roles_form = ShipRolesForm(self._apply_from_role)
        self.roles_form.apply_button.hide()
        self.roles_form.cancel_button.hide()
        self.roles_form.message.hide()
        self.roles_form.cancelled.connect(self._role_cancelled)
        self.roles_form.changed.connect(self._sync)
        role_page = ScrollBody()
        role_layout = QVBoxLayout(role_page)
        role_layout.setContentsMargins(12, 8, 12, 8)
        role_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        role_layout.addWidget(self.roles_form)
        role_layout.addStretch(1)
        role_scroll = QScrollArea()
        role_scroll.setWidgetResizable(True)
        role_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        role_scroll.setWidget(role_page)
        self.pages.addTab(role_scroll, tr("Vaisseaux par activité"))
        self.roles_form.setEnabled(False)
        self._receipt_timer = QTimer(self)
        self._receipt_timer.setInterval(25)
        self._receipt_timer.timeout.connect(self._poll_receipt)
        self._loading = False
        self._capacity_tip = tr(present.CAPACITY_HELP)
        self._restyle()

    # --- contenu ---------------------------------------------------------------------------------------------

    def relabel(self, rules: GameRules) -> None:
        """Les cases des activités pratiquées dans les termes affichés : la forme courte du terme, une majuscule à
        l'initiale ; l'infobulle commence par son nom entier, son statut et l'autre client. Récrites quand les termes
        du jeu changent (`MainWindow.on_terms_changed`), les cases cochées gardées."""
        self.activity_choices.relabel(rules)
        if hasattr(self, "roles_form"):
            self.roles_form.relabel()
        if hasattr(self, "_loading"):  # construit : la phrase qui nomme la case du minage, sans message affiché
            loading, self._loading = self._loading, True
            try:
                self._sync()
            finally:
                self._loading = loading

    def _restyle(self) -> None:
        """Le cadre, la couleur du message et « Appliquer », l'action principale (bord et texte d'accent, comme une
        vérification exigée ; « Annuler » garde l'aspect ordinaire), pris dans la palette du moment."""
        self.setStyleSheet(theme.frame_style("profileEditor", hover=False))
        self.roles_form.restyle()
        self.message.setStyleSheet(f"color: {theme.color('warn')};")
        accent = QColor(theme.color("accent"))
        ink, soft, strong = accent.name(), _rgba(accent, 0.12), _rgba(accent, 0.24)
        self.apply_button.setStyleSheet(
            f"QPushButton#applyProfile {{ color: {ink}; border: 1px solid {ink}; border-radius: 4px;"
            f" padding: 3px 14px; font-weight: 600; background: transparent; }}"
            f" QPushButton#applyProfile:hover {{ background: {soft}; }}"
            f" QPushButton#applyProfile:pressed {{ background: {strong}; }}"
            f" QPushButton#applyProfile:disabled {{ color: {theme.color('faint')};"
            f" border-color: {theme.color('border')}; font-weight: 400; }}"
        )

    def load(self, state: Mapping[str, Any]) -> bool:
        """Remplit l'encart de ce que le moteur évalue maintenant : ce qui n'a pas été appliqué est oublié."""
        if self._pending_handle is not None or not self._discarded and self.has_draft():
            return False
        self._restyle()
        self._loading = True
        try:
            power = str(state.get("power") or "")
            if power and self.power_box.findText(power) < 0:
                self.power_box.addItem(power)
            # aucune puissance : aucune ligne choisie (le texte « à choisir »), jamais la première de la liste
            self.power_box.setCurrentIndex(self.power_box.findText(power) if power else -1)
            self.activity_choices.load(set(state.get("activities") or ()), set(state.get("methods") or ()))
            self.capacity_box.setValue(int(state.get("capacity") or 0))
            self.pad_box.setCurrentIndex(max(self.pad_box.findData(state.get("pad")), 0))
            self.reference_edit.setText(str(state.get("reference") or ""))
            self.reference_edit.setPlaceholderText(reference_placeholder(state))
            show_placeholder(self.reference_edit, 200)
        finally:
            self._loading = False
        self._show_message("")
        self._sync()
        self._baseline = self.values()
        self._discarded = False
        return True

    def has_draft(self) -> bool:
        return bool(
            self._baseline is not None and self.values() != self._baseline or getattr(self.roles_form, "_dirty", False)
        )

    def load_roles(self, context: Mapping[str, Any], *, vehicles: Sequence[VehicleChoice] = ()) -> bool:
        """Receive already read choices without replacing either part of a draft."""
        if self._pending_handle is not None or getattr(self.roles_form, "_dirty", False):
            return False
        if self._roles_context is not None and self.has_draft():
            self._roles_loading = False
            self._roles_problem = tr(
                "Les configurations ne sont pas reçues. Le profil général reste modifiable sans les remplacer."
            )
            self._sync()
            return False
        choices = tuple(
            ShipChoice(
                item["key"],
                item["label"],
                item.get("reference"),
                item.get("capacity"),
                item.get("pad"),
                item.get("methods"),
                item.get("vehicle"),
                bool(item.get("vehicle_proposed")),
            )
            for item in context.get("choices", ())
        )
        accepted = self.roles_form.load(
            context["document"],
            choices=choices,
            resolved=context.get("resolved"),
            automatic=context.get("automatic"),
            fleet_options=context.get("fleet_options"),
            vehicle_choices=vehicles,
        )
        if accepted:
            self._roles_loading = False
            self._roles_received = True
            self._roles_context = dict(context)
            self.roles_form.setEnabled(True)
            for role in self.roles_form.roles.values():
                available = context.get("fleet_status", "received") == "received"
                if role._fleet_available != available:
                    role._fleet_available = available
                    role._sync()
            if context.get("status") not in ("valid", "absent"):
                self._roles_problem = tr(
                    "Le profil de vaisseaux conservé est illisible. Les autres réglages restent modifiables."
                )
            elif context.get("fleet_status", "received") != "received":
                self._roles_problem = tr("La liste des vaisseaux n'est pas reçue. Réessaie sa lecture.")
            elif context.get("limited"):
                self._roles_problem = tr(
                    "Choix limités à 100 vaisseaux reçus ; les références absentes restent conservées."
                )
            elif context.get("fleet_complete") is False:
                self._roles_problem = tr("La liste des vaisseaux reçue peut être incomplète.")
            elif not choices:
                self._roles_problem = tr("Aucun vaisseau disponible dans la flotte reçue.")
            else:
                self._roles_problem = ""
            self._sync()
        return accepted

    def begin_roles_read(self) -> bool:
        if self._pending_handle is not None or getattr(self.roles_form, "_dirty", False):
            return False
        if self._roles_context is not None and self.has_draft():
            return False
        self._roles_loading = True
        self._roles_received = False
        self._roles_problem = tr("Lecture des configurations de vaisseaux…")
        self.roles_form.setEnabled(False)
        self._sync()
        return True

    def roles_read_failed(self) -> None:
        self._roles_loading = False
        self._roles_received = False
        self._roles_problem = tr(
            "Les configurations ne sont pas reçues. Le profil général reste modifiable sans les remplacer."
        )
        self._sync()

    def values(self) -> dict[str, Any]:
        activities = frozenset(key for key, box in self.activity_boxes.items() if box.isChecked())
        methods = frozenset(method for method, box in self.method_boxes.items() if box.isChecked())
        return {
            "power": self.power_box.currentText().strip() or None,
            "activities": activities,
            "methods": methods or None,  # minage non pratiqué, aucune méthode : les méthodes restent telles quelles
            "capacity": int(self.capacity_box.value()),
            "pad": self.pad_box.currentData(),
            "reference": self.reference_edit.text().strip(),
        }

    def _sync(self, *_args: object) -> None:
        """Méthodes et soute seulement minage pratiqué ; « Appliquer » seulement avec au moins une activité, et au moins
        une méthode quand le minage en est (sans quoi plus rien n'aurait de score)."""
        mining = self.activity_boxes[MINING_ACTIVITY].isChecked()
        off = tr(
            "Sans le minage pratiqué, les méthodes et la soute ne comptent pas : coche « {0} » pour les régler."
        ).format(self.activity_boxes[MINING_ACTIVITY].text())
        for widget in (self.capacity_box, self.capacity_caption):
            widget.setEnabled(mining)
        self.capacity_box.setToolTip(self._capacity_tip if mining else off)
        problem = self.activity_choices.problem()
        self.apply_button.setEnabled(not problem and self._pending_handle is None and not self._roles_loading)
        retry = bool(self._roles_problem) and (
            not self._roles_received
            or self._roles_context is not None
            and self._roles_context.get("fleet_status", "received") != "received"
        )
        self.roles_retry_button.setVisible(retry and not self._roles_loading)
        retry_blocked = bool(
            self._pending_handle is not None
            or getattr(self.roles_form, "_dirty", False)
            or self._roles_context is not None
            and self.has_draft()
        )
        self.roles_retry_button.setEnabled(not self._roles_loading and not retry_blocked)
        if not self._loading:
            message = self._roles_problem
            if retry and retry_blocked:
                message = tr("Enregistre ou annule tes modifications avant de relire les configurations.")
            self._show_message(problem or message)

    def _show_message(self, text: str) -> None:
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.updateGeometry()

    # --- gestes ----------------------------------------------------------------------------------------------

    def open_below(self, anchor: QWidget, *, roles: bool = False) -> None:
        """Ouvre l'encart sous `anchor` (« Modifier ▾ »), ramené dans l'écran qui l'accueille ; au-dessus s'il n'y a
        pas la place en dessous."""
        self._return_focus = anchor
        self.pages.setCurrentIndex(1 if roles else 0)
        self.resize(740, 700)
        point = anchor.mapToGlobal(QPoint(0, anchor.height() + 2))
        screen = anchor.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.resize(min(760, max(EDITOR_MIN_WIDTH, area.width() - 24)), min(740, area.height() - 24))
            x = max(area.left(), min(point.x(), area.right() - self.width()))
            y = point.y()
            if y + self.height() > area.bottom():
                y = max(area.top(), anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - 2)
            point = QPoint(x, y)
        self.move(point)
        self.show()
        self.activateWindow()
        focus = self.roles_form.buttons["laser_mining"] if roles else self.apply_button
        focus.setFocus(Qt.FocusReason.PopupFocusReason)

    def _apply_from_role(self, document: ship_roles.RoleDocument, finish: Any) -> None:
        self._role_finish = finish
        self.apply(document=document)

    def _role_cancelled(self) -> None:
        if not self._restoring:
            self.cancel()

    def apply(self, *_args: Any, document: ship_roles.RoleDocument | None = None) -> None:
        if not self.apply_button.isEnabled():
            if self._role_finish is not None:
                finish, self._role_finish = self._role_finish, None
                finish(False, tr("Vérifie le profil général avant d'appliquer."))
            return
        values = self.values()
        context = self._roles_context if self._roles_received else None
        if (
            context is not None
            and context.get("fleet_status", "received") != "received"
            and not getattr(self.roles_form, "_dirty", False)
        ):
            context = None
        if context is not None and context.get("status") in ("valid", "absent"):
            try:
                selected = document if document is not None else self.roles_form.values()
            except ValueError as error:
                self.pages.setCurrentIndex(1)
                target = self.roles_form.reveal_error(error)
                if target is not None:
                    scroll = self.pages.widget(1)
                    QTimer.singleShot(0, lambda: scroll.ensureWidgetVisible(target))
                message = self.roles_form.message.text() or tr(
                    "Vérifie les configurations de vaisseaux avant d'appliquer."
                )
                self._show_message(message)
                if self._role_finish is not None:
                    finish, self._role_finish = self._role_finish, None
                    finish(False, message)
                return
            if context.get("status") == "absent" and context.get("expected") is None:
                baseline = {role.role: role for role in context["document"].roles}
                converted = ship_roles.convert_legacy(
                    mining_capacity=values["capacity"],
                    methods=tuple(values["methods"] or context.get("legacy_profile", {}).get("methods") or ()),
                    pad=values["pad"],
                )
                inherited = {role.role: role for role in converted.roles}
                selected = replace(
                    selected,
                    roles=tuple(
                        inherited[role.role]
                        if replace(role, overrides=()) == replace(baseline[role.role], overrides=())
                        and dict(role.overrides) == dict(baseline[role.role].overrides)
                        and all(value.origin == "legacy" for _name, value in role.overrides)
                        else role
                        for role in selected.roles
                    ),
                )
            values.update(ship_roles_document=selected, ship_roles_expected=context.get("expected"))
            self._pending_document = selected
        result = self._apply(values)
        if isinstance(result, str) and result:
            self._pending_document = None
            self._show_message(result)
            if self._role_finish is not None:
                finish, self._role_finish = self._role_finish, None
                finish(False, result)
            return
        self._submission_result = result
        handle = result.get("handle") if isinstance(result, Mapping) else None
        if handle is None:
            self._complete_apply()
            return
        self._pending_handle = handle
        self.pages.setEnabled(False)
        self.apply_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self._show_message(tr("Enregistrement du profil et des configurations en cours…"))
        self._receipt_timer.start()
        self._poll_receipt()

    def _poll_receipt(self) -> None:
        handle = self._pending_handle
        if handle is None or not handle.done.is_set():
            return
        self._receipt_timer.stop()
        self._pending_handle = None
        self.pages.setEnabled(True)
        self.cancel_button.setEnabled(True)
        self._sync()
        if not handle.committed:
            self._pending_document = None
            text = tr(
                "Enregistrement impossible. Le profil précédent reste actif et tes modifications sont conservées."
            )
            self._show_message(text)
            if self._role_finish is not None:
                finish, self._role_finish = self._role_finish, None
                finish(False, text)
            return
        self._complete_apply()

    def _complete_apply(self) -> None:
        if self._role_finish is not None:
            finish, self._role_finish = self._role_finish, None
            finish(True, None)
        self._restoring = True
        try:
            if self._pending_document is not None:
                self.roles_form.accept_document(self._pending_document)
                if self._roles_context is not None:
                    self._roles_context["document"] = self._pending_document
                    self._roles_context["expected"] = ship_roles.dump_roles(self._pending_document)
                    self._roles_context["status"] = "valid"
        finally:
            self._restoring = False
        self._pending_document = None
        self._baseline = self.values()
        self.profile_committed.emit(self._submission_result)
        self._submission_result = None
        self.editor_closed.emit()
        self._hide_and_return_focus()

    def cancel(self) -> None:
        if self._pending_handle is not None:
            return
        self._discarded = True
        self._pending_document = None
        self._restoring = True
        try:
            self.roles_form.cancel()
        finally:
            self._restoring = False
        self.editor_closed.emit()
        self._hide_and_return_focus()

    def _hide_and_return_focus(self) -> None:
        # A durable receipt may arrive while another application has focus.
        return_focus = self.isActiveWindow()
        self.hide()
        if (
            return_focus
            and self._return_focus is not None
            and isValid(self._return_focus)
            and self._return_focus.isVisible()
        ):
            self._return_focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        """An explicit window close cancels; an in-flight write must finish first."""
        parent = self.parentWidget()
        if self._pending_handle is not None and not getattr(parent, "quitting", False):
            event.ignore()
            return
        if self._pending_handle is None:
            self.cancel()
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - API Qt
        """Entrée applique, comme un dialogue ; Échap ferme sans rien changer (comportement d'un encart Qt)."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.focusWidget() is self.roles_retry_button:
            if self.roles_retry_button.isEnabled():
                self.roles_retry_button.click()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not isinstance(self.focusWidget(), QComboBox):
            self.apply()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            return
        super().keyPressEvent(event)


def _rgba(color: QColor, alpha: float) -> str:
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha:g})"


def reference_placeholder(state: Mapping[str, Any]) -> str:
    """Le texte d'aide du point de départ vide : ce qu'il donnera, ta position (nommée quand elle est connue), sinon
    le départ du profil (le siège de ta puissance ou la configuration)."""
    info = state.get("reference_info") or {}
    name = str(info.get("name") or "").strip()
    if info.get("mode") == "commandant" and name:
        return tr("vide : ta position ({0})").format(name)
    fallback = str(state.get("default_reference") or "").strip()
    if fallback:
        return tr("vide : ta position, sinon {0}").format(fallback)
    return tr("vide : ta position")


# --- « Ce que j'affiche » ------------------------------------------------------------------------------------------


class LeadActivityButton(QToolButton):
    """Le filtre « Activité en tête » : un bouton qui dit l'activité choisie (« toutes ▾ ») et ouvre un menu où chaque
    activité dit ce qu'elle rapporte dans le dernier classement, la plus payante d'abord
    (`present.lead_activity_items`) : la table « Ce que chaque activité rapporte » de l'écran Règles, là où elle aide à
    choisir. Un seul choix à la fois ; le menu se referme sur le clic, un seul rafraîchissement. `changed` part quand le
    choix change.

    Le menu ne se refait que quand ses lignes changent (une nouvelle table) : un choix ne fait que déplacer la coche,
    et un menu ouvert (`exec` laisse passer les événements du moteur) ne se refait pas sous le curseur, mais à sa
    fermeture. Un seul groupe exclusif pour toute la vie du bouton."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value: str | None = None
        self._items: list[dict[str, Any]] | None = None
        self._names: dict[str, str] = {}
        self._actions: dict[str | None, QAction] = {}
        self._stale = False
        self.menu_widget = QMenu(self)
        self.menu_widget.aboutToHide.connect(self._rebuild_later)
        self._group = QActionGroup(self)
        self._group.setExclusive(True)
        self.setToolTip(
            tr(
                "Ne garde que les systèmes où cette activité est en tête : celle qui paie le mieux ici parmi celles que"
                " tu pratiques (colonne « Activité »). Le menu dit ce que chacune rapporte dans le dernier classement."
            )
        )
        self.clicked.connect(self.open_menu)
        self.set_items([])

    def value(self) -> str | None:
        return self._value

    def set_value(self, key: str | None) -> None:
        """Pose le choix sans rien signaler (restauration d'un filtre mémorisé) ; rien ne se refait s'il ne change
        pas."""
        key = key or None
        if key == self._value:
            return
        self._value = key
        self._show_choice(deferred=False)

    def set_items(self, items: Sequence[Mapping[str, Any]]) -> None:
        listed = [dict(item) for item in items]
        if listed == self._items:
            return
        self._items = listed
        self._names.update({str(item["key"]): str(item["name"]) for item in listed})
        self._refresh()

    def actions_text(self) -> list[str]:
        """Les lignes du menu, dans l'ordre (tests, captures)."""
        return [action.text() for action in self.menu_widget.actions() if not action.isSeparator()]

    def group_count(self) -> int:
        """Les groupes d'actions du bouton et de son menu (test : un seul, quel que soit le nombre de tables)."""
        return len(self.findChildren(QActionGroup))

    def choose(self, key: str | None) -> None:
        """Le geste du menu : choisit une activité (None : toutes) et le signale."""
        if key == self._value:
            return
        self._value = key
        self._show_choice(deferred=True)
        self.changed.emit()

    def _show_choice(self, *, deferred: bool) -> None:
        """Le texte du bouton et la coche du menu. Un choix que le menu n'a pas (mémorisé, absent du dernier
        classement), ou une ligne « absente » devenue inutile, refont le menu ; `deferred` (le clic d'une action du
        menu) : après son signal, pour ne pas détruire l'action qui l'émet."""
        name = (
            tr("toutes") if self._value is None else self._names.get(self._value, present.activity_short(self._value))
        )
        self.setText(f"{name} ▾")
        action = self._actions.get(self._value)
        keys = self._keys()
        leftover = any(key is not None and key != self._value and key not in keys for key in self._actions)
        if action is not None and not action.isChecked():
            action.setChecked(True)
        if action is None or leftover:
            if deferred:
                QTimer.singleShot(0, self._refresh)
            else:
                self._refresh()

    def _keys(self) -> set[str]:
        return {str(item["key"]) for item in self._items or []}

    def _refresh(self) -> None:
        if self.menu_widget.isVisible():
            self._stale = True  # refait à la fermeture du menu, jamais sous le curseur
            return
        self._rebuild()

    def _rebuild_later(self) -> None:
        """À la fermeture du menu, ce qui a changé pendant qu'il était ouvert : après le clic qui l'a fermé, pour que
        l'action cliquée ne soit pas détruite pendant son propre signal."""
        if self._stale:
            self._stale = False
            QTimer.singleShot(0, self._rebuild)

    def _add(self, key: str | None, text: str, *, enabled: bool = True) -> None:
        action = QAction(text, self.menu_widget)
        action.setCheckable(True)
        action.setChecked(key == self._value)
        action.setEnabled(enabled or key == self._value)
        action.triggered.connect(lambda _checked=False, key=key: self.choose(key))
        self._group.addAction(action)
        self.menu_widget.addAction(action)
        self._actions[key] = action

    def _rebuild(self) -> None:
        menu = self.menu_widget
        menu.clear()  # détruit les actions du menu, qui quittent d'elles-mêmes le groupe
        self._actions = {}
        self._add(None, tr("toutes les activités"))
        menu.addSeparator()
        items = self._items or []
        for item in items:
            self._add(str(item["key"]), str(item["text"]), enabled=bool(item.get("enabled")))
        if self._value is not None and self._value not in self._keys():
            # un choix mémorisé que le dernier classement ne connaît plus : il reste choisi, et le dit
            name = self._names.get(self._value, present.activity_short(self._value))
            self._add(self._value, tr("{0} · absente du dernier classement").format(name))
        if not items:
            empty = QAction(tr("aucun classement calculé"), menu)
            empty.setEnabled(False)
            menu.addAction(empty)
        name = (
            tr("toutes") if self._value is None else self._names.get(self._value, present.activity_short(self._value))
        )
        self.setText(f"{name} ▾")

    def open_menu(self) -> None:
        """Le menu sous le bouton ; `exec` et non `setMenu` : sans flèche de menu dessinée par Qt en plus de « ▾ »."""
        self.menu_widget.exec(self.mapToGlobal(QPoint(0, self.height())))


class FilterGroup(QFrame):
    """Un groupe du panneau des filtres avancés (Site, Vente, Powerplay, Vérifications) : son titre, puis ses champs
    en grille, chacun sous son étiquette permanente (la valeur est dans le champ, une seule convention de libellé).
    Un champ masqué (minage non pratiqué) laisse sa place au suivant : la grille se refait sur les champs montrés, sans
    trou au milieu."""

    def __init__(self, key: str, title: str, columns: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.setObjectName("filterGroup")
        self._columns = max(1, int(columns))
        self._fields: list[tuple[QLabel, QWidget, int]] = []
        self._hidden: set[int] = set()
        box = QVBoxLayout(self)
        box.setContentsMargins(8, 4, 8, 6)
        box.setSpacing(2)
        self.title = QLabel(title)
        theme.set_font(self.title, "body", bold=True)
        box.addWidget(self.title)
        self.grid = QGridLayout()
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(1)
        box.addLayout(self.grid)
        box.addStretch(1)  # un groupe plus haut que son contenu (la ligne du panneau) : le contenu reste en haut
        # sa largeur, et la hauteur de la ligne du panneau (`FlowLayout(fill=True)`) : les cadres d'une ligne s'alignent
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.restyle()

    def restyle(self) -> None:
        self.setStyleSheet(theme.frame_style("filterGroup", hover=False))
        for label, _field, _span in self._fields:
            label.setStyleSheet(theme.muted_style())

    def add(self, caption: str, widget: QWidget, tip: str = "", *, span: int = 1) -> QLabel:
        """Ajoute un champ sous son étiquette, à la place suivante de la grille ; `span` : colonnes qu'il occupe."""
        label = QLabel(caption, self)
        label.setStyleSheet(theme.muted_style())
        label.setVisible(bool(caption))
        if tip:
            label.setToolTip(tip)
        self._fields.append((label, widget, max(1, min(int(span), self._columns))))
        self._place()
        return label

    def set_field_visible(self, widget: QWidget, visible: bool) -> None:
        for label, field, _span in self._fields:
            if field is not widget:
                continue
            label.setVisible(visible and bool(label.text()))
            field.setVisible(visible)
            if visible:
                self._hidden.discard(id(widget))
            else:
                self._hidden.add(id(widget))
            self._place()
            return
        raise KeyError(widget)

    def shown_count(self) -> int:
        """Les champs montrés : sans aucun, le groupe n'a plus rien à dire."""
        return sum(1 for _label, field, _span in self._fields if id(field) not in self._hidden)

    def _place(self) -> None:
        """Les champs montrés, dans leur ordre, aux places successives de la grille (étiquette, puis champ)."""
        for label, field, _span in self._fields:
            self.grid.removeWidget(label)
            self.grid.removeWidget(field)
        count = 0
        for label, field, span in self._fields:
            if id(field) in self._hidden:
                continue
            if count % self._columns + span > self._columns:
                count += self._columns - count % self._columns
            row, column = divmod(count, self._columns)
            self.grid.addWidget(label, 2 * row, column, 1, span)
            self.grid.addWidget(field, 2 * row + 1, column, 1, span)
            count += span


# les séparateurs de milliers qu'on peut taper ou coller : espace, espace insécable, espace fine insécable
_GROUPING = str.maketrans("", "", " \u00a0\u202f")


def _core(box: QSpinBox | QDoubleSpinBox, text: str) -> str:
    """Le texte d'un champ de nombre sans son préfixe ni son suffixe (« ≤ », « cr », « AL »)."""
    core = text
    if box.prefix() and core.startswith(box.prefix()):
        core = core[len(box.prefix()) :]
    if box.suffix() and core.endswith(box.suffix()):
        core = core[: -len(box.suffix())]
    return core.strip()


def _special(box: QSpinBox | QDoubleSpinBox, core: str, text: str) -> tuple[Any, str] | None:
    """Le texte « aucun », « tous », « toutes » (la valeur qui ne filtre pas), tapé en entier ou en partie."""
    special = box.specialValueText()
    if special and text == special:
        return QValidator.State.Acceptable, text
    if special and core and special.startswith(core) and not core[:1].isdigit():
        return QValidator.State.Intermediate, text
    return None


class AmountBox(QSpinBox):
    """Un montant entier du panneau avancé (prix, demande) écrit comme sa puce le dit : « 200 000 cr », séparateur de
    milliers compris, dans les deux langues (`present.amount_text`) ; 0 ne filtre pas et se dit en clair."""

    def textFromValue(self, value: int) -> str:  # noqa: N802 - API Qt
        return present.amount_text(float(value))

    def valueFromText(self, text: str) -> int:  # noqa: N802 - API Qt
        if self.specialValueText() and text == self.specialValueText():
            return self.minimum()
        digits = _core(self, text).translate(_GROUPING).replace(",", "").replace(".", "")
        return int(digits) if digits.isdigit() else self.minimum()

    def validate(self, text: str, pos: int) -> object:
        core = _core(self, text)
        special = _special(self, core, text)
        if special is not None:
            return special[0], special[1], pos
        digits = core.translate(_GROUPING).replace(",", "").replace(".", "")
        if not digits:
            return QValidator.State.Intermediate, text, pos
        if not digits.isdigit():
            return QValidator.State.Invalid, text, pos
        inside = self.minimum() <= int(digits) <= self.maximum()
        return (QValidator.State.Acceptable if inside else QValidator.State.Intermediate), text, pos


class DecimalBox(QDoubleSpinBox):
    """Un nombre du panneau avancé en `QDoubleSpinBox` (population en millions, distance au front) écrit comme sa
    puce le dit : la virgule du français, le point de l'anglais (`present.decimal_text`), des milliers séparés quand il
    n'a pas de décimale (`present.amount_text`)."""

    def textFromValue(self, value: float) -> str:  # noqa: N802 - API Qt
        if self.decimals() == 0:
            return present.amount_text(float(value))
        return present.decimal_text(float(value), self.decimals())

    def valueFromText(self, text: str) -> float:  # noqa: N802 - API Qt
        if self.specialValueText() and text == self.specialValueText():
            return self.minimum()
        number = self._number(_core(self, text))
        # arrondi aux décimales du champ, comme Qt le fait sans `valueFromText` : la valeur est celle qu'il affiche
        return round(number, self.decimals()) if number is not None else self.minimum()

    def _number(self, core: str) -> float | None:
        """Le nombre tapé : la marque décimale de la langue de l'interface, l'autre signe lu comme un séparateur de
        milliers ; sans décimale, les deux sont des séparateurs."""
        mark = "," if i18n_current() == SOURCE_LANGUAGE else "."
        other = "." if mark == "," else ","
        cleaned = core.translate(_GROUPING).replace(other, "")
        cleaned = cleaned.replace(mark, "" if self.decimals() == 0 else ".")
        try:
            return float(cleaned) if cleaned else None
        except ValueError:
            return None

    def validate(self, text: str, pos: int) -> object:
        core = _core(self, text)
        special = _special(self, core, text)
        if special is not None:
            return special[0], special[1], pos
        if not core or core in (",", "."):
            return QValidator.State.Intermediate, text, pos
        number = self._number(core)
        if number is None:
            typed = set(core) - set("0123456789,.\u00a0\u202f ")
            return (QValidator.State.Invalid if typed else QValidator.State.Intermediate), text, pos
        inside = self.minimum() <= number <= self.maximum()
        return (QValidator.State.Acceptable if inside else QValidator.State.Intermediate), text, pos


def chip(text: str, tip: str, on_click: Callable[[], None], *, ink: str | None = None) -> QToolButton:
    """Une puce « libellé : valeur ✕ » (un filtre posé, un niveau de tri) : un clic la retire."""
    button = QToolButton()
    button.setText(f"{text}  ✕")
    button.setToolTip(tip)
    button.setAutoRaise(True)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setStyleSheet(theme.removable_chip_style(ink))
    button.clicked.connect(lambda _checked=False: on_click())
    return button


class EmptyDestinations(EmptyState):
    """Explain the first ranking, a filtered result or a read failure."""

    def __init__(self, clear: Callable[[], None], settings: Callable[[], None], collection: Callable[[], None]) -> None:
        body = QLabel()
        super().__init__("destinationsEmpty", body)
        self.text = body
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.text.setWordWrap(True)
        self.clear_button = self.add_action(tr("Tout effacer"), tr(CLEAR_HELP), clear)
        self.collection_button = self.add_action(
            tr("Voir la collecte"), tr("Consulter les tâches dans l’écran Collecte."), collection
        )
        self.settings_button = self.add_action(
            present.settings_path("data"),
            tr("L'écran Réglages, là où il dit tes données : leur dossier et d'où elles viennent"),
            settings,
        )
        self.view: dict[str, Any] | None = None
        self.restyle()

    def restyle(self) -> None:
        self.setStyleSheet(theme.frame_style("destinationsEmpty", hover=False))
        self.text.setStyleSheet(theme.muted_style())

    def show_empty(self, view: Mapping[str, Any]) -> None:
        if dict(view) == self.view:
            return
        self.view = dict(view)
        self.restyle()
        self.set_heading(
            str(view.get("title") or ""), warning=view.get("kind") in ("ranking_unavailable", "calculation_failed")
        )
        self.text.setText("\n".join(str(line) for line in view.get("lines") or []))
        self.text.setVisible(bool(view.get("lines")))
        self.clear_button.setVisible(view.get("action") == "clear")
        self.collection_button.setVisible(view.get("kind") == "calculation_failed")
        self.settings_button.setVisible(view.get("action") == "settings")


# --- la table : ⧉, « Colonnes ▾ », le panneau de détail, les vues ----------------------------------

COLUMNS_WORDS = N_("Colonnes")  # « Colonnes ▾ », le mot du tableau commun (`tables_qt.COLUMNS_WORDS`)
DEFAULT_COLUMNS_TIP = N_(
    "L'essentiel, le vaisseau, la puissance et l'état, le RES, la marchandise, la station et son pad"
)
ALWAYS_SHOWN_TIP = N_("Le système reste toujours montré : la ligne n'aurait plus de nom.")
MINING_COLUMN_TIP = N_("Masquée tant que le minage n'est pas dans tes activités ; ton choix reste.")
MINING_COLUMNS_NOTE = N_(
    "Sans le minage dans tes activités, ses colonnes restent masquées (cases grisées) ; elles reviendront telles que tu"
    " les as choisies."
)
DETAIL_TITLE = N_("Détail de la ligne")
FOLD_TIP = N_("Replier ou déplier le détail de la ligne choisie ; replié, la table reprend la place")
OPEN_SHEET_WORDS = N_("Ouvrir la fiche")
OPEN_SHEET_TIP = N_(
    "Ouvre la fiche de cette destination. Tu peux aussi double-cliquer sur la ligne ou appuyer sur Entrée."
)
MENU_TIP = N_("Le menu du système : ouvrir la fiche, copier le nom, cibler ★ ou ☆, partager ses cartes Stratégie")
COPY_TIP = N_("Copier le nom du système")
SAVE_VIEW_WORDS = N_("Enregistrer la vue…")
SAVE_VIEW_TIP = N_(
    "Garde les filtres (sans la recherche par nom), le tri et les colonnes de l'écran sous un nom ; le même nom"
    " remplace ta vue"
)
DELETE_VIEW_WORDS = N_("Supprimer la vue")
DELETE_NAMED_WORDS = N_("Supprimer la vue « {0} »")
DELETE_VIEW_TIP = N_("Oublie ta vue courante ; les filtres, le tri et les colonnes de l'écran restent tels quels")
NO_VIEW_WORDS = N_("Aucune vue")
NO_VIEW_TIP = N_("L'écran garde ses filtres, son tri et ses colonnes, sans nom de vue")
UNPRACTISED_WORDS = N_("{0} · hors de tes activités")
UNPRACTISED_TIP = N_(
    "Cette activité n'est pas dans tes activités : la vue ne trouvera rien. Coche « {0} » dans « Modifier ▾ » de"
    " « Ce que j'évalue »."
)


class CopyDelegate(ElidingDelegate):
    """La cellule ⧉ d'une ligne : le signe centré, sur le fond d'un bouton d'outil au survol ; un clic sur la cellule
    copie le nom (`MainWindow.on_candidate_clicked`). Un bouton par ligne (`setCellWidget`) coûtait plus de la moitié
    du remplissage de la table à 5 000 lignes, avec ses événements (mesuré le 06/10/2026)."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        shown = QStyleOptionViewItem(option)
        self.initStyleOption(shown, index)
        text, shown.text = shown.text, ""
        widget = shown.widget
        style = widget.style() if widget is not None else None
        if style is None:
            super().paint(painter, option, index)
            return
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, shown, painter, widget)  # le fond, la sélection
        if option.state & QStyle.StateFlag.State_MouseOver:
            button = QStyleOptionToolButton()
            button.rect = option.rect.adjusted(3, 1, -3, -1)
            button.palette = option.palette
            button.state = (
                QStyle.StateFlag.State_Enabled
                | QStyle.StateFlag.State_MouseOver
                | QStyle.StateFlag.State_Raised
                | QStyle.StateFlag.State_AutoRaise
            )
            style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelButtonTool, button, painter, widget)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        painter.save()
        painter.setPen(shown.palette.color(role))
        painter.setFont(shown.font)
        painter.drawText(option.rect, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.restore()


class ColumnPicker(QWidget):
    """Le contenu de « Colonnes ▾ » : les préréglages (Essentiel, Minage, Powerplay, Tout) et « Colonnes par défaut »
    en tête, puis une case par colonne, rangées par groupe côte à côte (Essentiel, Powerplay, Minage, Vente,
    Vérification), l'aide de chaque colonne en infobulle. Une case s'applique tout de suite et le menu reste ouvert ; le
    système reste coché. Sans minage pratiqué, les cases du minage sont grisées : ton choix reste, leurs colonnes
    reviendront avec le minage. `changed` part avec les colonnes choisies."""

    changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.chosen: frozenset[str] = destinations_view.DEFAULT_COLUMNS | destinations_view.ALWAYS_SHOWN
        self.boxes: dict[str, QCheckBox] = {}
        self.preset_buttons: dict[str, QPushButton] = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(10, 8, 10, 8)
        column.setSpacing(6)
        presets = QHBoxLayout()
        presets.setSpacing(6)
        presets.addWidget(QLabel(tr("Préréglages :")))
        for key, label, keys in destinations_view.PRESETS:
            button = QPushButton(tr(label))
            button.setCheckable(True)
            button.setToolTip(tr(destinations_view.PRESET_TIPS[key]))
            button.clicked.connect(lambda _checked=False, keys=keys: self.choose(keys))
            self.preset_buttons[key] = button
            presets.addWidget(button)
        presets.addStretch(1)
        self.default_button = QPushButton(tr("Colonnes par défaut"))
        self.default_button.setToolTip(tr(DEFAULT_COLUMNS_TIP))
        self.default_button.clicked.connect(lambda _checked=False: self.choose(destinations_view.DEFAULT_COLUMNS))
        presets.addWidget(self.default_button)
        column.addLayout(presets)
        groups = QHBoxLayout()
        groups.setSpacing(18)
        self.titles: dict[str, QLabel] = {}
        for group, keys in destinations_view.COLUMN_GROUPS:
            box = QVBoxLayout()
            box.setSpacing(2)
            title = QLabel(tr(destinations_view.GROUP_TITLES[group]))
            theme.set_font(title, "body", bold=True)
            self.titles[group] = title
            box.addWidget(title)
            for key in keys:
                check = QCheckBox(destinations_view.column_label(key))
                check.toggled.connect(lambda checked, key=key: self._toggled(key, checked))
                self.boxes[key] = check
                box.addWidget(check)
            box.addStretch(1)
            groups.addLayout(box)
        column.addLayout(groups)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setVisible(False)
        column.addWidget(self.note)

    def load(self, chosen: Collection[str], *, mining: bool, helps: Mapping[str, str]) -> None:
        """Les cases de ton choix, sans rien signaler ; l'aide de chaque colonne en infobulle (celle de son en-tête)."""
        self.chosen = frozenset(chosen) | destinations_view.ALWAYS_SHOWN
        self.note.setStyleSheet(theme.muted_style())
        for key, check in self.boxes.items():
            check.blockSignals(True)
            check.setChecked(key in self.chosen)
            check.blockSignals(False)
            masked = not mining and key in present.MINING_COLUMNS
            check.setEnabled(key not in destinations_view.ALWAYS_SHOWN and not masked)
            tip = helps.get(key, "")
            if key in destinations_view.ALWAYS_SHOWN:
                tip = tr(ALWAYS_SHOWN_TIP) + ("\n\n" + tip if tip else "")
            elif masked:
                tip = tr(MINING_COLUMN_TIP) + ("\n\n" + tip if tip else "")
            check.setToolTip(tip)
        self.note.setText("" if mining else tr(MINING_COLUMNS_NOTE))
        self.note.setVisible(not mining)
        self._sync_presets()

    def choose(self, keys: Collection[str]) -> None:
        """Un préréglage, ou « Colonnes par défaut » : ces colonnes-là, les cases suivent."""
        self.chosen = frozenset(keys) | destinations_view.ALWAYS_SHOWN
        for key, check in self.boxes.items():
            check.blockSignals(True)
            check.setChecked(key in self.chosen)
            check.blockSignals(False)
        self._sync_presets()
        self.changed.emit(self.chosen)

    def _toggled(self, key: str, checked: bool) -> None:
        self.chosen = (self.chosen | {key}) if checked else (self.chosen - {key})
        self.chosen |= destinations_view.ALWAYS_SHOWN
        self._sync_presets()
        self.changed.emit(self.chosen)

    def _sync_presets(self) -> None:
        """Le préréglage que ton choix est exactement, enfoncé ; « Colonnes par défaut » grisé quand c'est le défaut."""
        matching = destinations_view.preset_of(self.chosen)
        for key, button in self.preset_buttons.items():
            button.setChecked(key == matching)
        default = destinations_view.DEFAULT_COLUMNS | destinations_view.ALWAYS_SHOWN
        self.default_button.setEnabled(self.chosen != default)


class ColumnsMenu(QMenu):
    """« Colonnes ▾ » des Destinations : un menu qui porte le sélecteur (`ColumnPicker`), ouvert sous le bouton de la
    rangée des filtres rapides et en sous-menu du clic droit sur un en-tête ; il se ferme d'un clic à côté ou d'Échap,
    jamais sur une case."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setToolTipsVisible(True)
        self.picker = ColumnPicker(self)
        action = QWidgetAction(self)
        action.setDefaultWidget(self.picker)
        self.addAction(action)


class DetailPanel(QFrame):
    """Le panneau de détail sous la table (spécification 11.3) : en tête, « ▾ Détail de la ligne » (replié, il ne garde
    que sa ligne de tête, et la table reprend la place), le nom du système, ⧉, « Ouvrir la fiche » et « ★ ▾ » (le menu
    commun d'un système) ; dessous, la ligne choisie en entier (`destinations_view.detail_html`). Rien ne se calcule
    ici : la fenêtre lui passe le détail de la ligne en mémoire. `folded_changed` part quand tu le replies ou le
    déplies."""

    folded_changed = Signal(bool)

    def __init__(
        self,
        *,
        open_sheet: Callable[[], None],
        copy_name: Callable[[], None],
        open_menu: Callable[[QWidget], None],
        follow: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("destinationsDetail")
        self.folded = False
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 2, 0, 0)
        box.setSpacing(2)
        self.head = QWidget()
        head = QHBoxLayout(self.head)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.fold_button = QToolButton()
        self.fold_button.setAutoRaise(True)
        self.fold_button.setToolTip(tr(FOLD_TIP))
        self.fold_button.clicked.connect(lambda _checked=False: self.set_folded(not self.folded, emit=True))
        self.name_label = ElidedLabel("")
        theme.set_font(self.name_label, "body", bold=True)
        self.copy_button = QToolButton()
        self.copy_button.setText("⧉")
        self.copy_button.setAutoRaise(True)
        self.copy_button.clicked.connect(lambda _checked=False: copy_name())
        self.open_button = QPushButton(tr(OPEN_SHEET_WORDS))
        self.open_button.setToolTip(tr(OPEN_SHEET_TIP))
        self.open_button.clicked.connect(lambda _checked=False: open_sheet())
        self.follow_button = QPushButton(tr("Suivre cette sortie"))
        self.follow_button.setToolTip(
            tr(
                "Retrouve cette estimation dans les écrans Destinations et Ici. Pour une sortie de minage, "
                "l’écran Sessions de minage la compare à la session correspondante."
            )
        )
        if follow is not None:
            self.follow_button.clicked.connect(follow)
        self.menu_button = QToolButton()
        self.menu_button.setText("★ ▾")
        self.menu_button.setToolTip(tr(MENU_TIP))
        self.menu_button.clicked.connect(lambda _checked=False: open_menu(self.menu_button))
        head.addWidget(self.fold_button)
        head.addWidget(self.name_label, 1)
        if follow is not None:
            head.addWidget(self.follow_button)
        else:
            self.follow_button.hide()
        for widget in (self.copy_button, self.open_button, self.menu_button):
            head.addWidget(widget)
        box.addWidget(self.head)
        self.browser = QTextBrowser()
        self.browser.setOpenLinks(False)
        self.browser.setOpenExternalLinks(False)
        self.browser.anchorClicked.connect(self._follow_anchor)
        box.addWidget(self.browser, 1)
        self.show_detail(None, "")
        self.set_folded(False)

    def show_detail(self, name: str | None, html_text: str) -> None:
        """Le détail d'une ligne (son nom, son HTML), lu du haut ; sans ligne choisie, ce que le panneau montrera."""
        self.name_label.setText(name or "")
        for button in (self.copy_button, self.open_button, self.menu_button):
            button.setEnabled(bool(name))
        self.copy_button.setToolTip(tr("Copier « {0} »").format(name) if name else tr(COPY_TIP))
        if not name:
            html_text = f'<p style="color:{theme.color("muted")}">{tr(destinations_view.NO_ROW_WORDS)}</p>'
        self.browser.setHtml(rich(html_text))
        self.browser.verticalScrollBar().setValue(0)

    def set_folded(self, folded: bool, *, emit: bool = False) -> None:
        """Replié : la ligne de tête seule, la table reprend la place ; déplié : le détail dessous."""
        self.folded = folded
        self.fold_button.setText(("▸ " if folded else "▾ ") + tr(DETAIL_TITLE))
        self.browser.setVisible(not folded)
        if folded:
            margins = self.layout().contentsMargins()
            self.setMaximumHeight(self.head.sizeHint().height() + margins.top() + margins.bottom())
        else:
            self.setMaximumHeight(16_777_215)
        if emit:
            self.folded_changed.emit(folded)

    def _follow_anchor(self, url: QUrl) -> None:
        if url.fragment():
            self.browser.scrollToAnchor(url.fragment())


def views_menu(
    parent: QWidget,
    *,
    mine: Sequence[destinations_view.View],
    current: str | None,
    activities: Collection[str],
    choose: Callable[[str | None], None],
    save: Callable[[], None],
    delete: Callable[[], None],
) -> QMenu:
    """Le menu « Vue : … ▾ » : les vues fournies, puis les tiennes, chacune avec ce qu'elle fait en infobulle (la
    courante cochée ; la choisir de nouveau défait tes retouches), puis « Enregistrer la vue… », « Supprimer la vue »
    (une des tiennes seulement) et « Aucune vue ». Une vue fournie dont l'activité n'est pas pratiquée le dit, sans se
    griser (rien n'est masqué d'office, décision 15)."""
    menu = QMenu(parent)
    menu.setToolTipsVisible(True)
    group = QActionGroup(menu)
    group.setExclusive(True)

    def add(view: destinations_view.View) -> None:
        text = view.title()
        tip = destinations_view.view_summary(view)
        needed = destinations_view.VIEW_ACTIVITIES.get(view.key)
        if needed and needed not in activities:
            text = tr(UNPRACTISED_WORDS).format(text)
            tip = tr(UNPRACTISED_TIP).format(present.activity_box_label(needed)) + "\n\n" + tip
        action = QAction(text, menu)
        action.setCheckable(True)
        action.setChecked(view.key == current)
        action.setToolTip(tip)
        action.triggered.connect(lambda _checked=False, key=view.key: choose(key))
        group.addAction(action)
        menu.addAction(action)

    for view in destinations_view.PROVIDED_VIEWS:
        add(view)
    if mine:
        menu.addSeparator()
        for view in mine:
            add(view)
    menu.addSeparator()
    saving = menu.addAction(tr(SAVE_VIEW_WORDS))
    saving.setToolTip(tr(SAVE_VIEW_TIP))
    saving.triggered.connect(lambda _checked=False: save())
    own = destinations_view.find_view(current, mine)
    removing = menu.addAction(
        tr(DELETE_NAMED_WORDS).format(own.name) if own is not None and not own.provided else tr(DELETE_VIEW_WORDS)
    )
    removing.setEnabled(own is not None and not own.provided)
    removing.setToolTip(tr(DELETE_VIEW_TIP))
    removing.triggered.connect(lambda _checked=False: delete())
    nothing = menu.addAction(tr(NO_VIEW_WORDS))
    nothing.setEnabled(current is not None)
    nothing.setToolTip(tr(NO_VIEW_TIP))
    nothing.triggered.connect(lambda _checked=False: choose(None))
    return menu
