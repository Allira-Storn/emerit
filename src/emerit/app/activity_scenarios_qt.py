# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native, session-only scenario entry; no database, configuration or network."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFormLayout, QLineEdit, QPushButton, QToolButton, QVBoxLayout, QWidget

from emerit import activity_scenario_present, activity_scenarios, sheet, terms
from emerit.app.fit import FlowLayout, WrapLabel, WrappingWidget, bounded_resize
from emerit.i18n import N_, tr

BUTTONS = {
    "sell_rare_goods": N_("Évaluer les rares"),
    "powerplay_cz": N_("Évaluer le combat en zone"),
    "power_kills": N_("Évaluer les agents isolés"),
}
ERRORS = {
    "quantity": N_("Renseigne une quantité entière positive ou nulle."),
    "assumed_gain": N_("Renseigne un gain supposé entier positif ou nul, ou laisse-le inconnu."),
    "total_seconds": N_("Renseigne une durée totale strictement positive."),
    "zero_quantity_gain": N_("Une quantité nulle ne peut pas rapporter un gain positif."),
    "numeric_result_unrepresentable": N_("Ces nombres dépassent la capacité de calcul ; réduis les hypothèses."),
}


class ScenarioBar(WrappingWidget):
    """Provide native Qt buttons alongside the What to do document."""

    def __init__(self, evaluate: Callable[[str], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        self.notice = WrapLabel(
            tr("Les estimations sont automatiques ; tu peux aussi explorer tes propres hypothèses.")
        )
        column.addWidget(self.notice)
        holder = WrappingWidget()
        flow = FlowLayout(holder, spacing=6)
        self.buttons = {}
        for family in activity_scenarios.FAMILIES:
            button = QPushButton(tr(BUTTONS[family]))
            button.clicked.connect(lambda _checked=False, selected=family: evaluate(selected))
            self.buttons[family] = button
            flow.addWidget(button)
        column.addWidget(holder)
        self.explore = QToolButton()
        self.explore.setText(tr("Explorer une hypothèse"))
        self.explore.setCheckable(True)
        self.explore.toggled.connect(holder.setVisible)
        column.insertWidget(1, self.explore)
        self.hypotheses = holder
        holder.setVisible(False)
        self.setVisible(False)

    def receive(self, evaluations: Sequence[Mapping[str, Any]], *, visible: bool, loading: bool = False) -> None:
        families = {item["activity_key"] for item in evaluations}
        self.setVisible(visible and bool(families))
        for family, button in self.buttons.items():
            button.setVisible(family in families)
            button.setEnabled(not loading and family in families)
        self.notice.setText(
            tr("Attends la fiche du système avant de saisir une hypothèse.")
            if loading
            else tr("Les estimations sont automatiques ; tu peux aussi explorer tes propres hypothèses.")
        )


class ScenarioDialog(QDialog):
    """Collect three explicit values and submit only through the context owner."""

    def __init__(
        self,
        evaluation: Mapping[str, Any],
        *,
        system_name: str,
        entered_at: str,
        admit: Callable[[dict[str, Any]], bool],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.evaluation = deepcopy(dict(evaluation))
        self.entered_at = entered_at
        self.admit = admit
        self.result_data: dict[str, Any] | None = None
        self.family = evaluation["activity_key"]
        self.setWindowTitle(tr("Évaluer {0}").format(terms.term("activity", self.family)))
        column = QVBoxLayout(self)
        column.addWidget(WrapLabel(tr("{0} · {1}").format(system_name, terms.term("activity", self.family))))
        decision = activity_scenario_present.summary(evaluation)[2]
        column.addWidget(WrapLabel(sheet.plain(decision)))
        column.addWidget(WrapLabel(tr("Les valeurs ci-dessous sont tes hypothèses, pas un tarif du jeu.")))
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.quantity = QLineEdit()
        self.gain = QLineEdit()
        self.duration = QLineEdit()
        rare = self.family == "sell_rare_goods"
        labels = (
            tr("Quantité envisagée (t)") if rare else tr("Éliminations envisagées"),
            tr("Gain supposé du lot (mérites)") if rare else tr("Gain moyen supposé par élimination (mérites)"),
            tr("Durée totale de la boucle (min)") if rare else tr("Durée totale de l'activité (min)"),
        )
        for text, edit in zip(labels, (self.quantity, self.gain, self.duration), strict=True):
            edit.setMaxLength(64)
            edit.setAccessibleName(text)
            label = WrapLabel(text)
            label.setBuddy(edit)
            form.addRow(label, edit)
        self.gain.setPlaceholderText(tr("Inconnu si laissé vide"))
        previous = evaluation.get("scenario") or {}
        for edit, value in ((self.quantity, previous.get("quantity")), (self.gain, previous.get("assumed_gain"))):
            if value is not None:
                edit.setText(str(value))
        if previous.get("total_seconds") is not None:
            self.duration.setText(f"{previous['total_seconds'] / 60:g}")
        column.addLayout(form)
        column.addWidget(
            WrapLabel(
                tr("Compte le retour, l'achat, les trajets, l'attente et la vente dans la durée.")
                if rare
                else tr(
                    "Compte le combat ou la recherche, les trajets, l'attente, le réarmement et la réparation "
                    "dans la durée."
                )
            )
        )
        column.addWidget(
            WrapLabel(
                tr(
                    "Ces hypothèses restent en mémoire pour ce contexte jusqu'à la fermeture d'Emerit "
                    "ou à un changement de contexte."
                )
            )
        )
        self.error = WrapLabel("")
        self.error.setVisible(False)
        column.addWidget(self.error)
        actions = WrappingWidget()
        flow = FlowLayout(actions, spacing=6)
        self.calculate_button = QPushButton(tr("Calculer"))
        self.calculate_button.setDefault(True)
        self.calculate_button.clicked.connect(self._calculate)
        self.close_button = QPushButton(tr("Fermer"))
        self.close_button.clicked.connect(self.reject)
        flow.addWidget(self.calculate_button)
        flow.addWidget(self.close_button)
        column.addWidget(actions)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        bounded_resize(self, 620, 490)
        self.quantity.setFocus()

    @staticmethod
    def _integer(edit: QLineEdit, field: str) -> int | None:
        value = edit.text().strip()
        if not value:
            return None
        if not value.isascii() or not value.isdigit():
            raise ValueError(field)
        return int(value)

    def _calculate(self) -> None:
        try:
            quantity = self._integer(self.quantity, "quantity")
            gain = self._integer(self.gain, "assumed_gain")
            text = self.duration.text().strip().replace(",", ".")
            try:
                seconds = float(text) * 60 if text else None
            except ValueError as exc:
                raise ValueError("total_seconds") from exc
            if quantity is None:
                raise ValueError("quantity")
            if seconds is None:
                raise ValueError("total_seconds")
            result = activity_scenarios.calculate(
                self.family,
                quantity=quantity,
                assumed_gain=gain,
                total_seconds=seconds,
                evaluation=self.evaluation,
                entered_at=self.entered_at,
            )
        except ValueError as exc:
            code = str(exc)
            self.error.setText(tr(ERRORS.get(code, N_("Vérifie les hypothèses saisies."))))
            self.error.setVisible(True)
            {"quantity": self.quantity, "assumed_gain": self.gain, "total_seconds": self.duration}.get(
                code, self.quantity
            ).setFocus()
            return
        if not self.admit(result):
            self.error.setText(
                tr("Le contexte a changé. Ferme cette saisie et reprends l'évaluation de la fiche actuelle.")
            )
            self.error.setVisible(True)
            self.calculate_button.setEnabled(False)
            self.close_button.setFocus()
            return
        self.result_data = result
        self.accept()
