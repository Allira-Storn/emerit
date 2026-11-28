# SPDX-License-Identifier: GPL-3.0-or-later
"""A separate, bounded local rare-seller reading for one system sheet."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import fields
from math import isfinite
from threading import Event
from time import monotonic
from typing import Any
from weakref import ref

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from emerit import i18n, terms
from emerit.app import theme
from emerit.combat_present import _stamp
from emerit.i18n import N_, tr
from emerit.rare_nearby import NearbyDeadlineExceeded, Offer, Request, Result, SearchFailure

_CACHE_ENTRIES = 12
_CACHE_NODES = 20_000
_CACHE_CHARS = 200_000
_CACHE_SECONDS = 60.0


def _bounded_result(value: Result) -> bool:
    """Accept only a small immutable result tree for the per-sheet cache."""
    pending: list[Any] = [value]
    nodes = chars = 0
    while pending:
        item = pending.pop()
        nodes += 1
        if nodes > _CACHE_NODES:
            return False
        if isinstance(item, str):
            chars += len(item)
            if chars > _CACHE_CHARS:
                return False
        elif item is None or type(item) in (int, float, bool):
            continue
        elif type(item) is tuple:
            if len(item) > _CACHE_NODES - nodes:
                return False
            pending.extend(item)
        elif type(item) in (Result, Request, Offer):
            pending.extend(getattr(item, field.name) for field in fields(item))
        else:
            return False
    return True


def _label(text: str = "") -> QLabel:
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    item.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return item


class _Lifetime:
    """Cancel pending work even if Qt destroys its widget directly."""

    def __init__(self) -> None:
        self.stopped = False
        self.cancel: Event | None = None

    def stop(self, *_args: Any) -> None:
        self.stopped = True
        if self.cancel is not None:
            self.cancel.set()


class RareSellersSheet(QWidget):
    """Preserve the last received snapshot without scheduling a read on every tick."""

    def __init__(self, sheet: Any) -> None:
        super().__init__()
        self.sheet, self.main, self.engine = sheet, sheet.main, sheet.engine
        self._cancel: Event | None = None
        self._lifetime = _Lifetime()
        self._serial = 0
        self._frame: tuple[Any, ...] | None = None
        self._attempted = False
        self._running = False
        self._stopped = False
        self._error: str | None = None
        self._stale = False
        self._result: Result | None = None
        self._applied_radius = 50
        self._source: Any = None
        self._attempt_time: float | None = None
        self._retained: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        self._retention_evicted = False
        self._render_key: Any = None
        self._rows_render_key: Any = None
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 6)
        self.scope = _label()
        box.addWidget(self.scope)
        self.title = _label()
        theme.set_font(self.title, "body", bold=True)
        box.addWidget(self.title)
        self.status = _label()
        box.addWidget(self.status)
        self.lines = QWidget()
        self.line_box = QVBoxLayout(self.lines)
        self.line_box.setContentsMargins(0, 0, 0, 0)
        self.lines_scroll = QScrollArea()
        self.lines_scroll.setWidgetResizable(True)
        self.lines_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.lines_scroll.setMinimumHeight(150)
        self.lines_scroll.setMaximumHeight(200)
        self.lines_scroll.setWidget(self.lines)
        box.addWidget(self.lines_scroll)
        controls = QHBoxLayout()
        self.radius_label = _label()
        self.radius = QSpinBox()
        self.radius.setRange(1, 100_000)
        self.radius.setValue(50)
        self.radius_label.setBuddy(self.radius)
        self.apply = QPushButton()
        self.retry = QPushButton()
        self.apply.clicked.connect(self._apply_radius)
        self.retry.clicked.connect(self._retry)
        controls.addWidget(self.radius_label)
        controls.addWidget(self.radius)
        controls.addWidget(self.apply)
        controls.addWidget(self.retry)
        controls.addStretch(1)
        box.addLayout(controls)
        self.transition = _label()
        box.addWidget(self.transition)
        self.destroyed.connect(self._lifetime.stop)
        self.hide()

    def _visible_context(self) -> tuple[Any, ...] | None:
        if not self.sheet.rare_circuit._visible():
            return None
        address, name = self.sheet._physical_target()
        if not isinstance(address, int) or not isinstance(name, str) or not name.strip():
            return None
        return address, name, self.sheet._document_navigation, self.sheet.rare_circuit._navigation()

    def _retire(self) -> None:
        self._serial += 1
        if self._cancel is not None:
            self._cancel.set()
        self._running = False

    def _remember(self) -> None:
        if self._frame is None or not self._attempted:
            return
        if len(self._frame[1]) > 1024:
            self._retention_evicted = True
            return
        result = self._result
        if result is not None and (
            result.request.radius != self._applied_radius
            or result.request.center != self._frame[1]
            or result.center_address != self._frame[0]
            or result.database_identity is None
            or (result.database_identity[0], result.database_generation) != self._source
        ):
            result = None
        error = "interrupted" if self._running else self._error
        if result is not None and not _bounded_result(result):
            result, error = None, "budget"
        if result is None and not error:
            error = "interrupted"
        key = (*self._frame[:2], self._applied_radius, self._source)
        self._retained[key] = {
            "result": result,
            "error": error[:128] if error else None,
            "at": self._attempt_time,
            "draft": self.radius.value(),
        }
        self._retained.move_to_end(key)
        while len(self._retained) > _CACHE_ENTRIES:
            self._retained.popitem(last=False)
            self._retention_evicted = True

    def _restore(self, frame: tuple[Any, ...], source: Any) -> bool:
        matches = [key for key in reversed(self._retained) if key[:2] == frame[:2]]
        if not matches:
            return False
        key = next((item for item in matches if item[3] == source), matches[0])
        entry = self._retained[key]
        self._retained.move_to_end(key)
        self._applied_radius, self._source = key[2], key[3]
        self.radius.setValue(entry["draft"])
        self._result, self._error = entry["result"], entry["error"]
        self._attempt_time = entry["at"]
        now = monotonic()
        age = now - self._attempt_time if self._attempt_time is not None else float("nan")
        expired = not isfinite(age) or age < 0 or age >= _CACHE_SECONDS
        self._stale = self._result is not None and (expired or source != self._source)
        if source != self._source:
            self._error = "source_changed"
        self._attempted = True
        return True

    def sync(self) -> None:
        if self._stopped or self._lifetime.stopped:
            return
        frame = self._visible_context()
        if frame is None:
            visible = self.sheet.rare_circuit._visible()
            self._remember()
            if self._running:
                self._retire()
                self._error = "cancelled"
            if not visible:
                self.hide()
                return
            self._frame = None
            self._result = None
            self._attempted = False
            self._render_key = None
            self._rows_render_key = None
            self.show()
            self.scope.clear()
            self.title.setText(tr("Vendeurs rares autour de ce système"))
            self.status.setText(tr("En attente de l'identité du système pour chercher les vendeurs."))
            self.lines_scroll.hide()
            self.radius_label.setText(tr("Rayon (AL)"))
            self.apply.setText(tr("Appliquer le rayon"))
            self.retry.setText(tr("Rechercher de nouveau"))
            self.radius.setEnabled(False)
            self.apply.setEnabled(False)
            self.retry.setEnabled(False)
            self.transition.clear()
            return
        self.show()
        self.radius.setEnabled(True)
        if frame != self._frame:
            self._remember()
            self._retire()
            self._frame = frame
            self._result = None
            self._error = None
            self._stale = False
            self._attempted = False
            self._applied_radius = 50
            self.radius.setValue(50)
            self._source = self.engine.rare_nearby_ram_key()
            self._attempt_time = None
            if not self._restore(frame, self._source) and self._retention_evicted:
                self._attempted, self._error = True, "invitation"
        elif self._source != self.engine.rare_nearby_ram_key():
            if self._running:
                self._retire()
            self._stale = self._result is not None
            self._error = "source_changed"
            self._attempted = True
        if not self._attempted:
            self._start()
        self._render()

    def _start(self) -> None:
        if self._stopped or self._lifetime.stopped or self._running or self._frame is None:
            return
        self._attempted, self._running, self._error = True, True, None
        self._attempt_time = monotonic()
        self._serial += 1
        serial, frame = self._serial, self._frame
        self._source = self.engine.rare_nearby_ram_key()
        source = self._source
        cancel = Event()
        self._cancel = cancel
        lifetime = self._lifetime
        lifetime.cancel = cancel
        engine = self.engine
        request = Request(frame[1], self._applied_radius)

        def compute() -> tuple[Any, ...]:
            if cancel.is_set() or lifetime.stopped:
                return serial, frame, source, "cancelled"
            try:
                result = engine.search_rare_nearby(request, cancel=cancel, time_budget_seconds=5)
                return serial, frame, source, result
            except NearbyDeadlineExceeded:
                return serial, frame, source, "deadline"
            except SearchFailure as exc:
                return serial, frame, source, str(exc)
            except Exception:  # noqa: BLE001 - no raw database or payload text crosses the boundary
                return serial, frame, source, "unavailable"

        widget_ref = ref(self)

        def receive(receipt: Any) -> None:
            widget = widget_ref()
            if not lifetime.stopped and widget is not None and isValid(widget):
                widget._receive(receipt)

        self.main._request_rare_sellers(self.sheet.key, compute, receive)
        self._render()

    def _receive(self, receipt: Any) -> None:
        if self._stopped or self._lifetime.stopped or not isinstance(receipt, tuple) or len(receipt) != 4:
            return
        serial, frame, source, result = receipt
        if serial != self._serial or frame != self._frame or frame != self._visible_context():
            return
        self._running = False
        if source != self.engine.rare_nearby_ram_key():
            self._error, self._stale = "source_changed", self._result is not None
        elif isinstance(result, Result):
            if (
                result.center_address != frame[0]
                or result.request.center != frame[1]
                or result.database_identity is None
                or (result.database_identity[0], result.database_generation) != source
                or result.request.radius != self._applied_radius
            ):
                self._error, self._stale = "source_changed", self._result is not None
            else:
                self._result, self._error, self._stale = result, None, False
        else:
            self._error, self._stale = str(result), self._result is not None
        self._attempt_time = monotonic()
        self._remember()
        self._render()

    def _apply_radius(self) -> None:
        if self._running or self._stopped or self._lifetime.stopped or self._frame != self._visible_context():
            return
        self._remember()
        self._applied_radius = self.radius.value()
        self._stale = self._result is not None
        self._start()

    def _retry(self) -> None:
        if self._running or self._stopped or self._lifetime.stopped or self._frame != self._visible_context():
            return
        self._stale = self._result is not None
        self._start()

    def _admit_action(self, offer: Offer) -> bool:
        return bool(
            not self._stopped
            and not self._lifetime.stopped
            and self._result is not None
            and self._frame == self._visible_context()
            and self._result.center_address == self._frame[0]
            and self._result.request.radius == self._applied_radius
            and self._result.database_identity is not None
            and (self._result.database_identity[0], self._result.database_generation)
            == self.engine.rare_nearby_ram_key()
            and (offer in self._result.offers or offer in self._result.leads)
        )

    def _act(self, offer: Offer, action: str) -> None:
        if not self._admit_action(offer):
            return
        if action == "copy":
            self.main._copy_name(offer.system)
        else:
            self.main.open_system(offer.system_address, offer.system, allow_enrichment=False)

    def _clear_lines(self) -> None:
        while self.line_box.count():
            item = self.line_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _offer_line(self, offer: Offer) -> None:
        line = QWidget()
        layout = QHBoxLayout(line)
        layout.setContentsMargins(0, 0, 0, 0)
        details = QVBoxLayout()
        headline = _label(
            tr("{0} · {1} · {2} · {3} AL").format(
                terms.term("commodity", offer.commodity),
                offer.station,
                offer.system,
                i18n.interface().decimal(offer.distance),
            )
        )
        headline.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        details.addWidget(headline)
        unknown = tr("inconnu")
        price = str(offer.price) if offer.price is not None and not offer.quote_not_unique else unknown
        stock = str(offer.stock) if offer.stock is not None and not offer.quote_not_unique else unknown
        details.addWidget(
            _label(
                tr("Prix d'achat : {0} Cr/t · stock : {1} t · cote : {2}").format(
                    price, stock, _stamp(offer.quote_at if not offer.quote_not_unique else None)
                )
            )
        )
        status = tr("fermée") if offer.station_closed is True else tr("inconnu")
        details.addWidget(
            _label(tr("Rareté relevée : {0} · statut de la station : {1}").format(_stamp(offer.rarity_at), status))
        )
        if offer.quote_not_unique:
            details.addWidget(_label(tr("Cotations contradictoires : prix et stock inconnus.")))
        layout.addLayout(details, 1)
        for word, action in ((tr("Copier le système"), "copy"), (tr("Ouvrir la fiche"), "open")):
            button = QPushButton(word)
            button.setAccessibleName(word + ": " + offer.system)
            button.setEnabled(self._admit_action(offer))
            button.clicked.connect(lambda _checked=False, item=offer, kind=action: self._act(item, kind))
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        self.line_box.addWidget(line)

    def _render(self) -> None:
        if self._lifetime.stopped or self._frame is None:
            return
        key = (
            self._frame,
            self._result,
            self._running,
            self._error,
            self._stale,
            self._applied_radius,
            self.engine.rare_nearby_ram_key(),
            i18n.current(),
            terms.current(),
            self.sheet.rare_circuit._shown_address,
            self.sheet.rare_circuit._shown is not None,
            self.sheet.rare_circuit.panel._history_mode,
            self.engine.rare_eddn_state,
        )
        if key == self._render_key:
            return
        self._render_key = key
        address, name = self._frame[:2]
        circuit = self.sheet.rare_circuit
        if circuit._shown is not None and circuit._shown_address == address and not circuit.panel._history_mode:
            self.scope.setText(
                tr(
                    "Le calcul ci-dessus utilise {0} comme système de vente. Il ne recherche pas encore de vente "
                    "dans un autre système au départ du système {0}."
                ).format(name)
            )
        else:
            self.scope.clear()
        displayed_radius = self._result.request.radius if self._result else self._applied_radius
        self.title.setText(tr("Vendeurs rares et pistes autour de {0} · rayon {1} AL").format(name, displayed_radius))
        self.radius_label.setText(tr("Rayon (AL)"))
        self.apply.setText(tr("Appliquer le rayon"))
        self.retry.setText(tr("Rechercher") if self._error == "invitation" else tr("Rechercher de nouveau"))
        self.apply.setEnabled(not self._running)
        self.retry.setEnabled(not self._running)
        self.transition.setText(tr("Recherche locale disponible dans l'écran Destinations."))
        if self._running:
            status = tr("Recherche locale en cours…")
        elif self._error == "deadline":
            status = tr("Recherche locale interrompue : délai de lecture atteint.")
        elif self._error:
            errors = {
                "center_unknown": N_("Ce système n'est pas connu localement."),
                "center_ambiguous": N_(
                    "Plusieurs systèmes portent ce nom : recherche impossible sans identité certaine."
                ),
                "center_coordinates_unknown": N_("Les coordonnées de ce système sont inconnues."),
                "radius_too_broad": N_("Trop de marchés locaux dans ce rayon. Réduis le rayon et réessaie."),
                "source_changed": N_("La source locale a changé. Recherche de nouveau."),
                "cancelled": N_("Recherche locale interrompue. Recherche de nouveau."),
                "interrupted": N_("Recherche interrompue ou résultat non reçu. Recherche de nouveau."),
                "budget": N_("Résultat non conservé. Recherche de nouveau."),
                "invitation": N_("Recherche disponible. Lance la recherche."),
            }
            status = tr(errors.get(self._error, N_("Recherche locale impossible. Réessaie plus tard.")))
        else:
            status = ""
        if self._result is not None:
            if self._stale and not self._running:
                status += "\n" + tr("Résultat conservé, à vérifier. Recherche de nouveau.")
            status += "\n" + tr("Recherche locale du {0} · données locales partielles.").format(
                _stamp(self._result.searched_at)
            )
            status += " " + tr("Relevés datés : les données peuvent avoir changé depuis.")
            if self.engine.rare_eddn_state == "pending":
                status += " " + tr("Une mise à jour des données est en cours.")
            elif self.engine.rare_eddn_state == "error":
                status += " " + tr("La vérification des mises à jour est indisponible.")
            if not self._result.offers and not self._result.leads:
                status += "\n" + tr("Aucun vendeur ni piste dans les données locales consultées.")
            elif not self._result.offers:
                status += "\n" + tr("Aucune offre observée ; des pistes restent à vérifier.")
        self.status.setText(status.strip())
        self.lines_scroll.setVisible(self._result is not None)
        rows_key = (
            self._frame,
            self._result,
            self._applied_radius,
            self.engine.rare_nearby_ram_key(),
            i18n.current(),
            terms.current(),
        )
        if rows_key == self._rows_render_key:
            return
        self._rows_render_key = rows_key
        self._clear_lines()
        if self._result is None:
            return
        offers, leads = self._result.offers[:5], self._result.leads[: max(0, 5 - len(self._result.offers))]
        for title, selected, all_items, omitted in (
            (
                N_("Offres de vente observées"),
                offers,
                self._result.offers,
                N_("Autres offres reçues non affichées : {0}."),
            ),
            (N_("Pistes à vérifier"), leads, self._result.leads, N_("Autres pistes reçues non affichées : {0}.")),
        ):
            if selected:
                self.line_box.addWidget(_label(tr(title)))
                for offer in selected:
                    self._offer_line(offer)
            if len(all_items) > len(selected):
                self.line_box.addWidget(_label(tr(omitted).format(len(all_items) - len(selected))))

    def stop(self, *_args: Any) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._lifetime.stop()
        self._retire()
