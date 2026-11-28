# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""System-sheet Markets facet, with explicit scopes and retained observation ages.

Local quotes appear first; cached nearby offers add their columns when received.
Sell and All open on the highest local sale price. Buy opens on the latest purchase
quote. Explicit sort and column choices remain independent of quote selection. The local ore scope uses
the consulted system's admitted mining facts, without requesting network data.
Calculation and presentation remain in markets and markets_view, without Qt.
"""

from __future__ import annotations

import copy
import hashlib
import html
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from PySide6.QtCore import QEvent, QModelIndex, QObject, QRect, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeyEvent, QKeySequence, QPainter, QPalette, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QStyle,
    QStyleOptionViewItem,
    QTableWidgetItem,
    QTextBrowser,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from emerit import i18n, market_selection, markets, sheet, ship_roles, terms
from emerit.app import markets_role_context, markets_view, navigation_trace, present, theme
from emerit.app.fit import ElidingDelegate, FlowLayout, fit_widths, install_text_tips
from emerit.app.sheet_cache import ProjectionKey, ReadingState, SheetCache
from emerit.app.ship_role_view import MODE_LABELS, ROLE_LABELS, _ship_label
from emerit.app.tables_qt import DataTable, SortItem, TableTools
from emerit.combat_present import _stamp
from emerit.i18n import N_, Lang, Nn_, ntr, tr
from emerit.powerplay import parse_timestamp

log = logging.getLogger(__name__)

SIDE_KEY = "markets_side"  # méta `ui:` : le côté montré, « sell », « buy » ou « all »
ORES_KEY = "markets_ores"  # « Minerais » coché (« 1 »)
SCOPE_KEY = "markets_scope"
CARRIERS_KEY = "markets_carriers"  # « Porte-vaisseaux » coché (« 1 »)
RADIUS_KEY = "markets_radius"  # le rayon de l'ailleurs, en AL (25, 50 ou 100 ; 50 au départ)
OLD_KEY = "markets_old"  # les marchés anciens de la tête dépliés (« 1 »)
COLUMNS_KEY = "table_columns:markets"  # la mémoire des colonnes du tableau commun
PAD_LABEL = N_("Pad pour les marchés")
PAD_GLOBAL = N_("Réglage global : {0}")
PAD_UNKNOWN = N_("inconnu")
PAD_ALL = N_("Tous les pads")
HIDDEN_PAD_TITLE = N_("Marchandises masquées par le pad requis {0} ({1})")
HIDDEN_PAD_ROW = N_("{0} · pad {1} trop petit · {2}")
HIDDEN_PAD_TIP = N_(
    "Ces offres sont absentes du tableau uniquement car leur pad connu est trop petit. "
    "Leur disponibilité actuelle peut avoir changé. Choisis « Tous les pads » pour les consulter."
)
PAD_SMALL = N_("Petit (S)")
PAD_MEDIUM = N_("Moyen (M)")
PAD_LARGE = N_("Grand (L)")
PAD_NOTE = N_(
    "Le réglage global ne précise pas de vaisseau. Ce choix ne change pas le réglage global. "
    "Les offres comparées dépendent du pad. "
    "Pad inconnu : accès à vérifier dans ce système ; station exclue aux alentours."
)

ROLE_CHOICE = N_("Configuration : {0}")
ROLE_PENDING = N_("Configuration en cours de réception · accès à vérifier")
ROLE_UNAVAILABLE = N_("Configuration indisponible · accès à vérifier")
ROLE_UNKNOWN = N_("Pad inconnu · accès à vérifier ; comparaisons alentours suspendues.")
ROLE_PAD_USER = N_("Pad déclaré : {0}")
ROLE_PAD_LEGACY = N_("Pad du réglage précédent : {0}")
ROLE_PAD_OTHER = N_("Pad de la configuration : {0}")
ROLE_NO_SHIP = N_("Aucun vaisseau associé")
ROLE_LOCAL = N_("Ce choix s’applique aux marchés de cette fiche.")
ROLE_EQUIPMENT_AT = N_("Équipement du {0}")

SELECTION_WRITING = N_("Enregistrement du choix…")
SELECTION_FAILED = N_("Choix non enregistré. Réessaie sur le marché.")
SELECTION_READING = N_("Choix enregistré · lecture en cours…")
SELECTION_READ_FAILED = N_("Choix enregistré · relecture nécessaire")
SELECTION_SAVED = N_("Choix enregistré · prix actualisés")
SELECTION_CALCULATION_FAILED = N_("Calcul local non actualisé")
PRELOAD_PENDING = N_("Données anticipées · actions de marché désactivées jusqu’à confirmation")
PRELOAD_FAILED = N_("Lecture impossible · données anticipées non confirmées")
PRELOAD_FAILED_TIP = N_("Relance la lecture locale pour confirmer les données et activer les actions de marché.")
PRELOAD_RETRY = N_("Réessayer")
SELECTION_RETRY = N_("Relire")
SELECTION_RETRY_TIP = N_(
    "Relit le choix et reprend les calculs locaux, sans réécrire le choix ni demander de données réseau."
)
SELECTION_UNKNOWN = Nn_(
    "{0} marché mémorisé sans nom dans cette lecture", "{0} marchés mémorisés sans nom dans cette lecture"
)


def _selection_facts(value: Any, address: int) -> dict[str, Any] | None:
    """Accept only scoped, versioned facts; equal IDs alone cannot acknowledge a choice."""
    if (
        isinstance(address, bool)
        or not isinstance(address, int)
        or not isinstance(value, dict)
        or isinstance(value.get("system_address"), bool)
        or value.get("system_address") != address
    ):
        return None
    revision, stamp, ids, signature = (
        value.get("revision"),
        value.get("stamp"),
        value.get("ids"),
        value.get("signature"),
    )
    if (
        isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < 0
        or not isinstance(stamp, str)
        or not stamp
        or not isinstance(signature, str)
        or not signature
        or stamp != f"{market_selection.CONTRACT}:{revision}:{signature}"
    ):
        return None
    if not isinstance(ids, (list, tuple)) or any(isinstance(key, bool) or not isinstance(key, int) for key in ids):
        return None
    return copy.deepcopy(value)


def _selection_current(facts: dict[str, Any], floor: dict[str, Any] | None) -> bool:
    if floor is None:
        return True
    if facts["revision"] > floor["revision"]:
        return True
    return (
        facts["revision"] == floor["revision"]
        and facts["stamp"] == floor["stamp"]
        and frozenset(facts["ids"]) == frozenset(floor["ids"])
    )


def _stamp_revision(stamp: Any) -> int | None:
    """A guide's global stamp is provenance, not a substitute for system-scoped market facts."""
    if not isinstance(stamp, str):
        return None
    parts = stamp.split(":")
    if (
        len(parts) != 3
        or parts[0] != market_selection.CONTRACT
        or not parts[1].isascii()
        or not parts[1].isdigit()
        or len(parts[1]) > 20
        or len(parts[2]) != 64
        or any(char not in "0123456789abcdef" for char in parts[2])
    ):
        return None
    return int(parts[1])


@dataclass
class _SelectionOperation:
    address: int
    serial: int
    chosen: frozenset[int]
    previous: frozenset[int]
    handle: Any
    intent: str


@dataclass
class _SelectionFeedback:
    serial: int
    phase: str
    intent: str = ""
    facts: dict[str, Any] | None = None
    chosen: frozenset[int] | None = None
    baseline: dict[str, Any] | None = None
    committed: bool = False


class _SelectionUi(QObject):
    """Share pending choices across sheets of one window and observe handles without blocking Qt."""

    changed = Signal(object)  # SystemAddress exceeds a Qt 32-bit int.

    def __init__(self, main: Any) -> None:
        super().__init__(main if isinstance(main, QObject) else None)
        self.engine = main.engine
        self.serial = 0
        self.pending: dict[int, _SelectionOperation] = {}
        self.feedback: dict[int, _SelectionFeedback] = {}
        self.confirmed: dict[int, dict[str, Any]] = {}
        self.expected: dict[int, dict[str, Any]] = {}
        self.calculation_errors: dict[int, str] = {}
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.poll)

    def begin(self, address: int, chosen: frozenset[int], previous: frozenset[int], intent: str) -> None:
        if address in self.pending:
            self.changed.emit(address)
            return
        self.serial += 1
        serial = self.serial
        self.feedback[address] = _SelectionFeedback(
            serial, "writing", intent, chosen=chosen, baseline=self.confirmed.get(address)
        )
        try:
            handle = self.engine.set_markets_excluded(address, chosen)
            if handle is None or not hasattr(handle, "done"):
                raise RuntimeError("market selection writer returned no receipt handle")
        except Exception:  # noqa: BLE001 - only safe local feedback is displayed
            self.feedback[address].phase = "failed"
            self.changed.emit(address)
            return
        self.pending[address] = _SelectionOperation(address, serial, chosen, previous, handle, intent)
        self.changed.emit(address)
        self.timer.start()
        self.poll()

    def poll(self) -> None:
        for address, operation in tuple(self.pending.items()):
            handle = operation.handle
            if not handle.done.is_set():
                continue
            if self.pending.get(address) is not operation:
                continue
            del self.pending[address]
            feedback = self.feedback[address]
            if feedback.serial != operation.serial:
                continue
            if not getattr(handle, "committed", False):
                feedback.phase = "failed"
            else:
                feedback.committed = True
                receipt = getattr(handle, "selection_receipt", None)
                facts = (
                    _selection_facts((receipt or {}).get("selection"), address) if isinstance(receipt, dict) else None
                )
                valid = (
                    isinstance(receipt, dict)
                    and receipt.get("system_address") == address
                    and facts is not None
                    and frozenset(facts["ids"]) == operation.chosen
                )
                if valid:
                    if self.expect(address, facts):
                        self.confirmed[address] = facts
                    feedback.facts = facts
                feedback.phase = (
                    "reading" if valid and getattr(handle, "callback_error", None) is None else "read_failed"
                )
            self.changed.emit(address)
        if not self.pending:
            self.timer.stop()

    def accept(self, address: int, facts: dict[str, Any] | None) -> None:
        if address in self.pending or facts is None:
            return
        self.confirmed[address] = facts
        self.expect(address, facts)
        feedback = self.feedback.get(address)
        if feedback is not None and feedback.phase == "reading":
            feedback.phase = "saved"
            feedback.facts = facts
            self.changed.emit(address)

    def read_current(self, address: int, facts: dict[str, Any] | None) -> bool:
        """A missing receipt requires a new scoped reading of the committed intention."""
        if facts is None or not _selection_current(facts, self.expected.get(address)):
            return False
        error_stamp = self.calculation_errors.get(address)
        error_revision = _stamp_revision(error_stamp)
        if error_revision is not None and (
            facts["revision"] < error_revision
            or (facts["revision"] == error_revision and facts["stamp"] != error_stamp)
        ):
            return False
        feedback = self.feedback.get(address)
        if feedback is None or not feedback.committed or feedback.facts is not None:
            return True
        baseline = feedback.baseline
        return frozenset(facts["ids"]) == feedback.chosen and (
            baseline is None or facts["revision"] > baseline["revision"]
        )

    def expect(self, address: int, facts: dict[str, Any]) -> bool:
        if not _selection_current(facts, self.expected.get(address)):
            return False
        self.expected[address] = facts
        failed_revision = _stamp_revision(self.calculation_errors.get(address))
        if failed_revision is not None and facts["revision"] > failed_revision:
            del self.calculation_errors[address]
        return True

    def calculation_failed(self, address: int, stamp: str) -> None:
        revision = _stamp_revision(stamp)
        floor = self.expected.get(address)
        if revision is None or (
            floor is not None
            and (revision < floor["revision"] or (revision == floor["revision"] and stamp != floor["stamp"]))
        ):
            return
        previous = self.calculation_errors.get(address)
        previous_revision = _stamp_revision(previous)
        if previous == stamp or (previous_revision is not None and previous_revision > revision):
            return
        self.calculation_errors[address] = stamp
        self.changed.emit(address)

    def calculation_ready(self, address: int, stamp: str) -> None:
        previous = self.calculation_errors.get(address)
        if previous is None:
            return
        previous_revision, revision = _stamp_revision(previous), _stamp_revision(stamp)
        if previous == stamp or (
            previous_revision is not None and revision is not None and revision > previous_revision
        ):
            del self.calculation_errors[address]
            self.changed.emit(address)

    def failed_read(self, address: int, serial: int) -> None:
        feedback = self.feedback.get(address)
        if feedback is not None and feedback.serial == serial and address not in self.pending:
            feedback.phase = "read_failed"
            self.changed.emit(address)


TABLE_TIP = N_(
    "Les cotes en infobulle. Clic sur un en-tête : trier ; clic droit : choisir les colonnes.\n"
    "Sur une ligne, clic droit ou Maj+F10 pour lire les offres locales, copier le système ou ouvrir ses marchés.\n\n"
    "⧉ copie le nom complet du système de l’offre ailleurs. Entrée ou double-clic hors ⧉ ouvre ses marchés."
    " Dans Tout, seuls les prix et écarts ailleurs visent leur côté ; depuis les autres cellules, deux offres"
    " donnent le choix Vendre/Acheter, une seule s’ouvre directement.\n\n"
    "Ctrl+C garde la priorité vente puis achat dans Tout, ou copie la marchandise sans offre."
)
FILTER_TIP = N_(
    "Ne garde que les marchandises dont le nom contient ce texte, sans égard aux accents ni à la casse. Entrée ou"
    " flèche vers le bas : la première ligne ; Échap efface."
)
ORES_WORDS = N_("Minerais")
ORES_TIP = N_("Seulement ce que tu peux miner : métaux et minéraux au laser, cœurs, sous-surface, minage au sol")
CARRIERS_WORDS = N_("Porte-vaisseaux ({0})")
CARRIERS_TIP = N_(
    "Montre les marchés et les cotes des porte-vaisseaux relevés ici. Jamais retenus pour « Vente ici » ; un achat"
    " peut être retenu. Ils bougent, et une vente n'y paie aucun mérite. Toujours exclus de l'ailleurs."
)
CARRIERS_NONE_TIP = N_("Aucun porte-vaisseaux relevé dans ce système")
RADIUS_WORDS = N_("Ailleurs :")
RADIUS_TIP = N_(
    "Le rayon du meilleur prix ailleurs, autour de ce système ; ton choix est gardé. 25 AL : un dixième de seconde,"
    " 50 AL : un quart, 100 AL : une seconde et plus sur une grande base"
)
RECOMPUTE_WORDS = N_("Recalculer")
RECOMPUTE_TIP = N_("Refait le meilleur prix ailleurs avec les relevés de ta base d'à présent (aucune requête réseau)")
FIT_TEXT_PREFERRED = 220  # une colonne de texte se resserre d'abord jusque-là (son infobulle garde le texte entier)
FIT_TEXT_FLOOR = 90  # puis jusque-là, ou son en-tête
# le nom de la marchandise fait la ligne : il se coupe en dernier (« Diamants basse température » tient en 160 px), le
# système de l'ailleurs ensuite, la station qui paie ici d'abord (elle est dans la tête, et dans l'infobulle)
FIT_FLOORS = {
    markets_view.COMMODITY: 160,
    markets_view.SELL_WHERE: 120,
    markets_view.BUY_WHERE: 120,
    markets_view.SELL_LOCATION: 130,
    markets_view.BUY_LOCATION: 130,
}
# In "All", preserve the station body's short name before making the wider table scroll.
FIT_FLOORS_ALL = {
    markets_view.COMMODITY: 100,
    markets_view.SELL_LOCATION: 130,
    markets_view.BUY_LOCATION: 130,
}


def link_style() -> str:
    """Un bouton de texte de la facette : en couleur d'accent, ce qui se clique (section 5.4), plus en couleur du texte,
    où il se lisait comme une étiquette."""
    return f"QToolButton {{ color: {theme.color('accent')}; }}"


OfferSide = Literal["sell", "buy"]


@dataclass(frozen=True, slots=True)
class _StationContext:
    """A received canonical block independent of whether Markets has been opened yet."""

    address: int
    generation: int
    name: str | None
    details: present.StationDetails
    language: str | None = None


class StationSummaryButton(QToolButton):
    """Activate the local command with Enter as well as the native Space gesture."""

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt API
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers():
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)


@dataclass(frozen=True, slots=True)
class _ElsewhereAction:
    """An offer captured from the displayed calculation and navigation context."""

    navigation: int
    address: int
    around: markets.Around
    commodity: str
    side: OfferSide
    offer: markets.Offer


@dataclass(frozen=True, slots=True)
class _MarketContext:
    """The navigation and operation that produced a local market response."""

    address: int
    navigation: int
    serial: int
    radius: int | None = None
    cache_key: ProjectionKey | None = None
    source_revision: tuple[int, int, int, int, int, int] | None = None
    pad_choice: str = "global"
    pad: str | None = None
    role_context: markets_role_context.MarketRole | None = None


@dataclass(frozen=True, slots=True)
class _HereResult:
    """Keep a successful local read independent from a failed cache lookup."""

    context: _MarketContext
    here: dict[str, Any] | None
    around_context: _MarketContext
    around: markets.Around | None = None
    failed: bool = False
    around_failed: bool = False
    around_pending: bool = False


@dataclass(frozen=True, slots=True)
class _AroundResult:
    """A calculation result carries its original request, never exception prose."""

    context: _MarketContext
    around: markets.Around | None = None
    failed: bool = False


class ElsewhereCopyDelegate(ElidingDelegate):
    """Paint a copy target beside an offer without changing its value or sort key."""

    COPY_WIDTH = 20
    RESERVATION = 24

    def __init__(self, panel: MarketsPanel) -> None:
        super().__init__(panel.table)
        self.panel = panel

    def action(self, index: QModelIndex) -> _ElsewhereAction | None:
        if not index.isValid():
            return None
        side = self.panel._copy_side(index.column())
        actions = self.panel._resolve_elsewhere(index.row(), side) if side is not None else []
        return actions[0] if actions else None

    def copy_rect(self, index: QModelIndex, option: QStyleOptionViewItem | None = None) -> QRect:
        """Use the same width admission for painting, tooltips and mouse actions."""
        if self.action(index) is None:
            return QRect()
        table = self.panel.table
        shown = QStyleOptionViewItem(option) if option is not None else QStyleOptionViewItem()
        if option is None:
            shown.initFrom(table)
            shown.rect = table.visualRect(index)
        self.initStyleOption(shown, index)
        style = table.style()
        area = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, shown, table)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, table) + 1
        needed = shown.fontMetrics.horizontalAdvance(shown.text) + 2 * margin + self.RESERVATION
        if area.width() < needed:
            return QRect()
        return QRect(shown.rect.right() - self.COPY_WIDTH + 1, shown.rect.top(), self.COPY_WIDTH, shown.rect.height())

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802 - Qt API
        size = super().sizeHint(option, index)
        if self.action(index) is not None:
            size.setWidth(size.width() + self.RESERVATION)
        return size

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        target = self.copy_rect(index, option)
        if target.isEmpty():
            super().paint(painter, option, index)
            return
        background = QStyleOptionViewItem(option)
        self.initStyleOption(background, index)
        background.text = ""
        self.panel.table.style().drawControl(
            QStyle.ControlElement.CE_ItemViewItem, background, painter, self.panel.table
        )
        value = QStyleOptionViewItem(option)
        value.rect = option.rect.adjusted(0, 0, -self.RESERVATION, 0)
        value.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, value, index)
        role = (
            QPalette.ColorRole.HighlightedText
            if option.state & QStyle.StateFlag.State_Selected
            else QPalette.ColorRole.Text
        )
        painter.save()
        painter.setPen(background.palette.color(role))
        painter.setFont(background.font)
        painter.drawText(target, int(Qt.AlignmentFlag.AlignCenter), "⧉")
        painter.restore()

    def helpEvent(self, event: Any, view: Any, option: QStyleOptionViewItem, index: QModelIndex) -> bool:  # noqa: N802
        target = self.copy_rect(index, option)
        if event is not None and event.type() == QEvent.Type.ToolTip and target.contains(event.pos()):
            action = self.action(index)
            if action is not None:
                prefix = tr(markets_view.SIDE_WORDS[action.side]) if self.panel.side == "all" else ""
                text = markets_view.menu_words(markets_view.COPY_WORDS, action.offer.system, prefix)
                QToolTip.showText(event.globalPos(), "<qt>" + html.escape(text) + "</qt>", view.viewport(), target)
                return True
        value = QStyleOptionViewItem(option)
        if not target.isEmpty():
            value.rect = option.rect.adjusted(0, 0, -self.RESERVATION, 0)
        return super().helpEvent(event, view, value, index)


class _MarketNullableItem(SortItem):
    """Keep missing estimates and unknown observation times last in either sort direction."""

    def __init__(self, item: QTableWidgetItem) -> None:
        QTableWidgetItem.__init__(self, item)
        self.key = getattr(item, "key", None)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        mine, theirs = self.key, getattr(other, "key", None)
        if mine is None or theirs is None:
            if mine is None and theirs is None:
                return False
            table = self.tableWidget()
            descending = (
                table is not None and table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
            )
            return mine is None if descending else mine is not None
        return super().__lt__(other)


class _MarketsTable(DataTable):
    """Own market age ordering and the optional legacy retained-age column locally."""

    def setItem(self, row: int, column: int, item: QTableWidgetItem) -> None:
        if 0 <= column < len(self.keys) and self.keys[column] in {
            markets_view.SELL_ESTIMATE,
            markets_view.AGE,
            markets_view.SELL_AGE,
            markets_view.BUY_AGE,
            markets_view.SELL_ELSE_AGE,
            markets_view.BUY_ELSE_AGE,
        }:
            item = _MarketNullableItem(item)
        super().setItem(row, column, item)

    def column_shown(self, index: int) -> bool:
        if 0 <= index < len(self.keys) and self.keys[index] == markets_view.AGE:
            return self.choices.get(markets_view.AGE, False)
        return super().column_shown(index)

    def set_column_shown(self, index: int, shown: bool) -> None:
        if 0 <= index < len(self.keys) and self.keys[index] == markets_view.AGE:
            self.choices[markets_view.AGE] = bool(shown)
            self._remember()
            self._show_columns()
            self.columns_changed.emit()
            return
        super().set_column_shown(index, shown)


class MarketsPanel(QWidget):
    """La facette « Marchés ». `view_name` : le nom d'une vue de la fiche qui la porte au fil des vues (« markets »,
    « consulted:markets »)."""

    scope_changed = Signal()
    board_rendered = Signal()

    def __init__(
        self, main: Any, view_name: Callable[[str], str], *, defer_read: Callable[[str], bool] | None = None
    ) -> None:
        super().__init__()
        self.main = main
        self.engine = main.engine
        self._view_name = view_name
        self._defer_read = defer_read
        self.address: int | None = None
        self._navigation_generation = 0
        self._station_context: _StationContext | None = None
        self._stations_summary: QToolButton | None = None
        self._stations_dialog: QDialog | None = None
        self._local_offers_dialog: QDialog | None = None
        self.station_focus_fallback: Callable[[], None] | None = None
        self.system_name: str | None = None
        self._pad_choice = "global"
        self._role_received_context: markets_role_context.MarketRole | None = None
        self.data: dict[str, Any] | None = None  # la partie « ici » : marchés, relevés, soute, moyennes, réglages
        self._observed_global_pad = self._global_pad()
        self._pad_refresh_due = False
        self.lines: list[markets.Line] = []
        self._hidden_pad_all_lines: list[markets.Line] | None = None
        self._hidden_pad_at: datetime | None = None
        self._hidden_pad_text_epoch: tuple[Any, ...] | None = None
        self._hidden_pad_text_cache: dict[tuple[str, tuple[markets.Quote, ...]], str] = {}
        self._hidden_pad_display_text: str | None = None
        self.around: markets.Around | None = None  # l'ailleurs montré (son rayon peut différer du rayon choisi)
        self._around_wanted: tuple[int, int] | None = None  # system and radius; the pad has its own serial
        self._trace_local: tuple[str, tuple[Any, ...], int, navigation_trace.Visit | None] | None = None
        self._trace_around_source = "cache"
        self._around_checked_visit: tuple[Any, ...] | None = None
        self._around_cache_probe: int | None = None
        self._here_serial = 0
        self._around_serial = 0
        self._here_pending = False
        # A speculative click owns a separate single-use identity.  It is
        # never assigned by the ordinary visible request path.
        self._preload_click_intent: object | None = None
        self._preload_data_waits_visible = False
        self._preload_visible_failure = False
        self._here_error: _MarketContext | None = None
        self._around_error: _MarketContext | None = None
        self._sheet_cache: SheetCache | None = None
        self._cache_key_provider: Callable[[], ProjectionKey | None] | None = None
        self._cache_key: ProjectionKey | None = None
        self._here_source_revision: tuple[int, int, int, int, int, int] | None = None
        self._around_source_revision: tuple[int, int, int, int, int, int] | None = None
        self._cache_commands_current = True
        stored_side = main._ui_state(SIDE_KEY)
        self.side = stored_side if stored_side in markets_view.SIDES else markets_view.DEFAULT_SIDE
        stored_scope = main._ui_state(SCOPE_KEY)
        self.scope = (
            stored_scope
            if stored_scope in markets_view.SCOPES
            else ("ores" if main._ui_state(ORES_KEY) == "1" else "all")
        )
        self.ores = self.scope != "all"
        self.carriers = main._ui_state(CARRIERS_KEY) == "1"
        stored_radius = main._ui_state(RADIUS_KEY)
        self.radius = int(stored_radius) if stored_radius in {str(r) for r in markets.RADII} else markets.DEFAULT_RADIUS
        self.old_open = main._ui_state(OLD_KEY) == "1"
        # Confirmed choices only; all sheets in this window share write serialization by address.
        self.excluded: frozenset[int] = frozenset()
        selection_ui = getattr(main, "_market_selection_ui", None)
        if selection_ui is None:
            selection_ui = _SelectionUi(main)
            main._market_selection_ui = selection_ui
        self._selection_ui: _SelectionUi = selection_ui
        self._selection_ui.changed.connect(self._selection_state_changed)
        self._selection_read_serial = 0
        self.selection_message: QLabel | None = None
        self.selection_retry: QToolButton | None = None
        self.restore_button: QToolButton | None = None
        self._sorts: dict[str, tuple[str, Qt.SortOrder]] = {}  # le tri choisi de chaque côté, pendant la session
        self._shown: tuple[Any, ...] | None = None  # ce que le tableau montre (son côté, ses colonnes)
        self._signature: tuple[Any, ...] | None = None  # son contenu, pour ne pas le remplir de nouveau à l'identique
        self._head_signature: tuple[Any, ...] | None = None
        self._fitting = False
        self._natural: list[int] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)
        # la tête : les marchés du système, une étiquette chacun (son infobulle dit tout), les anciens repliés
        self.head = FlowLayout(spacing=6, line_spacing=3)
        self.head_holder = QWidget()
        self.head_holder.setLayout(self.head)
        self.head.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.head_holder)
        self.old_toggle: QToolButton | None = None
        self._chips: list[QWidget] = []
        # la barre
        bar = FlowLayout(spacing=8, line_spacing=4)
        self.side_group = QButtonGroup(self)
        self.side_group.setExclusive(True)
        self.side_buttons: dict[str, QToolButton] = {}
        sides = QWidget()
        row = QHBoxLayout(sides)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        for key in markets_view.SIDES:
            button = QToolButton()
            button.setText(tr(markets_view.SIDE_WORDS[key]))
            button.setToolTip(tr(markets_view.SIDE_TIPS[key]))
            button.setCheckable(True)
            button.setChecked(key == self.side)
            self.side_group.addButton(button)
            self.side_buttons[key] = button
            button.clicked.connect(lambda _checked=False, side=key: self.set_side(side))
            row.addWidget(button)
        bar.addWidget(sides)
        self.scope_box = QComboBox()
        for key in markets_view.SCOPES:
            self.scope_box.addItem(tr(markets_view.SCOPE_WORDS[key]), key)
        self.scope_box.setCurrentIndex(markets_view.SCOPES.index(self.scope))
        self.scope_box.setToolTip(tr(markets_view.LOCAL_SCOPE_TIP))
        self.scope_box.setAccessibleName(tr(ORES_WORDS))
        self.scope_box.currentIndexChanged.connect(lambda _index: self.set_scope(self.scope_box.currentData()))
        bar.addWidget(self.scope_box)
        pad_row = QWidget()
        pad_layout = QHBoxLayout(pad_row)
        pad_layout.setContentsMargins(0, 0, 0, 0)
        pad_layout.setSpacing(4)
        self.pad_label = QLabel(tr(PAD_LABEL))
        self.pad_box = QComboBox()
        self.pad_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.pad_label.setBuddy(self.pad_box)
        self.pad_box.setAccessibleName(tr(PAD_LABEL))
        self.pad_box.addItem(tr(PAD_GLOBAL).format(tr(PAD_UNKNOWN)), "global")
        for value, label in (("S", PAD_SMALL), ("M", PAD_MEDIUM), ("L", PAD_LARGE)):
            self.pad_box.addItem(tr(label), value)
        for role in ship_roles.ROLE_KEYS:
            self.pad_box.addItem(tr(ROLE_CHOICE).format(tr(ROLE_LABELS[role])), "role:" + role)
        self.pad_box.addItem(tr(PAD_ALL), "all")
        self.pad_box.setToolTip(tr(PAD_NOTE))
        self.pad_box.currentIndexChanged.connect(self._pad_changed)
        pad_layout.addWidget(self.pad_label)
        pad_layout.addWidget(self.pad_box)
        bar.addWidget(pad_row)
        self.carriers_box = QCheckBox(tr(CARRIERS_WORDS).format(0))
        self.carriers_box.setChecked(self.carriers)
        self.carriers_box.toggled.connect(self.set_carriers)
        bar.addWidget(self.carriers_box)
        self.radius_label = QLabel(tr(RADIUS_WORDS))
        self.radius_box = QComboBox()
        for radius in markets.RADII:
            self.radius_box.addItem(tr(markets_view.LY_WORDS).format(radius), radius)
        self.radius_box.setCurrentIndex(markets.RADII.index(self.radius))
        self.radius_box.setToolTip(tr(RADIUS_TIP))
        self.radius_box.currentIndexChanged.connect(self._radius_changed)
        radius_row = QWidget()
        pair = QHBoxLayout(radius_row)
        pair.setContentsMargins(0, 0, 0, 0)
        pair.setSpacing(4)
        pair.addWidget(self.radius_label)
        pair.addWidget(self.radius_box)
        bar.addWidget(radius_row)
        self.status = QLabel("")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setStyleSheet(theme.muted_style())
        bar.addWidget(self.status)
        self.preload_retry = QToolButton()
        self.preload_retry.setText(tr(PRELOAD_RETRY))
        self.preload_retry.setToolTip(tr(PRELOAD_FAILED_TIP))
        self.preload_retry.setAccessibleDescription(tr(PRELOAD_FAILED_TIP))
        self.preload_retry.setAutoRaise(True)
        self.preload_retry.setStyleSheet(link_style())
        self.preload_retry.clicked.connect(self._retry_preload_confirmation)
        self.preload_retry.setVisible(False)
        bar.addWidget(self.preload_retry)
        self.recompute = QToolButton()
        self.recompute.setText(tr(RECOMPUTE_WORDS))
        self.recompute.setToolTip(tr(RECOMPUTE_TIP))
        self.recompute.setAutoRaise(True)
        self.recompute.setStyleSheet(link_style())  # ce qui se clique, en couleur d'accent (section 5.4)
        self.recompute.clicked.connect(lambda _checked=False: self.request_around(force=True))
        bar.addWidget(self.recompute)
        # le tableau commun : son tri, sa mémoire de colonnes (une colonne entièrement vide se masque d'elle-même), son
        # filtre sur le nom de la marchandise ; ses en-têtes rendus par `_say`
        # ses largeurs, la facette les pose elle-même (`fit_columns` : le nom de la marchandise se coupe en dernier)
        self.table = _MarketsTable(
            main, facet="markets", say=self._say, columns_key=COLUMNS_KEY, sizing=False, row_actions=False
        )
        self.table.setToolTip(tr(TABLE_TIP))
        self.table.setAccessibleDescription(tr(TABLE_TIP))
        self.copy_delegate = ElsewhereCopyDelegate(self)
        self.table.setItemDelegate(self.copy_delegate)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._row_menu)
        shortcuts = []
        for keys, slot in (
            (QKeySequence(Qt.Key.Key_Return), self.open_current),
            (QKeySequence(Qt.Key.Key_Enter), self.open_current),
            (QKeySequence(QKeySequence.StandardKey.Copy), self.copy_where),
            (QKeySequence(Qt.Key.Key_Menu), self._menu_current),
            (QKeySequence("Shift+F10"), self._menu_current),
        ):
            shortcut = QShortcut(keys, self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(slot)
            shortcuts.append(shortcut)
        self.table.list_keys = tuple(shortcuts)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().sectionResized.connect(self._on_section_resized)
        self.table.horizontalHeader().sortIndicatorChanged.connect(lambda _index, _order: self._show_sort_note())
        self.table.columns_changed.connect(self.fit_columns)
        self.table.viewport().installEventFilter(self)
        self._manual: dict[int, int] = {}
        self.tools = TableTools(self.table)
        self.tools.filter_edit.setToolTip(tr(FILTER_TIP))
        self.table.filtered.connect(self._show_filtered)
        bar.addWidget(self.tools.filter_edit)
        bar.addWidget(self.tools.count_label)
        bar.addWidget(self.tools.columns_button)
        self.sort_note = QLabel("")
        self.sort_note.setTextFormat(Qt.TextFormat.PlainText)
        self.sort_note.setStyleSheet(theme.muted_style())
        self.sort_note.setVisible(False)
        bar.addWidget(self.sort_note)
        layout.addLayout(bar)
        self.pad_note = QLabel(tr(PAD_NOTE))
        self.pad_note.setTextFormat(Qt.TextFormat.PlainText)
        self.pad_note.setWordWrap(True)
        self.pad_note.setStyleSheet(theme.muted_style())
        layout.addWidget(self.pad_note)
        self.local_note = QLabel("")
        self.local_note.setTextFormat(Qt.TextFormat.PlainText)
        self.local_note.setWordWrap(True)
        self.local_note.setStyleSheet(theme.muted_style())
        self.local_note.setVisible(False)
        layout.addWidget(self.local_note)
        self.zero_demand_goods: set[str] = set()
        self.zero_demand_note = QLabel()
        self.zero_demand_note.setTextFormat(Qt.TextFormat.PlainText)
        self.zero_demand_note.setWordWrap(True)
        self.zero_demand_note.hide()
        self.hidden_pad_button = QToolButton()
        self.hidden_pad_button.setCheckable(True)
        self.hidden_pad_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.hidden_pad_button.setArrowType(Qt.ArrowType.RightArrow)
        self.hidden_pad_button.setToolTip(tr(HIDDEN_PAD_TIP))
        self.hidden_pad_button.toggled.connect(self._toggle_hidden_pad)
        self.hidden_pad_button.setVisible(False)
        layout.addWidget(self.hidden_pad_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.hidden_pad_text = QTextBrowser()
        self.hidden_pad_text.setOpenExternalLinks(False)
        self.hidden_pad_text.setReadOnly(True)
        self.hidden_pad_text.setMaximumHeight(150)
        self.hidden_pad_text.setVisible(False)
        layout.addWidget(self.hidden_pad_text)
        self.tools.filter_edit.textChanged.connect(lambda _text: self._render_hidden_pad())
        layout.addWidget(self.zero_demand_note)
        layout.addWidget(self.table, 1)
        self.empty = QLabel("")
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet(theme.muted_style())
        self.empty.setVisible(False)
        layout.addWidget(self.empty)
        self._sync_carriers(0)

    # --- les en-têtes --------------------------------------------------------------------------------------------

    def _say(self, text: Any) -> str:
        """Le texte d'une cellule tel quel ; l'en-tête d'une colonne (sa clé) dans la langue de la fenêtre."""
        value = "" if text is None else str(text)
        return markets_view.header(value, self.side) if value.startswith(markets_view.KEY) else value

    # --- les choix de la barre -----------------------------------------------------------------------------------

    def set_side(self, side: str) -> None:
        """« Vendre », « Acheter » ou « Tout » : le tableau de ce côté, ton choix gardé."""
        if side not in markets_view.SIDES or side == self.side:
            self.side_buttons[self.side].setChecked(True)
            return
        self._remember_sort()
        self.side = side
        self.side_buttons[side].setChecked(True)
        self.main._persist(SIDE_KEY, side)
        self._render()

    def set_ores(self, checked: bool) -> None:
        """Preserve callers of the former global ore toggle."""
        self.set_scope("ores" if checked else "all")

    def set_scope(self, scope: str) -> None:
        """Choose a single commodity scope without changing quote selection or mining settings."""
        if scope not in markets_view.SCOPES or scope == self.scope:
            return
        self.scope = scope
        self.ores = scope != "all"
        blocker = QSignalBlocker(self.scope_box)
        self.scope_box.setCurrentIndex(markets_view.SCOPES.index(scope))
        del blocker
        self.main._persist(SCOPE_KEY, scope)
        self._render()
        self.scope_changed.emit()

    def set_carriers(self, checked: bool) -> None:
        """« Porte-vaisseaux » : leurs marchés en tête et leurs cotes ici ; l'ailleurs les exclut toujours."""
        self.carriers = bool(checked)
        self.main._persist(CARRIERS_KEY, "1" if self.carriers else "0")
        self._compose()
        self._show_head()
        self._render()

    def toggle_old(self) -> None:
        self.old_open = not self.old_open
        self.main._persist(OLD_KEY, "1" if self.old_open else "0")
        self._show_head()

    def _radius_changed(self, index: int) -> None:
        radius = self.radius_box.itemData(index)
        if radius not in markets.RADII or radius == self.radius:
            return
        self.radius = int(radius)
        self._around_serial += 1
        self.main._persist(RADIUS_KEY, str(self.radius))
        self.request_around()

    def _global_pad(self) -> str | None:
        """Use the received global setting, never an inferred ship identity."""
        settings = getattr(self.engine, "settings", None)
        value = (
            getattr(settings, "required_pad", None) if settings is not None else (self.data or {}).get("required_pad")
        )
        return value if value in {"S", "M", "L"} else None

    def _selected_role(self, choice: str | None = None) -> markets_role_context.MarketRole | None:
        choice = self._pad_choice if choice is None else choice
        if not choice.startswith("role:"):
            return None
        get_snapshot = getattr(self.engine, "role_snapshot", None)
        get_revision = getattr(self.engine, "role_context_stamp", None)
        get_generation = getattr(self.engine, "role_editor_generation", None)
        before = get_generation() if callable(get_generation) else get_revision() if callable(get_revision) else None
        snapshot = get_snapshot() if callable(get_snapshot) else None
        stamp = get_revision() if callable(get_revision) else None
        after = get_generation() if callable(get_generation) else stamp
        pending = (
            before != after
            or isinstance(stamp, tuple)
            and stamp
            and stamp[0] == "pending"
            or callable(get_generation)
            and (
                not isinstance(after, tuple)
                or len(after) != 3
                or after[1] != after[2]
                or not isinstance(stamp, tuple)
                or not stamp
                or stamp[0] != "received"
            )
        )
        revision = (after, stamp)
        return markets_role_context.resolve(None if pending else snapshot, choice.removeprefix("role:"), revision)

    def _pad_for_choice(self, choice: str, role: markets_role_context.MarketRole | None) -> str | None:
        if role is not None:
            return role.pad
        return self._global_pad() if choice == "global" else None if choice == "all" else choice

    def _effective_pad(self) -> str | None:
        choice = self._pad_choice
        return self._pad_for_choice(choice, self._selected_role(choice))

    def _role_pad_unknown(self) -> bool:
        role = self._selected_role()
        return role is not None and role.status != "known"

    def _local_pad(self) -> str | None:
        choice = self._pad_choice
        role = self._selected_role(choice)
        if role is not None and role.status != "known":
            return markets.UNKNOWN_SHIP_PAD
        return self._pad_for_choice(choice, role)

    def _around_section(
        self, radius: int, choice: str | None = None, role: markets_role_context.MarketRole | None = None
    ) -> str:
        choice = self._pad_choice if choice is None else choice
        base = f"markets:around:{radius}"
        if choice.startswith("role:"):
            role = self._selected_role(choice) if role is None else role
            fingerprint = hashlib.sha256(repr(role).encode("utf-8")).hexdigest()
            return f"{base}:role:{fingerprint}"
        return base if choice == "global" else f"{base}:pad:{choice}"

    def _update_pad_label(self) -> None:
        value = self._global_pad() or tr(PAD_UNKNOWN)
        self.pad_box.setItemText(0, tr(PAD_GLOBAL).format(value))
        role = self._selected_role()
        if role is None:
            self.pad_note.setText(tr(PAD_NOTE))
            return
        if role.status == "pending":
            details = tr(ROLE_PENDING)
        elif role.status == "unavailable":
            details = tr(ROLE_UNAVAILABLE)
        else:
            mode = tr(MODE_LABELS[role.mode]) if role.mode in MODE_LABELS else tr(ROLE_NO_SHIP)
            if role.ship_key:
                model = present.ship_label(role.model) if role.model else None
                ship = " · ".join(value for value in (role.ship_name, model, role.ship_ident) if value)
                ship = ship or _ship_label(role.model, role.ship_key, role.mode)
            else:
                ship = tr(ROLE_NO_SHIP)
            if role.pad is None:
                pad = tr(ROLE_UNKNOWN)
            elif role.pad_origin == "user":
                pad = tr(ROLE_PAD_USER).format(role.pad)
            elif role.pad_origin == "legacy":
                pad = tr(ROLE_PAD_LEGACY).format(role.pad)
            else:
                pad = tr(ROLE_PAD_OTHER).format(role.pad)
            equipment = tr(ROLE_EQUIPMENT_AT).format(_stamp(role.reference_at)) if role.reference_at else None
            details = " · ".join(value for value in (mode, ship, equipment, pad) if value)
        self.pad_note.setText(" · ".join((tr(ROLE_CHOICE).format(tr(ROLE_LABELS[role.role])), details, tr(ROLE_LOCAL))))

    def _observe_global_pad(self) -> bool:
        """Revoke work when a changed global setting is actually observed by this panel."""
        value = self._global_pad()
        if value == self._observed_global_pad:
            return False
        self._observed_global_pad = value
        self._update_pad_label()
        if self._pad_choice != "global":
            return False
        self._pad_refresh_due = True
        self._cache_commands_current = False
        self._here_serial += 1
        self._here_pending = False
        self._around_serial += 1
        self._around_wanted = None
        self._around_error = None
        self._around_source_revision = None
        self.around = None
        return True

    def _drop_wrong_pad_around(self) -> None:
        """Never present retained nearby offers under a different effective pad."""
        local_pad = self._local_pad()
        if self.around is not None and (local_pad == markets.UNKNOWN_SHIP_PAD or self.around.required_pad != local_pad):
            self.around = None
            self._around_source_revision = None
            self._around_wanted = None
            self._around_error = None
            self._around_serial += 1

    def _pad_changed(self, index: int) -> None:
        choice = self.pad_box.itemData(index)
        valid = {"global", "all", "S", "M", "L"} | {"role:" + role for role in ship_roles.ROLE_KEYS}
        if choice not in valid or choice == self._pad_choice:
            return
        self._pad_choice = choice
        self._role_or_pad_changed()

    def role_snapshot_changed(self) -> bool:
        """Retire only a changed local role receipt, including a pending source."""
        if self._pad_choice.startswith("role:") and self._selected_role() != self._role_received_context:
            self._role_or_pad_changed()
            return True
        return False

    def _role_or_pad_changed(self) -> None:
        pending_here = self._here_pending or self._pad_refresh_due
        self._role_received_context = self._selected_role()
        self._update_pad_label()
        self._around_serial += 1
        self._around_wanted = None
        self._around_error = None
        self._around_source_revision = None
        self.around = None
        self._here_serial += 1
        self._here_pending = False
        self._selection_read_serial += 1
        if self.data is not None:
            self._compose()
            self._show_head()
            self._render()
            self.request_around()
        if pending_here and self.address is not None:
            self.show_system(self.address, self.system_name)
        if self.address is not None:
            feedback = self._selection_ui.feedback.get(self.address)
            if feedback is not None and feedback.phase == "reading" and self._selection_read_active():
                self._request_selection_read()

    def _sync_carriers(self, count: int) -> None:
        self.carriers_box.setText(
            tr(CARRIERS_WORDS).format(present.integer_text(count) if type(count) is int else count)
        )
        self.carriers_box.setEnabled(count > 0)
        self.carriers_box.setToolTip(tr(CARRIERS_TIP) if count else tr(CARRIERS_NONE_TIP))

    # --- les données ---------------------------------------------------------------------------------------------

    def set_cache(self, cache: SheetCache, key_provider: Callable[[], ProjectionKey | None]) -> None:
        """Use the sheet owner's captured context; the store retains values only."""
        self._sheet_cache, self._cache_key_provider = cache, key_provider

    def _commands_current(self, *, around: bool = False) -> bool:
        if getattr(self.main, "_market_strict_verification_required", False):
            return False
        if self.role_snapshot_changed():
            return False
        if self._observe_global_pad():
            self.invalidate_commands()
            self._pad_refresh_due = True
            address, navigation, serial = self.address, self._navigation_generation, self._here_serial

            def refresh() -> None:
                if (
                    address is not None
                    and address == self.address
                    and navigation == self._navigation_generation
                    and serial == self._here_serial
                    and not self._here_pending
                ):
                    self.show_system(address, self.system_name)

            QTimer.singleShot(0, self, refresh)
            return False
        if not self._cache_commands_current:
            return False
        local_pad = self._local_pad()
        if around and (
            local_pad == markets.UNKNOWN_SHIP_PAD or self.around is None or self.around.required_pad != local_pad
        ):
            return False
        if self._sheet_cache is not None and self._cache_key is not None:
            if self._provided_cache_key(self.address) != self._cache_key:
                return False
            if self._sheet_cache.section_dirty(self._cache_key, "markets:here"):
                return False
            if self._here_source_revision != self._sheet_cache.source_revision(self.address, "markets:here"):
                return False
            if around:
                assert self.around is not None
                section = self._around_section(self.around.radius)
                if self._around_source_revision != self._sheet_cache.source_revision(self.address, section):
                    return False
                if self._sheet_cache.section_dirty(self._cache_key, section):
                    return False
        return True

    def invalidate_commands(self) -> None:
        """Revoke data-derived gestures without reading, computing or acknowledging a write."""
        self._cache_commands_current = False
        for chip in self._chips:
            if chip.property("market_id") is not None:
                chip.setEnabled(False)
        if self.restore_button is not None:
            self.restore_button.setEnabled(False)
        self._show_status()

    def _provided_cache_key(self, address: int | None) -> ProjectionKey | None:
        key = self._cache_key_provider() if self._cache_key_provider is not None else None
        return key if isinstance(key, ProjectionKey) and key.address == address else None

    def _remember_reading(self) -> None:
        cache, key = self._sheet_cache, self._cache_key
        if cache is None or key is None or self.data is None:
            return
        table = self.table
        column = table.currentColumn()
        row = table.row_key(table.currentRow()) if table.currentRow() >= 0 else None
        focus = QApplication.focusWidget()
        cache.set_reading(
            key,
            self._view_name("markets"),
            "markets",
            ReadingState(
                inner_scroll=(
                    ("table", table.verticalScrollBar().value()),
                    ("horizontal", table.horizontalScrollBar().value()),
                ),
                row_key=(row,) if row is not None else (),
                column_key=table.keys[column] if 0 <= column < len(table.keys) else None,
                focus_role="table" if focus is table or table.isAncestorOf(focus) else None,
            ),
        )

    def _restore_reading(self, key: ProjectionKey) -> None:
        cache = self._sheet_cache
        state = cache.get_reading(key, self._view_name("markets"), "markets") if cache is not None else None
        if state is None:
            return
        navigation = self._navigation_generation

        def restore() -> None:
            if self._cache_key != key or navigation != self._navigation_generation:
                return
            scroll = dict(state.inner_scroll)
            chosen = state.row_key[0] if state.row_key else None
            if self.table.select_address(None, scroll.get("table", 0), key=chosen):
                row = next((r for r in range(self.table.rowCount()) if self.table.row_key(r) == chosen), None)
                if row is not None and state.column_key in self.table.keys:
                    self.table.setCurrentCell(row, self.table.keys.index(state.column_key))
            self.table.verticalScrollBar().setValue(scroll.get("table", 0))
            self.table.horizontalScrollBar().setValue(scroll.get("horizontal", 0))
            if state.focus_role == "table" and self.isVisible():
                self.table.setFocus(Qt.FocusReason.OtherFocusReason)

        restore()
        QTimer.singleShot(0, self, restore)

    def _retain_here(self) -> None:
        cache, key = self._sheet_cache, self._cache_key
        if (
            cache is not None
            and key is not None
            and self.data is not None
            and self._provided_cache_key(self.address) == key
            and self._here_source_revision == cache.source_revision(self.address, "markets:here")
        ):
            cache.put(
                key,
                "markets:here",
                self.data,
                admission=(self._navigation_generation, self._here_serial, self._here_source_revision),
                received_at=time.monotonic(),
            )

    def _retain_around(self) -> None:
        cache, key = self._sheet_cache, self._cache_key
        if (
            cache is not None
            and key is not None
            and self.around is not None
            and self._provided_cache_key(self.address) == key
            and self._around_source_revision
            == cache.source_revision(self.address, self._around_section(self.around.radius))
        ):
            cache.put(
                key,
                self._around_section(self.around.radius),
                self.around,
                admission=(self._navigation_generation, self._around_serial, self._around_source_revision),
                received_at=time.monotonic(),
            )

    def _market_choice_safe(self, here: Any, address: int) -> bool:
        """Check the current scoped choice without changing panel state."""
        if not isinstance(here, dict) or here.get("address") != address:
            return False
        facts = _selection_facts(here.get("market_selection"), address)
        feedback = self._selection_ui.feedback.get(address)
        return (
            facts is not None
            and address not in self._selection_ui.pending
            and address not in self._selection_ui.calculation_errors
            and (feedback is None or feedback.phase == "saved")
            and self._selection_ui.read_current(address, facts)
        )

    def _fresh_cached_here(self, key: ProjectionKey | None, entry: Any = None) -> bool:
        """Inspect confirmed cache eligibility without presenting it."""
        cache = self._sheet_cache
        if cache is None or key is None:
            return False
        if entry is None:
            metadata = cache.market_here_metadata(key)
            if metadata is None:
                return False
            here = {
                "address": metadata.address,
                "market_selection": {
                    "system_address": metadata.selection_address,
                    "revision": metadata.selection_revision,
                    "signature": metadata.selection_signature,
                    "stamp": metadata.selection_stamp,
                    "ids": metadata.selection_ids,
                },
            }
            source_revision, received_at, dirty = metadata.source_revision, metadata.received_at, metadata.dirty
        else:
            if entry.received_at is None or len(entry.admission) != 3:
                return False
            here = entry.value
            source_revision, received_at, dirty = entry.admission[2], entry.received_at, entry.dirty
        age = time.monotonic() - received_at
        return (
            not dirty
            and 0 <= age < 60
            and source_revision == cache.source_revision(key.address, "markets:here")
            and self._market_choice_safe(here, key.address)
        )

    def _around_visit_key(self) -> tuple[Any, ...]:
        visit = getattr(self.main, "_navigation_visit", None)
        return (
            getattr(visit, "number", None),
            self._navigation_generation,
            self._cache_key,
            self.radius,
            self._local_pad(),
            self._pad_choice,
            self._around_source_revision,
        )

    def _restore_cached(self, key: ProjectionKey | None) -> bool:
        """Activate admitted facts without passing an old result through worker admission."""
        cache = self._sheet_cache
        if cache is None or key is None:
            return False
        entry = cache.get(key, "markets:here", allow_dirty=True)
        if entry is None or not isinstance(entry.value, dict):
            return False
        here = entry.value
        if here.get("address") != self.address:
            return False
        facts = _selection_facts(here.get("market_selection"), self.address)
        fresh = self._fresh_cached_here(key, entry)
        self._here_source_revision = entry.admission[2] if len(entry.admission) == 3 else None
        self.data = here
        if entry.dirty or self._here_source_revision != cache.source_revision(key.address, "markets:here"):
            self.data = {**here, "sale_estimates": {}}
        # A guide finishing in the same visit can present the board a second time
        # before its first paint. Keep the request that actually supplied these prices.
        visit = getattr(self.main, "_navigation_visit", None)
        if not (
            fresh
            and visit is not None
            and self._trace_local is not None
            and self._trace_local[1] == entry.admission
            and self._trace_local[3] is visit
        ):
            self._trace_local = ("cache" if fresh else "dated_cache", entry.admission, 0, None)
        self._update_pad_label()
        confirmed = self._selection_ui.confirmed.get(self.address)
        self.excluded = frozenset((confirmed or facts or {}).get("ids", here.get("excluded") or ()))
        self._cache_commands_current = fresh
        choice = self._pad_choice
        role = self._selected_role(choice)
        local_pad = (
            markets.UNKNOWN_SHIP_PAD
            if role is not None and role.status != "known"
            else self._pad_for_choice(choice, role)
        )
        around = (
            None
            if local_pad == markets.UNKNOWN_SHIP_PAD
            else cache.get(key, self._around_section(self.radius, choice, role), allow_dirty=True)
        )
        self.around = (
            around.value
            if around is not None
            and isinstance(around.value, markets.Around)
            and around.value.required_pad == local_pad
            else None
        )
        self._trace_around_source = (
            "dated_cache"
            if around is not None and (around.dirty or (self.around and self.around.prices_changed))
            else "cache"
        )
        self._around_source_revision = (
            around.admission[2] if around is not None and len(around.admission) == 3 else None
        )
        self._compose()
        self._show_head()
        self._render()
        self.board_rendered.emit()
        self._restore_reading(key)
        if fresh:
            if around is None or around.dirty or self.around is None:
                self.request_around()
            elif self._around_checked_visit != self._around_visit_key():
                # A clean board is immediately usable. Check its local revision once on return.
                self.request_around(cache_only=True)
        return fresh

    def trace_content(self, visit: navigation_trace.Visit, watched: QWidget | None) -> None:
        """Date the admitted local board and its first visible quote or empty result."""
        if self._trace_local is None or self.data is None or visit.address != self.address:
            return
        visit.cache("markets_around", self._trace_around_source if self.around is not None else "absent")
        if watched is not None:
            if not self.table.isHidden():
                surface = self.table.viewport()
            elif not self.empty.isHidden():
                surface = self.empty
            elif not self.local_note.isHidden():
                surface = self.local_note
            else:
                surface = self.head_holder
            if watched is not surface:
                return
        state, admission, request, origin = self._trace_local
        if origin is not visit and state == "received":
            state, request = "retained", 0
        painted = watched is not None and watched.isVisible() and not watched.visibleRegion().isEmpty()
        visit.content(state, admission, request, painted=painted)

    def _clear_market_data(self) -> None:
        """Invalidate admitted data and commands without removing a matching station receipt."""
        if self._local_offers_dialog is not None:
            self._local_offers_dialog.close()
        self._preload_click_intent = None
        self._preload_data_waits_visible = False
        self._preload_visible_failure = False
        self.preload_retry.setVisible(False)
        self._pad_refresh_due = False
        self.data = None
        self._trace_local = None
        self.lines = []
        self._hidden_pad_all_lines = None
        self._hidden_pad_at = None
        self._hidden_pad_text_epoch = None
        self._hidden_pad_text_cache.clear()
        self.around = None
        self._here_pending = False
        self._here_source_revision = None
        self._around_source_revision = None
        self._here_error = None
        self._around_wanted = None
        self._around_error = None
        self._shown = None
        self._signature = None
        self._head_signature = None
        self.excluded = frozenset()
        self._selection_read_serial += 1
        self.table.setRowCount(0)
        self._clear_head()
        self.empty.setVisible(False)
        self.local_note.clear()
        self.local_note.setVisible(False)
        self.zero_demand_goods.clear()
        self.zero_demand_note.hide()
        self.hidden_pad_button.setChecked(False)
        self.hidden_pad_button.setVisible(False)
        self.hidden_pad_text.clear()
        self._hidden_pad_display_text = None
        self.hidden_pad_text.setVisible(False)
        self.sort_note.clear()
        self.sort_note.setVisible(False)

    def _market_context(self, *, around: bool = False, prepared: bool = False) -> _MarketContext:
        """Snapshot the owner before its compute is scheduled."""
        assert self.address is not None
        choice = self._pad_choice
        role = self._selected_role(choice)
        return _MarketContext(
            self.address,
            self._navigation_generation,
            self._around_serial if around else self._here_serial,
            self.radius if around else None,
            self._cache_key if prepared else self._provided_cache_key(self.address),
            self._sheet_cache.source_revision(
                self.address, self._around_section(self.radius, choice, role) if around else "markets:here"
            )
            if self._sheet_cache is not None
            else None,
            choice,
            self._pad_for_choice(choice, role),
            role,
        )

    def _market_identity_current(self, context: _MarketContext, *, around: bool = False) -> bool:
        choice = self._pad_choice
        role = self._selected_role(choice)
        pad = self._pad_for_choice(choice, role)
        return (
            context.address == self.address
            and context.navigation == self._navigation_generation
            and context.serial == (self._around_serial if around else self._here_serial)
            and context.radius == (self.radius if around else None)
            and context.pad_choice == choice
            and context.role_context == role
            and (getattr(self.engine, "settings", None) is None or context.pad == pad)
        )

    def _current_market_context(self, context: _MarketContext, *, around: bool = False) -> bool:
        return self._market_identity_current(context, around=around) and (
            self._sheet_cache is None
            or (
                context.source_revision
                == self._sheet_cache.source_revision(
                    context.address,
                    self._around_section(context.radius, context.pad_choice, context.role_context)
                    if around
                    else "markets:here",
                )
                and context.cache_key == self._provided_cache_key(self.address)
            )
        )

    def _prepared_market_context_current(self, context: _MarketContext) -> bool:
        """Use the visible request's already captured key without a new live snapshot."""
        return self._market_identity_current(context) and (
            self._sheet_cache is None
            or (
                context.source_revision == self._sheet_cache.source_revision(context.address, "markets:here")
                and context.cache_key == self._cache_key
            )
        )

    def show_waiting(self, name: str | None) -> None:
        """La fiche passe à un autre système : rien de l'ancien, en attendant le nouveau."""
        self._remember_reading()
        self._cache_key = None
        self._navigation_generation += 1
        self._station_context = None
        self._close_stations()
        self.address = None
        self._clear_market_data()
        self.status.setText(tr("calcul…"))
        self.status.setToolTip("")
        self.status.setAccessibleDescription("")
        self.recompute.setEnabled(False)

    def show_system(self, address: int | None, name: str | None) -> None:
        """Les marchés d'un système, relus au fil des vues (quelques millisecondes) chaque fois que la fiche se refait :
        tes amarrages, ta soute et les prix suivent ; l'ailleurs gardé reste, le sien est demandé ensuite."""
        if getattr(self.main, "_market_strict_verification_required", False):
            self.show_waiting(name)
            return
        if address is None:
            self.show_waiting(name)
            self.status.setText("")
            self.empty.setText(tr(markets_view.NO_MARKET_WORDS))
            self.empty.setVisible(True)
            return
        if self._defer_read is not None and self._defer_read("markets"):
            return
        if address != self.address:
            self._remember_reading()
            self._navigation_generation += 1
            self._pad_choice = "global"
            self._role_received_context = None
            with QSignalBlocker(self.pad_box):
                self.pad_box.setCurrentIndex(self.pad_box.findData("global"))
            self._update_pad_label()
            if self._station_context is not None and self._station_context.address != address:
                self._station_context = None
            self._close_stations()
            self._clear_market_data()
        self.address, self.system_name = int(address), name
        self._observe_global_pad()
        pad_revalidation = self._pad_refresh_due
        self._pad_refresh_due = False
        self._drop_wrong_pad_around()
        self._remember_reading()
        previous_key = self._cache_key
        key = self._provided_cache_key(self.address)
        self._cache_key = key
        if previous_key != key:
            self._around_serial += 1
            self._around_wanted = None
            self._selection_read_serial += 1
        if key is not None and self._here_pending and previous_key == key:
            return
        if not self._preload_visible_failure and self._restore_cached(key):
            return
        self._here_serial += 1
        context = self._market_context()
        cached_context = self._market_context(around=True)
        cached_pending = self._around_wanted is not None
        self._here_pending = True
        self._here_error = None
        self._cache_commands_current = not (key is not None or pad_revalidation or self._preload_visible_failure)
        self._show_status()
        view = self._view_name("markets")

        def compute() -> _HereResult:
            try:
                with navigation_trace.phase("markets_local_facts"):
                    here = self.engine.markets_here(context.address, name)
            except Exception:  # noqa: BLE001 - preserve the worker diagnostic before returning safe UI state
                log.exception("Failed to compute view %s", view)
                return _HereResult(context, None, cached_context, failed=True)
            if cached_context.role_context is not None and (
                cached_context.role_context.status != "known" or cached_context.role_context != self._selected_role()
            ):
                return _HereResult(context, here, cached_context, around_pending=cached_pending)
            try:
                kwargs: dict[str, Any] = {"cached": True, "required_pad_override": cached_context.pad}
                with navigation_trace.phase("markets_around_cache"):
                    cached = self.engine.markets_around(context.address, cached_context.radius, **kwargs)
            except Exception:  # noqa: BLE001 - the local read remains usable when its independent cache fails
                log.exception("Failed to compute cached elsewhere data for view %s", view)
                return _HereResult(context, here, cached_context, around_failed=True, around_pending=cached_pending)
            return _HereResult(context, here, cached_context, cached, around_pending=cached_pending)

        self.main._request_view(view, compute, self._apply_here)
        self.main._hurry_view(view)

    def _retry_preload_confirmation(self) -> None:
        """Retry the ordinary local read only after the user requests it."""
        if self._preload_visible_failure and not self._here_pending and self.address is not None:
            self.show_system(self.address, self.system_name)

    def _admit_prepared_here(self, here: dict[str, Any]) -> bool:
        """Consume a prepared value only while the real visible request waits."""
        if not self._here_pending or self.address is None or not self.isVisible():
            return False
        if not self._market_choice_safe(here, self.address):
            return False
        intent = object()
        self._preload_click_intent = intent
        payload = _HereResult(
            self._market_context(prepared=True), here, self._market_context(around=True, prepared=True)
        )
        return self._apply_preload_here(payload, intent=intent)

    def _apply_preload_here(self, payload: Any, *, intent: object) -> bool:
        """Try a separately verified speculative receipt while its click waits.

        The caller owns database, hold, expiry and source verification.  This
        guard does not certify those inputs and is not used by ordinary reads.
        """
        if intent is None or self._preload_click_intent is not intent:
            return False
        # Do not allow a reentrant callback to reuse this intent or clear a
        # later one; the ordinary visible request remains independently owned.
        self._preload_click_intent = None
        if (
            not self._here_pending
            or not self.isVisible()
            or getattr(self.main, "quitting", False)
            or not isinstance(payload, _HereResult)
            or not self._prepared_market_context_current(payload.context)
            or self._preload_click_intent is not None
            or not self._here_pending
        ):
            return False
        return self._apply_here(payload, _speculative=True)

    def _apply_here(self, payload: Any, *, selection_only: bool = False, _speculative: bool = False) -> bool:
        if getattr(self.main, "_market_strict_verification_required", False):
            self.invalidate_commands()
            return False
        if self._observe_global_pad():
            self.show_system(self.address, self.system_name)
            return False
        if not isinstance(payload, _HereResult) or not self._market_identity_current(payload.context):
            navigation_trace.refused("market_identity")
            return False
        context_current = (
            self._prepared_market_context_current(payload.context)
            if _speculative
            else self._current_market_context(payload.context)
        )
        if not context_current:
            navigation_trace.refused("market_context")
            if _speculative:
                return False
            self._here_pending = False
            if self._preload_data_waits_visible or self._preload_visible_failure:
                self._preload_data_waits_visible = False
                self._preload_visible_failure = True
                self._here_error = payload.context
            self.invalidate_commands()
            return False
        if payload.failed:
            navigation_trace.refused("market_read_failed")
            if _speculative:
                return False
            self._here_pending = False
            self._preload_click_intent = None
            if self._preload_data_waits_visible:
                self._preload_data_waits_visible = False
                self._preload_visible_failure = True
                self.invalidate_commands()
            self._here_error = payload.context
            if self._sheet_cache is not None:
                self._sheet_cache.invalidate(self.address, sections=("markets:here",))
            self._show_status()
            return False
        if _speculative and not self._here_pending:
            return False
        here = payload.here or {}
        if here.get("address") != self.address:
            navigation_trace.refused("market_system")
            return False  # demandés pour un autre système : les bons sont en route
        facts = _selection_facts(here.get("market_selection"), self.address)
        floor = self._selection_ui.expected.get(self.address)
        if (
            self.address not in self._selection_ui.pending
            and (floor is not None or self.address in self._selection_ui.calculation_errors)
            and not self._selection_ui.read_current(self.address, facts)
        ):
            navigation_trace.refused("market_selection")
            if (
                not _speculative
                and (self._preload_data_waits_visible or self._preload_visible_failure)
                and self._here_pending
                and self._market_identity_current(payload.context)
            ):
                self._here_pending = False
                self._preload_data_waits_visible = False
                self._preload_visible_failure = True
                self._here_error = payload.context
                self.invalidate_commands()
            return False
        if _speculative and not self._here_pending:
            return False
        # An accepted speculative result does not complete the separately
        # scheduled visible request.  Its eventual callback remains decisive.
        self._here_pending = _speculative
        self._preload_data_waits_visible = _speculative
        if not _speculative:
            self._preload_click_intent = None
            self._preload_visible_failure = False
        self._here_error = None
        self._cache_key = payload.context.cache_key
        self._here_source_revision = payload.context.source_revision
        self._cache_commands_current = (
            not _speculative
            and not getattr(self.main, "_market_strict_verification_required", False)
            and (self._sheet_cache is None or self.address not in self._selection_ui.pending)
        )
        if selection_only:
            # A successfully admitted D269 repair supersedes older ordinary reads, without another receipt.
            self._here_serial += 1
        self.data = dict(here)
        self._trace_local = (
            "prepared" if _speculative else "received",
            (self._navigation_generation, self._here_serial, self._here_source_revision),
            0 if _speculative else navigation_trace.admitted("markets"),
            getattr(self.main, "_navigation_visit", None),
        )
        if getattr(self.engine, "settings", None) is None:
            self._observed_global_pad = self._global_pad()
        self._update_pad_label()
        self._drop_wrong_pad_around()
        if self.address not in self._selection_ui.pending:
            self.excluded = frozenset(facts["ids"] if facts is not None else here.get("excluded") or ())
            if not _speculative:
                self._selection_ui.accept(self.address, facts)
        else:
            # A read may observe the SQL write before its handle has acknowledged COMMIT.
            confirmed = self._selection_ui.confirmed.get(self.address)
            if confirmed is not None:
                self.excluded = frozenset(confirmed["ids"])
            self.data["excluded"] = sorted(self.excluded)
            self.data["market_selection"] = confirmed
        cache_current = (
            not selection_only
            and not _speculative
            and not payload.around_pending
            and self._current_market_context(payload.around_context, around=True)
            and self._around_wanted is None
        )
        if cache_current:
            if payload.around_failed:
                self._around_error = payload.around_context
                self._around_serial += 1
            elif (
                payload.around is not None
                and payload.around.address == self.address
                and payload.around.required_pad
                == (
                    self._effective_pad()
                    if payload.around_context.pad_choice == "global" and getattr(self.engine, "settings", None) is None
                    else payload.around_context.pad
                )
            ):
                self.around = payload.around
                self._trace_around_source = "cache"
                navigation_trace.admitted("markets_around")
                self._around_source_revision = payload.around_context.source_revision
                self._around_checked_visit = self._around_visit_key()
                self._around_serial += 1
        self._compose()
        self._show_head()
        self._render()
        self.board_rendered.emit()
        if not _speculative and self.address not in self._selection_ui.pending:
            self._retain_here()
        if cache_current and payload.around is not None and not payload.around_failed:
            self._retain_around()
        if (
            not selection_only
            and not _speculative
            and self._around_error is None
            and not payload.around_failed
            and (self.around is None or self.around.radius != self.radius or (cache_current and payload.around is None))
        ):
            self.request_around()
        return True

    def request_around(self, *, force: bool = False, cache_only: bool = False) -> None:
        """Le meilleur prix ailleurs, au rayon choisi : gardé par le moteur (par système et par rayon), sinon calculé au
        fil des vues ; `force` (« Recalculer ») le refait. Le tableau garde l'ailleurs d'avant jusque-là."""
        if self._preload_data_waits_visible or self._preload_visible_failure:
            return
        if self._observe_global_pad():
            self.show_system(self.address, self.system_name)
            return
        if (
            getattr(self.main, "_market_strict_verification_required", False)
            or self.address is None
            or self.data is None
        ):
            return
        if self.data.get("position") is None or self._role_pad_unknown():
            self._show_status()
            return
        key = (self.address, self.radius)
        if self._around_wanted == key and not force:
            return
        if self._defer_read is not None and self._defer_read("markets_probe" if cache_only else "markets_around"):
            return
        self._around_wanted = key
        self._around_serial += 1
        self._around_cache_probe = self._around_serial if cache_only else None
        context = self._market_context(around=True)
        self._around_error = None
        self._show_status()
        view = self._view_name("markets_around")

        def compute() -> _AroundResult:
            if context.role_context is not None and (
                context.role_context.status != "known" or context.role_context != self._selected_role()
            ):
                return _AroundResult(context)
            try:
                kwargs: dict[str, Any] = {"required_pad_override": context.pad}
                if cache_only:
                    kwargs["cached"] = True
                else:
                    kwargs["force"] = force
                result = self.engine.markets_around(context.address, context.radius, **kwargs)
            except Exception:  # noqa: BLE001 - keep the original traceback in the technical diagnostic only
                log.exception("Failed to compute view %s", view)
                return _AroundResult(context, failed=True)
            return _AroundResult(context, result)

        self.main._request_view(view, compute, self._apply_around)

    def _apply_around(self, payload: Any) -> None:
        if getattr(self.main, "_market_strict_verification_required", False):
            self.invalidate_commands()
            return
        if self._observe_global_pad():
            self.show_system(self.address, self.system_name)
            return
        if not isinstance(payload, _AroundResult) or not self._market_identity_current(payload.context, around=True):
            navigation_trace.refused("market_identity")
            return
        if not self._current_market_context(payload.context, around=True):
            navigation_trace.refused("market_context")
            self._around_wanted = None
            self.invalidate_commands()
            return
        self._around_wanted = None
        if payload.failed:
            navigation_trace.refused("market_read_failed")
            self._around_error = payload.context
            if self._sheet_cache is not None:
                self._sheet_cache.invalidate(self.address, sections=(self._around_section(self.radius),))
            self._show_status()
            return
        if payload.around is not None and payload.around.required_pad != payload.context.pad:
            navigation_trace.refused("market_pad")
            self._around_error = payload.context
            self._show_status()
            return
        self._around_error = None
        cache_probe = self._around_cache_probe == payload.context.serial
        self._around_cache_probe = None
        if cache_probe and payload.around is None:
            self.request_around()
            return
        self._around_source_revision = payload.context.source_revision
        self._around_checked_visit = self._around_visit_key()
        if cache_probe and self.around == payload.around:
            self._show_status()
            return
        self.around = payload.around
        self._trace_around_source = "cache" if cache_probe else "received"
        self._render()
        navigation_trace.admitted("markets_around")
        self.board_rendered.emit()
        self._retain_around()

    # --- l'affichage ---------------------------------------------------------------------------------------------

    def _now(self) -> datetime:
        stamp = (self.data or {}).get("now")
        try:
            return parse_timestamp(stamp) if stamp else datetime.now(UTC)
        except ValueError:
            return datetime.now(UTC)

    def _compose(self) -> None:
        """Les lignes du tableau d'après les données « ici » et « Porte-vaisseaux » (`markets.board`)."""
        data = self.data or {}
        now = self._now()
        self._hidden_pad_all_lines = None
        self._hidden_pad_at = now
        self._hidden_pad_text_epoch = None
        self._hidden_pad_text_cache.clear()
        self.lines = markets.board(
            data.get("markets") or [],
            data.get("listings") or [],
            now=now,
            max_age_hours=data.get("max_age_hours"),
            required_pad=self._local_pad(),
            carriers=self.carriers,
            hold=data.get("hold") or {},
            excluded=self.excluded,
        )

    # --- les marchés que tu écartes du tableau (D243) ---------------------------------------------------------------

    def set_market(self, market_id: int, used: bool) -> None:
        """Un clic sur un marché de la tête : ses cotes comptent dans le tableau (`used`), ou il en est écarté."""
        chosen = self.excluded - {int(market_id)} if used else self.excluded | {int(market_id)}
        self._set_excluded(chosen)

    def _market_toggled(self, address: int | None, market_id: int, used: bool) -> None:
        if (
            not self._commands_current()
            or address != self.address
            or not any(market.market_id == market_id for market in (self.data or {}).get("markets") or [])
        ):
            return
        self.set_market(market_id, used)

    def _restore_checks(self) -> None:
        for widget in self._chips:
            market_id = widget.property("market_id")
            if market_id is not None and isinstance(widget, QToolButton):
                with QSignalBlocker(widget):
                    widget.setChecked(int(market_id) not in self.excluded)

    def restore_all(self) -> None:
        """« Reprendre les n marchés écartés » : tous les marchés du système comptent de nouveau."""
        self._set_excluded(frozenset())

    def _set_excluded(self, chosen: frozenset[int]) -> None:
        """Request one scoped intention; prices and checked states remain committed until its receipt."""
        chosen = frozenset(int(market_id) for market_id in chosen)
        self._restore_checks()
        if not self._commands_current():
            return
        if self.address is None or chosen == self.excluded:
            self._head_signature = None  # rien ne change : la pastille cliquée reprend son état
            self._show_head()
            return
        changed = chosen ^ self.excluded
        names = [market.name for market in (self.data or {}).get("markets") or [] if market.market_id in changed]
        intent = i18n.interface().names(names)
        self._selection_ui.begin(self.address, chosen, self.excluded, intent)

    def _selection_read_active(self) -> bool:
        """Read a committed choice on the active page even while its host is hidden."""
        return self.isVisible() or (
            isinstance(self.main, QWidget) and self.main.isAncestorOf(self) and self.isVisibleTo(self.main)
        )

    def _selection_state_changed(self, address: int) -> None:
        feedback = self._selection_ui.feedback.get(address)
        if self._sheet_cache is not None and (feedback is None or feedback.phase != "saved"):
            self._sheet_cache.invalidate(address, sections=("markets:here",))
        if address != self.address or self.data is None:
            return
        self._restore_checks()
        facts = self._selection_ui.confirmed.get(address)
        if facts is not None and address not in self._selection_ui.pending:
            self.excluded = frozenset(facts["ids"])
            self.data = {**self.data, "excluded": sorted(self.excluded), "market_selection": facts}
            self._compose()
            self._render()
        self._show_head()
        feedback = self._selection_ui.feedback.get(address)
        if feedback is not None and feedback.phase == "reading" and self._selection_read_active():
            self._request_selection_read()

    def _request_selection_read(self) -> None:
        """Read this choice locally without touching the independent elsewhere cache or repeating SQL."""
        if self.address is None or self.address in self._selection_ui.pending:
            return
        self._selection_read_serial += 1
        token, address, name = self._selection_read_serial, self.address, self.system_name
        context = self._market_context()
        feedback = self._selection_ui.feedback.get(address)
        serial = feedback.serial if feedback else 0

        def apply(payload: Any) -> None:
            if token != self._selection_read_serial or address != self.address:
                return
            current = self._selection_ui.feedback.get(address)
            if current is not None and current.serial != serial:
                return
            valid = isinstance(payload, dict) and payload.get("address") == address
            facts = _selection_facts(payload.get("market_selection"), address) if valid else None
            if not self._selection_ui.read_current(address, facts):
                self._selection_ui.failed_read(address, serial)
                return
            result = _HereResult(context, payload, self._market_context(around=True))
            if not self._apply_here(result, selection_only=True):
                self._selection_ui.failed_read(address, serial)

        try:
            self.main._request_view(
                self._view_name("markets_selection"), lambda: self.engine.markets_here(address, name), apply
            )
            hurry = getattr(self.main, "_hurry_view", None)
            if hurry is not None:
                hurry(self._view_name("markets_selection"))
        except Exception:  # noqa: BLE001 - local scheduling failures use the same safe repair
            self._selection_ui.failed_read(address, serial)

    def retry_selection_read(self) -> None:
        """Repair local projections of an already committed choice; never retry the write."""
        if self.address is None or self.address in self._selection_ui.pending:
            return
        feedback = self._selection_ui.feedback.get(self.address)
        if feedback is None:
            if self.address not in self._selection_ui.calculation_errors:
                return
            feedback = _SelectionFeedback(0, "reading")
            self._selection_ui.feedback[self.address] = feedback
        try:
            self.engine.request_market_selection_refresh(self.address)
        except Exception:  # noqa: BLE001 - raw callbacks/SQL details do not enter local feedback
            self._selection_ui.failed_read(self.address, feedback.serial)
            return
        feedback.phase = "reading"
        self._selection_ui.changed.emit(self.address)

    def selection_changed(self, selection: dict[str, Any]) -> None:
        """A committed engine event invalidates this sheet; only its subsequent scoped read is adopted."""
        if not isinstance(selection, dict):
            return
        address = selection.get("system_address")
        facts = _selection_facts(selection, address)
        if facts is None:
            return
        floor = self._selection_ui.expected.get(address)
        if floor is not None and not _selection_current(facts, floor):
            return
        self._selection_ui.expect(address, facts)
        if self._sheet_cache is not None:
            self._sheet_cache.invalidate(address, sections=("markets:here",))
        if address != self.address:
            return
        if (
            self.data
            and self.data.get("sale_estimates")
            and self.data.get("sale_estimate_exclusions") != frozenset(facts["ids"])
        ):
            self.data = {**self.data, "sale_estimates": {}}
            self._render()
        if address in self._selection_ui.pending:
            return
        feedback = self._selection_ui.feedback.get(address)
        if feedback is None:
            feedback = _SelectionFeedback(0, "reading")
            self._selection_ui.feedback[address] = feedback
        # A failed post-COMMIT projection still offers its explicit local repair.
        if feedback.phase == "read_failed":
            return
        if self._selection_read_active():
            self._request_selection_read()

    def local_calculation_failed(self, stamp: str, *, address: int | None = None) -> None:
        """Keep a scoped guide failure independently of successful market-price readings."""
        wanted = self.address if address is None else address
        if isinstance(wanted, int) and not isinstance(wanted, bool):
            self._selection_ui.calculation_failed(wanted, stamp)

    def local_calculation_ready(self, stamp: str, *, address: int | None = None) -> None:
        """Resolve the matching guide failure, or an obsolete failure after a newer correlated guide result."""
        wanted = self.address if address is None else address
        if isinstance(wanted, int) and not isinstance(wanted, bool):
            self._selection_ui.calculation_ready(wanted, stamp)

    def receive_stations(
        self,
        address: int,
        name: str | None,
        generation: int,
        details: present.StationDetails,
        *,
        lang: Lang | None = None,
    ) -> bool:
        """Admit a document block before first opening; never show it under the previous address."""
        if (
            isinstance(address, bool)
            or not isinstance(address, int)
            or address <= 0
            or isinstance(generation, bool)
            or not isinstance(generation, int)
            or generation < 0
            or not isinstance(details, present.StationDetails)
            or details.state not in ("present", "absent")
            or not isinstance(details.block, sheet.BlockText)
            or details.block.key != "stations"
            or (details.state == "absent") != isinstance(details.block, sheet.Gap)
            or (self._station_context is not None and generation < self._station_context.generation)
        ):
            return False
        previous = self._station_context
        block = copy.deepcopy(details.block)
        self._station_context = _StationContext(
            address, generation, name, present.StationDetails(details.state, block), None if lang is None else lang.code
        )
        if previous is not None and previous.address != address:
            self._close_stations()
        if self.address == address and self.data is not None:
            self._show_head()
        return True

    def has_station_details(self, reference: sheet.FacetReference) -> bool:
        """Confirm receipt without requiring a first Markets read."""
        context = self._station_context
        return context is not None and (context.address, context.generation) == (
            reference.address,
            reference.generation,
        )

    def clear_station_details(self) -> None:
        self._station_context = None
        self._close_stations()
        if self.data is not None:
            self._show_head()

    def _close_stations(self) -> None:
        if self._stations_dialog is not None:
            self._stations_dialog.close()

    def _open_stations(self, context: _StationContext) -> None:
        """Show the received block once, frozen until closed or the system context changes."""
        if context != self._station_context or context.address != self.address:
            return
        if self._stations_dialog is not None:
            self._stations_dialog.raise_()
            self._stations_dialog.activateWindow()
            return
        section = sheet.Section("", key="stations")
        language = None if context.language is None else i18n.lang(context.language)
        say = tr if language is None else language.tr
        if not (self.data or {}).get("markets"):
            section.p(say(markets_view.NO_MARKET_WORDS))
        section.note(context.details.block)
        document = sheet.Document(context.name or "", "", [], [section])
        dialog = QDialog(self)
        dialog.setModal(False)
        dialog.setWindowTitle(say(markets_view.STATIONS_TITLE).format(context.name or ""))
        layout = QVBoxLayout(dialog)
        browser = QTextBrowser()
        browser.setReadOnly(True)
        browser.setOpenLinks(False)
        browser.setOpenExternalLinks(False)
        install_text_tips(browser)
        language_options = {} if language is None else {"lang": language}
        browser.setHtml(sheet.render_html_doc(document, header=False, colors=theme.html_colors(), **language_options))
        layout.addWidget(browser)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(say("Fermer"))
        buttons.rejected.connect(dialog.close)
        layout.addWidget(buttons)
        navigation = self._navigation_generation

        def closed() -> None:
            if self._stations_dialog is dialog:
                self._stations_dialog = None

            def restore_focus() -> None:
                if self._stations_dialog is not None:
                    return
                summary = self._stations_summary
                if (
                    navigation == self._navigation_generation
                    and self.address == context.address
                    and summary is not None
                    and summary.isVisible()
                    and summary.isEnabled()
                ):
                    summary.setFocus(Qt.FocusReason.OtherFocusReason)
                elif self.station_focus_fallback is not None:
                    self.station_focus_fallback()

            QTimer.singleShot(0, self, restore_focus)
            dialog.deleteLater()

        dialog.finished.connect(closed)
        self._stations_dialog = dialog
        dialog.resize(640, 360)
        dialog.show()
        browser.setFocus(Qt.FocusReason.OtherFocusReason)

    def _clear_head(self) -> None:
        while self.head.count():
            item = self.head.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._chips = []
        self.old_toggle = None
        self.restore_button = None
        self.selection_message = None
        self.selection_retry = None
        self._stations_summary = None

    def _chip(self, chip: dict[str, Any]) -> QWidget:
        """A selectable market is a checked chip; exclusion strikes it through with a dashed border.
        Unusable markets are plain names with their reason. Included sources show a tick;
        excluded sources keep their muted text."""
        if not chip.get("selectable"):
            label = QLabel(chip["text"])
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setToolTip(chip["tip"])
            label.setStyleSheet(f"color: {theme.color('muted')}; padding: 1px 8px;")  # informe : lisible, 4,5:1
            return label
        out = bool(chip.get("excluded"))
        tone = chip["tone"]
        button = QToolButton()
        button.setText(theme.selection_chip_text(chip["text"], included=not out))
        button.setAccessibleName(chip["text"])
        button.setToolTip(chip["tip"])
        button.setCheckable(True)
        button.setChecked(not out)
        button.setEnabled(self._cache_commands_current)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        font = button.font()
        font.setStrikeOut(out)
        button.setFont(font)
        button.setStyleSheet(theme.selection_chip_style(excluded=out, muted=tone in ("muted", "faint")))
        market_id = int(chip["market_id"])
        button.setProperty("market_id", market_id)
        button.setProperty("market_address", self.address)
        operation = self._selection_ui.pending.get(self.address)
        if operation is not None and market_id in operation.chosen ^ operation.previous:
            button.setText(button.text() + " · …")
            button.setToolTip(button.toolTip() + "\n" + tr(SELECTION_WRITING))
        button.toggled.connect(
            lambda checked, address=self.address, market_id=market_id: self._market_toggled(address, market_id, checked)
        )
        return button

    def _show_head(self) -> None:
        """Show fresh markets first, with old and unusable markets folded and their reasons readable.
        List carriers when requested, otherwise their hidden count; include stations with no readings."""
        data = self.data or {}
        found = data.get("markets") or []
        now = self._now()
        groups = markets_view.chips(
            found,
            now,
            max_age_hours=data.get("max_age_hours"),
            required_pad=self._local_pad(),
            excluded=self.excluded,
        )
        carriers = len(groups["carriers"])
        self._sync_carriers(carriers)
        listed = len(found) - (0 if self.carriers else carriers)
        station_context = self._station_context
        if station_context is not None and station_context.address != self.address:
            station_context = None
        feedback = self._selection_ui.feedback.get(self.address)
        calculation_failed = self.address in self._selection_ui.calculation_errors
        feedback_signature = (feedback.serial, feedback.phase, feedback.intent) if feedback else None
        signature = (
            i18n.current(),
            self._cache_commands_current,
            self.old_open,
            self.carriers,
            repr(groups),
            tuple(data.get("silent") or ()),
            tuple(sorted(self.excluded)),
            feedback_signature,
            self._selection_ui.calculation_errors.get(self.address),
            station_context,
        )
        if signature == self._head_signature and self._chips:
            return  # la même tête : ses étiquettes restent (et l'infobulle que tu lis)
        self._head_signature = signature
        focused = QApplication.focusWidget()
        focus_key = None
        if focused in self._chips:
            if focused.property("market_id") is not None:
                focus_key = ("market", focused.property("market_id"))
            else:
                focus_key = (focused.property("selection_role"), None)
        self._clear_head()
        if station_context is not None:
            language = None if station_context.language is None else i18n.lang(station_context.language)
            say = tr if language is None else language.tr
            plural = ntr if language is None else language.ntr
            title = StationSummaryButton()
            title.setText(
                plural(*markets_view.STATIONS_SUMMARY, listed).format(listed)
                if found
                else say(markets_view.STATIONS_NO_QUOTES)
            )
            title.setToolTip(
                plural(*markets_view.MARKETS_TITLE, listed).format(listed)
                if found
                else say(markets_view.NO_MARKET_WORDS)
            )
            title.setCheckable(False)
            title.setAutoRaise(False)
            title.setCursor(Qt.CursorShape.PointingHandCursor)
            title.setStyleSheet(theme.command_chip_style())
            title.setProperty("selection_role", "stations")
            title.clicked.connect(lambda _checked=False, context=station_context: self._open_stations(context))
            self._stations_summary = title
            self.head.addWidget(title)
            self._chips.append(title)
        elif not found:
            title = QLabel(tr(markets_view.NO_MARKET_WORDS))
            title.setWordWrap(True)
            title.setStyleSheet(theme.muted_style())
            self.head.addWidget(title)
            self._chips.append(title)
        else:
            title = QLabel(ntr(*markets_view.MARKETS_TITLE, listed).format(listed))
            theme.set_font(title, "body", bold=True)
            self.head.addWidget(title)
            self._chips.append(title)
        if feedback is not None or calculation_failed:
            words = {
                "writing": SELECTION_WRITING,
                "failed": SELECTION_FAILED,
                "reading": SELECTION_READING,
                "read_failed": SELECTION_READ_FAILED,
                "saved": SELECTION_SAVED,
            }
            phase = feedback.phase if feedback is not None else None
            failed_calculation_visible = calculation_failed and phase != "writing"
            text = tr(words[phase]) if phase is not None else ""
            if failed_calculation_visible:
                text = (
                    text + " · " + tr(SELECTION_CALCULATION_FAILED)
                    if phase in ("failed", "read_failed")
                    else tr(SELECTION_CALCULATION_FAILED)
                )
            message = QLabel(text)
            message.setTextFormat(Qt.TextFormat.PlainText)
            message.setToolTip(feedback.intent if feedback is not None else "")
            message.setStyleSheet(
                f"color: {theme.color('danger')};"
                if phase in ("failed", "read_failed") or failed_calculation_visible
                else theme.muted_style()
            )
            self.selection_message = message
            self.head.addWidget(message)
            self._chips.append(message)
            if (
                phase == "read_failed" or failed_calculation_visible
            ) and self.address not in self._selection_ui.pending:
                retry = QToolButton()
                retry.setText(tr(SELECTION_RETRY))
                retry.setToolTip(tr(SELECTION_RETRY_TIP))
                retry.setAutoRaise(True)
                retry.setStyleSheet(link_style())
                retry.setProperty("selection_role", "retry")
                retry.clicked.connect(self.retry_selection_read)
                self.selection_retry = retry
                self.head.addWidget(retry)
                self._chips.append(retry)
        widgets: list[QWidget] = [self._chip(c) for c in groups["fresh"]]
        folded = [*groups["old"], *groups["other"]]
        if folded:
            toggle = QToolButton()
            toggle.setAutoRaise(True)
            toggle.setProperty("selection_role", "old")
            toggle.setStyleSheet(link_style())
            words = markets_view.OLD_TOGGLE_OPEN if self.old_open else markets_view.OLD_TOGGLE_CLOSED
            toggle.setText(ntr(*words, len(folded)).format(present.integer_text(len(folded))))
            limit = markets_view.limit_text(data.get("max_age_hours"))
            toggle.setToolTip(tr(markets_view.OLD_TOGGLE_TIP).format(limit))
            toggle.clicked.connect(lambda _checked=False: self.toggle_old())
            self.old_toggle = toggle
            widgets.append(toggle)
            if self.old_open:
                widgets.extend(self._chip(c) for c in folded)
        if self.carriers:
            widgets.extend(self._chip(c) for c in groups["carriers"])
        elif carriers:
            hidden = QLabel(ntr(*markets_view.CARRIERS_HIDDEN, carriers).format(present.integer_text(carriers)))
            hidden.setStyleSheet(theme.muted_style())
            hidden.setToolTip(tr(CARRIERS_TIP))
            widgets.append(hidden)
        silent = data.get("silent") or []
        if silent:
            quiet = QLabel(ntr(*markets_view.SILENT_WORDS, len(silent)).format(present.integer_text(len(silent))))
            quiet.setStyleSheet(theme.faint_style())
            quiet.setToolTip("\n".join(silent))
            widgets.append(quiet)
        # les marchés écartés, même repliés ou masqués : de quoi les reprendre tous d'un clic (D243)
        out = len(self.excluded)
        if out:
            restore = QToolButton()
            restore.setAutoRaise(True)
            restore.setProperty("selection_role", "restore")
            restore.setStyleSheet(link_style())
            restore.setText(ntr(*markets_view.RESTORE_WORDS, out).format(present.integer_text(out)))
            restore.setToolTip(tr(markets_view.RESTORE_TIP))
            unknown = len(self.excluded - {market.market_id for market in found})
            if unknown:
                restore.setToolTip(
                    restore.toolTip() + "\n" + ntr(*SELECTION_UNKNOWN, unknown).format(present.integer_text(unknown))
                )
            restore.clicked.connect(lambda _checked=False: self.restore_all())
            self.restore_button = restore
            widgets.append(restore)
        for widget in widgets:
            self.head.addWidget(widget)
            self._chips.append(widget)
        self.head_holder.updateGeometry()
        if focus_key is not None:
            restored = False
            for widget in self._chips:
                key = (
                    ("market", widget.property("market_id"))
                    if widget.property("market_id") is not None
                    else (widget.property("selection_role"), None)
                )
                if key == focus_key and widget.isEnabled():
                    widget.setFocus(Qt.FocusReason.OtherFocusReason)
                    restored = True
                    break
            if not restored and focus_key[0] in ("retry", "restore", "stations"):
                self.side_buttons[self.side].setFocus(Qt.FocusReason.OtherFocusReason)

    def _show_status(self) -> None:
        """Present independent read and calculation states without exposing technical exceptions."""
        data = self.data or {}
        role = self._selected_role()
        role_unknown = role is not None and role.status != "known"
        can_compute = (
            self.address is not None and self.data is not None and data.get("position") is not None and not role_unknown
        )
        self.recompute.setEnabled(
            can_compute and not self._preload_data_waits_visible and not self._preload_visible_failure
        )
        self.preload_retry.setText(tr(PRELOAD_RETRY))
        self.preload_retry.setToolTip(tr(PRELOAD_FAILED_TIP))
        self.preload_retry.setAccessibleDescription(tr(PRELOAD_FAILED_TIP))
        self.preload_retry.setVisible(self._preload_visible_failure and not self._here_pending)
        states: list[str] = []
        tips: list[str] = []
        if self._here_pending:
            states.append(
                tr(PRELOAD_PENDING)
                if self._preload_data_waits_visible or self._preload_visible_failure
                else tr(markets_view.HERE_WAIT)
            )
        elif self._here_error is not None:
            if self._preload_visible_failure:
                states.append(tr(PRELOAD_FAILED))
                tips.append(tr(PRELOAD_FAILED_TIP))
            else:
                states.append(tr(markets_view.HERE_FAILED))
                tips.append(tr(markets_view.HERE_FAILED_TIP))
                if self.data is not None:
                    tips.append(tr(markets_view.PREVIOUS_DATA_TIP))
        elif not self._cache_commands_current and self.data is not None:
            states.append(tr(markets_view.PREVIOUS_DATA_TIP))
        if self._around_error is not None:
            states.append(tr(markets_view.AROUND_FAILED))
            radius = tr(markets_view.LY_WORDS).format(self._around_error.radius)
            tips.append(tr(markets_view.AROUND_FAILED_TIP).format(radius))
            if self.around is not None:
                displayed = tr(markets_view.LY_WORDS).format(self.around.radius)
                age = markets_view.calculation_age(self.around, self._now())
                tips.append(tr(markets_view.AROUND_DISPLAYED_TIP).format(displayed, age))
            if can_compute:
                tips.append(tr(markets_view.AROUND_RETRY_TIP))
        elif role_unknown:
            states.append(tr(ROLE_UNKNOWN))
        elif data and data.get("position") is None:
            states.append(tr(markets_view.AROUND_NO_POSITION))
        elif self.data is not None:
            calculating = self._around_wanted is not None and self._around_cache_probe != self._around_serial
            waiting = calculating or self.around is None or self.around.radius != self.radius
            text, tip = markets_view.around_status(
                self.around,
                self._now(),
                radius=self.radius,
                waiting=waiting,
                all_pads=self._pad_choice == "all",
            )
            states.append(text)
            if tip:
                tips.append(tip)
        text, tip = " · ".join(states), "\n\n".join(tips)
        self.status.setText(text)
        self.status.setToolTip(tip)
        self.status.setAccessibleDescription(tip or text)

    def _remember_sort(self) -> None:
        """Le tri du côté montré, gardé pendant la session (par la clé de sa colonne)."""
        if self._shown is None:
            return
        header = self.table.horizontalHeader()
        index = header.sortIndicatorSection()
        columns = self._shown[1]
        if 0 <= index < len(columns):
            self._sorts[self._shown[0]] = (columns[index], header.sortIndicatorOrder())

    def _toggle_hidden_pad(self, checked: bool) -> None:
        self.hidden_pad_button.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
        if checked:
            self._hidden_pad_text_epoch = None
            self._render_hidden_pad()
        self.hidden_pad_text.setVisible(checked and not self.hidden_pad_button.isHidden())

    def _render_hidden_pad(self) -> None:
        """Explain excluded pad-only commodities using the already received local facts."""
        data = self.data
        if data is None:
            self.hidden_pad_button.setVisible(False)
            self.hidden_pad_text.setVisible(False)
            return
        clock = getattr(self.engine, "clock", None)
        try:
            display_now = clock() if callable(clock) else self._now()
            if not isinstance(display_now, datetime) or display_now.utcoffset() is None:
                display_now = self._now()
        except (TypeError, ValueError, OverflowError):
            display_now = self._now()
        now = self._hidden_pad_at or display_now
        required = self._local_pad()
        if required in {"S", "M", "L"} and self._hidden_pad_all_lines is None:
            self._hidden_pad_all_lines = markets.board(
                data.get("markets") or [],
                data.get("listings") or [],
                now=now,
                max_age_hours=data.get("max_age_hours"),
                required_pad=None,
                carriers=self.carriers,
                hold=data.get("hold") or {},
                excluded=self.excluded,
            )
        hidden = markets_view.hidden_by_pad(
            data.get("markets") or [],
            data.get("listings") or [],
            self.lines,
            now=now,
            max_age_hours=data.get("max_age_hours"),
            required_pad=required,
            carriers=self.carriers,
            hold=data.get("hold") or {},
            excluded=self.excluded,
            side=self.side,
            scope=self.scope,
            local_mining=data.get("local_mining"),
            address=self.address,
            needle=self.table.needle,
            unrestricted_lines=self._hidden_pad_all_lines,
        )
        if not hidden:
            self.hidden_pad_button.setChecked(False)
            self.hidden_pad_button.setVisible(False)
            self.hidden_pad_text.setVisible(False)
            return
        title = tr(HIDDEN_PAD_TITLE).format(required, present.integer_text(len(hidden)))
        self.hidden_pad_button.setText(title)
        self.hidden_pad_button.setToolTip(tr(HIDDEN_PAD_TIP))
        self.hidden_pad_text.setAccessibleName(title)
        self.hidden_pad_button.setVisible(True)
        if not self.hidden_pad_button.isChecked():
            self.hidden_pad_text.setVisible(False)
            return
        # The displayed ages have minute-or-coarser precision. Refresh at
        # opening and at each minute, without truncating any stations.
        epoch = (i18n.current(), terms.current(), display_now.replace(second=0, microsecond=0))
        if epoch != self._hidden_pad_text_epoch:
            self._hidden_pad_text_epoch = epoch
            self._hidden_pad_text_cache.clear()
        blocks: list[str] = []
        for line, quotes in hidden:
            key = (line.commodity, quotes)
            block = self._hidden_pad_text_cache.get(key)
            if block is None:
                rows = [present.commodity_name(line.commodity)]
                for quote in quotes:
                    seen = markets_view.seen_text(display_now, quote.seen_at, quote.source)
                    rows.append("  " + tr(HIDDEN_PAD_ROW).format(quote.market.name, quote.market.pad, seen))
                block = "\n".join(rows)
                self._hidden_pad_text_cache[key] = block
            blocks.append(block)
        text = "\n".join(blocks)
        if text != self._hidden_pad_display_text:
            self.hidden_pad_text.setPlainText(text)
            self._hidden_pad_display_text = text
        self.hidden_pad_text.setVisible(True)

    def _render(self) -> None:
        """Render the chosen scope, preserving explicit sorting, selection and scroll."""
        if self.data is None:
            return
        self.table.setToolTip(tr(TABLE_TIP))
        self.table.setAccessibleDescription(tr(TABLE_TIP))
        self._show_status()
        data = self.data
        shown = markets_view.table(
            self.lines,
            self.around,
            side=self.side,
            ores=self.ores,
            means=data.get("means") or {},
            now=self._now(),
            max_age_hours=data.get("max_age_hours"),
            excluded=[market.name for market in data.get("markets") or [] if market.market_id in self.excluded],
            scope=self.scope,
            local_mining=data.get("local_mining"),
            # The displayed selection can temporarily differ from the one read with the prices.
            sale_estimates=data.get("sale_estimates")
            if data.get("sale_estimate_exclusions") == self.excluded
            else None,
            required_pad=self._local_pad(),
            address=self.address,
        )
        self._render_hidden_pad()
        local = shown["local"]
        self.local_note.setText(local["text"] if local else "")
        self.local_note.setToolTip(tr(markets_view.LOCAL_SCOPE_TIP) if local else "")
        self.local_note.setVisible(local is not None)
        self.zero_demand_goods = shown["zero_demand"]
        self.zero_demand_note.setText(tr(markets_view.ZERO_DEMAND_NOTE))
        self._show_sort_note()
        # la fiche se refait à chaque évènement du jeu : un tableau qui ne change pas ne se remplit pas de nouveau (ni
        # l'infobulle que tu lis ni la ligne survolée ne bougent)
        signature = (
            self.side,
            i18n.current(),
            self.around.radius if self.around is not None else None,
            tuple(shown["columns"]),
            tuple((row["key"], tuple(tuple(cell) for cell in row["cells"])) for row in shown["rows"]),
        )
        if signature == self._signature:
            self._show_empty(shown)
            return
        self._signature = signature
        table = self.table
        same_side = self._shown is not None and self._shown[0] == self.side
        if same_side:
            self._remember_sort()
        chosen = table.row_key(table.currentRow()) if table.currentRow() >= 0 else None
        column_key = table.keys[table.currentColumn()] if 0 <= table.currentColumn() < len(table.keys) else None
        scroll = table.verticalScrollBar().value()
        self._fitting = True
        try:
            table.fill(shown["columns"], shown["rows"], shown["numeric"], shown["column_help"])
        finally:
            self._fitting = False
        if not same_side or (self._shown is not None and self._shown[1] != shown["columns"]):
            self._manual = {}
        self._shown = (self.side, list(shown["columns"]))
        default_column = shown["columns"][shown["sort"]]
        default_order = (
            Qt.SortOrder.DescendingOrder if default_column == markets_view.SELL else Qt.SortOrder.AscendingOrder
        )
        column, order = self._sorts.get(self.side, (default_column, default_order))
        if column not in shown["columns"]:
            column, order = default_column, default_order
        table.sortByColumn(shown["columns"].index(column), order)
        self._show_sort_note()
        if table.select_address(None, scroll, key=chosen) and column_key in table.keys:
            row = next(row for row in range(table.rowCount()) if table.row_key(row) == chosen)
            table.setCurrentCell(row, table.keys.index(column_key))
            table.verticalScrollBar().setValue(scroll)
        self._measure()
        self._show_empty(shown)

    def _show_sort_note(self) -> None:
        """Describe the real All fallback sort only while its ascending order is active."""
        if self._fitting or not hasattr(self, "sort_note"):
            return
        header = self.table.horizontalHeader()
        index = header.sortIndicatorSection()
        active = (
            self.side == "all"
            and 0 <= index < len(self.table.keys)
            and self.table.keys[index] == markets_view.AGE
            and header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        )
        self.sort_note.setText(tr(markets_view.RECENT_SORT) if active else "")
        self.sort_note.setToolTip(tr(markets_view.RECENT_SORT_TIP) if active else "")
        self.sort_note.setAccessibleDescription(tr(markets_view.RECENT_SORT_TIP) if active else "")
        self.sort_note.setVisible(active)

    def _show_empty(self, shown: dict[str, Any]) -> None:
        """Un tableau sans ligne laisse la place à sa phrase : aucun marché relevé, rien de ce côté ici, ou rien qui
        passe « Minerais »."""
        if shown["rows"]:
            self.empty.setVisible(False)
            self.table.setVisible(True)
            self._show_filtered(
                sum(not self.table.isRowHidden(row) for row in range(self.table.rowCount())), self.table.rowCount()
            )
            return
        self.table.setVisible(False)
        self.zero_demand_note.hide()
        if shown.get("local") is not None:
            self.empty.setVisible(False)  # The scoped coverage and return path are already visible above.
            return
        if not (self.data or {}).get("markets") and not self.lines:
            self.empty.setVisible(False)  # la tête le dit : aucun marché relevé ici
            return
        side = sum(1 for line in self.lines if markets_view.keep(line, self.side, False))
        if side:
            text = tr(markets_view.FILTERED_EMPTY).format(side)
        else:
            text = tr(markets_view.NOTHING_SIDE[self.side])
            # des marchés écartés n'y comptent pas : la phrase le dit, et comment les reprendre (D243)
            found = {market.market_id for market in (self.data or {}).get("markets") or []}
            out = len(self.excluded & found)
            if out:
                text = f"{text} {ntr(*markets_view.EXCLUDED_NOTE, out).format(out)}"
        self.empty.setText(text)
        self.empty.setVisible(True)

    def _show_filtered(self, shown: int, total: int) -> None:
        """« Filtrer » ne garde rien : le tableau reste (son en-tête), la phrase le dit."""
        if self._local_offers_dialog is not None and not self._fitting:
            self._update_local_offers()
        self.zero_demand_note.setVisible(
            bool(shown and self.zero_demand_goods)
            and any(
                not self.table.isRowHidden(row) and self.table.row_key(row) in self.zero_demand_goods
                for row in range(self.table.rowCount())
            )
        )
        if total and not shown:
            self.empty.setText(tr(markets_view.FILTERED_EMPTY).format(total))
            self.empty.setVisible(True)
        elif total:
            self.empty.setVisible(False)

    # --- le meilleur prix ailleurs d'une ligne : copier son système, ouvrir ses marchés ------------------------------

    def _resolve_elsewhere(self, row: int, side: OfferSide | None = None) -> list[_ElsewhereAction]:
        """Resolve a visible commodity against the displayed calculation, never a pending radius."""
        if (
            not self._commands_current(around=True)
            or row < 0
            or row >= self.table.rowCount()
            or self.table.isRowHidden(row)
        ):
            return []
        key = self.table.row_key(row)
        around = self.around
        if key is None or self.address is None or self.data is None or around is None or around.address != self.address:
            return []
        shown: tuple[OfferSide, ...] = ("sell", "buy") if self.side == "all" else (self.side,)
        sides = (side,) if side is not None and side in shown else (() if side is not None else shown)
        found: list[_ElsewhereAction] = []
        for chosen in sides:
            offer = around.best_sell(key) if chosen == "sell" else around.best_buy(key)
            if offer is not None and offer.commodity == key:
                found.append(_ElsewhereAction(self._navigation_generation, self.address, around, key, chosen, offer))
        return found

    def _valid_elsewhere(self, action: _ElsewhereAction) -> bool:
        """Re-resolve mutable Around mappings and reject stale menus, hidden rows and navigation ABA."""
        if (
            not self._commands_current(around=True)
            or action.navigation != self._navigation_generation
            or action.address != self.address
            or action.around is not self.around
        ):
            return False
        row = next((row for row in range(self.table.rowCount()) if self.table.row_key(row) == action.commodity), -1)
        current = self._resolve_elsewhere(row, action.side)
        return bool(current and current[0].offer == action.offer)

    def _copy_elsewhere(self, action: _ElsewhereAction) -> None:
        if self._valid_elsewhere(action):
            self.main._copy_name(action.offer.system)

    def _open_elsewhere(self, action: _ElsewhereAction) -> None:
        if self._valid_elsewhere(action):
            self.main.open_system(action.offer.system_address, action.offer.system, facet="markets")

    def _column_side(self, column: int) -> OfferSide | None:
        """Only elsewhere prices and gaps choose a side in All; local facts remain neutral."""
        if self.side != "all":
            return self.side
        key = self.table.keys[column] if 0 <= column < len(self.table.keys) else None
        if key in (markets_view.SELL_ELSE, markets_view.SELL_GAP):
            return "sell"
        if key in (markets_view.BUY_ELSE, markets_view.BUY_GAP):
            return "buy"
        return None

    def _copy_side(self, column: int) -> OfferSide | None:
        key = self.table.keys[column] if 0 <= column < len(self.table.keys) else None
        if (self.side == "sell" and key == markets_view.SELL_WHERE) or (
            self.side == "all" and key == markets_view.SELL_ELSE
        ):
            return "sell"
        if (self.side == "buy" and key == markets_view.BUY_WHERE) or (
            self.side == "all" and key == markets_view.BUY_ELSE
        ):
            return "buy"
        return None

    def offers_of(self, row: int) -> list[tuple[str, markets.Offer]]:
        """Keep the historical neutral sell-before-buy projection for callers and Ctrl+C."""
        return [(action.side, action.offer) for action in self._resolve_elsewhere(row)]

    def copy_where(self) -> None:
        """Ctrl+C keeps its neutral priority and commodity fallback regardless of the active column."""
        row = self.table.currentRow()
        if row < 0 or self.table.isRowHidden(row):
            return
        actions = self._resolve_elsewhere(row)
        if actions:
            self._copy_elsewhere(actions[0])
            return
        item = self.table.item(row, 0)
        self.main._copy_name(item.text() if item is not None else None)

    def _add_open_action(self, menu: QMenu, action: _ElsewhereAction) -> None:
        prefix = tr(markets_view.SIDE_WORDS[action.side]) if self.side == "all" else ""
        name = action.offer.system.replace("&", "&&")
        show = QAction(markets_view.menu_words(markets_view.OPEN_WORDS, name, prefix), menu)
        show.setToolTip(action.offer.market.name)
        show.triggered.connect(lambda _checked=False, captured=action: self._open_elsewhere(captured))
        menu.addAction(show)

    def open_current(self) -> None:
        """Activate the explicit elsewhere side, or offer a named choice for neutral ambiguity."""
        row, column = self.table.currentRow(), self.table.currentColumn()
        actions = self._resolve_elsewhere(row, self._column_side(column))
        if len(actions) == 1:
            self._open_elsewhere(actions[0])
        elif actions:
            menu = QMenu(self.table)
            menu.setToolTipsVisible(True)
            for action in actions:
                self._add_open_action(menu, action)
            self._exec_menu(menu, row, column)

    def _local_offers(self, row: int) -> tuple[int, str, str, str] | None:
        """Capture the visible local offers independently of the nearby comparison."""
        if (
            self.side == "buy"
            or not self.data
            or not 0 <= row < self.table.rowCount()
            or self.table.isRowHidden(row)
            or markets_view.SELL not in self.table.keys
            or not self._commands_current()
        ):
            return None
        commodity = self.table.row_key(row)
        if not any(line.commodity == commodity and line.sales for line in self.lines):
            return None
        item = self.table.item(row, self.table.keys.index(markets_view.SELL))
        if item is None or not item.toolTip():
            return None
        title = tr(N_("Offres de vente pour {0} · {1}")).format(present.commodity_name(commodity), self.system_name)
        return self._navigation_generation, commodity, title, item.toolTip()

    def _update_local_offers(self) -> None:
        """Keep an open list on its commodity through price changes, sorting and filtering."""
        dialog = self._local_offers_dialog
        if dialog is None:
            return
        commodity = dialog.property("commodity")
        row = next((r for r in range(self.table.rowCount()) if self.table.row_key(r) == commodity), -1)
        current = self._local_offers(row)
        if current is None:
            dialog.close()
            return
        dialog.setWindowTitle(current[2])
        reader = dialog.findChild(QTextBrowser)
        if reader.toPlainText() != current[3]:
            scroll = reader.verticalScrollBar().value()
            reader.setPlainText(current[3])
            reader.verticalScrollBar().setValue(scroll)

    def _open_local_offers(self, snapshot: tuple[int, str, str, str]) -> None:
        """Open the displayed quote list only while the context menu still describes that row."""
        row = next((r for r in range(self.table.rowCount()) if self.table.row_key(r) == snapshot[1]), -1)
        if self._local_offers(row) != snapshot:
            return
        if self._local_offers_dialog is not None:
            self._local_offers_dialog.close()
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(snapshot[2])
        dialog.setProperty("commodity", snapshot[1])
        layout = QVBoxLayout(dialog)
        browser = QTextBrowser()
        browser.setPlainText(snapshot[3])
        browser.setOpenExternalLinks(False)
        layout.addWidget(browser)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(tr("Fermer"))
        buttons.rejected.connect(dialog.close)
        layout.addWidget(buttons)

        def closed() -> None:
            if self._local_offers_dialog is dialog:
                self._local_offers_dialog = None
                if self.isVisible() and self._navigation_generation == snapshot[0]:
                    self.table.setFocus(Qt.FocusReason.OtherFocusReason)

        self._local_offers_dialog = dialog
        dialog.finished.connect(closed)
        dialog.resize(620, 380)
        dialog.show()
        browser.setFocus(Qt.FocusReason.OtherFocusReason)

    def row_menu(self, row: int) -> QMenu | None:
        """Name each displayed side's copy/open commands and guard every deferred action."""
        if row < 0 or row >= self.table.rowCount() or self.table.isRowHidden(row):
            return None
        self.table.setCurrentCell(row, max(0, self.table.currentColumn()))
        menu = QMenu(self.table)
        menu.setToolTipsVisible(True)
        actions = self._resolve_elsewhere(row)
        for action in actions:
            prefix = tr(markets_view.SIDE_WORDS[action.side]) if self.side == "all" else ""
            name = action.offer.system.replace("&", "&&")
            copy = QAction(markets_view.menu_words(markets_view.COPY_WORDS, name, prefix), menu)
            copy.triggered.connect(lambda _checked=False, captured=action: self._copy_elsewhere(captured))
            menu.addAction(copy)
            self._add_open_action(menu, action)
        local = self._local_offers(row)
        if local is not None:
            show = QAction(tr(N_("Voir les offres de vente locales")), menu)
            show.triggered.connect(lambda _checked=False: self._open_local_offers(local))
            menu.addAction(show)
        if not actions and local is None:
            nothing = QAction(tr(markets_view.NO_OFFER_MENU), menu)
            nothing.setEnabled(False)
            menu.addAction(nothing)
        return menu

    def _exec_menu(self, menu: QMenu, row: int, column: int) -> None:
        rect = self.table.visualRect(self.table.model().index(row, max(0, column)))
        try:
            menu.exec(self.table.viewport().mapToGlobal(rect.bottomLeft()))
        finally:
            menu.deleteLater()

    def _menu_current(self) -> None:
        row, column = self.table.currentRow(), self.table.currentColumn()
        menu = self.row_menu(row)
        if menu is not None:
            self._exec_menu(menu, row, column)

    def _row_menu(self, position: Any) -> None:
        row, column = self.table.rowAt(position.y()), self.table.columnAt(position.x())
        if row >= 0 and column >= 0:
            self.table.setCurrentCell(row, column)
        menu = self.row_menu(row)
        if menu is not None:
            try:
                menu.exec(self.table.viewport().mapToGlobal(position))
            finally:
                menu.deleteLater()

    # --- les largeurs --------------------------------------------------------------------------------------------

    def _measure(self) -> None:
        """La largeur de contenu de chaque colonne montrée, puis l'ajustement à la largeur du tableau."""
        table = self.table
        self._fitting = True
        try:
            table.resizeColumnsToContents()
        finally:
            self._fitting = False
        self._natural = [0 if table.isColumnHidden(c) else table.columnWidth(c) for c in range(table.columnCount())]
        self.fit_columns()

    def fit_columns(self) -> None:
        """Toutes les colonnes dans la largeur du tableau tant que c'est possible : une colonne de texte se resserre
        d'abord (son texte coupé par « … » reste entier en infobulle), un chiffre jamais ; si tout tient, la place qui
        reste va d'abord aux textes coupés, jusqu'à leur texte entier, puis à la dernière colonne de texte (D228,
        décidé par délégation) ; si même cela ne tient pas, le tableau défile. Une colonne réglée à la main garde ta
        largeur."""
        table = self.table
        columns = (self._shown or (None, []))[1]
        natural = list(self._natural)
        if not natural or len(natural) != table.columnCount() or len(columns) != len(natural):
            return
        available = table.viewport().width()
        if available < 200:
            return
        header = table.horizontalHeader()
        texts = [i for i, key in enumerate(columns) if key in markets_view.TEXT_COLUMNS and natural[i] > 0]
        floors = list(natural)
        caps = list(natural)
        for index in texts:
            head = header.sectionSizeHint(index)
            caps[index] = min(natural[index], max(head, FIT_TEXT_PREFERRED))
            floor = (FIT_FLOORS_ALL if self.side == "all" else FIT_FLOORS).get(columns[index], FIT_TEXT_FLOOR)
            floors[index] = min(natural[index], max(head, floor))
        manual = {c: w for c, w in self._manual.items() if 0 <= c < len(natural) and natural[c] > 0}
        for index, width in manual.items():
            natural[index] = caps[index] = floors[index] = width
        widths = fit_widths(natural, available, preferred=caps, minimum=floors)
        spare = available - sum(widths)
        if spare > 0:
            cut = {i: natural[i] - widths[i] for i in texts if i not in manual and natural[i] > widths[i]}
            missing = sum(cut.values())
            if missing:
                share = min(spare, missing)
                for index, gap in cut.items():
                    widths[index] += share * gap // missing
                spare = available - sum(widths)
            last = next((i for i in reversed(texts) if i not in manual), None)
            if spare > 0 and last is not None:
                widths[last] += spare
        self._fitting = True
        try:
            for index, width in enumerate(widths):
                if not table.isColumnHidden(index) and table.columnWidth(index) != width:
                    table.setColumnWidth(index, width)
        finally:
            self._fitting = False

    def _on_section_resized(self, index: int, old: int, new: int) -> None:
        if not self._fitting and old > 0 and new > 0:
            self._manual[index] = int(new)

    def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - API Qt
        if watched is self.table.viewport() and event.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
        ):
            if event.button() == Qt.MouseButton.LeftButton:
                index = self.table.indexAt(event.position().toPoint())
                if index.isValid():
                    target = self.copy_delegate.copy_rect(index)
                    if target.contains(event.position().toPoint()):
                        self.table.setCurrentCell(index.row(), index.column())
                        if event.type() == QEvent.Type.MouseButtonPress:
                            action = self.copy_delegate.action(index)
                            if action is not None:
                                self._copy_elsewhere(action)
                        return True
                    if event.type() == QEvent.Type.MouseButtonDblClick:
                        self.table.setCurrentCell(index.row(), index.column())
                        self.open_current()
                        return True
        if event.type() == QEvent.Type.Resize and watched is self.table.viewport():
            if event.size().width() != event.oldSize().width():
                QTimer.singleShot(0, self, self.fit_columns)
        return super().eventFilter(watched, event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if self._local_offers_dialog is not None:
            self._local_offers_dialog.close()
        self._remember_reading()
        super().hideEvent(event)
