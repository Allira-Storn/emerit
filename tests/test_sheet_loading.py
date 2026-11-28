# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise navigation and loading with controlled reader responses."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit.config import Settings
from tests.test_here_screen import window  # noqa: F401
from tests.test_tracking import HOME, LHS
from tests.test_tracking_view import _close, _window


class Held:
    """Retient les vues choisies par `keep` au lieu de les calculer ; `run(name)` calcule et livre la plus ancienne de
    ce nom, comme le fil des vues le ferait plus tard (le calcul se fait à la livraison)."""

    def __init__(self, window: Any, keep: Callable[[str], bool]) -> None:  # noqa: F811
        self.real = window._request_view
        self.keep = keep
        self.waiting: list[tuple[str, Callable[[], Any], Callable[[Any], None]]] = []

    def __call__(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        if self.keep(name):
            self.waiting.append((name, compute, apply))
        else:
            self.real(name, compute, apply)

    def names(self) -> list[str]:
        return [name for name, _compute, _apply in self.waiting]

    def run(self, name: str, index: int = 0) -> None:
        position = [i for i, (held, _c, _a) in enumerate(self.waiting) if held == name][index]
        _name, compute, apply = self.waiting.pop(position)
        apply(compute())


def _consulted_views(name: str) -> bool:
    return name.startswith("consulted:")


@pytest.mark.parametrize("detail_first", [True, False])
def test_a_new_system_is_named_at_once_and_nothing_of_the_old_one_stays(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, detail_first: bool
) -> None:
    app, engine, window = _window(settings, monkeypatch)  # noqa: F811
    try:
        window.open_system(LHS, None, facet="powerplay")
        sheet = window.consulted
        panel = sheet.powerplay_panel
        assert sheet.guide_address == LHS and panel.charts_scroll.isVisibleTo(panel) and sheet.here_busy.isHidden()
        held = Held(window, _consulted_views)
        monkeypatch.setattr(window, "_request_view", held)
        window.open_system(HOME, "Maison", facet="powerplay")
        # tout de suite : son nom, la phrase et la barre d'attente ; rien de Aster 42 sous ce nom
        assert sheet.here_name.text() == "Maison" and sheet.here_line.text() == "Calcul de la fiche de Maison…"
        assert not sheet.here_busy.isHidden() and sheet.here_status.isHidden()
        assert not sheet.here_target.isEnabled() and sheet.here_target.text() == "Cibler"
        assert not sheet.here_share.isEnabled() and sheet.here_copy.isEnabled()
        assert sheet.here_readings.isHidden() and sheet.here_total.text() == "calcul…"
        assert sheet.verdict_word.text() == "…" and sheet.here_gauge.isHidden()
        assert [row["label"] for row in sheet.here_tasks.rows] == []
        for key in ("todo", "mining", "measures"):
            assert sheet.facet_text(key) == "Calcul de la fiche de Maison…", key
        # l'encadré et les courbes gardent leur cadre, « calcul… » dedans : rien ne saute à l'arrivée de la fiche
        assert panel.charts_scroll.isVisibleTo(panel) and panel.track_box.plain_text() == "calcul…"
        assert all(not chart.series and chart.empty == "calcul…" for chart in panel.detail_charts())
        assert panel.detail_text.toPlainText() == "Calcul de la fiche de Maison…"
        assert held.names() == ["consulted:guide_origin"]
        held.run("consulted:guide_origin")
        detail = "consulted:here_powerplay"
        assert held.names() == ["consulted:guide", detail]
        if detail_first:
            held.run(detail)
            assert sheet._loading[0] == HOME and sheet._powerplay_shown == HOME
            assert panel.track_box.plain_text() != "calcul…" and panel.focus_box._decisions_suspended
            assert not sheet.here_target.isEnabled()
        held.run("consulted:guide")
        assert sheet.guide_address == HOME and sheet.here_line.text() != "Calcul de la fiche de Maison…"
        assert sheet.here_copy.isEnabled()
        if detail_first:
            assert detail not in held.names()
        else:
            assert held.names().count(detail) == 1 and held.names().index(detail) < held.names().index("consulted:here")
            assert not sheet.here_busy.isHidden() and panel.track_box.plain_text() == "calcul…"
            held.run(detail)
        assert sheet.here_busy.isHidden() and panel.track_box.plain_text() != "calcul…"
        assert not panel.focus_box._decisions_suspended
        assert panel.charts_scroll.isVisibleTo(panel) and any(chart.series for chart in panel.detail_charts())
        # une fiche demandée pour Aster 42 qui arriverait maintenant ne change rien
        window.consulted._apply_powerplay({"address": LHS, "detail": None})
        assert panel.charts_scroll.isVisibleTo(panel) and any(chart.series for chart in panel.detail_charts())
    finally:
        _close(app, engine, window)


def test_an_update_of_the_same_system_keeps_its_sheet_until_the_new_one(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, window = _window(settings, monkeypatch)  # noqa: F811
    try:
        window.open_system(LHS, None, facet="powerplay")
        sheet = window.consulted
        panel = sheet.powerplay_panel
        box, name, line = panel.track_box.plain_text(), sheet.here_name.text(), sheet.here_line.text()
        held = Held(window, _consulted_views)
        monkeypatch.setattr(window, "_request_view", held)
        # une tâche Powerplay finie : la fiche Stratégie se refait, celle d'avant reste à l'écran jusque-là, sans barre
        window.on_engine_event("job", {"name": "powerplay", "running": False, "status": "ok", "summary": ""})
        assert held.names().count("consulted:here_powerplay") == 1
        assert panel.charts_scroll.isVisibleTo(panel) and panel.track_box.plain_text() == box
        assert sheet.here_busy.isHidden()
        # la fiche elle-même, refaite pour le même système : rien ne s'efface en attendant
        sheet.refresh_guide()
        assert sheet.here_name.text() == name and sheet.here_line.text() == line and sheet.here_busy.isHidden()
        assert sheet.facet_text("todo") != f"Calcul de la fiche de {name}…"
        if "consulted:guide_origin" in held.names():
            held.run("consulted:guide_origin")
        held.run("consulted:guide")
        held.run("consulted:here_powerplay")
        assert panel.charts_scroll.isVisibleTo(panel) and panel.track_box.plain_text() == box
        # une mise à jour impossible laisse la fiche d'avant
        sheet.powerplay_stale()
        held.waiting.clear()
        sheet._apply_powerplay(RuntimeError("base occupée"))
        assert panel.charts_scroll.isVisibleTo(panel) and panel.track_box.plain_text() == box
    finally:
        _close(app, engine, window)


def test_the_consulted_sheet_takes_the_consignes_of_a_new_dashboard(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le tableau de bord qu'une fiche consultée demande lui revient : ses consignes de « Quoi faire » suivent (seule
    Ici les reprenait)."""
    app, engine, window = _window(settings, monkeypatch)  # noqa: F811
    try:
        window.open_system(LHS, None, facet="todo")
        sheet = window.consulted
        assert window.strategy_page.view is not None  # demandé par la fiche, faute de tableau de bord
        calls: list[str] = []
        monkeypatch.setattr(type(sheet), "dashboard_changed", lambda self: calls.append(self.key))
        # Use the real request envelope and native Engine computation: bare
        # historical packets no longer have authority to repaint the page.
        held = []
        monkeypatch.setattr(window, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))
        window.strategy_page.refresh(force=True)
        _, compute, apply = next(item for item in held if item[0] == "strategy")
        apply(compute())
        assert calls == ["here", "consulted"]
    finally:
        _close(app, engine, window)


def test_here_says_at_once_that_you_arrived_elsewhere(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Ici, après un saut : le système où tu arrives tout de suite ; une fiche demandée avant le saut, qui arriverait
    après, ne remet pas l'ancien système à l'écran."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    here = window.here
    window.tabs.setCurrentWidget(here)
    window.engine.live.feed_events(
        [{"timestamp": stamp, "event": "Location", "StarSystem": "Twin", "SystemAddress": 1700, "Docked": False}]
    )
    here.refresh_guide()
    assert here.guide_address == 1700 and here.here_busy.isHidden()
    held = Held(window, lambda name: name == "guide")
    monkeypatch.setattr(window, "_request_view", held)
    here.refresh_guide()  # le même système : rien ne change en attendant
    assert here.here_name.text() == "Twin" and here.here_busy.isHidden()
    window.engine.live.feed_events(
        [
            {
                "timestamp": stamp,
                "event": "FSDJump",
                "StarSystem": "Chez Moi",
                "SystemAddress": 60,
                "StarPos": [0.0, 0.0, 0.0],
            }
        ]
    )
    here.refresh_guide()
    assert here.here_name.text() == "Chez Moi" and here.here_line.text() == "Calcul de la fiche de Chez Moi…"
    assert not here.here_busy.isHidden()
    held.run("guide")  # demandée avant le saut : ignorée
    assert here.here_name.text() == "Chez Moi" and not here.here_busy.isHidden()
    held.run("guide")
    assert here.here_busy.isHidden() and here.here_line.text() != "Calcul de la fiche de Chez Moi…"


def test_a_hurried_view_is_the_next_one_computed() -> None:
    from emerit.app.qt import ViewWorker

    done: list[str] = []
    finished = threading.Event()
    gate = threading.Event()

    def deliver(name: str, _result: object) -> None:
        done.append(name)
        if len(done) == 4:
            finished.set()

    worker = ViewWorker(deliver)
    try:
        worker.request("first", lambda: gate.wait(5))
        deadline = time.monotonic() + 5
        while worker._pending and time.monotonic() < deadline:  # « first » en calcul
            time.sleep(0.01)
        for name in ("a", "b", "c"):
            worker.request(name, lambda: None)
        worker.hurry("c")
        worker.hurry("absent")  # rien en attente sous ce nom : rien ne change
        gate.set()
        assert finished.wait(5)
        assert done == ["first", "c", "a", "b"]
    finally:
        worker.stop()


def test_the_busy_bar_moves_only_while_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app.here_qt import BusyBar

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    bar = BusyBar(3)
    bar.resize(200, 3)
    try:
        assert bar.sizePolicy().retainSizeWhenHidden()  # cachée, sa place reste prise : rien ne bouge
        bar.show()
        first = bar.phase()
        time.sleep(0.05)
        app.processEvents()
        assert bar._timer.isActive() and bar.phase() != first
        bar.hide()
        assert not bar._timer.isActive()
    finally:
        bar.close()
