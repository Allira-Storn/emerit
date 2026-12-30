# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Powerplay tracking separates the admitted categorical state from its quantitative band zoom.

The four client categories appear in native, wrapping labels with the received state and observation date first.
Their widths carry no control-point scale. The existing numeric band, reinforcement, actual undermining, erosion
and tick projection are received from ``track_view.gauge_view`` without a second calculation. Filled categorical
and hollow progress markers have written legends; native time labels remain readable when painted marks coincide.
Personal points since the observation retain their own estimate and colour, never changing the admitted state or
the projection from observations. ``TrackBox`` uses the same presentation in the shared system panel.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget

from emerit.app import theme, track_view
from emerit.app.fit import FlowLayout, rich
from emerit.app.track_view import num, pct
from emerit.i18n import N_, tr
from emerit.powerplay import POWERPLAY_STATES

GAUGE_HEIGHT = 78  # zones, deux couloirs, la bande, les repères
GAUGE_COMPACT_HEIGHT = 54  # dans le bandeau de l'écran Ici : sans ligne des zones ni valeurs des couloirs
LABELS_GAP = 18  # des couloirs à la ligne des libellés : le triangle de la position ne mord pas sur « maintenant »
MARK_GAP = 8  # entre deux libellés de repères
LEADER_MIN = 6  # un libellé écarté de plus que cela de son repère y est relié par un trait
GAUGE_MIN_WIDTH = 260
DOMAIN_LOW, DOMAIN_HIGH = -1.05, 3.0  # au-delà, la jauge s'arrête au bord et une flèche dit la valeur
MIN_ZONE = 0.22  # la zone de chute et celle de l'état voisin restent visibles, même vides
START_WORDS = N_("début {0}")
NOW_WORDS = N_("progression relevée {0}")
NOW_BOUND_WORDS = N_("progression relevée au plus {0}")
# tu as agi depuis le relevé : la position du relevé et la position estimée en direct, sous le même repère
NOW_LIVE_WORDS = N_("relevé {0} → estimé {1}")
NOW_LIVE_BOUND_WORDS = N_("relevé au plus {0} → estimé au plus {1}")
TICK_WORDS = N_("au tick {0}")
TICK_BOUND_WORDS = N_("au tick au plus {0}")  # la projection d'un majorant (progression écrite au plus bas)
FLOOR_WORDS = N_("0 % plancher")
TOP_WORDS = N_("100 %")
REINFORCEMENT_WORDS = N_("renforcement {0}")
UNDERMINING_WORDS = N_("déstabilisation {0}")
REINFORCEMENT_LIVE_WORDS = N_("renforcement {0} au moins")  # le relevé plus tes points d'après : un minorant
UNDERMINING_LIVE_WORDS = N_("déstabilisation {0} au moins")
LIVE_MIN_PX = 2.0  # tes points d'après le relevé restent visibles au bout du segment, même peu nombreux
EROSION_WORDS = N_("érosion {0}")
NO_GAUGE = N_("pas de jauge : aucun relevé du cycle")


def _towards(value: float, sign: str) -> str:
    """« +18 899 » vers le haut, « −11 994 » vers le bas ; « 0 » sans signe."""
    text = num(value)
    return f"{sign}{text}" if round(value) else text


def _alpha(name: str, alpha: int) -> QColor:
    color = QColor(theme.color(name))
    color.setAlpha(alpha)
    return color


class _BandGauge(QWidget):
    """Paint the existing quantitative zoom; its container names the admitted state and all time markers."""

    def __init__(self, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.compact = compact
        self.view: dict[str, Any] | None = None
        self.placed: list[tuple[str, float, float, float]] = []  # les libellés du dernier dessin (mesures et tests)
        self.raised: list[str] = []  # ceux montés sur la ligne des zones, faute de place sous la jauge
        height = GAUGE_COMPACT_HEIGHT if compact else GAUGE_HEIGHT
        self.setMinimumSize(GAUGE_MIN_WIDTH, height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802 - API Qt
        return QSize(520, GAUGE_COMPACT_HEIGHT if self.compact else GAUGE_HEIGHT)

    def set_view(self, view: dict[str, Any] | None) -> None:
        self.view = view
        self.placed = []
        self.raised = []
        self.setToolTip(str((view or {}).get("tip") or ""))
        self.update()

    def labels(self) -> list[str]:
        """Les textes que la jauge écrit, dans l'ordre du dessin (mesures et tests)."""
        view = self.view
        if not view:
            return []
        out = [tr(FLOOR_WORDS), tr(TOP_WORDS) + (f" · {view['upper']}" if view.get("upper") else "")]
        if not self.compact:
            out += [self._reinforcement_words(view), self._undermining_words(view)]
            if view["erosion_cp"] >= 0.5:
                out.append(tr(EROSION_WORDS).format(_towards(view["erosion_cp"], "−")))
        out += [tr(START_WORDS).format(pct(view["start"])), self._now_words(view)]
        if view.get("projected") is not None:
            out.append(self._tick_words(view, *self.domain()))
        return out

    @staticmethod
    def _now_words(view: dict[str, Any]) -> str:
        """Name the last observation and optional personal estimate, never a freshly measured current position."""
        live = view.get("live")
        if live:
            words = NOW_LIVE_BOUND_WORDS if view.get("bound") else NOW_LIVE_WORDS
            return tr(words).format(pct(view["current"]), pct(live["current"]))
        return tr(NOW_BOUND_WORDS if view.get("bound") else NOW_WORDS).format(pct(view["current"]))

    @staticmethod
    def _reinforcement_words(view: dict[str, Any]) -> str:
        """« renforcement +18 899 » ; « renforcement +19 399 au moins » avec tes points d'après le relevé."""
        total = (view.get("live") or {}).get("reinforcement_cp")
        if total is not None:
            return tr(REINFORCEMENT_LIVE_WORDS).format(_towards(float(total), "+"))
        return tr(REINFORCEMENT_WORDS).format(_towards(view["reinforcement_cp"], "+"))

    @staticmethod
    def _undermining_words(view: dict[str, Any]) -> str:
        """« déstabilisation −11 994 » ; « déstabilisation −16 176 au moins » avec tes points d'après le relevé."""
        total = (view.get("live") or {}).get("undermining_cp")
        if total is not None:
            return tr(UNDERMINING_LIVE_WORDS).format(_towards(float(total), "−"))
        return tr(UNDERMINING_WORDS).format(_towards(view["undermining_cp"], "−"))

    @staticmethod
    def _tick_words(view: dict[str, Any], low: float, high: float) -> str:
        """« au tick −17,7 % » ; « au plus » pour un majorant ; hors du cadre, une flèche du côté où la projection
        sort (« ◂ au tick au plus −1 718,6 % », HR 2204), le libellé restant au bord."""
        projected = float(view["projected"])
        words = tr(TICK_BOUND_WORDS if view.get("bound") else TICK_WORDS).format(pct(projected))
        if projected < low:
            return f"◂ {words}"
        if projected > high:
            return f"{words} ▸"
        return words

    def domain(self) -> tuple[float, float]:
        """Les bornes dessinées, en fractions de la bande : la bande entière, une zone de chute et une zone de l'état
        voisin, et tout ce que la jauge montre (début, segments, position, projection), borné à [DOMAIN_LOW,
        DOMAIN_HIGH]."""
        view = self.view or {}
        values = [0.0, 1.0, -MIN_ZONE, 1.0 + MIN_ZONE]
        for key in ("start", "current", "projected"):
            if view.get(key) is not None:
                values.append(float(view[key]))
        if view:
            live = view.get("live") or {}
            values.append(view["start"] + view["reinforcement"] + float(live.get("reinforcement") or 0.0))
            values.append(view["start"] - view["erosion"] - view["undermining"] - float(live.get("undermining") or 0.0))
            if live:
                values.append(float(live["current"]))
        low = max(DOMAIN_LOW, min(values) - 0.03)
        high = min(DOMAIN_HIGH, max(values) + 0.03)
        return low, high

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - API Qt
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(self.font())
        painter.setFont(font)
        metrics = QFontMetrics(font)
        view = self.view
        if not view:
            painter.setPen(QColor(theme.color("faint")))
            painter.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, tr(NO_GAUGE))
            painter.end()
            return
        low, high = self.domain()
        left, right = 6.0, float(self.width()) - 6.0

        def at(value: float) -> float:
            clipped = min(max(value, low), high)
            return left + (clipped - low) / (high - low) * (right - left)

        compact = self.compact
        zones_y = 0.0
        reinforce_y = 1.0 if compact else 15.0
        lane = 6.0 if compact else 8.0
        bar_y = reinforce_y + lane + 2.0
        bar_h = 14.0 if compact else 16.0
        undermine_y = bar_y + bar_h + 2.0
        labels_y = undermine_y + lane + LABELS_GAP  # sous le triangle de la position
        text = self.palette().color(self.foregroundRole())
        muted = QColor(theme.color("muted"))
        reinforce = QColor(theme.color("ally" if view.get("mine") else "rival"))
        undermine = QColor(theme.color("undermine"))
        # les zones : chute sous le plancher, la bande de l'état, l'état voisin au-dessus
        floor_x, top_x = at(0.0), at(1.0)
        painter.fillRect(QRectF(left, bar_y, floor_x - left, bar_h), _alpha("undermine", 46))
        painter.fillRect(QRectF(floor_x, bar_y, top_x - floor_x, bar_h), _alpha("chart_grid", 60))
        painter.fillRect(
            QRectF(top_x, bar_y, right - top_x, bar_h), _alpha("ok" if view.get("upper") else "chart_grid", 40)
        )
        # le plus bas que le jeu écrive n'est pas un fond : la vraie progression continue dessous (29/09/2026), la
        # jauge ne s'y arrête pas ; l'infobulle le dit quand la position ou la projection y arrive
        # la position : la bande remplie jusqu'à elle, au camp qui défend ; sous le plancher, en rouge
        current = float(view["current"])
        if current >= 0:
            fill = QColor(reinforce)
            fill.setAlpha(150)
            painter.fillRect(QRectF(floor_x, bar_y + 3, at(current) - floor_x, bar_h - 6), fill)
        else:
            fill = QColor(undermine)
            fill.setAlpha(170)
            painter.fillRect(QRectF(at(current), bar_y + 3, floor_x - at(current), bar_h - 6), fill)
        edge = QPen(QColor(theme.color("border")))
        painter.setPen(edge)
        painter.drawRect(QRectF(left, bar_y, right - left, bar_h))
        for x, color in ((floor_x, undermine), (top_x, QColor(theme.color("ok")))):
            pen = QPen(color)
            pen.setWidthF(2.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(x, bar_y - 1), QPointF(x, bar_y + bar_h + 1))
        # les deux couloirs : le renfort monte depuis le début du cycle, la sape (érosion d'abord) descend
        start = float(view["start"])
        up_end = start + float(view["reinforcement"])
        painter.fillRect(QRectF(at(start), reinforce_y, max(1.0, at(up_end) - at(start)), lane), reinforce)
        eroded = start - float(view["erosion"])
        down_end = eroded - float(view["undermining"])
        if view["erosion"] > 0:
            grey = QColor(theme.color("chart_state"))
            painter.fillRect(QRectF(at(eroded), undermine_y, at(start) - at(eroded), lane), grey)
        painter.fillRect(QRectF(at(down_end), undermine_y, max(1.0, at(eroded) - at(down_end)), lane), undermine)
        # tes points d'après le relevé, au bout de chaque segment, à ta couleur : l'estimation en direct
        live = view.get("live") or {}
        mine = QColor(theme.color("followed"))
        live_up = up_end + float(live.get("reinforcement") or 0.0)
        live_down = down_end - float(live.get("undermining") or 0.0)
        if live_up > up_end:
            painter.fillRect(QRectF(at(up_end), reinforce_y, max(LIVE_MIN_PX, at(live_up) - at(up_end)), lane), mine)
        if live_down < down_end:
            width = max(LIVE_MIN_PX, at(down_end) - at(live_down))
            painter.fillRect(QRectF(at(down_end) - width, undermine_y, width, lane), mine)
        # la ligne des zones (sauf en petit) : le plancher et le cran suivant nommés, l'état voisin
        painter.setPen(muted)
        if not compact:
            floor_text = tr(FLOOR_WORDS)
            painter.drawText(QPointF(floor_x + 3, zones_y + 11), floor_text)
            top_text = tr(TOP_WORDS) + (f" · {view['upper']}" if view.get("upper") else "")
            width = metrics.horizontalAdvance(top_text)
            x = top_x + 3 if top_x + 3 + width <= right else top_x - 3 - width
            painter.drawText(QPointF(x, zones_y + 11), top_text)
            if view.get("lower"):
                lower = f"{view['lower']} ↓"
                width = metrics.horizontalAdvance(lower)
                if floor_x - left - 6 >= width:
                    painter.drawText(QPointF(floor_x - 4 - width, zones_y + 11), lower)
            # les valeurs des couloirs, au bout de chaque segment
            self._lane_text(
                painter,
                metrics,
                self._reinforcement_words(view),
                at(live_up) + 4,
                at(start) - 4,
                reinforce_y + lane - 0.5,
                reinforce,
                right,
                left,
            )
            words = [(self._undermining_words(view), undermine)]
            if view["erosion_cp"] >= 0.5:
                # l'érosion à la couleur de son segment gris, jamais au rouge de la sape
                erosion_words = " · " + tr(EROSION_WORDS).format(_towards(view["erosion_cp"], "−"))
                words.append((erosion_words, QColor(theme.color("chart_state"))))
            self._lane_parts(painter, metrics, words, at(start) + 4, at(live_down) - 4, undermine_y + lane - 0.5,
                             right, left, prefer_left=True)  # fmt: skip
        else:
            # en petit : le nom de l'état dans sa bande, le cran suivant dans sa zone
            painter.setPen(muted)
            name = view.get("state") or ""
            if top_x - floor_x > metrics.horizontalAdvance(name) + 8:
                painter.drawText(QRectF(floor_x, bar_y, top_x - floor_x, bar_h), Qt.AlignmentFlag.AlignCenter, name)
        # les repères : début du cycle, position, position au tick
        start_pen = QPen(muted)
        start_pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(start_pen)
        painter.drawLine(QPointF(at(start), reinforce_y - 1), QPointF(at(start), undermine_y + lane + 1))
        now_pen = QPen(text)
        now_pen.setWidthF(2.4)
        painter.setPen(now_pen)
        painter.drawLine(QPointF(at(current), bar_y - 3), QPointF(at(current), bar_y + bar_h + 3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(text, 1.6))
        tip_y = undermine_y + lane + 1.5
        painter.drawPolygon(
            QPolygonF(
                [QPointF(at(current), tip_y), QPointF(at(current) - 4, tip_y + 5), QPointF(at(current) + 4, tip_y + 5)]
            )
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if live:
            # la position estimée en direct : un repère fin à ta couleur, et son triangle creux sous la jauge
            x = at(float(live["current"]))
            painter.setPen(QPen(mine, 1.6))
            painter.drawLine(QPointF(x, bar_y - 3), QPointF(x, bar_y + bar_h + 3))
            painter.drawPolygon(QPolygonF([QPointF(x, tip_y), QPointF(x - 4, tip_y + 5), QPointF(x + 4, tip_y + 5)]))
        marks = [(at(start), tr(START_WORDS).format(pct(start)), muted, False, "start")]
        projected = view.get("projected")
        tone = QColor(theme.color(view.get("tone") or "muted")) if view.get("tone") != "muted" else muted
        if projected is not None:
            x = at(float(projected))
            pen = QPen(tone)
            pen.setStyle(Qt.PenStyle.DotLine)
            pen.setWidthF(2.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(x, bar_y - 3), QPointF(x, bar_y + bar_h + 3))
            painter.setPen(QPen(tone, 1.4))
            size = 4.0
            painter.drawPolygon(
                QPolygonF(
                    [
                        QPointF(x, bar_y + bar_h / 2 - size),
                        QPointF(x + size, bar_y + bar_h / 2),
                        QPointF(x, bar_y + bar_h / 2 + size),
                        QPointF(x - size, bar_y + bar_h / 2),
                    ]
                )
            )
            marks.append((x, self._tick_words(view, low, high), tone, True, "tick"))
        marks.append((at(current), self._now_words(view), text, True, "now"))
        self.raised = []
        self.placed = self._marks(
            painter, marks, labels_y, left, right, None if compact else zones_y + 11, raised=self.raised
        )
        painter.end()

    @staticmethod
    def _lane_text(
        painter: QPainter,
        metrics: QFontMetrics,
        words: str,
        after: float,
        before: float,
        baseline: float,
        color: QColor,
        right: float,
        left: float,
        *,
        prefer_left: bool = False,
    ) -> None:
        """La valeur d'un couloir, au bout de son segment : après lui s'il y a la place, sinon avant."""
        _BandGauge._lane_parts(
            painter, metrics, [(words, color)], after, before, baseline, right, left, prefer_left=prefer_left
        )

    @staticmethod
    def _lane_parts(
        painter: QPainter,
        metrics: QFontMetrics,
        parts: list[tuple[str, QColor]],
        after: float,
        before: float,
        baseline: float,
        right: float,
        left: float,
        *,
        prefer_left: bool = False,
    ) -> None:
        """Les valeurs d'un couloir, chacune à la couleur de son segment, au bout du couloir : après lui s'il y a la
        place, sinon avant."""
        width = sum(metrics.horizontalAdvance(words) for words, _color in parts)
        room_after = after + width <= right
        room_before = before - width >= left
        if prefer_left and room_before:
            x = before - width
        elif room_after:
            x = after
        elif room_before:
            x = before - width
        else:
            x = max(left, min(after, right - width))
        for words, color in parts:
            painter.setPen(color)
            painter.drawText(QPointF(x, baseline + 1), words)
            x += metrics.horizontalAdvance(words)

    @staticmethod
    def _marks(
        painter: QPainter,
        marks: list[tuple[float, str, QColor, bool, str]],
        baseline: float,
        left: float,
        right: float,
        upper: float | None = None,
        raised: list[str] | None = None,
    ) -> list[tuple[str, float, float, float]]:
        """Les libellés des repères sous la jauge, dans l'ordre de leurs repères, de gauche à droite : « maintenant »
        d'abord, centré sous son triangle ; les autres poussés à gauche ou à droite de leur voisin, jamais l'un sur
        l'autre ni dans le désordre, reliés à leur repère par un trait quand ils s'en écartent. Sans place, le début
        du cycle monte sur la ligne des zones (`upper`, à côté de son trait pointillé) ou se tait ; la position au tick
        ne se tait pas : sans place de son côté (une projection sortie du cadre, au bord que « maintenant » occupe
        déjà, HR 2204 à −1 718,6 %), elle passe de l'autre, reliée à son repère, sa flèche disant où elle sort ; sans
        place du tout, le début du cycle lui cède la sienne, et en dernier recours elle monte sur la ligne des zones.
        Seule la jauge compacte, sans cette ligne, peut la taire, trop étroite pour elle et « maintenant » (l'infobulle
        la dit). Les positions se calculent d'abord, puis se dessinent. Rend (clé, repère, début, fin) de chaque
        libellé écrit sur la ligne ; `raised` reçoit les clés montées sur la ligne des zones (mesures et tests)."""
        font = QFont(painter.font())
        mark_type = tuple[float, str, QColor, bool, str]

        def width_of(words: str, bold: bool) -> float:
            probe = QFont(font)
            probe.setBold(bold)
            return float(QFontMetrics(probe).horizontalAdvance(words))

        def plan(chosen: list[mark_type]) -> tuple[list[tuple[mark_type, float]], list[mark_type]]:
            """(libellés posés sur la ligne avec leur début, libellés sans place) pour ces repères."""
            now = next(mark for mark in chosen if mark[4] == "now")
            width = width_of(now[1], now[3])
            begin = min(max(now[0] - width / 2, left), right - width)
            laid: list[tuple[mark_type, float]] = [(now, begin)]
            # la place libre : avant `floor`, après `ceiling`
            floor, ceiling = begin - MARK_GAP, begin + width + MARK_GAP
            others = [mark for mark in chosen if mark[4] != "now"]
            before = sorted(
                (m for m in others if m[0] < now[0] or (m[0] == now[0] and m[4] == "start")), key=lambda m: -m[0]
            )
            after = sorted((m for m in others if m not in before), key=lambda m: m[0])
            silent: list[mark_type] = []
            for mark in before:
                size = width_of(mark[1], mark[3])
                # centré sur son repère autant que possible, jamais hors de la jauge ni sur son voisin de droite
                start = max(min(mark[0] - size / 2, floor - size), left)
                if start + size <= floor:
                    laid.append((mark, start))
                    floor = start - MARK_GAP
                else:
                    silent.append(mark)
            for mark in after:
                size = width_of(mark[1], mark[3])
                start = min(max(mark[0] - size / 2, ceiling), right - size)
                if start >= ceiling:
                    laid.append((mark, start))
                    ceiling = start + size + MARK_GAP
                else:
                    silent.append(mark)
            for mark in [m for m in silent if m[4] == "tick"]:
                size = width_of(mark[1], mark[3])
                if floor - size >= left:
                    laid.append((mark, floor - size))
                    floor -= size + MARK_GAP
                    silent.remove(mark)
                elif ceiling + size <= right:
                    laid.append((mark, ceiling))  # de l'autre côté de « maintenant », relié à son repère
                    ceiling += size + MARK_GAP
                    silent.remove(mark)
            return laid, silent

        if not any(mark[4] == "now" for mark in marks):
            return []
        laid, silent = plan(marks)
        if any(mark[4] == "tick" for mark in silent):
            # la position au tick passe avant le début du cycle : il lui cède sa place sur la ligne
            yielded = [mark for mark in marks if mark[4] == "start"]
            laid, silent = plan([mark for mark in marks if mark[4] != "start"])
            silent.extend(yielded)
        placed: list[tuple[str, float, float, float]] = []
        for mark, start in laid:
            x, words, color, bold, key = mark
            width = width_of(words, bold)
            if abs(start + width / 2 - x) > LEADER_MIN:
                pen = QPen(color)
                pen.setWidthF(1.0)
                painter.setPen(pen)
                painter.drawLine(QPointF(x, baseline - 12), QPointF(min(max(x, start), start + width), baseline - 9))
            shown = QFont(font)
            shown.setBold(bold)
            painter.setFont(shown)
            painter.setPen(color)
            painter.drawText(QPointF(start, baseline), words)
            painter.setFont(font)
            placed.append((key, x, start, start + width))
        # sur la ligne des zones, à côté de son trait : la position au tick d'abord, le début du cycle s'il reste seul
        up = [mark for mark in silent if mark[4] == "tick"] or [mark for mark in silent if mark[4] == "start"]
        if upper is not None:
            for mark in up[:1]:
                size = width_of(mark[1], mark[3])
                shown = QFont(font)
                shown.setBold(mark[3])
                painter.setFont(shown)
                painter.setPen(mark[2])
                painter.drawText(QPointF(min(max(mark[0] + 4, left), right - size), upper), mark[1])
                painter.setFont(font)
                if raised is not None:
                    raised.append(mark[4])
        return placed


class PowerplayGauge(QWidget):
    """Show a categorical state rail above the separate, existing quantitative band zoom."""

    def __init__(self, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.compact = compact
        self.view: dict[str, Any] | None = None
        self.setMinimumWidth(GAUGE_MIN_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(3)
        self.state_label = self._label(column, bold=True)
        self.provenance_label = self._label(column)
        self.rail = QWidget()
        rail = FlowLayout(self.rail, spacing=6, line_spacing=3)
        self.category_labels: list[QLabel] = []
        for _ in POWERPLAY_STATES:
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
            )
            label.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            rail.addWidget(label)
            self.category_labels.append(label)
        column.addWidget(self.rail)
        self.band_title = self._label(column)
        self.band = _BandGauge(compact=compact)
        theme.set_font(self.band, "body")
        column.addWidget(self.band)
        self.marker_row = QWidget()
        marker_flow = FlowLayout(self.marker_row, spacing=12, line_spacing=3)
        self.marker_labels = [self._label(marker_flow) for _ in range(4)]
        column.addWidget(self.marker_row)
        self.unavailable_label = self._label(column)
        self.set_view(None)

    @staticmethod
    def _label(column: QVBoxLayout | FlowLayout, *, bold: bool = False) -> QLabel:
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_font(label, "body", bold=bold)
        label.setWordWrap(True)
        label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        label.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        column.addWidget(label)
        return label

    def set_view(self, view: dict[str, Any] | None) -> None:
        """Consume received presentation only; no state inference, clocks, queries or collection."""
        self.view = view
        context = (view or {}).get("state_context") or {}
        quantitative = bool(view and view.get("quantitative", "current" in view))
        state = str(context.get("state") or (view or {}).get("state") or "")
        self.state_label.setText(str(context.get("title") or tr(track_view.STATE_TITLE).format(state)))
        self.state_label.setToolTip(str(context.get("state_tip") or ""))
        self.provenance_label.setText(str(context.get("provenance") or ""))
        self.state_label.setVisible(view is not None)
        self.provenance_label.setVisible(bool(context.get("provenance")))
        self.provenance_label.setStyleSheet(theme.muted_style())
        categories = context.get("categories") or []
        self.rail.setVisible(bool(categories))
        for index, label in enumerate(self.category_labels):
            category = categories[index] if index < len(categories) else {}
            selected = bool(category.get("selected"))
            label.setText(("▼ " if selected else "") + str(category.get("label") or ""))
            label.setToolTip(str(category.get("tip") or ""))
            theme.set_font(label, "body", bold=selected)
            ink = theme.color("text" if selected else "muted")
            edge = theme.color("heading" if selected else "border")
            label.setStyleSheet(f"color: {ink}; border: 1px solid {edge}; padding: 3px 5px;")
            label.setVisible(bool(category))
        self.band_title.setText("△ " + tr(track_view.BAND_TITLE).format(state))
        self.band_title.setVisible(quantitative)
        self.band.set_view(view if quantitative else None)
        self.band.setVisible(quantitative)
        markers = track_view.gauge_markers(view or {})
        self.marker_row.setVisible(bool(markers))
        for index, label in enumerate(self.marker_labels):
            label.setText(markers[index] if index < len(markers) else "")
            label.setVisible(index < len(markers))
        if context.get("key") == "Unoccupied":
            unavailable = tr(track_view.ACQUISITION_SEPARATE)
        else:
            unavailable = (view or {}).get("position_label") or tr(track_view.BAND_UNAVAILABLE)
        self.unavailable_label.setText(unavailable)
        self.unavailable_label.setVisible(view is not None and not quantitative)
        self.unavailable_label.setStyleSheet(theme.muted_style())
        self.setToolTip(str((view or {}).get("tip") or ""))
        self.updateGeometry()

    @property
    def placed(self) -> list[tuple[str, float, float, float]]:
        """Expose the quantitative mark measurements used by the existing checks."""
        return self.band.placed

    @property
    def raised(self) -> list[str]:
        return self.band.raised

    def domain(self) -> tuple[float, float]:
        return self.band.domain()

    def labels(self) -> list[str]:
        """Return the native categorical/time labels and the retained quantitative labels."""
        labels = [
            label.text()
            for label in (
                self.state_label,
                self.provenance_label,
                *self.category_labels,
                self.band_title,
                *self.marker_labels,
                self.unavailable_label,
            )
            if not label.isHidden() and label.text()
        ]
        return labels + self.band.labels()


class TrackBox(QFrame):
    """L'encadré « Où en est ce système » de la fiche : son titre, la jauge du jeu sur toute sa largeur (comme la barre
    du panneau Powerplay), puis ses lignes (texte riche)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("trackBox")
        self.setStyleSheet(theme.frame_style("trackBox", hover=False))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        column = QVBoxLayout(self)
        column.setContentsMargins(10, 6, 10, 6)
        column.setSpacing(4)
        self.title = QLabel("")
        theme.set_font(self.title, "subtitle")
        self.title.setStyleSheet(f"color: {theme.color('heading')};")
        column.addWidget(self.title)
        self.gauge = PowerplayGauge()
        column.addWidget(self.gauge)
        self.text = QLabel("")
        self.text.setTextFormat(Qt.TextFormat.RichText)
        self.text.setWordWrap(True)
        self.text.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.text.setSizePolicy(policy)
        column.addWidget(self.text)

    def show_track(self, box: dict[str, Any], gauge: dict[str, Any] | None) -> None:
        self.setStyleSheet(theme.frame_style("trackBox", hover=False))
        self.title.setText(str(box.get("title") or ""))
        self.title.setStyleSheet(f"color: {theme.color('heading')};")
        self.text.setText(rich("<br>".join(str(line) for line in box.get("lines") or [])))
        tip = str(box.get("tip") or "")
        self.title.setToolTip(tip)
        self.text.setToolTip(tip)
        received = gauge
        if received is None and box.get("state_context"):
            received = {"state_context": box["state_context"], "quantitative": False}
        self.gauge.set_view(received)
        self.gauge.setVisible(received is not None)

    def plain_text(self) -> str:
        """Le texte de l'encadré sans balises (mesures et tests)."""
        from PySide6.QtGui import QTextDocument

        document = QTextDocument()
        document.setHtml(self.text.text())
        text = document.toRawText().replace("\u2029", "\n")
        return "\n".join([*self.gauge.labels(), text]) if not self.gauge.isHidden() else text
