# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Courbes datées de la fiche d'un système (écran Stratégie), dessinées au pinceau, sans dépendance.

Une courbe se fait de segments (le renforcement et la déstabilisation d'un cycle repartent de 0 à chaque tick), d'un
style de trait (plein, tirets pour ta part, pointillé pour une projection, l'érosion ou un tronçon estimé), et de sa
valeur écrite au bout : une courbe se lit par son nom et sa valeur, jamais par sa seule couleur (lisible pour un
daltonien). La légende se dessine toujours, même pour une seule courbe ; les traits horizontaux (plancher, cran suivant,
seuils) portent leur nom ; le survol dit la valeur de chaque courbe à l'instant pointé, dans le segment qui le contient,
et ce que les repères y marquent (tes actions BGS). Plusieurs courbes l'une sous l'autre partagent l'axe du temps
(`x_range`) et leurs marges (`sync_margins`) : les dates se lisent à l'aplomb (décision du 25/09/2026).

Les libellés (valeurs au bout des courbes, noms des traits, « tick », « maintenant », notes du haut) se posent sans se
recouvrir, sur un fond qui les garde lisibles quand une courbe passe dessous, jamais hors du cadre (relecture du
29/09/2026 : libellés empilés sous le plancher, « tick » sur le plancher, valeurs barrées par la projection).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from emerit import i18n
from emerit.app import theme
from emerit.i18n import N_, tr

# pas « ronds » des graduations d'un axe, en multiples d'une puissance de dix
AXIS_STEPS = (1.0, 2.0, 2.5, 5.0, 10.0)
CHART_MIN_HEIGHT = 120  # titre, légende et axes lisibles
PLOT_MIN_HEIGHT = 100  # la zone de tracé ne descend pas sous cette hauteur : la légende grandit le cadre
TITLE_HEIGHT = 20
LEGEND_ROW = 14
SWATCH = 18  # le trait d'une courbe dans la légende
AXIS_GAP = 6  # entre les libellés de l'axe vertical et le cadre
END_GAP = 5  # entre le bout d'une courbe et sa valeur
LEADER_MIN = 6  # une valeur écartée de plus que cela de son bout de courbe y est reliée par un trait
LABEL_HEIGHT = 12  # la hauteur d'un libellé posé dans le cadre
LABEL_PAD = 2  # le fond d'un libellé déborde d'autant de chaque côté
LABEL_ALPHA = 200  # le fond d'un libellé, presque opaque : une courbe qui passe dessous ne le barre pas
BOTTOM = 26  # les dates sous l'axe
MARKER_SIZE = 5.0
HOVER_PX = 6  # un repère se dit au survol à cette distance
# une projection n'étend l'axe que d'une part de la hauteur des relevés : au-delà, elle sort du cadre et sa valeur se
# dit au bord, avec une flèche (−368 % écrasait la bande 0-100 % sur 15 px, relecture du 29/09/2026)
BOUND_REACH = 0.6
STYLES = {"solid": Qt.PenStyle.SolidLine, "dash": Qt.PenStyle.DashLine, "dot": Qt.PenStyle.DotLine}
NOW_WORDS = N_("maintenant")


def axis_ticks(low: float, high: float, count: int = 5) -> tuple[list[float], float]:
    """Graduations « rondes » d'un axe (pas de 1, 2, 2,5 ou 5 fois une puissance de dix), au plus `count` environ,
    toutes dans [low, high] : deux graduations ne portent jamais le même libellé. Cinq graduations régulières arrondies
    au pourcent donnaient « 2 % » deux fois et « -0 % » sur une courbe presque plate (relevé du 28/09/2026)."""
    span = high - low
    if span <= 0:
        return [low], 1.0
    raw = span / max(1, count - 1)
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in AXIS_STEPS if m * magnitude >= raw * (1 - 1e-9))
    first = math.ceil(low / step - 1e-9) * step
    ticks: list[float] = []
    value = first
    while value <= high + step * 1e-9:
        ticks.append(0.0 if abs(value) < step * 1e-6 else value)  # jamais « -0 »
        value = first + step * len(ticks)
    return ticks, step


def axis_label(value: float, step: float) -> str:
    """Localize a grouped tick after rounding, preserving the step's precision and ASCII sign."""
    exponent = math.floor(math.log10(step) + 1e-9)
    decimals = max(0, -exponent + (1 if math.isclose(step / 10**exponent, 2.5) else 0))
    rounded = f"{value:.{decimals}f}"
    if not math.isfinite(value):
        return rounded
    sign = "-" if rounded.startswith("-") else ""
    whole, _point, fraction = rounded.removeprefix("-").partition(".")
    lang = i18n.interface()
    grouped = sign + lang.num(int(whole))
    separator = lang.decimal(0.0, 1)[1]
    return grouped + separator + fraction if fraction else grouped


def _points_text(value: float) -> str:
    lang = i18n.interface()
    text = f"{int(round(value)):,}"
    return text.replace(",", i18n.THIN_SPACE) if lang.source else text


def _percent_text(value: float) -> str:
    lang = i18n.interface()
    return lang.decimal(value * 100).replace("-", "−") + (" %" if lang.source else "%")


def _axis_time(moment: datetime, span: float) -> str:
    """Format the existing UTC tick at hour precision without rounding its instant."""
    day = i18n.interface().day_month(moment)
    return f"{day} {moment:%H}h" if span <= 4 * 86400 else day


@dataclass(slots=True)
class Series:
    """Une courbe : son nom (légende), sa couleur, ses segments de points (horodatage epoch, valeur), dessinés chacun à
    part, son trait (`style` : plein, tirets, pointillé ; `step` : en paliers) et sa valeur écrite au bout (`end`).
    `bounded` : une projection, qui n'étend l'axe que de `BOUND_REACH` ; `future` : elle se dit au survol après
    « maintenant » ; `legend` : False pour un tronçon estimé, dessiné sans entrée de légende."""

    label: str
    color: QColor
    segments: list[list[tuple[float, float]]]
    width: float = 1.8
    style: Qt.PenStyle = Qt.PenStyle.SolidLine
    step: bool = False
    end: str | None = None
    bounded: bool = False
    future: bool = False
    legend: bool = True

    def pen(self) -> QPen:
        pen = QPen(self.color)
        pen.setWidthF(self.width)
        pen.setStyle(self.style)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        return pen

    def points(self) -> list[tuple[float, float]]:
        return [point for segment in self.segments for point in segment]

    def value_at(self, moment: float) -> float | None:
        """La valeur au moment donné, dans le segment qui le contient (de son premier à son dernier point) : en
        paliers, celle du dernier point d'avant (un compteur ne se connaît qu'aux relevés) ; sinon interpolée entre
        les deux points qui l'encadrent, comme le trait dessiné. None hors de tout segment : ni avant, ni après, ni
        par-dessus un tick (l'érosion d'un cycle n'est pas celle du suivant)."""
        for segment in reversed(self.segments):
            if not segment or not segment[0][0] <= moment <= segment[-1][0]:
                continue
            before = [point for point in segment if point[0] <= moment]
            at, value = before[-1]
            if self.step or at == moment:
                return value
            after = next(point for point in segment if point[0] > moment)
            span = after[0] - at
            return value + (after[1] - value) * ((moment - at) / span if span > 0 else 1.0)
        return None


@dataclass(slots=True)
class HLine:
    """Un trait horizontal nommé (plancher, cran suivant, seuil) ; `include` : l'axe s'étend jusqu'à lui, sinon il
    se dit au bord quand il sort du cadre ; `start` : l'instant où il commence (le plancher de l'état actuel ne vaut
    que depuis que le système est dans cet état), None depuis le bord gauche."""

    value: float
    label: str
    include: bool = True
    color: QColor | None = None
    start: float | None = None


@dataclass(frozen=True, slots=True)
class _ChartText:
    title: int
    legend: int
    label: int
    axis: int

    def plot_top(self, rows: int) -> int:
        return self.title + 2 + self.legend * rows + (4 if rows else 0)

    @property
    def bottom(self) -> int:
        return max(BOTTOM, self.axis + 8)

    def box(self, left: float, top: float, width: float) -> QRectF:
        return QRectF(left - LABEL_PAD, top, width + 2 * LABEL_PAD + 1, self.label)


@dataclass(slots=True)
class _Layout:
    plot: QRectF
    x0: float
    x1: float
    y0: float
    y1: float
    text: _ChartText
    legend: list[list[tuple[str, Any]]] = field(default_factory=list)


class _Placer:
    """Les libellés posés dans le cadre : chacun prend la première place libre parmi celles qu'on lui propose, sans
    jamais sortir du cadre ni recouvrir un libellé déjà posé."""

    def __init__(self, bounds: QRectF) -> None:
        self.bounds = bounds
        self.taken: list[QRectF] = []

    def free(self, rect: QRectF) -> bool:
        inside = (
            rect.left() >= self.bounds.left() - 0.5
            and rect.right() <= self.bounds.right() + 0.5
            and rect.top() >= self.bounds.top() - 0.5
            and rect.bottom() <= self.bounds.bottom() + 0.5
        )
        return inside and not any(rect.intersects(other) for other in self.taken)

    def place(self, candidates: Sequence[QRectF]) -> QRectF | None:
        for rect in candidates:
            if self.free(rect):
                self.taken.append(rect)
                return rect
        return None

    def reserve(self, rect: QRectF) -> None:
        self.taken.append(rect)


class LineChart(QWidget):
    """Courbes datées : axes, traits horizontaux et verticaux nommés, légende, valeurs au bout des courbes, repères,
    zone à venir après « maintenant »."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.title = title
        self.series: list[Series] = []
        self.h_lines: list[HLine] = []
        self.v_lines: list[tuple[float, str]] = []
        self.markers: list[tuple[float, str]] = []
        self.marker_label = ""
        self.marker_color: QColor | None = None
        self.percent = True
        self.include_zero = False
        self.empty = tr("aucune donnée")
        self.x_range: tuple[float, float] | None = None  # axe du temps imposé, partagé avec une autre courbe
        self.y_range: tuple[float, float] | None = None  # axe des valeurs imposé (le cycle en cours, `focus`)
        self.notes: list[tuple[float, str]] = []  # (instant, texte) écrits en haut du cadre (« ↑ 409 456 … »)
        self.now: float | None = None
        self.help = ""
        self.drawn: list[tuple[str, QRectF]] = []  # les libellés posés au dernier dessin (mesures et tests)
        self._margins: tuple[int, int] | None = None  # (gauche, droite), communes aux courbes l'une sous l'autre
        self.floor_height = CHART_MIN_HEIGHT  # la hauteur minimale voulue par l'écran ; la légende peut l'augmenter
        self.setMinimumHeight(CHART_MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)

    # --- données ---------------------------------------------------------------------------------------------

    def set_data(
        self,
        series: Sequence[Series | tuple[str, str, Sequence[tuple[float, float]], bool]],
        *,
        h_lines: Sequence[HLine | tuple[Any, ...]] = (),
        v_lines: Sequence[tuple[float, str]] = (),
        markers: Sequence[tuple[float, str]] = (),
        marker_label: str = "",
        marker_color: str | None = None,
        percent: bool = True,
        include_zero: bool = False,
        empty: str | None = None,
        x_range: tuple[float, float] | None = None,
        y_range: tuple[float, float] | None = None,
        notes: Sequence[tuple[float, str]] = (),
        now: float | None = None,
        tip: str = "",
    ) -> None:
        """`series` : des `Series`, ou (légende, couleur, points, trait épais) ; fractions si `percent` ;
        `h_lines` : des `HLine` ou (valeur, libellé[, compris dans l'axe[, couleur]]) ; `x_range` : l'axe du temps
        (début, fin), le même pour les courbes l'une sous l'autre ; `y_range` : l'axe des valeurs, quand il ne suit
        pas toutes les courbes (les cycles passés sortent alors du cadre, `notes` dit leur valeur en haut) ; `now` :
        l'instant de la fiche, au-delà la zone à venir ; `markers` : (horodatage, texte du survol) ; `tip` :
        l'explication, sous les valeurs du survol."""
        self.series = []
        for entry in series:
            if isinstance(entry, Series):
                if entry.points():
                    self.series.append(entry)
                continue
            label, color, points, bold = entry
            if points:
                self.series.append(Series(label, QColor(color), [sorted(points)], 2.6 if bold else 1.4))
        self.h_lines = []
        for line in h_lines:
            if isinstance(line, HLine):
                self.h_lines.append(line)
            else:
                value, label, *rest = line
                include = bool(rest[0]) if rest else True
                color = QColor(rest[1]) if len(rest) > 1 and rest[1] else None
                self.h_lines.append(HLine(float(value), str(label), include, color))
        self.v_lines = list(v_lines)
        self.markers = sorted(markers)
        self.marker_label = marker_label
        self.marker_color = QColor(marker_color) if marker_color else None
        self.percent = percent
        self.include_zero = include_zero
        self.empty = empty if empty is not None else tr("aucune donnée")
        self.x_range = x_range
        self.y_range = y_range
        self.notes = list(notes)
        self.now = now
        self.help = tip
        self.setToolTip(tip)
        self._fit_height()
        self.update()

    def set_floor_height(self, height: int) -> None:
        """La hauteur minimale que l'écran veut pour ce graphique ; une légende sur plusieurs lignes l'augmente."""
        self.floor_height = int(height)
        self._fit_height()

    def _fit_height(self) -> None:
        """Une zone de tracé d'au moins PLOT_MIN_HEIGHT sous la légende, quelle que soit sa hauteur à cette largeur :
        à 1520 × 793, quatre lignes de légende laissaient 82 px aux courbes (29/09/2026)."""
        metrics = QFontMetrics(self._font())
        left = self._margins[0] if self._margins else 40
        rows = len(self._legend_rows(max(self.width(), 200), metrics, float(left))) if self.series else 0
        text = self._text_metrics(metrics)
        wanted = text.plot_top(rows) + PLOT_MIN_HEIGHT + text.bottom
        height = max(self.floor_height, wanted)
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit_height()  # une autre largeur : la légende peut prendre une ligne de plus ou de moins

    def set_margins(self, left: int, right: int) -> None:
        self._margins = (int(left), int(right))
        self._fit_height()
        self.update()

    def end_texts(self) -> list[str]:
        return [series.end for series in self.series if series.end]

    def legend_labels(self) -> list[str]:
        labels = [series.label for series in self.series if series.legend]
        if self.markers and self.marker_label:
            labels.append(self.marker_label)
        return labels + [text for text, _line in self._outside()]

    # --- géométrie -------------------------------------------------------------------------------------------

    def _font(self, size: int = 8, bold: bool = False) -> QFont:
        font = QFont(self.font())
        font.setPointSizeF(theme.scaled_points(size))
        font.setBold(bold)
        return font

    def _text_metrics(self, caption: QFontMetrics) -> _ChartText:
        label = max(caption.height(), QFontMetrics(self._font(bold=True)).height())
        return _ChartText(
            max(TITLE_HEIGHT, QFontMetrics(self._font(9, bold=True)).height() + 4),
            max(LEGEND_ROW, label + 1),
            max(LABEL_HEIGHT, label),
            max(16, label),
        )

    def _format(self, value: float) -> str:
        return _percent_text(value) if self.percent else _points_text(value)

    def _ranges(self) -> tuple[float, float, float, float] | None:
        points = [point for series in self.series for point in series.points()]
        if not points:
            if self.markers and self.x_range is not None:
                # aucune courbe, mais des repères : l'axe du temps seul, pour les placer
                return self.x_range[0], self.x_range[1], 0.0, 1.0
            return None
        xs = [p[0] for p in points]
        x0, x1 = self.x_range if self.x_range is not None else (min(xs), max(xs))
        if x1 - x0 < 3600:
            x0, x1 = x0 - 3600, x1 + 3600
        if self.y_range is not None:
            y0, y1 = self.y_range
            pad = (y1 - y0) * 0.08 or (0.05 if self.percent else 1.0)
            return x0, x1, y0 - (pad * 0.5 if self.include_zero and y0 >= 0 else pad), y1 + pad
        fixed = [p[1] for series in self.series if not series.bounded for p in series.points()]
        fixed += [line.value for line in self.h_lines if line.include]
        if self.include_zero:
            fixed.append(0.0)
        if not fixed:
            fixed = [p[1] for p in points]
        low, high = min(fixed), max(fixed)
        reach = ((high - low) or (0.05 if self.percent else 1.0)) * BOUND_REACH
        y0, y1 = low, high
        for series in self.series:
            if series.bounded:
                for _at, value in series.points():
                    y0 = min(y0, max(value, low - reach))
                    y1 = max(y1, min(value, high + reach))
        pad = (y1 - y0) * 0.08 or (0.05 if self.percent else 1.0)
        y0, y1 = y0 - pad, y1 + pad
        if self.include_zero and min(p[1] for p in points) >= 0:
            y0 = max(y0, -pad * 0.5)  # un compteur ne descend pas sous 0 : pas de graduation négative inutile
        return x0, x1, y0, y1

    def _axis(self, y0: float, y1: float) -> tuple[list[float], float, list[str]]:
        scale = 100.0 if self.percent else 1.0
        ticks, step = axis_ticks(y0 * scale, y1 * scale)
        unit = (" %" if i18n.interface().source else "%") if self.percent else ""
        labels = [axis_label(tick, step).replace("-", "−") + unit for tick in ticks]
        return ticks, step, labels

    def _legend_rows(self, width: float, metrics: QFontMetrics, left: float) -> list[list[tuple[str, Any]]]:
        entries: list[tuple[str, Any]] = [(series.label, series) for series in self.series if series.legend]
        if self.markers and self.marker_label:
            entries.append((self.marker_label, "marker"))
        entries.extend((text, line) for text, line in self._outside())
        rows: list[list[tuple[str, Any]]] = [[]]
        x = left
        for label, what in entries:
            span = SWATCH + 6 + metrics.horizontalAdvance(label) + 14
            if rows[-1] and x + span > width - 8:
                rows.append([])
                x = left
            rows[-1].append((label, what))
            x += span
        return [row for row in rows if row]

    def _outside(self) -> list[tuple[str, HLine]]:
        """Les traits nommés hors du cadre (« ↑ cran suivant : Consolidé ») : dits dans la légende."""
        ranges = self._ranges()
        if ranges is None:
            return []
        _x0, _x1, y0, y1 = ranges
        out = []
        for line in self.h_lines:
            if line.label and not y0 <= line.value <= y1:
                out.append((f"{'↑' if line.value > y1 else '↓'} {line.label}", line))
        return out

    def needed_margins(self) -> tuple[int, int]:
        """Les marges que demandent ce graphique : à gauche, le plus large libellé de l'axe ; à droite, de quoi écrire
        la valeur au bout d'une courbe qui finit au bord du cadre."""
        metrics = QFontMetrics(self._font())
        ranges = self._ranges()
        if ranges is None:
            return 40, 12
        x0, x1, y0, y1 = ranges
        _ticks, _step, labels = self._axis(y0, y1)
        left = max(40, max((metrics.horizontalAdvance(text) for text in labels), default=0) + AXIS_GAP + 4)
        bold = QFontMetrics(self._font(bold=True))
        right = 12
        width = max(float(self.width()), 200.0)
        for series in self.series:
            if not series.end:
                continue
            last = series.segments[-1][-1][0]
            share = (last - x0) / (x1 - x0) if x1 > x0 else 1.0
            text = bold.horizontalAdvance(series.end + " ↓") + END_GAP + 6
            if share <= 0:
                continue
            # le bout de la courbe est à left + share × (largeur − left − droite) : de la place à droite pour le texte
            need = width - left - (width - left - text) / share
            right = max(right, int(math.ceil(need)))
        return int(left), int(min(right, width / 3))

    def _layout(self) -> _Layout | None:
        ranges = self._ranges()
        metrics = QFontMetrics(self._font())
        left, right = self._margins or self.needed_margins()
        rows = self._legend_rows(self.width(), metrics, float(left))
        text = self._text_metrics(metrics)
        top = text.plot_top(len(rows))
        plot = QRectF(
            float(left), float(top), float(self.width() - left - right), float(self.height() - top - text.bottom)
        )
        if ranges is None:
            return _Layout(plot, 0, 1, 0, 1, text, rows)
        return _Layout(plot, *ranges, text, rows)

    @staticmethod
    def _to_point(layout: _Layout, x: float, y: float) -> QPointF:
        plot = layout.plot
        return QPointF(
            plot.left() + (x - layout.x0) / (layout.x1 - layout.x0) * plot.width(),
            plot.bottom() - (y - layout.y0) / (layout.y1 - layout.y0) * plot.height(),
        )

    def _label(self, painter: QPainter, rect: QRectF, text: str, color: QColor, *, bold: bool = False) -> None:
        """Un libellé posé, sur un fond de la couleur de la fenêtre presque opaque : lisible par-dessus une courbe."""
        background = QColor(self.palette().color(QPalette.ColorRole.Window))
        background.setAlpha(LABEL_ALPHA)
        painter.fillRect(rect, background)
        self.drawn.append((text, QRectF(rect)))
        painter.setFont(self._font(bold=bold))
        painter.setPen(color)
        painter.drawText(
            rect.adjusted(LABEL_PAD, 0, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text
        )
        painter.setFont(self._font())

    # --- dessin ----------------------------------------------------------------------------------------------

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - API Qt
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.drawn = []
        text_color = self.palette().color(self.foregroundRole())
        muted = QColor(theme.color("muted"))
        faint = QColor(theme.color("faint"))
        painter.setPen(QColor(theme.color("heading")))
        layout = self._layout()
        assert layout is not None
        painter.setFont(self._font(9, bold=True))
        painter.drawText(QRectF(8, 2, self.width() - 16, layout.text.title - 2), Qt.AlignmentFlag.AlignLeft, self.title)
        painter.setFont(self._font())
        metrics = painter.fontMetrics()
        plot = layout.plot
        # la légende sous le titre, sur autant de lignes qu'il faut, jamais sur les courbes ; toujours dessinée
        y = layout.text.title + 2 + layout.text.legend - 3
        for row in layout.legend:
            x = plot.left()
            for label, what in row:
                if what == "marker":
                    self._triangle(painter, QPointF(x + SWATCH / 2, y - 2), self.marker_color or muted)
                elif isinstance(what, HLine):
                    pen = QPen(what.color or QColor(theme.color("chart_grid")))
                    pen.setStyle(Qt.PenStyle.DashLine)
                    painter.setPen(pen)
                    painter.drawLine(QPointF(x, y - 4), QPointF(x + SWATCH, y - 4))
                else:
                    painter.setPen(what.pen())
                    painter.drawLine(QPointF(x, y - 4), QPointF(x + SWATCH, y - 4))
                painter.setPen(text_color)
                painter.drawText(QPointF(x + SWATCH + 6, y), label)
                x += SWATCH + 6 + metrics.horizontalAdvance(label) + 14
            y += layout.text.legend
        if (not self.series and not self._ranges()) or plot.width() < 40 or plot.height() < 30:
            painter.setPen(faint)
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, self.empty)
            painter.end()
            return
        if not self.series:
            # des repères sans courbe : l'axe du temps, les repères, et ce qui manque, au milieu
            painter.setPen(faint)
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, self.empty)
        # à venir : après l'instant de la fiche, jusqu'au tick
        now_x: float | None = None
        if self.now is not None and layout.x0 < self.now < layout.x1:
            now_x = self._to_point(layout, self.now, layout.y1).x()
            shade = QColor(theme.color("chart_grid"))
            shade.setAlpha(28)
            painter.fillRect(QRectF(now_x, plot.top(), plot.right() - now_x, plot.height()), shade)
            pen = QPen(faint)
            pen.setWidthF(1.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(now_x, plot.top()), QPointF(now_x, plot.bottom()))
        ticks, _step, labels = self._axis(layout.y0, layout.y1) if self.series else ([], 1.0, [])
        scale = 100.0 if self.percent else 1.0
        for tick, text in zip(ticks, labels, strict=True):
            point = self._to_point(layout, layout.x0, tick / scale)
            if not plot.top() - 1 <= point.y() <= plot.bottom() + 1:
                continue
            faint_grid = QColor(theme.color("chart_grid"))
            faint_grid.setAlpha(70)
            painter.setPen(QPen(faint_grid, 0.6))
            painter.drawLine(QPointF(plot.left(), point.y()), QPointF(plot.right(), point.y()))
            painter.setPen(muted)
            painter.drawText(
                QRectF(0, point.y() - layout.text.axis / 2, plot.left() - AXIS_GAP, layout.text.axis),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
        span = layout.x1 - layout.x0
        painter.setPen(muted)
        for index in range(5):
            x = layout.x0 + span * index / 4
            point = self._to_point(layout, x, layout.y0)
            label = _axis_time(datetime.fromtimestamp(x, UTC), span)
            width = metrics.horizontalAdvance(label) + 4
            left = max(0.0, min(point.x() - width / 2, self.width() - width))
            box = QRectF(left, plot.bottom() + 4, width, layout.text.axis)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label)
        h_placed = self._draw_h_lines(painter, layout)
        dotted = QPen(QColor(theme.color("chart_tick")))
        dotted.setStyle(Qt.PenStyle.DotLine)
        dotted.setWidthF(1.2)
        v_shown = []
        for value, label in sorted(self.v_lines):
            if not layout.x0 <= value <= layout.x1:
                continue
            point = self._to_point(layout, value, layout.y1)
            painter.setPen(dotted)
            painter.drawLine(QPointF(point.x(), plot.top()), QPointF(point.x(), plot.bottom()))
            if label:
                v_shown.append((point.x(), label))
        painter.setClipRect(plot.adjusted(-2, -2, 2, 2))
        for series in self.series:
            painter.setPen(series.pen())
            for segment in series.segments:
                path = QPainterPath()
                previous: QPointF | None = None
                for x, value in segment:
                    point = self._to_point(layout, x, value)
                    if previous is None:
                        path.moveTo(point)
                    elif series.step:
                        path.lineTo(QPointF(point.x(), previous.y()))
                        path.lineTo(point)
                    else:
                        path.lineTo(point)
                    previous = point
                painter.drawPath(path)
                if len(segment) == 1 and previous is not None:
                    painter.drawEllipse(previous, 2.5, 2.5)
        painter.setClipping(False)
        for at, _tip in self.markers:
            if layout.x0 <= at <= layout.x1:
                point = self._to_point(layout, at, layout.y0)
                self._triangle(painter, QPointF(point.x(), plot.bottom() - MARKER_SIZE), self.marker_color or muted)
        # les libellés, sans se recouvrir, du plus parlant au plus répété : les valeurs au bout des courbes, les noms
        # des traits horizontaux, les notes du haut (les cycles d'avant sortis du cadre), les changements d'état,
        # « maintenant », puis les « tick »
        placer = _Placer(plot)
        self._draw_ends(painter, layout, placer)
        for rect, text, color in h_placed(placer):
            self._label(painter, rect, text, color)
        rows = [plot.top() + 1 + layout.text.label * row for row in range(4)]
        bottom = plot.bottom() - layout.text.label - 1
        for at, note in self.notes:
            if not layout.x0 <= at <= layout.x1:
                continue
            x = self._to_point(layout, at, layout.y1).x()
            width = metrics.horizontalAdvance(note)
            candidates = []
            for top in rows:
                candidates += [
                    layout.text.box(max(x - width - 4, plot.left() + 2), top, width),
                    layout.text.box(min(x + 4, plot.right() - width - 4), top, width),
                ]
            rect = placer.place(candidates)
            if rect is not None:
                self._label(painter, rect, note, muted)
        tick_color = QColor(theme.color("chart_tick"))
        plain = tr("tick")

        def vertical(x: float, label: str) -> None:
            width = metrics.horizontalAdvance(label)
            candidates = [layout.text.box(x + 3, top, width) for top in rows]
            candidates += [layout.text.box(x - 3 - width, top, width) for top in rows]
            candidates += [layout.text.box(x + 3, bottom, width), layout.text.box(x - 3 - width, bottom, width)]
            rect = placer.place(candidates)
            if rect is not None:
                self._label(painter, rect, label, tick_color)

        for x, label in v_shown:
            if label != plain:
                vertical(x, label)  # « monte en Défendu ↑ »
        if now_x is not None:
            words = tr(NOW_WORDS)
            width = metrics.horizontalAdvance(words)
            candidates = [layout.text.box(now_x + 3, bottom, width), layout.text.box(now_x - 3 - width, bottom, width)]
            candidates += [layout.text.box(now_x + 3, top, width) for top in rows[:2]]
            candidates += [layout.text.box(now_x - 3 - width, top, width) for top in rows[:2]]
            rect = placer.place(candidates)
            if rect is not None:
                self._label(painter, rect, words, faint)
        for x, label in v_shown:
            if label == plain:
                vertical(x, label)
        painter.end()

    def _draw_h_lines(
        self, painter: QPainter, layout: _Layout
    ) -> Callable[[_Placer], list[tuple[QRectF, str, QColor]]]:
        """Les traits horizontaux nommés, dans le cadre (ceux qui en sortent se disent dans la légende) ; rend de quoi
        poser leurs noms une fois les valeurs au bout des courbes posées : au-dessus du trait à gauche, dessous, puis
        dans la zone à venir, jamais au-dessus du cadre."""
        plot = layout.plot
        metrics = painter.fontMetrics()
        pending: list[tuple[float, float, str, QColor]] = []
        for line in self.h_lines:
            point = self._to_point(layout, layout.x0, line.value)
            color = line.color or QColor(theme.color("chart_grid"))
            label_color = line.color or QColor(theme.color("muted"))
            if not plot.top() <= point.y() <= plot.bottom():
                continue  # hors du cadre : dit dans la légende
            start = plot.left()
            if line.start is not None and layout.x0 < line.start < layout.x1:
                start = self._to_point(layout, line.start, line.value).x()
            pen = QPen(color)
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setWidthF(1.2 if line.color else 1.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(start, point.y()), QPointF(plot.right(), point.y()))
            if line.label:
                pending.append((start, point.y(), line.label, label_color))
        future = self._to_point(layout, self.now, layout.y0).x() if self.now is not None else None

        def place(placer: _Placer) -> list[tuple[QRectF, str, QColor]]:
            out = []
            room = plot.right() - plot.left()
            for start, y, full, color in pending:
                # jamais plus large que le cadre, et de plus en plus court tant qu'aucune place n'est libre : coupé par
                # « … », le nom entier dans l'infobulle du graphique ; au dernier recours, sur son fond, par-dessus
                rect = None
                text = full
                for share in (1.0, 0.7, 0.5, 0.35, 0.2):
                    limit = int(max(40.0, min(max(plot.right() - start, start - plot.left()) - 10, room * share)))
                    text = metrics.elidedText(full, Qt.TextElideMode.ElideRight, limit)
                    width = metrics.horizontalAdvance(text)
                    lefts = [start + 6, start + 6 + (plot.right() - start) * 0.35, plot.right() - width - 8]
                    if future is not None and plot.left() < future < plot.right():
                        lefts.append(future + 6)
                    candidates = []
                    for top in (y - layout.text.label - 1, y + 2):
                        candidates += [
                            layout.text.box(left, top, width) for left in lefts if start <= left <= plot.right() - width
                        ]
                    if start > plot.left() + 20:
                        # un trait qui ne commence qu'avec l'état actuel : son nom juste avant lui, à sa hauteur
                        candidates.append(layout.text.box(start - 8 - width, y - layout.text.label / 2, width))
                    rect = placer.place(candidates)
                    if rect is not None:
                        break
                if rect is None:
                    top = min(max(y - layout.text.label - 1, plot.top()), plot.bottom() - layout.text.label)
                    rect = layout.text.box(start + 6, top, metrics.horizontalAdvance(text))
                    placer.reserve(rect)
                out.append((rect, text, color))
            return out

        return place

    def _draw_ends(self, painter: QPainter, layout: _Layout, placer: _Placer) -> None:
        """La valeur au bout de chaque courbe, à sa couleur et en gras, sur son fond ; hors du cadre (une projection
        bornée), au bord avec une flèche. Deux valeurs proches s'écartent juste ce qu'il faut, les autres restent à
        hauteur de leur bout de courbe ; une valeur écartée y est reliée par un trait fin."""
        plot = layout.plot
        painter.setFont(self._font(bold=True))
        metrics = painter.fontMetrics()
        low, high = plot.top() + layout.text.label / 2, plot.bottom() - layout.text.label / 2 - 1
        ends = []
        for series in self.series:
            if not series.end:
                continue
            x, value = series.segments[-1][-1]
            point = self._to_point(layout, x, value)
            text = str(series.end)
            if point.y() > plot.bottom():
                text += " ↓"
            elif point.y() < plot.top():
                text += " ↑"
            wanted = min(max(point.y(), low), high)
            ends.append([wanted, wanted, point, text, series])
        ends.sort(key=lambda item: item[0])
        # vers le bas, seulement ce qui se recouvre ; puis ce qui dépasse le bas du cadre remonte, de proche en proche
        for index in range(1, len(ends)):
            ends[index][1] = max(ends[index][1], ends[index - 1][1] + layout.text.label)
        limit = high
        for index in range(len(ends) - 1, -1, -1):
            if ends[index][1] > limit:
                ends[index][1] = limit
            limit = ends[index][1] - layout.text.label
        for wanted, y, point, text, series in ends:
            width = metrics.horizontalAdvance(text)
            anchor = min(max(point.x(), plot.left()), plot.right())
            left = anchor + END_GAP
            if left + width + LABEL_PAD + 1 > self.width() - 1:
                left = max(plot.left(), anchor - END_GAP - width)
            y = max(low, y)
            rect = layout.text.box(left, y - layout.text.label / 2, width)
            if abs(y - wanted) > LEADER_MIN or abs(wanted - point.y()) > LEADER_MIN:
                pen = QPen(series.color)
                pen.setWidthF(1.0)
                painter.setPen(pen)
                edge = rect.left() if rect.left() >= anchor else rect.right()
                painter.drawLine(QPointF(anchor, min(max(point.y(), plot.top()), plot.bottom())), QPointF(edge, y))
            placer.reserve(rect)
            self._label(painter, rect, text, series.color, bold=True)
        painter.setFont(self._font())

    @staticmethod
    def _triangle(painter: QPainter, tip: QPointF, color: QColor) -> None:
        """Un repère : un petit triangle pointe en haut, plein."""
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(tip.x(), tip.y() - MARKER_SIZE),
                    QPointF(tip.x() - MARKER_SIZE, tip.y() + MARKER_SIZE * 0.6),
                    QPointF(tip.x() + MARKER_SIZE, tip.y() + MARKER_SIZE * 0.6),
                ]
            )
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)

    # --- survol ------------------------------------------------------------------------------------------------

    def hover_text(self, x: float) -> str:
        """Ce que dit le survol à l'abscisse `x` (en pixels) : l'instant, la valeur de chaque courbe à cet instant (dans
        le segment qui le contient ; après « maintenant », la seule projection), les repères tout proches, puis
        l'explication du graphique."""
        layout = self._layout()
        if layout is None or self._ranges() is None or layout.plot.width() <= 0:
            return self.help
        plot = layout.plot
        share = (x - plot.left()) / plot.width()
        if not 0 <= share <= 1:
            return self.help
        moment = layout.x0 + share * (layout.x1 - layout.x0)
        instant = datetime.fromtimestamp(moment, UTC)
        lines = [f"{i18n.interface().day_month(instant)} {instant:%H:%M} UTC"]
        for series in self.series:
            if not series.legend or (self.now is not None and moment > self.now and not series.future):
                continue
            value = series.value_at(moment)
            if value is not None:
                lines.append(tr("{0} : {1}").format(series.label, self._format(value)))
        for at, tip in self.markers:
            point = self._to_point(layout, at, layout.y0)
            if abs(point.x() - x) <= HOVER_PX:
                lines.append(f"▲ {tip}")
        if self.help:
            lines.extend(("", self.help))
        return "\n".join(lines)

    def event(self, event: QEvent) -> bool:  # noqa: N802 - API Qt
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange) and hasattr(
            self, "floor_height"
        ):
            self._fit_height()
            self.update()
        if event.type() == QEvent.Type.ToolTip:
            x = float(event.pos().x())  # type: ignore[attr-defined]
            text = self.hover_text(x)
            if text:
                area = QRect(int(x) - 4, 0, 8, self.height())
                QToolTip.showText(event.globalPos(), text, self, area)  # type: ignore[attr-defined]
            else:
                QToolTip.hideText()
            return True
        return super().event(event)


def sync_margins(charts: Sequence[LineChart]) -> None:
    """Les mêmes marges pour des courbes l'une sous l'autre : la plus large à gauche (libellés de l'axe) et à droite
    (valeurs au bout des courbes), pour que les dates se lisent à l'aplomb."""
    needed = [chart.needed_margins() for chart in charts]
    if not needed:
        return
    left = max(item[0] for item in needed)
    right = max(item[1] for item in needed)
    for chart in charts:
        chart.set_margins(left, right)


def color_of(name: str) -> QColor:
    """Une couleur de la palette par son nom (`ally`, `undermine`…), ou « series:N » (la N-ième des séries)."""
    if name.startswith("series:"):
        colors = theme.palette().series
        return QColor(colors[int(name.split(":", 1)[1]) % len(colors)])
    return QColor(theme.color(name))


def build_series(
    specs: Sequence[dict[str, Any]], epoch: Callable[[Any], float | None], *, bold_keys: Sequence[str] = ()
) -> list[Series]:
    """Des courbes de `emerit.app.track_view` (noms de couleurs, instants ISO) prêtes à dessiner."""
    out = []
    for spec in specs:
        segments = []
        for segment in spec.get("segments") or []:
            points = [(at, float(value)) for stamp, value in segment if (at := epoch(stamp)) is not None]
            if points:
                segments.append(points)
        if not segments:
            continue
        out.append(
            Series(
                label=str(spec.get("label") or ""),
                color=color_of(str(spec.get("color") or "chart_line")),
                segments=segments,
                width=float(spec.get("width") or 1.8) + (0.6 if spec.get("key") in bold_keys else 0.0),
                style=STYLES.get(str(spec.get("style") or "solid"), Qt.PenStyle.SolidLine),
                step=bool(spec.get("step")),
                end=spec.get("end"),
                bounded=bool(spec.get("bounded")),
                future=bool(spec.get("future")),
                legend=spec.get("legend", True) is not False,
            )
        )
    return out
