# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""« Où en est ce système » : l'encadré et la jauge du jeu, la cible Powerplay de ta puissance jour
par jour, les trois courbes sur le même axe du temps, et le texte de la fiche : la facette « Powerplay et BGS » de la
fiche le montre (l'écran Stratégie le montrait dans sa fiche) ; la donnée vient de `strategy.detail`."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QByteArray, QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFrame, QScrollArea, QSplitter, QTextBrowser, QVBoxLayout, QWidget
from shiboken6 import isValid

from emerit import i18n, terms
from emerit.app import bgs_goals_qt, focus_qt, theme, track_qt, track_view
from emerit.app.charts_qt import HLine, LineChart, Series, build_series, sync_margins
from emerit.app.fit import install_text_tips, rich
from emerit.i18n import N_, tr
from emerit.powerplay import parse_timestamp

# fiche d'un système (29/09/2026) : l'encadré, la jauge et les trois courbes à gauche du texte à partir de
# DETAIL_SIDE_WIDTH de large (le texte garde alors toute la hauteur pour « Que faire »), dessus en dessous ; partages
# de départ, puis ceux que tu choisis, un par disposition (la fenêtre mémorise celui qui est à l'écran)
DETAIL_SIDE_WIDTH = 1300
DETAIL_SIDE_SPLIT = (60, 40)
# côte à côte, le texte garde de quoi montrer ses tables sans couper les mots (« Indépenda/nte » à 592 px, relevé à
# 1520 px le 29/09/2026), tant que les courbes gardent la moitié de la place
DETAIL_TEXT_WIDTH = 700
DETAIL_SETTLED = 200  # un séparateur plus petit n'a pas encore sa taille
DETAIL_SPLIT = (560, 440)
# une courbe de la fiche reste lisible (une zone de tracé d'au moins 100 px) : la colonne des courbes défile plutôt ;
# à 140 px, les zones de tracé tombaient à 46-77 px à 1520 × 793 (relecture du 29/09/2026)
DETAIL_CHART_MIN = 190
# les couleurs de la palette que l'encadré « Où en est ce système » donne à ses chiffres
TRACK_COLORS = ("ally", "rival", "undermine", "followed", "danger", "ok", "warn", "muted")
INFLUENCE_TITLE = N_("Influence des factions (14 jours)")
INFLUENCE_TIP = N_(
    "Influence des factions du système sur 14 jours (archives et relevés EDDN). Les repères en bas : tes actions pour"
    " la faction suivie ici (missions, primes, commerce, données), pour voir l'influence bouger au tick BGS suivant."
)


def epoch(stamp: Any) -> float | None:
    """Un instant ISO en secondes depuis l'époque ; None s'il est absent ou illisible."""
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return parse_timestamp(stamp).timestamp()
    except ValueError:
        return None


def theme_color(name: str | None) -> str | None:
    """Une couleur de la palette par son nom, ou None (le trait prend alors sa couleur ordinaire)."""
    return theme.color(name) if name else None


class PowerplayPanel(QWidget):
    """L'encadré « Où en est ce système » et sa jauge, l'encadré des jours ciblés, les trois courbes l'une sous l'autre
    (la colonne défile quand la place manque), et le texte : côte à côte à partir de `side_width` de large (mesurée par
    `measure`, la largeur du panneau par défaut), l'un sous l'autre en dessous. `decide` écrit une décision sur un jour
    ciblé ; `my_power` dit ta puissance."""

    def __init__(
        self,
        engine: Any,
        decide: Callable[[focus_qt.Decision], bool],
        *,
        my_power: Callable[[], str | None],
        measure: Callable[[], int] | None = None,
        side_width: int = DETAIL_SIDE_WIDTH,
        bgs_goal_ui: bgs_goals_qt.BgsGoalUi | None = None,
    ) -> None:
        super().__init__()
        self.engine = engine
        self.my_power = my_power
        self.measure = measure or self.width
        self.side_width = side_width
        self._detail_render_key: tuple[Any, ...] | None = None
        self._detail_render_serial = 0
        self._text_html: str | None = None
        self._text_render_serial = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.bgs_goal_panel = bgs_goals_qt.BgsGoalPanel(bgs_goal_ui, parent=self) if bgs_goal_ui is not None else None
        if self.bgs_goal_panel is not None:
            layout.addWidget(self.bgs_goal_panel)
        # en tête, « Où en est ce système » et la jauge du jeu ; puis les trois courbes l'une sous l'autre, sur le même
        # axe du temps : les dates se lisent à l'aplomb (25/09/2026) ; la colonne défile quand la place manque
        charts_box = QWidget()
        charts = QVBoxLayout(charts_box)
        charts.setContentsMargins(0, 0, 4, 0)
        charts.setSpacing(6)
        self.track_box = track_qt.TrackBox()
        charts.addWidget(self.track_box)
        # la cible Powerplay de ta puissance, jour par jour : tes cases, la preuve des compteurs, les propositions à
        # confirmer (D185) ; les jours récents et ceux où il y a à décider restent ouverts, les autres se replient (les
        # courbes restent à portée de vue)
        self.focus_box = focus_qt.FocusDaysBox(decide)
        self.focus_box.setVisible(False)
        charts.addWidget(self.focus_box)
        self.counter_chart = LineChart(tr(track_view.COUNTER_TITLE))
        self.pp_chart = LineChart(tr(track_view.PROGRESS_TITLE))
        self.influence_chart = LineChart(tr(INFLUENCE_TITLE))
        for chart in self.detail_charts():
            chart.set_floor_height(DETAIL_CHART_MIN)
            charts.addWidget(chart, 1)
        self.charts_scroll = QScrollArea()
        self.charts_scroll.setWidgetResizable(True)
        self.charts_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.charts_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.charts_scroll.setWidget(charts_box)
        self._chart_margin_timer = QTimer(self)
        self._chart_margin_timer.setSingleShot(True)
        self._chart_margin_timer.timeout.connect(self._sync_chart_margins)
        self._charts_viewport = self.charts_scroll.viewport()
        self._charts_viewport.installEventFilter(self)  # une autre largeur : les marges des courbes suivent
        self.detail_text = QTextBrowser()
        self.detail_text.setOpenLinks(False)
        self.detail_text.setOpenExternalLinks(False)
        # le sommaire en tête du texte mène à ses sections (`sheet.render_html_doc` pose une ancre par titre)
        self.detail_text.anchorClicked.connect(self._follow_anchor)
        install_text_tips(self.detail_text)  # les termes du jeu de la fiche, au survol (décision 3)
        # courbes et texte séparés : côte à côte quand la place le permet (`arrange`), sinon l'un sous l'autre
        self.detail_split = QSplitter(Qt.Orientation.Vertical)
        self.detail_split.addWidget(self.charts_scroll)
        self.detail_split.addWidget(self.detail_text)
        self.detail_split.setChildrenCollapsible(False)
        self.detail_split.setSizes(list(DETAIL_SPLIT))
        self._detail_states: dict[Qt.Orientation, QByteArray] = {}  # le partage de chaque disposition
        self._detail_pending = False  # le partage de départ attend que le séparateur ait sa taille
        self.detail_split.installEventFilter(self)
        layout.addWidget(self.detail_split, 1)

    def detail_charts(self) -> tuple[LineChart, LineChart, LineChart]:
        """Les trois courbes, de haut en bas : renforcement et déstabilisation du cycle, position dans la bande,
        influence."""
        return (self.counter_chart, self.pp_chart, self.influence_chart)

    @property
    def render_revisions(self) -> tuple[int, int]:
        """Return the native revisions of the chart group and the text document."""
        return self._detail_render_serial, self._text_render_serial

    def _sync_chart_margins(self) -> None:
        """Skip deferred work if the panel or any of its charts was destroyed."""
        if not isValid(self) or not isValid(self.charts_scroll):
            return
        if not isValid(self._charts_viewport):
            return
        charts = self.detail_charts()
        if all(isValid(chart) for chart in charts):
            sync_margins(charts)

    def show_detail(self, data: dict[str, Any], html_text: str, *, render_key: Any = None) -> None:
        """La fiche d'un système (`strategy.detail`) : l'encadré et la jauge, les jours ciblés, les courbes, puis le
        texte (`html_text`, rendu par l'appelant : la fiche Stratégie entière, ou la seule facette)."""
        address, name = int(data["address"]), str(data["name"])
        self.charts_scroll.setVisible(True)
        # « Où en est ce système » et la jauge : les chiffres de la lecture de Stratégie et de ton bilan
        power = self.my_power()
        colors = {key: theme.color(key) for key in TRACK_COLORS}
        # tu es dans ce système ? le conseil de recharger la partie (estimation en direct) ne vaut que sur place
        on_site = self.engine.live.snapshot(self.engine.clock()).get("system_address") == address
        track = track_view.track_box(data, colors, my_power=power, on_site=on_site, lang=None)
        gauge = track_view.gauge_view(data, my_power=power, lang=None)
        days = (data.get("track") or {}).get("focus_days")
        today_tip = focus_qt.today_tip(self.engine.rules, self.engine.clock(), power)
        span, now = self._time_span(data)
        ticks = self._ticks(data)
        projections = {
            "address": address,
            "name": name,
            "power": power,
            "on_site": on_site,
            "lang": i18n.current(),
            "terms": terms.current(),
            "colors": colors,
            "series_colors": theme.palette().series,
            "track": track,
            "gauge": gauge,
            "days": days,
            "today_tip": today_tip,
            "span": span,
            "now": now,
            "ticks": ticks,
            "counter": track_view.counter_chart(data, my_power=power),
            "progress": track_view.progress_chart(data, None),
            "influence": data.get("influence_series") or {},
            "factions": data.get("factions") or [],
            "markers": track_view.influence_markers(data),
        }
        try:
            signature = hashlib.sha256(
                json.dumps(projections, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
            ).digest()
        except (TypeError, ValueError):
            signature = None  # Unsupported projections are displayed, never reused by identity.
        current_key = (
            (render_key, signature, theme.palette(), self.font().toString()) if signature is not None else None
        )
        if current_key is not None and current_key == self._detail_render_key:
            self.arrange()
            self.show_text(html_text)
            return
        self._detail_render_key = current_key
        self._detail_render_serial += 1
        serial = self._detail_render_serial
        charts_scroll = self.charts_scroll.verticalScrollBar().value()
        self.track_box.show_track(
            # les termes d'affichage, comme les cartes (C2) ; le document de la fiche, plus bas, reste en français
            track,
            gauge,
        )
        self.focus_box.set_today_tip(today_tip)
        self.focus_box.show_days({**days, "address": address, "name": name} if days else None)
        # les trois courbes, l'une sous l'autre, sur le même axe du temps : les dates se lisent à l'aplomb
        self._show_counter_chart(data, span, now, ticks, power)
        self._show_pp_chart(data, span, now, ticks)
        self._show_influence_chart(data, span, now)
        sync_margins(self.detail_charts())
        self.arrange()
        self.show_text(html_text)

        def restore() -> None:
            if serial == self._detail_render_serial:
                bar = self.charts_scroll.verticalScrollBar()
                bar.setValue(min(charts_scroll, bar.maximum()))

        restore()
        QTimer.singleShot(0, self, restore)

    def show_waiting(self, html_text: str) -> None:
        """Sans fiche Stratégie (absente, impossible, aucun système) : le texte seul, ni encadré ni courbes."""
        self._detail_render_key = None
        self._detail_render_serial += 1
        self.charts_scroll.setVisible(False)
        self.show_text(html_text)

    def show_loading(self, html_text: str) -> None:
        """Keep the summary and chart frames in place while the new system’s Strategy sheet is loading."""
        self._detail_render_key = None
        self._detail_render_serial += 1
        waiting = tr("calcul…")
        self.charts_scroll.setVisible(True)
        self.track_box.show_track({"title": tr(track_view.BOX_TITLE), "lines": [waiting]}, None)
        self.focus_box.show_days(None)
        titles = (track_view.COUNTER_TITLE, track_view.PROGRESS_TITLE, INFLUENCE_TITLE)
        for chart, title in zip(self.detail_charts(), titles, strict=True):
            chart.title = tr(title)
            chart.set_data([], empty=waiting)
        self.pp_chart.setVisible(True)
        self.arrange()
        self.show_text(html_text)

    def clear_on_stop(self) -> None:
        """Discard rendered text and its cache without reading or restoring a view."""
        self._text_render_serial += 1
        self._detail_render_serial += 1
        self._text_html = None
        self.detail_text.clear()
        self.detail_text.clearHistory()

    def show_text(self, html_text: str) -> None:
        """Le texte, sans perdre la position de lecture."""
        if html_text == self._text_html:
            return
        bar = self.detail_text.verticalScrollBar()
        position = bar.value()
        cursor = self.detail_text.textCursor()
        anchor, text_position, selected = cursor.anchor(), cursor.position(), cursor.selectedText()
        self._text_html = html_text
        self._text_render_serial += 1
        serial = self._text_render_serial
        self.detail_text.setHtml(rich(html_text))
        cursor = self.detail_text.textCursor()
        limit = max(0, self.detail_text.document().characterCount() - 1)
        cursor.setPosition(min(anchor, limit))
        cursor.setPosition(min(text_position, limit), cursor.MoveMode.KeepAnchor)
        if cursor.selectedText() != selected:
            cursor.clearSelection()
        self.detail_text.setTextCursor(cursor)
        bar.setValue(min(position, bar.maximum()))

        def restore() -> None:
            if serial == self._text_render_serial:
                bar.setValue(min(position, bar.maximum()))

        QTimer.singleShot(0, self.detail_text, restore)

    def _follow_anchor(self, url: QUrl) -> None:
        if url.fragment():
            self.detail_text.scrollToAnchor(url.fragment())

    def arrange(self) -> None:
        """Courbes à gauche et texte à droite à partir de DETAIL_SIDE_WIDTH de page, l'un sous l'autre en dessous.
        Chaque disposition garde son partage pendant que l'autre est à l'écran ; un partage mémorisé d'avant (courbes
        au-dessus) reste celui de la disposition l'une sous l'autre."""
        split = self.detail_split
        wanted = Qt.Orientation.Horizontal if self.measure() >= self.side_width else Qt.Orientation.Vertical
        if split.orientation() == wanted:
            return
        self._detail_states[split.orientation()] = split.saveState()
        split.setOrientation(wanted)
        wide = wanted == Qt.Orientation.Horizontal
        # côte à côte, la place gagnée ou perdue va aux courbes : le texte garde sa largeur (ses tables ne coupent pas
        # les mots quand la fenêtre passe de 1 920 à 1 520 px) ; l'une sous l'autre, à parts égales
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0 if wide else 1)
        state = self._detail_states.get(wanted)
        if state is None or not split.restoreState(state):
            # la largeur du séparateur n'est connue qu'une fois la fiche disposée (elle peut être cachée derrière le
            # tableau de bord) : le partage de départ se pose à son premier redimensionnement utile
            self._detail_pending = True
            self._default_sizes()

    def _default_sizes(self) -> None:
        """Le partage de départ de la disposition à l'écran, en proportion de la place qu'a le séparateur ; attendu
        tant que le séparateur n'a pas sa taille (fiche pas encore disposée)."""
        split = self.detail_split
        wide = split.orientation() == Qt.Orientation.Horizontal
        shares = DETAIL_SIDE_SPLIT if wide else DETAIL_SPLIT
        room = split.width() if wide else split.height()
        if not self._detail_pending or not split.isVisible() or room < DETAIL_SETTLED:
            return
        self._detail_pending = False
        total = max(1, room - split.handleWidth())
        second = total * shares[1] // sum(shares)
        if wide:
            second = max(second, min(DETAIL_TEXT_WIDTH, total // 2))
        split.setSizes([total - second, second])

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        self.arrange()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().showEvent(event)
        self.arrange()

    def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - API Qt
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show) and watched is self.detail_split:
            self._default_sizes()
        if (
            event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange)
            and watched is self._charts_viewport
        ):
            if isValid(self._chart_margin_timer) and (
                event.type() != QEvent.Type.Resize or event.size().width() != event.oldSize().width()
            ):
                self._chart_margin_timer.start(0)  # la valeur au bout garde sa place
        return super().eventFilter(watched, event)

    def _time_span(self, data: dict[str, Any]) -> tuple[tuple[float, float] | None, float | None]:
        """L'axe du temps commun aux trois courbes : du premier relevé des 14 jours à l'instant de la fiche, prolongé
        jusqu'au tick qui vient quand une projection y mène (la zone à venir) ; et l'instant de la fiche. La piste
        remonte au tick d'avant les 14 jours (pour situer leur début) : l'axe n'y remonte pas, le premier cycle garde
        son départ à 0 hors du cadre."""
        track = data.get("track") or {}
        since = epoch(track.get("since"))
        stamps = [epoch(row.get("at")) for row in data.get("pp_series") or [] if row.get("progress") is not None]
        stamps += [epoch(stamp) for points in (data.get("influence_series") or {}).values() for stamp, _v in points]
        stamps += [epoch(point.get("at")) for cycle in track.get("cycles") or [] for point in cycle.get("points") or []]
        known = [stamp for stamp in stamps if stamp is not None and (since is None or stamp >= since)]
        now = epoch(data.get("generated_at"))
        if not known:
            return None, now
        high = max([*known, now or 0.0])
        projection = track.get("projection")
        tick = epoch((projection or {}).get("tick_at"))
        if tick is not None:
            high = max(high, tick)
        return (min(known), high), now

    def _ticks(self, data: dict[str, Any]) -> list[tuple[float, str]]:
        """Les ticks Powerplay des 14 jours et le prochain, en traits verticaux : chaque courbe du cycle repart de 0."""
        cycle = data.get("cycle") or {}
        start = epoch(cycle.get("started_at"))
        if start is None:
            return []
        return [(start + weeks * 7 * 86400, tr("tick")) for weeks in range(-2, 2)]

    def _show_counter_chart(
        self,
        data: dict[str, Any],
        span: tuple[float, float] | None,
        now: float | None,
        ticks: list[tuple[float, str]],
        power: str | None,
    ) -> None:
        """« Renforcement et déstabilisation du cycle » (`track_view.counter_chart`) ; dans un système inoccupé, la
        course."""
        spec = track_view.counter_chart(data, my_power=power)
        chart = self.counter_chart
        chart.title = spec["title"]
        chart.set_data(
            build_series(spec["series"], epoch),
            h_lines=[
                HLine(line["value"], line["label"], line["include"], theme_color(line.get("color")))
                for line in spec["h_lines"]
            ],
            v_lines=ticks,
            percent=False,
            include_zero=True,
            empty=spec["empty"],
            x_range=span,
            y_range=spec.get("focus"),
            notes=[(at, text) for stamp, text in spec.get("notes") or [] if (at := epoch(stamp)) is not None],
            now=now,
            tip=spec["tip"],
        )

    def _show_pp_chart(
        self,
        data: dict[str, Any],
        span: tuple[float, float] | None = None,
        now: float | None = None,
        ticks: list[tuple[float, str]] | None = None,
    ) -> None:
        """« Position dans la bande d'état » (`track_view.progress_chart`) : les ticks et les changements d'état en
        traits verticaux, le plancher et le cran suivant nommés, la projection au tick en pointillé."""
        spec = track_view.progress_chart(data, None)
        # un système inoccupé n'a pas de bande : la courbe ne se montre que s'il en a eu une sur les 14 jours
        self.pp_chart.setVisible(bool(spec["series"]) or data.get("state") != "Unoccupied")
        # les changements d'état et de puissance, nommés avec leur sens (« monte en Défendu ↑ »)
        states = [(at, label) for stamp, label in spec.get("v_lines") or [] if (at := epoch(stamp)) is not None]
        h_lines = [
            HLine(
                line["value"], line["label"], line["include"], theme_color(line.get("color")), epoch(line.get("start"))
            )
            for line in spec["h_lines"]
        ]
        self.pp_chart.title = spec["title"]
        self.pp_chart.set_data(
            build_series(spec["series"], epoch),
            h_lines=h_lines,
            v_lines=(ticks if ticks is not None else self._ticks(data)) + states,
            empty=spec["empty"],
            x_range=span,
            now=now,
            tip=spec["tip"],
        )

    def _show_influence_chart(
        self, data: dict[str, Any], span: tuple[float, float] | None = None, now: float | None = None
    ) -> None:
        """L'influence des factions (la suivie en premier, à sa couleur, sa valeur au bout) ; en repères, tes actions
        pour elle dans ce système (`track_view.influence_markers`)."""
        series_data = data.get("influence_series") or {}
        factions = data.get("factions") or []
        chosen = [f["faction"] for f in factions if f.get("followed")]
        chosen += [f["faction"] for f in factions if not f.get("followed")][: 6 - len(chosen)]
        series = []
        series_colors = theme.palette().series
        ui = i18n.interface()
        for index, name in enumerate(chosen):
            points = [(at, value) for stamp, value in series_data.get(name, []) if (at := epoch(stamp)) is not None]
            if not points:
                continue
            entry = next((f for f in factions if f["faction"] == name), {})
            followed = bool(entry.get("followed"))
            color = theme.color("followed") if followed else series_colors[index % len(series_colors)]
            allegiance = entry.get("allegiance")
            label = f"{name} ({terms.term('allegiance', allegiance)})" if allegiance else name
            end = (ui.decimal(points[-1][1] * 100) + (" %" if ui.source else "%")) if followed else None
            series.append(Series(label, QColor(color), [sorted(points)], 2.6 if followed else 1.4, end=end))
        markers = track_view.influence_markers(data)
        self.influence_chart.set_data(
            series,
            markers=[(at, tip) for stamp, tip in markers["markers"] if (at := epoch(stamp)) is not None],
            marker_label=markers["label"],
            marker_color=theme.color("followed"),
            empty=tr("historique d'influence en cours de constitution (archives EDDN)"),
            x_range=span,
            now=now,
            tip=tr(INFLUENCE_TIP),
        )
