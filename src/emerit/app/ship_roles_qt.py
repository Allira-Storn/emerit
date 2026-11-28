# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Compose one private role draft without activating, reading or persisting it."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from emerit import i18n, sheet, ship_roles, terms
from emerit.app import present, theme
from emerit.app.fit import FlowLayout, WrapLabel, WrappingWidget
from emerit.app.ship_role_view import MODE_LABELS, ROLE_LABELS
from emerit.catalog import ship_name
from emerit.combat_present import _number, _stamp
from emerit.i18n import N_, tr
from emerit.rules import METHODS

FIELD_LABELS = {
    "capacity": N_("Soute totale (t)"),
    "reserves": N_("Tonnes réservées en soute"),
    "loaded_range": N_("Portée en charge (a.l.)"),
    "reference_load": N_("Charge de référence (t)"),
    "empty_range": N_("Portée sans cargaison (a.l.)"),
    "pad": N_("Pad de cette configuration"),
}
MANUAL_MODE_LABELS = {
    "follow_latest": N_("Suivre un vaisseau"),
    "pinned": N_("Garder un équipement daté"),
    "custom": N_("Saisir les valeurs"),
}
EDITABLE_FIELDS = tuple(FIELD_LABELS)
FIELD_LABELS.update({"methods": N_("Méthodes de minage"), "vehicle": N_("Véhicule pour ce calcul")})
INTEGER_FIELDS = frozenset(("capacity", "reserves", "reference_load"))
MAX_CHOICES = 100
Finish = Callable[[bool, str | None], None]
Apply = Callable[[ship_roles.RoleDocument, Finish], None]


@dataclass(frozen=True, slots=True)
class ShipChoice:
    """An already admitted native identity and optional exact equipment reference."""

    ship_key: ship_roles.ShipKey
    label: str
    reference: ship_roles.LoadoutReference | None = None
    capacity: int | None = None
    pad: str | None = None
    methods: tuple[str, ...] | None = None
    vehicle: str | None = None
    vehicle_proposed: bool = False


@dataclass(frozen=True, slots=True)
class VehicleChoice:
    """A bounded rule choice labelled by its host, without assuming a client term."""

    value: str
    label: str
    client_term: bool = False


def _vehicle_choices(values: Sequence[VehicleChoice]) -> tuple[VehicleChoice, ...]:
    if len(values) > MAX_CHOICES:
        raise ValueError("vehicle_choice_budget")
    result = tuple(values)
    if any(
        not isinstance(item, VehicleChoice)
        or type(item.value) is not str
        or not 0 < len(item.value) <= 4096
        or type(item.label) is not str
        or not 0 < len(item.label) <= 4096
        or type(item.client_term) is not bool
        for item in result
    ) or len({item.value for item in result}) != len(result):
        raise ValueError("invalid_vehicle_choices")
    return result


def _origin_box(name: str) -> QComboBox:
    box = QComboBox()
    for title, key in (
        (tr("Automatique"), "automatic"),
        (tr("Valeur déclarée"), "user"),
        (tr("Inconnu"), "unknown"),
    ):
        box.addItem(title, key)
    box.setAccessibleName(tr("Origine de {0}").format(tr(FIELD_LABELS[name])))
    return box


def _label(text: str) -> WrapLabel:
    label = WrapLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _disclosure(title: str) -> QToolButton:
    button = QToolButton()
    button.setText(title)
    button.setCheckable(True)
    button.setAutoRaise(True)
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    button.setArrowType(Qt.ArrowType.RightArrow)
    button.toggled.connect(
        lambda opened: button.setArrowType(Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow)
    )
    return button


def _evidence_text(evidence: ship_roles.EvidenceValue) -> str:
    value = evidence.value
    text = str(value) if isinstance(value, str) else _number(value, 1 if isinstance(value, float) else 0)
    if evidence.source == "hull_size":
        return tr("{0} · taille de la coque").format(text)
    if evidence.source == "compatible_hangar":
        return tr("{0} · hangar compatible").format(text)
    if evidence.origin == "observed":
        return tr("{0} · observé le {1}").format(text, _stamp(evidence.at))
    if evidence.origin == "legacy":
        return (
            tr("{0} · réglage précédent du {1}").format(text, _stamp(evidence.at))
            if evidence.at
            else tr("{0} · réglage précédent").format(text)
        )
    if evidence.origin == "user":
        return (
            tr("{0} · valeur déclarée le {1}").format(text, _stamp(evidence.at))
            if evidence.at
            else tr("{0} · valeur déclarée").format(text)
        )
    return tr("inconnu")


class _Field(WrappingWidget):
    changed = Signal()

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self._original: ship_roles.EvidenceValue | None = None
        self._automatic = ship_roles.EvidenceValue()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        row = FlowLayout(spacing=6)
        self.mode = _origin_box(name)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(tr("à renseigner"))
        self.edit.setAccessibleName(tr(FIELD_LABELS[name]))
        self.pad = QComboBox()
        self.pad.addItem(tr("à choisir"), None)
        for pad in ("S", "M", "L"):
            self.pad.addItem(pad, pad)
        self.pad.setAccessibleName(tr(FIELD_LABELS[name]))
        row.addWidget(self.mode)
        row.addWidget(self.pad if name == "pad" else self.edit, stretch=1)
        layout.addLayout(row)
        self.source = _label("")
        layout.addWidget(self.source)
        self.mode.currentIndexChanged.connect(self._change)
        self.edit.textChanged.connect(self._change)
        self.pad.currentIndexChanged.connect(self._change)
        self.load(None, ship_roles.EvidenceValue())

    def load(self, value: ship_roles.EvidenceValue | None, automatic: ship_roles.EvidenceValue) -> None:
        self._original = value
        self._automatic = automatic
        controls = (self.mode, self.edit, self.pad)
        blocked = [control.blockSignals(True) for control in controls]
        try:
            key = "automatic" if value is None else "unknown" if value.value is None else "user"
            self.mode.setCurrentIndex(self.mode.findData(key))
            self.edit.setText("" if value is None or value.value is None else str(value.value))
            self.pad.setCurrentIndex(max(0, self.pad.findData(value.value if value is not None else None)))
        finally:
            for control, previous in zip(controls, blocked, strict=True):
                control.blockSignals(previous)
        self._sync()

    def _sync(self) -> None:
        declared = self.mode.currentData() == "user"
        control = self.pad if self.name == "pad" else self.edit
        control.setEnabled(declared)
        # Keep the exact manual draft, including an incomplete value, without
        # showing it as the current automatic or explicitly unknown value.
        control.setVisible(declared)
        self._show_sources()

    def _describe(self, evidence: ship_roles.EvidenceValue) -> str:
        return _evidence_text(evidence)

    def _show_sources(self) -> None:
        if self.mode.currentData() == "unknown":
            self.source.setText(tr("inconnu"))
            return
        automatic = tr("Valeur automatique : {0}").format(self._describe(self._automatic))
        if self._original is not None and self.mode.currentData() != "automatic":
            automatic = tr("Valeur conservée : {0}\n{1}").format(self._describe(self._original), automatic)
        self.source.setText(automatic)

    def _change(self, *_args: Any) -> None:
        self._sync()
        self.changed.emit()

    def value(self) -> ship_roles.EvidenceValue | None:
        mode = self.mode.currentData()
        if mode == "automatic":
            return None
        if mode == "unknown":
            result = None
        elif self.name == "pad":
            result = self.pad.currentData()
            if result is None:
                raise ValueError(self.name)
        else:
            text = self.edit.text().strip().replace(",", ".")
            try:
                result = int(text) if self.name in INTEGER_FIELDS else float(text)
                if result < 0 or not math.isfinite(result):
                    raise ValueError(self.name)
            except (OverflowError, ValueError):
                raise ValueError(self.name) from None
        if self._original is not None and self._original.value == result:
            return self._original
        return ship_roles.EvidenceValue(result, origin="user", unit="t" if self.name in INTEGER_FIELDS else None)

    def effective(self) -> Any:
        value = self.value()
        return self._automatic.value if value is None else value.value


class _MethodsField(_Field):
    def __init__(self, parent: QWidget | None = None) -> None:
        WrappingWidget.__init__(self, parent)
        self.name = "methods"
        self._original = None
        self._automatic = ship_roles.EvidenceValue()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.mode = _origin_box(self.name)
        layout.addWidget(self.mode)
        self.boxes: dict[str, QCheckBox] = {}
        choices = FlowLayout(spacing=8)
        for key in METHODS:
            box = QCheckBox(present.method_name(key))
            box.toggled.connect(self._change)
            self.boxes[key] = box
            choices.addWidget(box)
        layout.addLayout(choices)
        self.source = _label("")
        layout.addWidget(self.source)
        self.empty_notice = _label(tr("Aucune méthode déclarée."))
        layout.addWidget(self.empty_notice)
        self.mode.currentIndexChanged.connect(self._change)
        self.load(None, ship_roles.EvidenceValue())

    def load(self, value: ship_roles.EvidenceValue | None, automatic: ship_roles.EvidenceValue) -> None:
        self._original, self._automatic = value, automatic
        controls = (self.mode, *self.boxes.values())
        blocked = [control.blockSignals(True) for control in controls]
        try:
            key = "automatic" if value is None else "unknown" if value.value is None else "user"
            self.mode.setCurrentIndex(self.mode.findData(key))
            received = automatic.value if value is None else value.value
            for method, box in self.boxes.items():
                box.setChecked(received is not None and method in received)
        finally:
            for control, state in zip(controls, blocked, strict=True):
                control.blockSignals(state)
        self._sync()

    def _describe(self, evidence: ship_roles.EvidenceValue) -> str:
        text = (
            None
            if evidence.value is None
            else ", ".join(present.method_name(key) for key in evidence.value) or tr("aucune méthode")
        )
        return _evidence_text(replace(evidence, value=text))

    def _sync(self) -> None:
        declared = self.mode.currentData() == "user"
        for box in self.boxes.values():
            box.setEnabled(declared)
            box.setVisible(declared)
        self.empty_notice.setVisible(declared and not any(box.isChecked() for box in self.boxes.values()))
        self._show_sources()

    def value(self) -> ship_roles.EvidenceValue | None:
        mode = self.mode.currentData()
        if mode == "automatic":
            return None
        result = None if mode == "unknown" else tuple(key for key, box in self.boxes.items() if box.isChecked())
        original = self._original
        if original is not None and (
            original.value is None
            and result is None
            or original.value is not None
            and result is not None
            and set(original.value) == set(result)
        ):
            return original
        return ship_roles.EvidenceValue(result, "user")

    def relabel(self) -> None:
        for key, box in self.boxes.items():
            box.setText(present.method_name(key))
        self._sync()


class _VehicleField(_Field):
    def __init__(self, parent: QWidget | None = None) -> None:
        WrappingWidget.__init__(self, parent)
        self.name = "vehicle"
        self._original = None
        self._automatic = ship_roles.EvidenceValue()
        self._choices: tuple[VehicleChoice, ...] = ()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.mode = _origin_box(self.name)
        self.combo = QComboBox()
        self.combo.setMinimumWidth(0)
        self.combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumContentsLength(12)
        self.combo.setAccessibleName(tr(FIELD_LABELS[self.name]))
        layout.addWidget(self.mode)
        layout.addWidget(self.combo)
        self.source = _label("")
        self.notice = _label("")
        layout.addWidget(self.source)
        layout.addWidget(self.notice)
        self.mode.currentIndexChanged.connect(self._change)
        self.combo.currentIndexChanged.connect(self._change)
        self.load(None, ship_roles.EvidenceValue())

    def load(self, value: ship_roles.EvidenceValue | None, automatic: ship_roles.EvidenceValue) -> None:
        self._original, self._automatic = value, automatic
        self._populate(value.value if value is not None else None)
        previous = self.mode.blockSignals(True)
        key = "automatic" if value is None else "unknown" if value.value is None else "user"
        self.mode.setCurrentIndex(self.mode.findData(key))
        self.mode.blockSignals(previous)
        self._sync()

    def _populate(self, value: str | None) -> None:
        previous = self.combo.blockSignals(True)
        try:
            self.combo.clear()
            self.combo.addItem(tr("à choisir"), None)
            for item in self._choices:
                self.combo.addItem(item.label, item.value)
            found = self.combo.findData(value)
            if found < 0 and value is not None:
                self.combo.addItem(tr("Véhicule déclaré non proposé"), value)
                found = self.combo.count() - 1
            self.combo.setCurrentIndex(max(0, found))
        finally:
            self.combo.blockSignals(previous)

    def receive_choices(self, choices: tuple[VehicleChoice, ...]) -> None:
        selected = self.combo.currentData()
        self._choices = choices
        self._populate(selected)
        self._sync()

    def _describe(self, evidence: ship_roles.EvidenceValue) -> str:
        if evidence.value is None:
            return _evidence_text(evidence)
        item = next((choice for choice in self._choices if choice.value == evidence.value), None)
        text = item.label if item is not None else tr("véhicule non proposé")
        return _evidence_text(replace(evidence, value=text))

    def _sync(self) -> None:
        declared = self.mode.currentData() == "user"
        self.combo.setEnabled(declared)
        self.combo.setVisible(declared)
        self._show_sources()
        selected = next((item for item in self._choices if item.value == self.combo.currentData()), None)
        if not self._choices:
            message = tr("Aucun véhicule proposé par les règles reçues ; Automatique et Inconnu restent possibles.")
        elif selected is not None and not selected.client_term:
            message = tr("Ce nom de véhicule est un libellé de calcul Emerit, sans confirmation du libellé client.")
        elif self.combo.currentData() is not None and selected is None:
            message = tr("Le véhicule déclaré est conservé, mais ne figure plus dans les choix reçus.")
        else:
            message = ""
        self.notice.setText(message)
        self.notice.setVisible(declared and bool(message))

    def value(self) -> ship_roles.EvidenceValue | None:
        mode = self.mode.currentData()
        if mode == "automatic":
            return None
        value = None if mode == "unknown" else self.combo.currentData()
        if mode == "user" and value is None:
            raise ValueError("vehicle")
        if self._original is not None and self._original.value == value:
            return self._original
        return ship_roles.EvidenceValue(value, "user")


class _Role(QFrame):
    changed = Signal()

    def __init__(self, role: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.role = role
        self._config = ship_roles.RoleConfig(role)
        self._choices: tuple[ShipChoice, ...] = ()
        self._fleet_available = True
        self._retained_pin: ShipChoice | None = None
        self._resolved: ship_roles.ResolvedRole | None = None
        self._automatic_role: ship_roles.ResolvedRole | None = None
        self._active_mode: str | None = None
        self._manual_mode: str | None = None
        self._drafts: dict[str | None, tuple[Any, ...]] = {}
        self._switching = False
        self._fleet_options: tuple[ship_roles.RoleEvaluationContext, ...] | None = None
        self.destination_cargo = False
        self._received_cargo = False
        layout = QVBoxLayout(self)
        self.setObjectName("shipRoleDetails")
        layout.setContentsMargins(12, 8, 12, 8)
        self.advanced = _disclosure(tr("Équipement daté et paramètres de calcul"))
        self.advanced_body = QWidget()
        form = QFormLayout(self.advanced_body)
        self.parameters = form
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.source_mode = QComboBox()
        self.source_mode.addItem(tr("Automatique"), "automatic")
        self.source_mode.addItem(tr("Je choisis"), "choose")
        form.addRow(tr("Base de la configuration"), self.source_mode)
        self.choose_ship_button = QPushButton(tr("Choisir un vaisseau à suivre"))
        self.choose_ship_button.clicked.connect(self._choose_ship)
        form.addRow(self.choose_ship_button)
        self.mode = QComboBox()
        for key in ship_roles.MODES:
            self.mode.addItem(tr(MANUAL_MODE_LABELS.get(key, MODE_LABELS[key])), key)
        self.mode.setPlaceholderText(tr("à choisir"))
        theme.readable_placeholder(self.mode)
        # The historical automatic mode belongs to the first selector only.
        # Hiding alone does not prevent keyboard or wheel selection.
        automatic_row = self.mode.findData("automatic")
        self.mode.model().item(automatic_row).setEnabled(False)
        self.mode.view().setRowHidden(automatic_row, True)
        self.mode_caption = _label(tr("Configuration choisie"))
        form.addRow(self.mode_caption, self.mode)
        self.choice = QComboBox()
        self.choice.setMinimumWidth(0)
        self.choice.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.choice.setMinimumContentsLength(12)
        self.choice.setMaxVisibleItems(12)
        self.choice.setPlaceholderText(tr("Choisir un vaisseau"))
        theme.readable_placeholder(self.choice)
        self.choice_caption = _label(tr("Vaisseau · {0}").format(tr(ROLE_LABELS[role])))
        theme.set_font(self.choice_caption, "body", bold=True)
        self.choice_caption.setBuddy(self.choice)
        layout.addWidget(self.choice_caption)
        layout.addWidget(self.choice)
        self.reference = _label("")
        layout.addWidget(self.reference)
        self.fleet_button = _disclosure(tr("Vaisseaux comparés"))
        self.fleet_table = QTreeWidget()
        self.fleet_table.setRootIsDecorated(False)
        self.fleet_table.setAlternatingRowColors(True)
        self.fleet_table.setAccessibleName(tr("Vaisseaux comparés"))
        self.fleet_table.setHeaderLabels([tr("Vaisseau"), tr("Pad"), tr("Soute"), tr("Équipement")])
        self.fleet_table.header().setStretchLastSection(False)
        self.fleet_table.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for index in (1, 2, 3):
            self.fleet_table.header().setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
        self.fleet_table.setMaximumHeight(185)
        self.fleet_button.toggled.connect(self.fleet_table.setVisible)
        layout.addWidget(self.fleet_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.fleet_table)
        layout.addWidget(self.advanced, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.advanced_body)
        self.advanced_body.hide()
        self.advanced.toggled.connect(self.advanced_body.setVisible)
        self.fields = {name: _Field(name) for name in EDITABLE_FIELDS}
        if role in ("laser_mining", "planetary_mining"):
            self.fields["methods"] = _MethodsField()
        if role == "planetary_mining":
            self.fields["vehicle"] = _VehicleField()
        for name, field in self.fields.items():
            form.addRow(tr(FIELD_LABELS[name]), field)
            field.changed.connect(self._change)
        self.useful = _label("")
        form.addRow(self.useful)
        self.reserves_help = _label(
            tr(
                "Les réserves sont des tonnes réellement embarquées ou réservées en soute. Les modules sont déjà"
                " comptés dans la capacité totale ; ne les retire pas une seconde fois."
            )
        )
        form.addRow(self.reserves_help)
        self.range_help = _label(
            tr(
                "La portée en charge est une hypothèse pour la charge de référence indiquée. Une charge supérieure"
                " reste sans portée estimée ; Emerit n'extrapole pas."
            )
        )
        form.addRow(self.range_help)
        self.kept = _label(
            tr("L'outillage natif reste une observation ; les réglages de carburant existants sont conservés.")
        )
        form.addRow(self.kept)
        self.source_mode.currentIndexChanged.connect(self._source_changed)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.choice.currentIndexChanged.connect(self._choice_changed)
        QWidget.setTabOrder(self.choice, self.fleet_button)
        QWidget.setTabOrder(self.fleet_button, self.fleet_table)
        QWidget.setTabOrder(self.fleet_table, self.advanced)
        QWidget.setTabOrder(self.advanced, self.source_mode)

    def set_fleet_options(
        self, options: Sequence[ship_roles.RoleEvaluationContext] | None, vehicles: Sequence[VehicleChoice]
    ) -> None:
        self._fleet_options = tuple(options) if options is not None else None
        self.fleet_table.clear()
        for context in self._fleet_options or ():
            vessel = context.fleet_ship
            model = context.role.field("model").value
            key = context.role.ship_key
            label = next((choice.label for choice in self._choices if choice.ship_key == key), None)
            capacity = context.role.field(context.capacity_field()).value
            equipment = tr("équipement à prévoir") if vessel.equipment == "proposed" else tr("équipement observé")
            if vessel.source == "compatible_hangar":
                equipment = tr("présence du véhicule à vérifier")
            elif context.assignment in ship_roles.CARGO_ASSIGNMENTS and vessel.at:
                equipment = tr("équipement du {0}").format(_stamp(vessel.at))
            tools = sheet.ship_tool_labels(
                vessel.tool_counts, i18n.interface(), lambda key: terms.term("mining_tool", key, short=True)
            )
            vehicle = context.role.field("vehicle").value
            if vehicle:
                tools.append(
                    next((choice.label for choice in vehicles if choice.value == vehicle), tr("véhicule non proposé"))
                )
            item = QTreeWidgetItem(
                [
                    label or ship_name(model) or tr("modèle inconnu"),
                    context.role.field("pad").value or "?",
                    tr("{0} t").format(_number(capacity)) if capacity is not None else "?",
                    "\n".join([*tools, equipment]),
                ]
            )
            for column in (0, 3):
                item.setToolTip(column, item.text(column))
            self.fleet_table.addTopLevelItem(item)
        rows_height = sum(self.fleet_table.sizeHintForRow(i) for i in range(self.fleet_table.topLevelItemCount()))
        self.fleet_table.setFixedHeight(
            min(185, self.fleet_table.header().sizeHint().height() + rows_height + 2 * self.fleet_table.frameWidth())
        )
        self.fleet_button.setText(tr("Vaisseaux comparés ({0})").format(len({c.role.ship_key for c in options or ()})))

    def _automatic_title(self) -> str:
        if self.destination_cargo:
            return tr("Configuration déclarée") if self._declares_dimensions() else tr("Comparer ma flotte")
        if self.role in ("laser_mining", "planetary_mining"):
            return tr("Comparer ma flotte")
        return tr("Réglages de transport actuels")

    def _declares_dimensions(self) -> bool:
        for name in ("capacity", "pad"):
            try:
                value = self.fields[name].value()
            except ValueError:
                return True
            if value is not None and value.origin == "user":
                return True
        return False

    def _choice_changed(self, index: int) -> None:
        mode = self.mode.currentData()
        if index == 0 and mode in ("pinned", "follow_latest", "custom"):
            self.source_mode.setCurrentIndex(self.source_mode.findData("automatic"))
        elif self._chosen() is not None and mode in ("automatic", "custom"):
            previous = self.choice.blockSignals(True)
            self.choice.setCurrentIndex(0 if mode == "automatic" else self.choice.findData("custom"))
            self.choice.blockSignals(previous)
            self._choose_ship(index)
        else:
            self._change()

    def load(
        self,
        config: ship_roles.RoleConfig,
        choices: Sequence[ShipChoice],
        resolved: ship_roles.ResolvedRole | None,
        vehicles: tuple[VehicleChoice, ...] = (),
        automatic: ship_roles.ResolvedRole | None = None,
        fleet_options: Sequence[ship_roles.RoleEvaluationContext] | None = None,
    ) -> None:
        self._config = config
        self._received_cargo = self.destination_cargo
        self._choices = tuple(choices)
        self._retained_pin = None
        self._resolved = resolved
        self._automatic_role = automatic
        self.blockSignals(True)
        controls = (self.source_mode, self.mode, self.choice)
        previous = [control.blockSignals(True) for control in controls]
        try:
            self.mode.setCurrentIndex(self.mode.findData(config.mode))
            category = "automatic" if config.mode == "automatic" else "choose"
            self.source_mode.setCurrentIndex(self.source_mode.findData(category))
            self._active_mode = config.mode
            self._manual_mode = None if config.mode == "automatic" else config.mode
            self._drafts.clear()
            self.choice.clear()
            self.choice.addItem(self._automatic_title(), None)
            for index, choice in enumerate(self._choices):
                title = choice.label
                self.choice.addItem(title, index)
            exact = next(
                (
                    index + 1
                    for index, choice in enumerate(self._choices)
                    if choice.ship_key == config.ship_key
                    and (
                        config.mode != "pinned"
                        or choice.reference is not None
                        and config.loadout_reference is not None
                        and choice.reference.source_key == config.loadout_reference.source_key
                    )
                ),
                None,
            )
            if exact is None and config.ship_key is not None:
                if self._pin_received():
                    native = next((item for item in self._choices if item.ship_key == config.ship_key), None)
                    label = native.label if native is not None else tr(MODE_LABELS["pinned"])
                    self._retained_pin = ShipChoice(config.ship_key, label, config.loadout_reference)
                    title = tr("{0} · équipement du {1}").format(label, _stamp(config.loadout_reference.timestamp))
                    self.choice.addItem(title, "received_pin")
                else:
                    self.choice.addItem(tr("Référence sélectionnée introuvable"), "unavailable")
                exact = self.choice.count() - 1
            self.choice.setCurrentIndex(exact or 0)
            overrides = dict(config.overrides)
            for name, field in self.fields.items():
                if isinstance(field, _VehicleField):
                    field.receive_choices(vehicles)
                saved = overrides.get(name)
                if (
                    self.destination_cargo
                    and config.mode in ("follow_latest", "pinned")
                    and name in ("capacity", "pad")
                    and saved
                    and saved.origin == "legacy"
                ):
                    saved = None
                field.load(saved, self._automatic_field(name))
        finally:
            for control, state in zip(controls, previous, strict=True):
                control.blockSignals(state)
            self.blockSignals(False)
        self.set_fleet_options(fleet_options, vehicles)
        self._sync()

    def _save_draft(self, mode: str | None) -> None:
        """Keep raw values, even invalid or partially typed, across base changes."""
        fields = {}
        for name, field in self.fields.items():
            if isinstance(field, _MethodsField):
                payload = tuple((key, box.isChecked()) for key, box in field.boxes.items())
            elif isinstance(field, _VehicleField):
                payload = field.combo.currentData()
            else:
                payload = (field.edit.text(), field.pad.currentData())
            fields[name] = (field.mode.currentData(), payload, field._original)
        self._drafts[mode] = (self.choice.currentData(), fields)

    def _restore_draft(self, draft: tuple[Any, ...]) -> None:
        choice, fields = draft
        controls = [self.choice]
        for field in self.fields.values():
            controls.append(field.mode)
            if isinstance(field, _MethodsField):
                controls.extend(field.boxes.values())
            elif isinstance(field, _VehicleField):
                controls.append(field.combo)
            else:
                controls.extend((field.edit, field.pad))
        previous = [control.blockSignals(True) for control in controls]
        try:
            self.choice.setCurrentIndex(max(0, self.choice.findData(choice)))
            for name, (origin, payload, original) in fields.items():
                field = self.fields[name]
                field._original = original
                field.mode.setCurrentIndex(field.mode.findData(origin))
                if isinstance(field, _MethodsField):
                    for key, checked in payload:
                        field.boxes[key].setChecked(checked)
                elif isinstance(field, _VehicleField):
                    # A newer choice list may no longer contain this draft.
                    # _populate keeps an unavailable value as an opaque item.
                    field._populate(payload)
                else:
                    text, pad = payload
                    field.edit.setText(text)
                    field.pad.setCurrentIndex(max(0, field.pad.findData(pad)))
        finally:
            for control, old in zip(controls, previous, strict=True):
                control.blockSignals(old)

    def _select_mode(self, mode: str | None, choice_index: int | None = None) -> None:
        if self._switching:
            return
        self._switching = True
        try:
            if mode != self._active_mode:
                self._save_draft(self._active_mode)
                if mode in self._drafts:
                    self._restore_draft(self._drafts[mode])
                elif mode in ("follow_latest", "pinned"):
                    previous = self.choice.blockSignals(True)
                    self.choice.setCurrentIndex(-1)
                    self.choice.blockSignals(previous)
                    for name, field in self.fields.items():
                        old = dict(self._config.overrides).get(name)
                        if old is not None and old.origin == "legacy":
                            field.load(None, ship_roles.EvidenceValue())
                elif mode == "automatic":
                    previous = self.choice.blockSignals(True)
                    self.choice.setCurrentIndex(0)
                    self.choice.blockSignals(previous)
            self._active_mode = mode
            if choice_index is not None:
                previous = self.choice.blockSignals(True)
                self.choice.setCurrentIndex(choice_index)
                self.choice.blockSignals(previous)
            if mode is not None and mode != "automatic":
                self._manual_mode = mode
            previous = self.mode.blockSignals(True)
            self.mode.setCurrentIndex(self.mode.findData(mode) if mode is not None else -1)
            self.mode.blockSignals(previous)
            self._sync()
        finally:
            self._switching = False
        self.changed.emit()

    def _source_changed(self, *_args: Any) -> None:
        if not self._switching:
            self._select_mode("automatic" if self.source_mode.currentData() == "automatic" else self._manual_mode)

    def _choose_ship(self, index: int | None = None) -> None:
        """Open the follow-ship draft without choosing a ship or writing it."""
        previous = self.source_mode.blockSignals(True)
        self.source_mode.setCurrentIndex(self.source_mode.findData("choose"))
        self.source_mode.blockSignals(previous)
        self._select_mode("follow_latest", index if type(index) is int else None)
        self.choice.setFocus(Qt.FocusReason.OtherFocusReason)

    def _mode_changed(self, *_args: Any) -> None:
        if self._switching:
            return
        mode = self.mode.currentData()
        previous = self.source_mode.blockSignals(True)
        self.source_mode.setCurrentIndex(self.source_mode.findData("automatic" if mode == "automatic" else "choose"))
        self.source_mode.blockSignals(previous)
        self._select_mode(mode)

    def _pin_received(self) -> bool:
        """A bounded latest-choice page does not disprove an exact admitted pin."""
        config, received = self._config, self._resolved
        return bool(
            config.mode == "pinned"
            and config.ship_key is not None
            and config.loadout_reference is not None
            and received is not None
            and received.role == config.role
            and received.mode == "pinned"
            and received.ship_key == config.ship_key
            and received.reference is not None
            and received.reference.source_key == config.loadout_reference.source_key
            and "configuration_unavailable" not in received.reasons
        )

    def _chosen(self) -> ShipChoice | None:
        current = self.choice.currentData()
        if type(current) is int and 0 <= current < len(self._choices):
            return self._choices[current]
        return self._retained_pin if current == "received_pin" else None

    def _automatic_field(self, name: str) -> ship_roles.EvidenceValue:
        received, effective = self._automatic_role, self._resolved
        if (
            received is not None
            and effective is not None
            and (
                received.role == effective.role
                and received.mode == effective.mode
                and received.ship_key == effective.ship_key
                and (received.reference.source_key if received.reference else None)
                == (effective.reference.source_key if effective.reference else None)
            )
        ):
            return received.field(name)
        if effective is not None and name not in dict(self._config.overrides):
            return effective.field(name)
        return ship_roles.EvidenceValue()

    def _sync(self) -> None:
        mode = self.mode.currentData()
        manual = self.source_mode.currentData() == "choose"
        self.mode.setVisible(manual)
        self.mode_caption.setVisible(manual)
        self.choose_ship_button.setVisible(mode not in ("follow_latest", "pinned"))
        self.choose_ship_button.setEnabled(self._fleet_available)
        special = self.choice.findData("custom")
        previous = self.choice.blockSignals(True)
        if mode == "custom":
            if special == -1:
                self.choice.addItem(tr(MODE_LABELS["custom"]), "custom")
            self.choice.setCurrentIndex(self.choice.findData("custom"))
        elif special >= 0:
            self.choice.removeItem(special)
        self.choice.blockSignals(previous)
        self.choice.setVisible(mode is not None)
        self.choice_caption.setVisible(not self.choice.isHidden())
        self.choice.setEnabled(self._fleet_available)
        current = self.choice.currentData()
        choice = self._chosen()
        declared_cargo = self.destination_cargo and self._declares_dimensions()
        compares = (self.destination_cargo and not declared_cargo) or self.role in ("laser_mining", "planetary_mining")
        self.choice.setItemText(0, self._automatic_title())
        fleet_visible = compares and mode == "automatic" and bool(self._fleet_options)
        self.fleet_button.setVisible(fleet_visible)
        self.fleet_table.setVisible(fleet_visible and self.fleet_button.isChecked())
        same_identity = mode == self._config.mode and (
            mode in ("automatic", "custom")
            or choice is not None
            and choice.ship_key == self._config.ship_key
            and (
                mode != "pinned"
                or choice.reference is not None
                and self._config.loadout_reference is not None
                and choice.reference.source_key == self._config.loadout_reference.source_key
            )
            or current == "unavailable"
        )
        comparison = compares and mode == "automatic" and self._fleet_options is not None
        for name, field in self.fields.items():
            self.parameters.setRowVisible(field, not comparison or name not in ("capacity", "pad", "vehicle"))
            field._automatic = self._automatic_field(name) if same_identity else ship_roles.EvidenceValue()
            if choice and mode in ("follow_latest", "pinned") and field._automatic.value is None:
                methods = (
                    (("planetary",) if choice.vehicle else None) if self.role == "planetary_mining" else choice.methods
                )
                fact = {
                    "capacity": choice.capacity,
                    "pad": choice.pad,
                    "methods": methods,
                    "vehicle": choice.vehicle,
                }.get(name)
                if fact is not None and (choice.reference or name == "pad") and current != "received_pin":
                    proposed = (
                        choice.vehicle_proposed and self.role == "planetary_mining" and name in ("methods", "vehicle")
                    )
                    field._automatic = ship_roles.EvidenceValue(
                        fact,
                        "documented" if name == "pad" else "estimated" if proposed else "observed",
                        at=choice.reference.timestamp if choice.reference else None,
                        reference=choice.reference,
                        source="hull_size" if name == "pad" else "compatible_hangar" if proposed else "Loadout",
                    )
            field._sync()
        if mode is None:
            text = tr("Choisis une configuration ou saisis les valeurs.")
        elif mode in ("follow_latest", "pinned") and current == "unavailable":
            text = tr("Cette référence n'est pas reçue. Aucun autre vaisseau ne la remplace automatiquement.")
        elif mode == "pinned" and (choice is None or choice.reference is None):
            text = tr("Choisis un équipement daté pour garder cette configuration.")
        elif mode == "pinned":
            text = " · ".join(
                (
                    tr("Équipement conservé du {0} ; disponibilité actuelle à vérifier.").format(
                        _stamp(choice.reference.timestamp)
                    ),
                    self._ship_preview(choice, include_date=False),
                )
            )
        elif mode == "follow_latest":
            text = (
                (
                    tr("Choisis un vaisseau ; ses champs automatiques suivent son dernier équipement reçu.")
                    if self._choices
                    else tr("Aucun vaisseau reçu à proposer pour le moment.")
                )
                if choice is None
                else self._ship_preview(choice)
            )
        elif mode == "custom":
            text = tr("Configuration déclarée : les valeurs inconnues restent inconnues.")
        elif declared_cargo:
            text = tr("La soute ou le pad déclaré définit cette configuration de transport.")
        elif compares:
            if self._fleet_options == ():
                text = tr("Aucun montage compatible reçu pour cette activité.")
            elif not self._fleet_available:
                text = tr("Flotte indisponible. Le classement utilise les valeurs de référence disponibles.")
            elif not self._choices:
                text = tr("Flotte vide. Le classement utilise les valeurs de référence disponibles.")
            elif self._fleet_options is None and (
                self._config.mode != "automatic"
                or self.destination_cargo
                and (not self._received_cargo or self._config.declares_cargo_dimensions)
            ):
                text = tr("La flotte sera comparée au prochain calcul après application.")
            elif self.destination_cargo:
                text = (
                    tr("La fiche de chaque système compare les vaisseaux de transport selon leur soute et leur pad.")
                    if self._fleet_options
                    else tr(
                        "Aucune soute de la flotte n'est reçue pour ce rôle. Le profil de transport sert de référence."
                    )
                )
            elif self._fleet_options is None:
                text = tr(
                    "Équipement ou soute à vérifier. En attendant, le classement utilise les références de minage"
                    " disponibles dans tes journaux et ton profil."
                )
            else:
                text = tr(
                    "Chaque système indique le meilleur vaisseau. Ouvre « {0} » dans sa fiche pour comparer les autres."
                ).format(tr(present.FACET_LABELS["mining"]))
        elif self._config.mode == "automatic":
            text = tr("Utilise les réglages et observations historiques ; leur provenance peut varier selon le champ.")
        else:
            text = tr(
                "Après application, utilisera les réglages et observations historiques ;"
                " leurs valeurs restent inconnues avant réception."
            )
        self.reference.setText(text)
        try:
            capacity, reserves = self.fields["capacity"].effective(), self.fields["reserves"].effective()
            value = (
                capacity - reserves if capacity is not None and reserves is not None and reserves <= capacity else None
            )
        except ValueError:
            value = None
        self.useful.setVisible(not comparison)
        if (
            mode in ("pinned", "follow_latest")
            and value is None
            and choice
            and self.fields["capacity"]._automatic.value is not None
            and self.fields["reserves"].mode.currentData() == "automatic"
            and self.fields["reserves"]._automatic.value is None
            and self.fields["capacity"].mode.currentData() == "automatic"
            and (self.role in ("laser_mining", "planetary_mining") or self.destination_cargo)
        ):
            self.useful.setText(tr("Soute entière utilisée · aucune réserve déclarée"))
        else:
            self.useful.setText(tr("Capacité utile : {0} t").format(_number(value)))

    def _ship_preview(self, choice: ShipChoice, *, include_date: bool = True) -> str:
        try:
            capacity = self.fields["capacity"].effective()
            pad = self.fields["pad"].effective()
        except ValueError:
            return tr("Paramètres à vérifier")
        facts = [
            tr("{0} t").format(_number(capacity)) if capacity is not None else tr("soute inconnue"),
            tr("pad {0}").format(pad) if pad else tr("pad inconnu"),
        ]
        if "methods" in self.fields:
            methods = self.fields["methods"].effective()
            if methods is None:
                facts.append(tr("méthodes de minage inconnues"))
            elif methods:
                facts.append(", ".join(present.method_name(method) for method in methods))
            else:
                facts.append(tr("aucune méthode de minage disponible"))
            if (
                self.role == "planetary_mining"
                and self.fields["vehicle"].mode.currentData() == "automatic"
                and self.fields["vehicle"]._automatic.source == "compatible_hangar"
            ):
                facts.append(tr("présence du véhicule à vérifier"))
        if include_date and choice.reference:
            facts.append(tr("équipement du {0}").format(_stamp(choice.reference.timestamp)))
        return " · ".join(facts)

    def _change(self, *_args: Any) -> None:
        self._sync()
        self.changed.emit()

    def value(self) -> ship_roles.RoleConfig:
        mode = self.mode.currentData()
        if mode is None:
            raise ValueError("configuration")
        key, reference = self._config.ship_key, self._config.loadout_reference
        current = self.choice.currentData()
        choice = self._chosen()
        if choice is not None:
            key, reference = choice.ship_key, choice.reference
        elif current != "unavailable":
            key, reference = None, None
        if mode == "automatic":
            key, reference = None, None
        elif mode == "custom":
            key = self._config.ship_key if self._config.mode == "custom" else None
            reference = None
        elif mode != "pinned":
            reference = None
        if mode in ("follow_latest", "pinned") and key is None or mode == "pinned" and reference is None:
            raise ValueError("configuration")
        overrides = {name: value for name, value in self._config.overrides if name not in self.fields}
        for name, field in self.fields.items():
            value = field.value()
            if value is not None:
                overrides[name] = value
            elif (
                self.destination_cargo
                and mode == self._config.mode
                and mode in ("pinned", "follow_latest")
                and key == self._config.ship_key
                and name in ("capacity", "pad")
            ):
                saved = dict(self._config.overrides).get(name)
                if saved and saved.origin == "legacy":
                    # Another activity (rare goods) may still use the stored
                    # legacy value. Merely opening the transport editor keeps it.
                    overrides[name] = saved
        capacity, reserves = self.fields["capacity"].effective(), self.fields["reserves"].effective()
        compared = mode == "automatic" and self._fleet_options is not None
        if not compared and capacity is not None and reserves is not None and reserves > capacity:
            raise ValueError("reserves")
        if (mode, key, reference) == (
            self._config.mode,
            self._config.ship_key,
            self._config.loadout_reference,
        ) and overrides == dict(self._config.overrides):
            return self._config
        return ship_roles.RoleConfig(self.role, mode, key, reference, tuple(overrides.items()))

    def summary(self) -> str:
        mode = self.mode.currentData()
        if mode == "automatic":
            return self._automatic_title()
        if mode is None:
            return tr("Configuration à choisir")
        return (
            tr("{0} · {1}").format(tr(MODE_LABELS[mode]), self.choice.currentText())
            if mode in ("follow_latest", "pinned")
            else tr(MODE_LABELS[mode])
        )


class ShipRolesForm(WrappingWidget):
    """Edit a supplied role block; the host alone owns placement and durable writes."""

    applied = Signal(object)
    cancelled = Signal()
    changed = Signal()
    _settled = Signal(int, bool, str)

    def __init__(self, apply: Apply, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._apply = apply
        self._document = ship_roles.RoleDocument()
        self._choices: tuple[ShipChoice, ...] = ()
        self._vehicles: tuple[VehicleChoice, ...] = ()
        self._resolved: Mapping[str, ship_roles.ResolvedRole] = {}
        self._automatic: Mapping[str, ship_roles.ResolvedRole] = {}
        self._fleet_options: Mapping[str, Sequence[ship_roles.RoleEvaluationContext]] = {}
        self._pending = False
        self._editable = True
        self._token = 0
        self._loading = False
        self._dirty = False
        self._submitted: ship_roles.RoleDocument | None = None
        self.setMaximumWidth(760)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.message = _label("")
        layout.addWidget(self.message)
        self.body = QWidget()
        column = QVBoxLayout(self.body)
        column.setContentsMargins(0, 0, 0, 0)
        overview = QGridLayout()
        overview.setColumnStretch(1, 1)
        for index, text in enumerate((tr("Activité"), tr("Vaisseau utilisé"))):
            label = _label(text)
            theme.set_font(label, "body", bold=True)
            overview.addWidget(label, 0, index)
        column.addLayout(overview)
        self.buttons: dict[str, QPushButton] = {}
        self.summaries: dict[str, WrapLabel] = {}
        self.roles: dict[str, _Role] = {}
        for row, key in enumerate(ship_roles.ROLE_KEYS, 1):
            button = QPushButton(tr(ROLE_LABELS[key]))
            button.setObjectName("rolePicker")
            button.setCheckable(True)
            button.clicked.connect(lambda checked, role=key: self.open_role(role if checked else None))
            self.buttons[key] = button
            overview.addWidget(button, row, 0)
            summary = _label("")
            self.summaries[key] = summary
            overview.addWidget(summary, row, 1)
            role = _Role(key)
            role.changed.connect(self._changed)
            self.roles[key] = role
            column.addWidget(role)
        layout.addWidget(self.body)
        self.assignments_button = _disclosure(tr("Affectations cargo (3)"))
        self.assignments_body = QWidget()
        assignment_form = QFormLayout(self.assignments_body)
        assignment_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.assignment_boxes: dict[str, QComboBox] = {}
        self.assignment_labels: dict[str, WrapLabel] = {}
        for assignment, activity in (
            ("power_transport", "transport_power_commodities"),
            ("flood", "flood_markets"),
            ("rare_goods", "sell_rare_goods"),
        ):
            box = QComboBox()
            for key in ship_roles.ASSIGNMENTS[assignment]:
                box.addItem(tr(ROLE_LABELS[key]), key)
            box.setAccessibleName(terms.term("activity", activity))
            box.currentIndexChanged.connect(self._changed)
            self.assignment_boxes[assignment] = box
            caption = _label(terms.term("activity", activity))
            caption.setBuddy(box)
            self.assignment_labels[assignment] = caption
            assignment_form.addRow(caption, box)
        self.assignments_body.hide()
        self.assignments_button.toggled.connect(self.assignments_body.setVisible)
        layout.addWidget(self.assignments_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.assignments_body)
        self.circuit_notice = _label(
            tr(
                "L'affectation rare s'applique lorsque la source Configuration future est choisie dans la boucle. "
                "Le combat conserve le choix de session."
            )
        )
        assignment_form.addRow(self.circuit_notice)
        actions = QHBoxLayout()
        self.cancel_button = QPushButton(tr("Annuler"))
        self.cancel_button.clicked.connect(self.cancel)
        self.apply_button = QPushButton(tr("Appliquer"))
        self.apply_button.clicked.connect(self.apply)
        actions.addStretch(1)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.apply_button)
        layout.addLayout(actions)
        self._settled.connect(self._finish)
        self.load(ship_roles.RoleDocument())
        self.open_role("laser_mining")
        self.restyle()

    def restyle(self) -> None:
        accent = theme.color("accent")
        self.setStyleSheet(
            theme.frame_style("shipRoleDetails", accent, hover=False)
            + " QPushButton#rolePicker { text-align: left; padding: 3px 8px; }"
            + f" QPushButton#rolePicker:checked {{ color: {accent}; border: 1px solid {accent}; font-weight: 600; }}"
        )
        self.message.setStyleSheet(theme.muted_style())

    def _feedback(self, text: str) -> None:
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def load(
        self,
        document: ship_roles.RoleDocument,
        *,
        choices: Sequence[ShipChoice] = (),
        resolved: Mapping[str, ship_roles.ResolvedRole] | None = None,
        automatic: Mapping[str, ship_roles.ResolvedRole] | None = None,
        fleet_options: Mapping[str, Sequence[ship_roles.RoleEvaluationContext]] | None = None,
        vehicle_choices: Sequence[VehicleChoice] | None = None,
    ) -> bool:
        """Receive a block without writing or overwriting a pending submission."""
        if self._pending:
            return False
        if self._dirty:
            self._feedback(tr("De nouvelles données sont disponibles. Tes modifications sont conservées."))
            return False
        vehicles = self._vehicles if vehicle_choices is None else _vehicle_choices(vehicle_choices)
        self._token += 1
        self._document = document
        self._choices = tuple(choices[:MAX_CHOICES])
        self._vehicles = vehicles
        self._resolved = dict(resolved or {})
        self._automatic = dict(automatic or {})
        self._fleet_options = dict(fleet_options or {})
        self._editable = document.status in ("absent", "valid")
        if document.status == "valid":
            try:
                ship_roles.dump_roles(document)
            except (TypeError, ValueError):
                self._editable = False
        self.body.setEnabled(self._editable)
        self.body.setVisible(self._editable)
        self.assignments_button.setEnabled(self._editable)
        self.assignments_body.setEnabled(self._editable)
        self.apply_button.setEnabled(self._editable)
        if not self._editable:
            self._feedback(tr("Ces réglages ne peuvent pas être lus. Le contenu conservé n'est pas remplacé."))
            return True
        self._loading = True
        try:
            configs = {config.role: config for config in document.roles}
            assignments = dict(document.assignments)
            cargo_roles = {assignments.get(key, ship_roles.ASSIGNMENTS[key][0]) for key in ship_roles.CARGO_ASSIGNMENTS}
            for key, role in self.roles.items():
                role.destination_cargo = key in cargo_roles
                role.load(
                    configs.get(key, ship_roles.RoleConfig(key)),
                    self._choices,
                    self._resolved.get(key),
                    vehicles,
                    self._automatic.get(key),
                    self._fleet_options.get(key),
                )
                self.summaries[key].setText(role.summary())
            for key, box in self.assignment_boxes.items():
                box.setCurrentIndex(box.findData(assignments.get(key, ship_roles.ASSIGNMENTS[key][0])))
        finally:
            self._loading = False
        self._dirty = False
        self._feedback(tr("Choix limités aux 100 premières références reçues.") if len(choices) > MAX_CHOICES else "")
        return True

    def open_role(self, key: str | None) -> None:
        for role_key, role in self.roles.items():
            role.setVisible(role_key == key)
            previous = self.buttons[role_key].blockSignals(True)
            self.buttons[role_key].setChecked(role_key == key)
            self.buttons[role_key].blockSignals(previous)

    def relabel(self, *, vehicle_choices: Sequence[VehicleChoice] | None = None) -> None:
        """Relabel supplied terms without replacing the draft or its declared keys."""
        vehicles = self._vehicles if vehicle_choices is None else _vehicle_choices(vehicle_choices)
        self._vehicles = vehicles
        for role in self.roles.values():
            role.set_fleet_options(role._fleet_options, vehicles)
            for field in role.fields.values():
                if isinstance(field, _MethodsField):
                    field.relabel()
                elif isinstance(field, _VehicleField):
                    field.receive_choices(vehicles)
        for assignment, activity in (
            ("power_transport", "transport_power_commodities"),
            ("flood", "flood_markets"),
            ("rare_goods", "sell_rare_goods"),
        ):
            text = terms.term("activity", activity)
            self.assignment_labels[assignment].setText(text)
            self.assignment_boxes[assignment].setAccessibleName(text)

    def values(self) -> ship_roles.RoleDocument:
        """Validate the draft without normalising an unreadable saved document."""
        if not self._editable:
            raise ValueError("document_unreadable")
        assignments = dict(
            self._document.assignments or tuple((key, values[0]) for key, values in ship_roles.ASSIGNMENTS.items())
        )
        assignments.update({key: box.currentData() for key, box in self.assignment_boxes.items()})
        document = ship_roles.RoleDocument(
            status="valid",
            roles=tuple(role.value() for role in self.roles.values()),
            assignments=tuple(assignments.items()),
        )
        ship_roles.dump_roles(document)
        return document

    def _changed(self, *_args: Any) -> None:
        if self._loading:
            return
        self._dirty = True
        cargo_roles = {self.assignment_boxes[key].currentData() for key in ship_roles.CARGO_ASSIGNMENTS}
        for key, role in self.roles.items():
            if role.destination_cargo != (key in cargo_roles):
                role.destination_cargo = key in cargo_roles
                role._sync()
            self.summaries[key].setText(role.summary())
        self._feedback(tr("Modifications non appliquées."))
        self.changed.emit()

    def reveal_error(self, error: ValueError) -> QWidget | None:
        """Reveal and focus the first invalid control without submitting another write."""
        field = str(error)
        self._feedback(
            tr("Vérifie {0} : renseigne une valeur valide ou choisis Inconnu.").format(tr(FIELD_LABELS[field]))
            if field in FIELD_LABELS
            else tr("Vérifie la configuration et sa référence avant d'appliquer.")
        )
        for key, role in self.roles.items():
            try:
                role.value()
            except ValueError:
                self.open_role(key)
                role.advanced.setChecked(field in role.fields or role.mode.currentData() is None)
                target: QWidget = role.mode if role.mode.currentData() is None else role.choice
                if field in role.fields:
                    control = role.fields[field]
                    target = control.mode
                    if control.mode.currentData() == "user":
                        if isinstance(control, _VehicleField):
                            target = control.combo
                        elif isinstance(control, _MethodsField):
                            target = control.mode
                        elif control.name == "pad":
                            target = control.pad
                        else:
                            target = control.edit
                target.setFocus(Qt.FocusReason.OtherFocusReason)
                return target
        return None

    def apply(self) -> None:
        if self._pending or not self._editable:
            return
        try:
            document = self.values()
        except ValueError as error:
            self.reveal_error(error)
            return
        self._pending = True
        self._token += 1
        token = self._token
        self._submitted = document
        self.body.setEnabled(False)
        self.assignments_body.setEnabled(False)
        self.assignments_button.setEnabled(False)
        self.apply_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self._feedback(tr("Enregistrement en cours…"))

        def finish(committed: bool, message: str | None = None) -> None:
            try:
                self._settled.emit(token, committed is True, message or "")
            except RuntimeError:
                pass  # The host may already have destroyed this inactive editor.

        try:
            self._apply(document, finish)
        except Exception:
            finish(False)

    def _finish(self, token: int, committed: bool, message: str) -> None:
        if token != self._token or not self._pending:
            return
        self._pending = False
        self.body.setEnabled(self._editable)
        self.assignments_body.setEnabled(self._editable)
        self.assignments_button.setEnabled(self._editable)
        self.apply_button.setEnabled(self._editable)
        self.cancel_button.setEnabled(True)
        if committed:
            self._document = self._submitted or self._document
            self._dirty = False
            self._feedback(tr("Réglages enregistrés."))
            self.applied.emit(self._document)
        else:
            self._feedback(message or tr("Enregistrement impossible. Tes modifications sont conservées."))
        self._submitted = None

    def accept_document(self, document: ship_roles.RoleDocument) -> None:
        """Accept the host's durable receipt and retain only matching observed profiles."""
        self._dirty = False
        configs = {role.role: role for role in document.roles}

        def matching(role: ship_roles.ResolvedRole) -> bool:
            config = configs.get(role.role)
            return (
                config is not None
                and (config.mode, config.ship_key) == (role.mode, role.ship_key)
                and (config.mode != "pinned" or config.loadout_reference == role.reference)
            )

        self.load(
            document,
            choices=self._choices,
            fleet_options=self._fleet_options,
            automatic={key: role for key, role in self._automatic.items() if matching(role)},
            resolved={key: role for key, role in self._resolved.items() if matching(role)},
        )

    def cancel(self) -> None:
        if self._pending:
            return
        self._dirty = False
        self.load(
            self._document,
            choices=self._choices,
            resolved=self._resolved,
            automatic=self._automatic,
            fleet_options=self._fleet_options,
        )
        self.cancelled.emit()

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            event.accept()
        elif event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self.apply()
            event.accept()
        else:
            super().keyPressEvent(event)
