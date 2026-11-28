# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Choose a private advice ship from already received, bounded fleet values."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QComboBox, QFormLayout, QSizePolicy, QVBoxLayout, QWidget

from emerit.app.fit import WrapLabel, WrappingWidget
from emerit.catalog import ship_name
from emerit.combat_present import _number, _stamp
from emerit.i18n import tr

SelectionKey = tuple[str, str, int, str]
MAX_SHIPS = 100


def _key(value: Any) -> SelectionKey | None:
    """Accept only the native plain identity, including the valid ship ID zero."""
    if type(value) not in (tuple, list) or len(value) != 4:
        return None
    dataset, scope, ship_id, continuity = value
    if (
        not all(type(item) is str and item for item in (dataset, scope, continuity))
        or type(ship_id) is not int
        or ship_id < 0
    ):
        return None
    return dataset, scope, ship_id, continuity


def _name(ship: Mapping[str, Any]) -> str:
    """Compose received names as plain text, using the existing model owner."""
    model = ship_name(ship.get("model")) or tr("Modèle inconnu")
    name = ship.get("name")
    ident = ship.get("ident")
    parts = [str(name), model] if isinstance(name, str) and name.strip() else [model]
    if isinstance(ident, str) and ident.strip():
        parts.append(ident)
    return " · ".join(dict.fromkeys(parts))


class FleetSelector(WrappingWidget):
    """Show one shared calculation choice without reading fleet payloads or SQL."""

    def __init__(self, change: Callable[[SelectionKey | None], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._change = change
        self._snapshot: Mapping[str, Any] = {}
        self._keys: list[Any] = []
        self._rows: list[Mapping[str, Any]] = []
        self._selection_key: Any = None
        self._loading = False
        self._failed = False
        self._rare_source = "session"
        self._limited = False
        self._unavailable_index: int | None = None
        self._items: list[tuple[str, Any]] = []
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 6)
        column.setSpacing(4)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.label = WrapLabel(tr("Vaisseau pour les estimations"))
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.combo = QComboBox()
        self.combo.setAccessibleName(self.label.text())
        self.combo.setMinimumWidth(0)
        self.combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumContentsLength(20)
        self.combo.setMaxVisibleItems(12)
        self.label.setBuddy(self.combo)
        form.addRow(self.label, self.combo)
        column.addLayout(form)
        self.scope = WrapLabel(tr("Ce choix modifie les estimations rares et combat de toutes les fiches."))
        self.scope.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(self.scope)
        self.context = WrapLabel()
        self.context.setTextFormat(Qt.TextFormat.PlainText)
        self.context.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        column.addWidget(self.context)
        self.notice = WrapLabel()
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(self.notice)
        self.combo.currentIndexChanged.connect(self._changed)
        self.receive({}, None)

    def receive(
        self,
        snapshot: Mapping[str, Any] | None,
        selection_key: SelectionKey | None,
        *,
        loading: bool = False,
        rare_source: str = "session",
        failed: bool = False,
    ) -> None:
        """Receive an admitted selection; initial default and updates never emit writes."""
        if snapshot is not None:
            self._snapshot = snapshot
        self._selection_key = _key(selection_key) or selection_key
        self._loading = loading
        self._failed = failed
        self._rare_source = rare_source
        self.scope.setText(
            tr("Combat : ce choix · boucle rare : configuration future.")
            if rare_source == "role"
            else tr("Ce choix modifie les estimations rares et combat de toutes les fiches.")
        )
        rows = []
        seen: set[SelectionKey] = set()
        raw_rows = self._snapshot.get("ships") or []
        self._limited = len(raw_rows) > MAX_SHIPS
        for row in raw_rows[: MAX_SHIPS + 1]:
            if not isinstance(row, Mapping):
                self._limited = True
                continue
            key = _key(row.get("key"))
            if key is None or key in seen:
                self._limited = True
                continue
            seen.add(key)
            if row.get("ownership") != "sold":
                rows.append(row)
        rows = rows[:MAX_SHIPS]
        # Keep a received effective ship selectable even when a page omits it.
        selected = self._snapshot.get("selected") or {}
        selected_ship = selected.get("ship") or {}
        selected_key = _key(selected_ship.get("key"))
        if (
            selected_key is not None
            and selected_ship.get("ownership") != "sold"
            and selected_key not in {_key(row.get("key")) for row in rows}
            and selected_key == (self._selection_key or _key(self._snapshot.get("current_key")))
        ):
            if len(rows) == MAX_SHIPS:
                rows.pop()
                self._limited = True
            rows.append(selected_ship)
        self._rows = rows
        labels = [_name(row) for row in rows]
        counts = Counter(labels)
        items: list[tuple[str, Any]] = [(tr("Vaisseau en cours — automatique"), None)]
        repeats: Counter[str] = Counter()
        for row, label in zip(rows, labels, strict=True):
            if counts[label] > 1:
                repeats[label] += 1
                label = tr("{0} · exemplaire {1}").format(label, _number(repeats[label]))
            items.append((label, _key(row.get("key"))))
        self._unavailable_index = None
        if self._selection_key is not None and not any(key == self._selection_key for _, key in items):
            self._unavailable_index = len(items)
            items.append((tr("Vaisseau sélectionné indisponible"), self._selection_key))
        previous = self.combo.blockSignals(True)
        try:
            if items != self._items:
                self.combo.clear()
                for label, key in items:
                    self.combo.addItem(label, key)
                self._items = items
            self._keys = [key for _, key in items]
            model = self.combo.model()
            if isinstance(model, QStandardItemModel):
                for index in range(len(items)):
                    model.item(index).setEnabled(index != self._unavailable_index)
            self.combo.setCurrentIndex(self._keys.index(self._selection_key))
        finally:
            self.combo.blockSignals(previous)
        self._render_context()

    def _changed(self, index: int) -> None:
        if index < 0 or index >= len(self._keys) or index == self._unavailable_index:
            return
        self._selection_key = self._keys[index]
        self._loading = True
        self._render_context()
        self._change(self._selection_key)

    def _render_context(self) -> None:
        desired = self._selection_key or _key(self._snapshot.get("current_key"))
        selected = self._snapshot.get("selected") or {}
        effective = selected.get("ship") or {}
        row = next((item for item in self._rows if _key(item.get("key")) == desired), None)
        if row is None and _key(effective.get("key")) == desired:
            row = effective
        received = (
            desired is not None and _key(effective.get("key")) == desired and selected.get("status") == "received"
        )
        lines = []
        if row:
            label = next((text for text, key in self._items if key == desired), _name(row))
            unavailable_choice = self._unavailable_index is not None and desired == self._selection_key
            lines.append(_name(row) if unavailable_choice else label)
            unavailable = row.get("ownership") == "sold" or (
                _key(effective.get("key")) == desired and selected.get("status") == "unavailable"
            )
            if unavailable:
                lines.append(tr("Ce vaisseau n'est plus disponible dans la flotte reçue. Choisis un autre vaisseau."))
            elif received:
                capacity = selected.get("capacity")
                lines.append(
                    tr("Capacité de soute inconnue · équipement reçu le {0}.").format(_stamp(selected.get("at")))
                    if capacity is None
                    else tr("Soute totale : {0} t · équipement reçu le {1}.").format(
                        _number(capacity), _stamp(selected.get("at"))
                    )
                )
            else:
                lines.append(tr("Équipement de ce vaisseau pas encore reçu."))
            if not unavailable and desired != _key(self._snapshot.get("current_key")):
                lines.append(tr("Chargement de ce vaisseau inconnu ; sa soute courante n'est pas supposée vide."))
        elif self._selection_key is None:
            lines.append(tr("Vaisseau courant pas encore identifié dans les journaux reçus."))
        else:
            lines.append(tr("Ce vaisseau n'est plus disponible dans la flotte reçue. Choisis un autre vaisseau."))
        lines.append(tr("Inventaire reçu le {0}.").format(_stamp(self._snapshot.get("inventory_at"))))
        self.context.setText("\n".join(lines))
        notices = []
        if self._loading and not self._failed:
            notices.append(tr("Actualisation de la flotte… Les faits conservés gardent leur date."))
        if self._limited:
            notices.append(tr("Liste limitée à 100 vaisseaux ; certaines coques ne sont pas proposées."))
        if self._snapshot.get("complete") is not True:
            notices.append(tr("Liste partielle : les vaisseaux absents ne sont pas présumés vendus."))
        if "identity_unknown" in (self._snapshot.get("reasons") or []):
            notices.append(tr("Identité du joueur pas encore établie par les journaux reçus."))
        if self._snapshot.get("mode") == "Operation":
            notices.append(tr("Équipement observé en opération ; possession dans la galaxie principale non confirmée."))
        if self._failed or self._snapshot.get("status") == "error":
            notices.append(tr("Lecture de la flotte indisponible. Les faits conservés ne sont pas actualisés."))
        self.notice.setText("\n".join(notices))
        self.notice.setVisible(bool(notices))
