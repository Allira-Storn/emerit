# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Fumée de l'interface Qt : la fenêtre s'ouvre, le moteur tourne et tout s'arrête proprement (hors écran)."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from emerit import terms
from emerit.config import Settings
from tests.conftest import write_journal
from tests.test_trials import journey

pytest.importorskip("PySide6")


@pytest.mark.parametrize("command", ["installed", "cli"])
def test_window_entry_points_apply_preferences_once_after_previous_exit_before_logging_and_welcome(
    settings, conn, monkeypatch, command
):
    from emerit import cli, logging_setup, startup_preferences
    from emerit.app import qt
    from emerit.storage import db

    with db.write_transaction(conn):
        startup_preferences.save(conn, settings, {"offline_mode": True, "log_level": "WARNING", "update_check": False})
    calls = []
    read = startup_preferences.for_launch

    def restore(initial):
        calls.append("preferences")
        return read(initial)

    def welcome(effective, **_kwargs):
        calls.append(effective)
        return SimpleNamespace(kind="close")

    monkeypatch.setattr(qt.restart, "wait_for_previous", lambda: calls.append("previous") is None)
    monkeypatch.setattr(qt.lock, "other_app", lambda path: calls.append("peer"))
    monkeypatch.setattr(startup_preferences, "for_launch", restore)
    monkeypatch.setattr(
        logging_setup if command == "installed" else cli,
        "configure_logging",
        lambda level, path: calls.append((level, path)),
    )
    monkeypatch.setattr(qt.welcome_qt, "FirstLaunchSession", lambda *a, **kw: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(qt.welcome_qt, "run_first_launch", welcome)
    args = ["--no-env-file", "--data-dir", str(settings.data_dir)]
    if command == "cli":
        args.append("ui")
    assert (qt.main if command == "installed" else cli.main)([*args, "--no-eddn"]) == 1
    effective = calls[-1]
    assert calls[:-1] == ["previous", "peer", "preferences", ("WARNING", settings.log_dir)]
    assert effective.offline_mode and not effective.update_check and not effective.eddn_enabled
    assert "eddn_enabled" in effective.locked_startup_options


@pytest.mark.parametrize("command", ["installed", "cli"])
def test_secondary_window_launch_raises_existing_window_before_any_database_read(settings, conn, monkeypatch, command):
    from emerit import cli
    from emerit.app import qt
    from emerit.storage import db

    calls = []
    monkeypatch.setattr(qt.restart, "wait_for_previous", lambda: calls.append("previous") is None)
    monkeypatch.setattr(qt.lock, "other_app", lambda path: {"pid": 42} if path == settings.data_dir else None)
    monkeypatch.setattr(qt, "_raise_existing_window", lambda: calls.append("raise") is None)
    monkeypatch.setattr(db, "connect_readonly", lambda *a, **kw: pytest.fail("Touched the existing instance database"))
    args = ["--no-env-file", "--data-dir", str(settings.data_dir)]
    if command == "cli":
        args.append("ui")
    assert (qt.main if command == "installed" else cli.main)(args) == 0
    assert calls == ["previous", "raise"]


@pytest.mark.parametrize("frozen", [False, True])
def test_restart_preserves_the_current_command_and_waits_for_its_parent(monkeypatch, frozen):
    from emerit.app import restart

    calls = []
    monkeypatch.setattr(restart.sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(restart.sys, "executable", "em_host")
    monkeypatch.setattr(restart.sys, "argv", ["Emerit.exe", "--no-eddn"])
    monkeypatch.setattr(restart.sys, "orig_argv", ["python", "-m", "emerit", "ui", "--no-eddn"])
    monkeypatch.setattr(restart.os, "getpid", lambda: 123)
    monkeypatch.setattr(restart.subprocess, "Popen", lambda command, env: calls.append((command, env)))
    restart.launch()
    command, environment = calls[0]
    assert command == (["em_host", "--no-eddn"] if frozen else ["python", "-m", "emerit", "ui", "--no-eddn"])
    assert environment[restart.PARENT_VARIABLE] == "123"
    assert environment["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def test_restart_waits_for_previous_process_and_refuses_timeout(monkeypatch):
    from emerit.app import restart

    monkeypatch.setattr(restart.os, "getpid", lambda: 123)
    monkeypatch.setenv(restart.PARENT_VARIABLE, "456")
    states = iter([True, False])
    monkeypatch.setattr(restart.lock, "process_alive", lambda pid: pid == 456 and next(states))
    monkeypatch.setattr(restart, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda seconds: None))
    assert restart.wait_for_previous()
    assert restart.PARENT_VARIABLE not in restart.os.environ

    monkeypatch.setenv(restart.PARENT_VARIABLE, "456")
    monkeypatch.setattr(restart.lock, "process_alive", lambda pid: True)
    times = iter([0.0, restart.WAIT_SECONDS])
    monkeypatch.setattr(restart.time, "monotonic", lambda: next(times))
    assert not restart.wait_for_previous()
    assert restart.PARENT_VARIABLE not in restart.os.environ


def test_restart_closes_the_engine_before_relaunch(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import QTimer

    from emerit.app import qt

    real_engine, real_window = qt.AppEngine, qt.MainWindow
    events = []

    class ObservedEngine(real_engine):
        def stop(self):
            super().stop()
            assert not (settings.data_dir / "collector.lock").exists()
            events.append("stopped")

    class ObservedWindow(real_window):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            QTimer.singleShot(0, self.restart_button.click)

    monkeypatch.setattr(qt, "AppEngine", ObservedEngine)
    monkeypatch.setattr(qt, "MainWindow", ObservedWindow)
    monkeypatch.setattr(qt.restart, "launch", lambda: events.append("launched"))
    assert qt.run_ui(settings, enable_eddn=False, smoke=0) == 0
    assert events == ["stopped", "launched"]


def test_failed_restart_reports_an_error_after_shutdown(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import QTimer

    from emerit.app import qt

    real_window = qt.MainWindow
    errors = []

    class ObservedWindow(real_window):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            QTimer.singleShot(0, self.restart_button.click)

    def fail():
        raise OSError("synthetic")

    monkeypatch.setattr(qt, "MainWindow", ObservedWindow)
    monkeypatch.setattr(qt.restart, "launch", fail)
    monkeypatch.setattr(qt.QMessageBox, "critical", lambda _parent, _title, message: errors.append(message))
    assert qt.run_ui(settings, enable_eddn=False, smoke=0) == 1
    assert errors and "manuellement" in errors[0]


def test_ui_smoke_runs_engine_and_quits(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit.app import qt

    moment = datetime(2026, 9, 14, 20, tzinfo=UTC)
    real_engine, real_window = qt.AppEngine, qt.MainWindow
    real_freshness = qt.present.ranking_freshness
    engines, windows, ages = [], [], []

    class ObservedEngine(real_engine):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            assert kwargs["clock"]() == moment  # Before the actual constructor.
            super().__init__(*args, **kwargs)
            assert self.clock() == self.live.clock() == self.scheduler.clock() == moment
            assert self.live.snapshot()["at"] == "2026-09-14T20:00:00Z"
            engines.append(self)

    class ObservedWindow(real_window):
        def __init__(self, engine: Any, *args: Any, **kwargs: Any) -> None:
            assert engine.started_at == moment
            assert engine.tailer is not None and engine.tailer.clock() == moment
            super().__init__(engine, *args, **kwargs)
            windows.append(self)

    def freshness(run: Any, now: datetime, **kwargs: Any) -> Any:
        ages.append(now)
        assert now == moment
        return real_freshness(run, now, **kwargs)

    monkeypatch.setattr(qt, "AppEngine", ObservedEngine)
    monkeypatch.setattr(qt, "MainWindow", ObservedWindow)
    monkeypatch.setattr(qt.present, "ranking_freshness", freshness)

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", journey())
    assert qt.run_ui(settings, enable_eddn=False, smoke=2.5) == 0
    assert len(engines) == len(windows) == 1 and ages
    assert not windows[0]._back_filter_installed
    assert (settings.data_dir / "emerit.sqlite3").is_file()
    assert not (settings.data_dir / "collector.lock").exists()
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"  # posé par le test, jamais par l'application
    # une fenêtre déjà ouverte (battement d'un autre processus vivant) : le second lancement s'efface
    from emerit.app import lock, qt

    lock.write_heartbeat(settings.data_dir, "app", pid=999999)
    monkeypatch.setattr(lock, "process_alive", lambda pid: True)
    raised: list[bool] = []
    monkeypatch.setattr(qt, "_raise_existing_window", lambda: raised.append(True) or True)
    assert qt.run_ui(settings, enable_eddn=False, smoke=2.5) == 0 and raised == [True]
    assert len(engines) == len(windows) == 1
    assert lock.read_heartbeat(settings.data_dir)["pid"] == 999999  # le battement de l'autre reste intact


def test_normal_startup_keeps_the_default_engine_clock(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Normal startup must not inherit the smoke clock or construct a window early."""
    from emerit.app import qt

    class ConstructorReached(Exception):
        pass

    seen = []

    def make_engine(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["clock"])
        raise ConstructorReached

    monkeypatch.setattr(qt, "AppEngine", make_engine)
    monkeypatch.setattr(
        qt.welcome_qt, "run_first_launch", lambda _settings, **kw: SimpleNamespace(kind="not_presented")
    )
    with pytest.raises(ConstructorReached):
        qt.run_ui(settings, enable_eddn=False, enable_journal=False, chosen_journal_dir=False)
    assert seen == [None]


def test_destination_detail_uses_the_injected_engine_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """An old synthetic clock must reach the reader instead of the wall clock."""
    from emerit.app import qt

    moment = datetime(2001, 2, 3, 4, tzinfo=UTC)
    observed, painted = [], []
    candidate = {"system_name": "Synthetic", "system_address": 1001}

    def detail(row: Any, rules: Any, now: datetime, **kwargs: Any) -> Any:
        assert row is candidate
        observed.append(now)
        return {"received": True}

    owner = SimpleNamespace(
        engine=SimpleNamespace(clock=lambda: moment),
        _selected_candidate=lambda: candidate,
        detail_panel=SimpleNamespace(folded=False, show_detail=lambda *args: painted.append(args)),
        rules=object(),
        _mining=lambda: None,
    )
    monkeypatch.setattr(qt.destinations_view, "candidate_detail", detail)
    monkeypatch.setattr(qt.destinations_view, "detail_html", lambda _detail, _colors: "Synthetic detail")
    qt.MainWindow._show_candidate_detail(owner)
    assert observed == [moment] and painted == [("Synthetic", "Synthetic detail")]


def test_backfill_tailer_uses_the_current_engine_clock(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rescanning observes synthetic journals on the same clock as live collection."""
    from emerit.app import engine as engine_module

    moment = datetime(2001, 2, 3, 4, tzinfo=UTC)
    engine = engine_module.AppEngine(settings, enable_eddn=False, clock=lambda: moment)
    received = []
    admissions = []

    def tailer(*args: Any, **kwargs: Any) -> Any:
        received.append(kwargs["clock"]())
        return SimpleNamespace(
            rescan=lambda: (0, 0),
            wait_rescan=lambda timeout: admissions.append(("rescan", timeout)) or True,
        )

    receipt = SimpleNamespace(wait=lambda timeout: admissions.append(("receipt", timeout)) or True)
    engine.writer = SimpleNamespace(
        barrier=lambda timeout: admissions.append(("barrier", timeout)) or True,
        submit_receipt=lambda *args: admissions.append(("signature", args[1:])) or receipt,
    )
    monkeypatch.setattr(engine_module, "JournalTailer", tailer)
    monkeypatch.setattr(
        engine, "scheduler", SimpleNamespace(request=lambda *args, **kwargs: admissions.append(("derive", args)))
    )
    assert engine._job_rescan() == "0 ligne relue, 0 événement retenu"
    assert received == [moment]
    assert admissions == [
        ("rescan", 600.0),
        ("signature", (engine_module.RETENTION_META_KEY, engine_module.RETENTION_SIGNATURE)),
        ("barrier", 60.0),
        ("receipt", 0),
        ("derive", ("derive",)),
    ]


def test_activity_tab_has_no_manual_network_refresh(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """D168 : seules les tâches locales ont un bouton ; rien dans la fenêtre ne sollicite un service à la demande."""
    from PySide6.QtWidgets import QApplication, QPushButton

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    now = datetime(2026, 9, 14, 20, tzinfo=UTC)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: now)
    window = MainWindow(engine, settings)
    try:
        panel = window.collection_health_panel
        assert tuple(panel.actions) == ("journals", "players", "database", "jobs")
        card_buttons = set(panel.actions.values())
        assert set(panel.findChildren(QPushButton)) == card_buttons
        folder = window.collection_log_panel.folder
        assert folder.text() == "Ouvrir le dossier"
        preview = window.collection_log_panel.copy_report
        assert preview.text() == "Copier pour un rapport de bug…"
        local_buttons = set(window.activity_page.findChildren(QPushButton)) - card_buttons
        assert {folder, preview} <= local_buttons and len(local_buttons) == 4
        commands = local_buttons - {folder, preview}
        assert len(commands) == 2
        labels = {button.text() for button in commands}
        assert labels == {"Recalculer les destinations", "Relire les journaux"}
        for key in ("players", "database", "jobs"):
            assert panel.actions[key].isHidden() and panel.actions[key].text() == ""
        journals = panel.actions["journals"]
        assert (journals.isHidden() and journals.text() == "") or (
            not journals.isHidden() and journals.text() == "Réglages des journaux"
        )
    finally:
        window.timer.stop()
        window.close()


def test_the_screens_are_named_for_what_they_show_in_order(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lot A, puis lot B, tranche 2 : sept écrans, dans l'ordre Ici, Destinations, Stratégie, Bilan (ses sessions de
    minage comprises), Règles, Collecte, Réglages, chacun avec l'infobulle qui dit ce qu'il montre ; les attributs du
    code gardent leur nom."""
    from PySide6.QtWidgets import QApplication

    from emerit.app import present
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    window = MainWindow(engine, settings)
    try:
        tabs = window.tabs
        # la fiche consultée, dernière page de la pile, n'est pas un écran de la barre (lot B, tranche 4)
        names = [tabs.tabText(index) for index in range(len(window.screen_keys))]
        assert tabs.indexOf(window.consulted) == len(window.screen_keys)
        assert names == [
            "Ici",
            "Destinations",
            "Stratégie",
            "Bilan",
            "Règles",
            "Collecte",
            "Réglages",
        ]
        pages = [
            window.guide_page,
            window.candidates_page,
            window.strategy_page,
            window.squad_page,
            window.rules_page,
            window.activity_page,
            window.settings_page,
        ]
        assert [tabs.indexOf(page) for page in pages] == list(range(7))
        assert not hasattr(window, "trials_page")  # l'onglet « Sessions de minage » du Bilan
        tips = [tabs.tabToolTip(index) for index in range(len(window.screen_keys))]
        assert tips == [present.screen(key)[1] for key, _name, _tip in present.SCREENS]
        assert tips[3] == "Ce que tu as fait sur une période, tes sessions de minage, et le rapport à partager"
        assert all(tips)
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()


def _store_candidates(settings: Settings) -> list[Any]:
    """Trois candidats en base, dans l'ordre de rang Beta, Alpha, Gamma (mêmes profils que `_sort_rows`)."""
    from emerit import market_selection
    from emerit.candidates import Candidate, store
    from emerit.storage import db, schema

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.data_dir / "emerit.sqlite3")
    schema.initialize(conn)
    beta = Candidate(
        system_address=1,
        system_name="Beta",
        status="à vérifier",
        score=100.0,
        controlling_power="Zemina Torval",
        powerplay_state="Fortified",
        res_level="res_high",
        best_commodity="platinum",
        best_sell_price=100,
        best_demand=500,
        best_station="Beta Port",
        best_station_pad="M",
        best_price_observed_at="2026-09-15T10:00:00Z",
        distance_ly=10.0,
        carrier_status="sans objet",
        ring_classes=["metallic"],
        site_summary="Beta 1 A Ring",
        best_share=0.1,
        merits_per_hour_est=900.0,
        score_confidence="C",
        best_method="laser",
        pp_activity="undermining",
        frontline_distance_ly=12.0,
        population=4_000_000,
    )
    alpha = Candidate(
        system_address=2,
        system_name="Alpha",
        status="recommandable",
        score=300.0,
        controlling_power="Edmund Mahon",
        powerplay_state="Stronghold",
        res_level="res_hazardous",
        res_source="drop",
        best_commodity="lowtemperaturediamond",
        best_sell_price=300,
        best_demand=2000,
        best_station="Alpha Hub",
        best_station_pad="L",
        best_price_observed_at="2026-09-14T10:00:00Z",
        distance_ly=5.0,
        carrier_status="absent",
        ring_classes=["icy"],
        site_summary="Alpha 2 A Ring",
        best_prior=0.3,
        merits_per_hour_est=4000.0,
        score_confidence="B",
        best_method="core",
        pp_activity="undermining",
        ssp="high",
        bfp="standard",
        frontline_distance_ly=40.0,
        population=100_000,
    )
    gamma = Candidate(
        system_address=3,
        system_name="Gamma",
        status="à vérifier",
        controlling_power="Edmund Mahon",
        powerplay_state="Exploited",
        carrier_status="présent",
        site_kind="body",
        site_label="2 a (roch)",
        best_method="planetary",
        pp_activity="undermining",
    )
    stamp = market_selection.load(conn).stamp
    store(conn, settings, [beta, alpha, gamma], {"trigger": "test"}, expected_selection_stamp=stamp)
    conn.close()
    return [beta, alpha, gamma]


def test_candidates_table_sorts_by_headers_and_filters(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from emerit.app import present, theme
    from emerit.app.engine import AppEngine
    from emerit.app.qt import NOT_MINE, MainWindow
    from emerit.storage import db, repo

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    rows = _store_candidates(settings)
    from emerit import fleet, ship_role_reader
    from emerit.rules import load_rules
    from tests.test_candidates import NOW
    from tests.test_fleet import add

    connection = db.connect(settings.db_path)
    try:
        add(
            connection,
            [
                ("LoadGame", {"FID": "F_PART04_SYNTHETIC"}),
                ("GameModeChange", {"GameMode": "MainGame"}),
                ("StoredShips", {"ShipsHere": [], "ShipsRemote": []}),
            ],
            fid="F_PART04_SYNTHETIC",
            file="Journal.part04.synthetic.01.log",
            start=-60,
        )
        native = fleet.load(connection, load_rules(), NOW)
        assert native["status"] == "received"
        assert not native["ships"] and native["ship_count"] == 0
        assert ship_role_reader.read_document(connection).status == "absent"
    finally:
        connection.close()
    app = QApplication.instance() or QApplication([])
    from tests.test_candidates import NOW
    from tests.test_destinations import _publish_synthetic_ranking

    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    _publish_synthetic_ranking(engine, monkeypatch, rows)
    window = MainWindow(engine, settings)
    try:
        window.set_columns(present.COLUMN_KEYS)  # une base neuve part de 12 colonnes (lot B, tranche 8) : toutes ici
        window.refresh_candidates()
        names = lambda: [r["system_name"] for r in window.visible_rows]  # noqa: E731
        assert names() == ["Alpha", "Beta", "Gamma"] and window.sort_spec == present.DEFAULT_SORT
        assert window._current_filter() == present.UI_DEFAULT_FILTER  # 500 AL par défaut
        assert window.candidates_table.horizontalHeaderItem(present.COLUMN_INDEX["score"]).text() == "Mérites/h"
        assert window.candidates_table.item(0, present.COLUMN_INDEX["score"]).text() == "4\u202f000 B"
        assert window.candidates_table.item(0, present.COLUMN_INDEX["carrier"]).text() == "absent"
        assert window.candidates_table.item(1, present.COLUMN_INDEX["carrier"]).text() == "-"
        assert window.candidates_table.item(0, present.COLUMN_INDEX["penalties"]).text() == "H/S"
        # la colonne Statut montre le mot du statut, coloré d'après sa clé ; la liste « Statut » filtre sur la clé
        status = present.COLUMN_INDEX["status"]
        cells = [window.candidates_table.item(r, status) for r in range(3)]
        assert [c.text() for c in cells] == ["vérifié", "à confirmer sur place", "à confirmer sur place"]
        assert cells[0].foreground().color().name() == theme.status("recommandable")
        assert cells[1].foreground().color().name() == theme.status("à vérifier") != theme.color("muted")
        choices = [window.status_filter.itemText(i) for i in range(window.status_filter.count())]
        assert choices == ["non écartés", "vérifié", "à confirmer sur place", "écarté", "tous"]
        window.status_filter.setCurrentIndex(window.status_filter.findData("à vérifier"))
        assert names() == ["Beta", "Gamma"] and window._current_filter().status == "à vérifier"
        window.status_filter.setCurrentIndex(window.status_filter.findData(present.ALL_STATUSES))
        assert window._current_filter().status is None and not window._current_filter().hide_excluded
        window.reset_filters()
        assert window.status_filter.currentData() == present.NOT_EXCLUDED
        assert names() == ["Alpha", "Beta", "Gamma"]
        price = present.COLUMN_INDEX["price"]
        window.on_header_clicked(price, Qt.KeyboardModifier.NoModifier)
        assert window.sort_spec == (("price", True),) and names() == ["Alpha", "Beta", "Gamma"]
        window.on_header_clicked(price, Qt.KeyboardModifier.NoModifier)
        assert window.sort_spec == (("price", False),) and names() == ["Beta", "Alpha", "Gamma"]
        window.on_header_clicked(present.COLUMN_INDEX["status"], Qt.KeyboardModifier.ShiftModifier)
        assert window.sort_spec == (("price", False), ("status", False))
        assert window.candidates_table.horizontalHeaderItem(price).text() == "Prix ▲¹"
        # le tri en puces (zone C), une par niveau, sa couleur de niveau ; son mode d'emploi en infobulle de « Tri : »
        assert window.sort_label.text() == "Tri :" and "Maj+clic" in window.sort_label.toolTip()
        assert [chip.text() for chip in window.sort_chips] == ["Prix ▲  ✕", "Statut ▲  ✕"]
        cell = window.candidates_table.item(0, price)
        assert cell is not None and cell.background().color().alpha() == 60  # colonne du tri principal teintée
        window.on_header_clicked(price, Qt.KeyboardModifier.ControlModifier)
        assert window.sort_spec == (("status", False),)
        window.on_header_clicked(present.COPY_COLUMN, Qt.KeyboardModifier.NoModifier)  # colonne non triable
        assert window.sort_spec == (("status", False),)
        window.reset_sort()
        assert window.sort_spec == present.DEFAULT_SORT
        # filtres appliqués par la base : puissance (menu rempli depuis la table), prix minimal, remise à zéro
        window.power_filter.setCurrentIndex(window.power_filter.findData("Edmund Mahon"))
        assert names() == ["Alpha", "Gamma"]
        window.price_min.setValue(200)
        assert names() == ["Alpha"] and window.rows_label.text() == "1–1 sur 1 · 3 au total"
        assert [chip.text() for chip in window.filter_chips] == ["Prix min : 200 cr  ✕"]
        window.reset_filters()
        assert names() == ["Alpha", "Beta", "Gamma"] and window._current_filter() == present.UI_DEFAULT_FILTER
        # « toutes sauf la mienne » suit la puissance choisie
        window.power_filter.setCurrentIndex(window.power_filter.findData(NOT_MINE))
        assert names() == ["Alpha", "Beta", "Gamma"]
        # la puissance se change dans l'encart de « Ce que j'évalue » (« Modifier ▾ », puis « Appliquer »)
        editor = window.profile_editor
        previous_run = dict(window._last_run)
        previous_snapshot = window._ranking_snapshot_at
        window.open_profile_editor()
        editor.power_box.setCurrentText("Edmund Mahon")
        editor.apply()
        assert not editor.isVisible()
        assert engine.flush_writes()
        assert engine.power == "Edmund Mahon" and names() == ["Beta"]
        # The stored head remains display-only under the current NOT_MINE filter.
        assert window._ranking_display_state == "historical"
        assert window._last_run["run_id"] == previous_run["run_id"]
        assert window._ranking_snapshot_at == previous_snapshot
        assert window._historical_context["power"] == (previous_run.get("power") or None)
        assert window._historical_context["reference_system"] == (previous_run.get("reference_system") or None)
        context_text = present.historical_ranking_context(window._historical_context)
        assert context_text in window.local_global_status.text()
        assert window.freshness.text() == "Résultat précédent · réglages non vérifiés"
        assert not engine.ranking_still_current(engine.ranking_epoch())
        current_page = engine.candidates_page(
            window._current_filter(), window.sort_spec, window.row_limit, prose=engine.ranking_prose()
        )
        assert current_page["ranking_state"] == "unavailable" and current_page["rows"] == []
        assert engine.ui_state("power") == "Edmund Mahon"
        assert window.profile_summary.text().startswith(
            "Pour Edmund Mahon · configurations de vaisseaux en préparation · "
        )
        assert window.profile_summary.text().endswith(" · minage, primes")
        _publish_synthetic_ranking(engine, monkeypatch, rows)
        window.refresh_candidates()
        assert engine.power == "Edmund Mahon" and names() == ["Beta"]
        window._show_profile()
        assert present.role_profile(engine.role_snapshot()).status == "current"
        assert window.profile_summary.text().startswith("Pour Edmund Mahon · configurations par activité : ")
        assert window.profile_summary.text().endswith(" · minage, primes")
        assert all(context.role.field("pad").value == "M" for context in engine.role_snapshot().contexts)
        previous_run = dict(window._last_run)
        previous_snapshot = window._ranking_snapshot_at
        window.open_profile_editor()
        editor.power_box.setCurrentText("Arissa Lavigny-Duval")
        editor.apply()
        assert engine.flush_writes()
        assert names() == ["Alpha", "Beta", "Gamma"]
        # A new current ranking is still required for the changed power.
        assert window._ranking_display_state == "historical"
        assert window._last_run["run_id"] == previous_run["run_id"]
        assert window._ranking_snapshot_at == previous_snapshot
        assert window._historical_context["power"] == (previous_run.get("power") or None)
        assert window._historical_context["reference_system"] == (previous_run.get("reference_system") or None)
        context_text = present.historical_ranking_context(window._historical_context)
        assert context_text in window.local_global_status.text()
        assert window.freshness.text() == "Résultat précédent · réglages non vérifiés"
        assert not engine.ranking_still_current(engine.ranking_epoch())
        current_page = engine.candidates_page(
            window._current_filter(), window.sort_spec, window.row_limit, prose=engine.ranking_prose()
        )
        assert current_page["ranking_state"] == "unavailable" and current_page["rows"] == []
        _publish_synthetic_ranking(engine, monkeypatch, rows)
        window.refresh_candidates()
        assert engine.power == "Arissa Lavigny-Duval" and names() == ["Alpha", "Beta", "Gamma"]
        window.reset_filters()
        # pénalités saisies dans le guide
        window.here.guide_address, window.here.guide_system_name = 3, "Gamma"
        window.here.ssp_box.setCurrentIndex(window.here.ssp_box.findData("moderate"))
        window.here.bfp_box.setCurrentIndex(window.here.bfp_box.findData("standard"))
        window.here.save_penalties()
        conn = db.connect_readonly(settings.data_dir / "emerit.sqlite3")
        row = repo.system_penalties(conn, 3)
        conn.close()
        assert row is not None and row["ssp"] == "moderate" and row["bfp"] == "standard"
        # largeurs de colonnes : ajustées au contenu ; une colonne réglée à la main garde ta largeur, par sa clé
        header = window.candidates_table.horizontalHeader()
        window.candidates_table.setColumnWidth(present.COLUMN_INDEX["notes"], 333)
        window._persist_widths()
        assert json.loads(engine.ui_state("candidates_column_widths") or "{}") == {"notes": 333}
        assert not header.stretchLastSection()
        assert present.parse_sort(engine.ui_state("candidates_sort")) == present.DEFAULT_SORT
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.stop_views()
        window.quitting = True
        window.close()
        engine.stop()
        window.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_guide_sheet_keeps_scroll_position(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _store_candidates(settings)
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    window = MainWindow(engine, settings)
    try:
        from PySide6.QtWidgets import QPushButton

        # plus de bouton « Quitter » dans l'écran Collecte : quitter passe par l'icône de notification
        assert not [b for b in window.findChildren(QPushButton) if b.text() == "Quitter Emerit"]
        # listes déroulantes remplies après l'ouverture : la largeur suit les libellés, rien n'est tronqué
        from PySide6.QtWidgets import QComboBox

        rings = window.here.res_ring_box
        assert rings.sizeAdjustPolicy() == QComboBox.SizeAdjustPolicy.AdjustToContents
        empty = rings.sizeHint().width()
        rings.addItem("Col 999 Sector QQ-Q a0-01 B 2 A Ring (métallique)")
        label = rings.fontMetrics().horizontalAdvance(rings.itemText(0))
        assert rings.sizeHint().width() > empty and rings.sizeHint().width() >= label
        assert window.power_filter.sizeAdjustPolicy() == QComboBox.SizeAdjustPolicy.AdjustToContents
        rings.clear()
        sessions = window.squad_page.sessions  # l'onglet Sessions de minage du Bilan : des tableaux
        sessions.refresh(force=True)
        assert sessions.data is not None and set(sessions.tables) == {"sessions", "sales", "loops", "ledger"}
        window.resize(1000, 400)
        window.show()
        app.processEvents()
        long_html = "<p>" + "</p><p>".join(f"ligne {i}" for i in range(300)) + "</p>"
        window.here.show_facet("mining")
        window.here._show_facet("mining", long_html)
        app.processEvents()
        bar = window.here.facet_texts["mining"].verticalScrollBar()
        assert bar.maximum() > 0
        bar.setValue(bar.maximum() // 2)
        position = bar.value()
        window.here._show_facet("mining", long_html)  # contenu identique : rien n'est réécrit
        assert bar.value() == position
        # contenu proche : position rétablie
        window.here._show_facet("mining", long_html.replace("ligne 5<", "ligne cinq<"))
        app.processEvents()
        assert abs(bar.value() - position) <= 2
    finally:
        window.close()


def test_guide_refresh_keeps_the_penalties_you_are_typing(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le guide se recalcule toutes les cinq secondes : il ne doit pas remettre les pénalités choisies sur « ? »."""
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.storage import db, repo

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _store_candidates(settings)
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    window = MainWindow(engine, settings)
    try:
        window.here.follow_current = False
        # le guide suit un système : son adresse tient d'un rafraîchissement à l'autre
        window.here.followed = (3, "Gamma")
        window.here.refresh_guide()
        assert window.here.guide_address == 3
        # saisie en cours, pas encore enregistrée
        window.here.ssp_box.setCurrentIndex(window.here.ssp_box.findData("standard"))
        window.here.bfp_box.setCurrentIndex(window.here.bfp_box.findData("very_high"))
        window.here.refresh_guide()  # le rafraîchissement périodique ne doit rien effacer
        assert window.here.ssp_box.currentData() == "standard" and window.here.bfp_box.currentData() == "very_high"
        window.here.save_penalties()
        assert window.statusBar().currentMessage() == "pénalités mémorisées, recalcul demandé"
        conn = db.connect_readonly(settings.data_dir / "emerit.sqlite3")
        row = repo.system_penalties(conn, 3)
        focus = repo.system_focus(conn, 3, engine.rules.focus.day(datetime.now(UTC)))  # le jour du jeu
        conn.close()
        assert row is not None and row["ssp"] == "standard" and row["bfp"] == "very_high"
        # « Enregistrer » ne porte que les pénalités : la cible du jour a sa case, dans l'encadré des jours, qui
        # s'applique au clic (tests/test_focus.py)
        assert focus is None
        # enregistrées : le guide les relit et les affiche toujours
        window.here.refresh_guide()
        assert window.here.ssp_box.currentData() == "standard" and window.here.bfp_box.currentData() == "very_high"
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.stop_views()
        window.quitting = True
        window.close()
        engine.stop()
        window.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_the_res_form_keeps_the_ring_and_the_hotspot_together(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prendre le hotspot d'un autre anneau doit déplacer l'anneau, pas noter un recoupement qui n'existe pas."""
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _store_candidates(settings)
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    window = MainWindow(engine, settings)
    try:
        window.here._guide_candidate = {
            "system_name": "Twin",
            "system_address": 7,
            "evidence": {
                "rings": [
                    {"kind": "ring", "ring": "Twin 2 A Ring", "key": "2 a", "class": "metallic"},
                    {"kind": "ring", "ring": "Twin 4 A Ring", "key": "4 a", "class": "metallic"},
                ],
                "hotspots_by_ring": {
                    "2 a": {"ring": "Twin 2 A Ring", "signals": {"platinum": 1}},
                    "4 a": {"ring": "Twin 4 A Ring", "signals": {"painite": 1}},
                },
            },
        }
        window.here._refresh_res_rings()
        window.here._refresh_res_materials()
        assert window.here.res_ring_box.count() == 2 and window.here.res_ring_box.currentData() == "Twin 2 A Ring"
        assert window.here.res_material_box.itemText(1).endswith("(relevé ici)")
        assert window.here.res_material_box.isEnabled()
        # le hotspot de l'autre anneau déplace l'anneau, et la liste des anneaux se resserre sur lui
        window.here.res_material_box.setCurrentIndex(window.here.res_material_box.findData("painite"))
        assert window.here.res_ring_box.currentData() == "Twin 4 A Ring"
        assert window.here.res_material_box.currentData() == "painite"
        assert window.here.res_ring_box.count() == 1
        assert window.here.res_material_box.itemText(window.here.res_material_box.currentIndex()).endswith(
            "(relevé ici)"
        )
        # revenir à « hotspot non précisé » rend les deux anneaux
        window.here.res_material_box.setCurrentIndex(0)
        assert window.here.res_ring_box.count() == 2 and window.here.res_ring_box.currentData() == "Twin 4 A Ring"
        # « aucun RES » : aucun recoupement à noter
        window.here.res_material_box.setCurrentIndex(window.here.res_material_box.findData("painite"))
        window.here.res_level_box.setCurrentIndex(window.here.res_level_box.findData("none"))
        assert window.here.res_material_box.currentIndex() == 0 and not window.here.res_material_box.isEnabled()
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_views_are_computed_off_the_interface_thread(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """La fiche du guide, les essais et l'activité se calculent hors de l'interface : la fenêtre reste vive pendant
    ce temps, et une fiche calculée pour un système que le guide ne suit plus n'est pas affichée."""
    import threading
    import time

    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _store_candidates(settings)
    app = QApplication.instance() or QApplication([])
    now = datetime(2026, 9, 14, 20, tzinfo=UTC)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: now)
    threads: list[int] = []
    interface_thread = threading.get_ident()
    original = engine.guide

    def guide(*args: object, **kwargs: object) -> object:
        threads.append(threading.get_ident())
        return original(*args, **kwargs)

    engine.guide = guide  # type: ignore[method-assign]
    window = MainWindow(engine, settings, background_views=True)

    def wait(predicate: object) -> bool:
        deadline = time.monotonic() + 15
        while not predicate() and time.monotonic() < deadline:  # type: ignore[operator]
            app.processEvents()
            time.sleep(0.01)
        return bool(predicate())  # type: ignore[operator]

    try:
        window.here.follow_current = False
        window.here.followed = (3, "Gamma")
        window.here.refresh_guide()
        assert wait(lambda: window.here.guide_address == 3)
        assert window.here.guide_system_name == "Gamma" and threads and interface_thread not in threads
        # une fiche calculée pour Gamma arrive alors que le guide suit déjà Beta : elle n'est pas affichée
        stale = window.here._compute_guide((False, (3, "Gamma"), *window.here._guide_key()[2:]))
        window.here.followed = (1, "Beta")
        window.here.guide_address = None
        window.here._apply_guide(stale)
        assert window.here.guide_address is None
        window.squad_page.sessions.refresh(force=True)
        window.show()
        window.tabs.setCurrentWidget(window.activity_page)
        window.refresh_activity()
        assert wait(
            lambda: (
                window.squad_page.sessions.data is not None
                and window._collection_database is not None
                and [card["key"] for card in window._collection_display["cards"]]
                == ["journals", "players", "database", "jobs"]
                and "Événements de journal : 0" in window.collection_health_panel.details["database"].text()
            )
        )
    finally:
        window.timer.stop()
        window.stop_views()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_enrichment_reads_the_last_table(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Automatic enrichment uses an admitted ranking, never an unsealed historical table."""
    from emerit import candidates as candidate_engine
    from emerit.app.engine import AppEngine
    from tests.test_candidates import NOW
    from tests.test_destinations import _publish_synthetic_ranking

    rows = _store_candidates(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)

    def forbidden(*_args: object, **_kwargs: object) -> list[object]:
        raise AssertionError("pas de recalcul complet quand la table porte le drapeau")

    try:
        monkeypatch.setattr(candidate_engine, "generate", forbidden)
        with engine._job_lock:
            assert engine._enrichment_targets(engine._connection()) == []
        _publish_synthetic_ranking(engine, monkeypatch, rows)
        with engine._job_lock:
            # Gamma n'a ni anneaux ni acheteur connus : c'est lui qu'un dump Spansh compléterait.
            assert engine._enrichment_targets(engine._connection()) == [(3, "Gamma")]
        # A later legacy run has no admission: never silently recompute or enrich from it.
        _store_candidates(settings)
        with engine._job_lock:
            assert engine._enrichment_targets(engine._connection()) == []
    finally:
        engine.stop()


def test_destination_columns_fit_the_table_and_keep_hand_set_widths(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Décision 12 : les colonnes des Destinations suivent leur contenu et tiennent dans la table quand c'est possible ;
    une colonne réglée à la main garde ta largeur (mémorisée par sa clé) jusqu'à ce que tu la rendes à l'automatique,
    la vieille liste de largeurs figées ne compte plus, et une méta illisible est ignorée."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from emerit.app import present
    from emerit.app.engine import AppEngine
    from emerit.app.qt import COLUMN_WIDTHS_KEY, MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _store_candidates(settings)
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine.set_ui_state("candidates_widths", json.dumps([100] * len(present.CANDIDATE_COLUMNS)))
    engine.set_ui_state(COLUMN_WIDTHS_KEY, json.dumps({"station": 140, "inconnue": 90, "site": "large"}))
    window = MainWindow(engine, settings)
    try:
        assert window._user_widths == {"station": 140}  # clés inconnues et valeurs illisibles écartées
        window.resize(4200, 900)  # hors écran, les polices de secours sont larges : assez de place pour tout
        window.tabs.setCurrentWidget(window.candidates_page)
        window.show()
        window.refresh_candidates()
        app.processEvents()
        window._fit_candidate_columns(window._fit_cells)
        table = window.candidates_table
        header = table.horizontalHeader()
        shown = [c for c in range(header.count()) if not header.isSectionHidden(c)]
        total = sum(header.sectionSize(c) for c in shown)
        assert total == table.viewport().width()  # tout tient, les notes prennent le reste
        assert table.columnWidth(present.COLUMN_INDEX["station"]) == 140
        assert table.columnWidth(present.COLUMN_INDEX["pad"]) != 100  # plus de largeur figée par défaut
        # d'autres filtres, d'autres lignes : les colonnes se refont (un départ qui bouge, lui, ne les refait pas)
        fitted_for = window._fit_key
        window.commodity_filter.setText("platine")
        app.processEvents()
        assert window._fit_key != fitted_for and "platine" in window._fit_table[1]
        window.commodity_filter.setText("")
        app.processEvents()
        # une colonne resserrée à la main : retenue, puis gardée au prochain ajustement
        table.setColumnWidth(present.COLUMN_INDEX["system"], 77)
        window._persist_widths()
        assert json.loads(engine.ui_state(COLUMN_WIDTHS_KEY) or "{}") == {"station": 140, "system": 77}
        window._schedule_column_fit()
        window._fit_candidate_columns()
        assert table.columnWidth(present.COLUMN_INDEX["system"]) == 77
        # double-clic sur son bord d'en-tête : elle revient à l'ajustement automatique
        window._on_handle_double_clicked(present.COLUMN_INDEX["system"])
        assert "system" not in window._user_widths
        # clic droit sur l'en-tête : toutes reviennent à l'automatique (et plus le menu de la table)
        assert header.contextMenuPolicy() == Qt.ContextMenuPolicy.ActionsContextMenu
        (automatic,) = [a for a in header.actions() if a.text() == "Largeurs de colonnes automatiques"]
        automatic.trigger()
        assert window._user_widths == {} and json.loads(engine.ui_state(COLUMN_WIDTHS_KEY) or "") == {}
        # filtres en années-lumière entières : une distance mémorisée avec des décimales est arrondie au-dessus, jamais
        # à 0 (la valeur « toutes »)
        window._restore_filter(present.CandidateFilter(max_distance=12.5, max_front=0.4), combos=False)
        assert window.distance_filter.value() == 13 and window.front_filter.value() == 1
        # méta illisible : aucune largeur à la main
        engine.set_ui_state(COLUMN_WIDTHS_KEY, "{pas du json")
        assert window._stored_column_widths() == {}
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_the_penalty_form_is_only_offered_where_it_weighs(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Décision 4 : dans un système de ta puissance, l'écran Ici ne propose pas le formulaire SSP / BFP / « ciblé » ;
    la ligne dit « Pénalités de déstabilisation : sans objet ici (renforcement) », et un relevé ancien s'y lit et s'efface."""
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.storage import db, repo, schema
    from tests.test_candidates import _system

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _store_candidates(settings)
    conn = db.connect(settings.data_dir / "emerit.sqlite3")
    schema.initialize(conn)
    _system(conn, 60, "Chez Moi", settings.power, "Fortified")
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    window = MainWindow(engine, settings)
    try:
        window.here.follow_current = False
        window.here.followed = (60, "Chez Moi")
        window.here.refresh_guide()
        assert window.here.guide_address == 60
        assert all(widget.isHidden() for widget in window.here.penalty_form_widgets)
        assert window.here.penalties_info.text() == "Pénalités de déstabilisation : sans objet ici (renforcement)"
        assert window.here.forget_penalties_button.isHidden()  # rien de relevé : rien à effacer
        # un relevé d'avant, quand le système était tenu par une autre puissance : lisible, effaçable
        conn = db.connect(settings.data_dir / "emerit.sqlite3")
        repo.set_system_penalties(conn, 60, "Chez Moi", "very_high", "standard", 2958, "2026-09-10T12:00:00Z", None)
        conn.close()
        window.here.refresh_guide()
        assert (
            f"relevé ancien, hors du score : SSP {terms.term('penalty_level', 'very_high')} / BFP {terms.term('penalty_level', 'standard')}"
            in window.here.penalties_info.text()
        )
        assert not window.here.forget_penalties_button.isHidden()
        window.here.forget_penalties()
        conn = db.connect_readonly(settings.data_dir / "emerit.sqlite3")
        assert repo.system_penalties(conn, 60) is None
        conn.close()
        # dans un système rival, le formulaire revient
        window.here.followed = (3, "Gamma")
        window.here.refresh_guide()
        assert not any(widget.isHidden() for widget in window.here.penalty_form_widgets)
        assert window.here.forget_penalties_button.isHidden()
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.stop_views()
        window.quitting = True
        window.close()
        engine.stop()
        window.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        app.processEvents()


FRENCH_MARKS = frozenset("éèêàâùûçîôœ«»")


def _texts(widget: Any) -> list[str]:
    """Ce qu'un widget et ses enfants donnent à lire : textes, infobulles, textes d'invite, éléments des listes."""
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QGroupBox, QLabel, QLineEdit, QWidget

    out: list[str] = []
    for child in [widget, *widget.findChildren(QWidget)]:
        out.append(child.toolTip())
        if isinstance(child, QLabel | QAbstractButton):
            out.append(child.text())
        if isinstance(child, QGroupBox):
            out.append(child.title())
        if isinstance(child, QLineEdit):
            out.append(child.placeholderText())
        if isinstance(child, QComboBox):
            out.extend(child.itemText(index) for index in range(child.count()))
    return [text for text in out if text]


def _discord_cards(window: Any) -> list[Any]:
    from PySide6.QtWidgets import QGroupBox

    cards = []
    for kind in ("powerplay", "bgs"):
        widget = window.auto_controls[kind]["alerts"]
        while widget is not None and not isinstance(widget, QGroupBox):
            widget = widget.parentWidget()
        cards.append(widget)
    return cards


def test_the_discord_cards_set_their_own_scope(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Réglages › Partage Discord (décision 8) : la liste de portée a disparu ; rayon, centre, système fixe, rythme et
    faction sont là, et actifs alertes décochées (le centre, avec un rayon : sans lui, il ne sert pas et se grise) ;
    la phrase en clair dit le périmètre, en français comme en anglais ; aucune chaîne des deux cartes ne reste en
    français dans l'interface anglaise, ni la signature du rapport personnel, voisine."""
    from PySide6.QtWidgets import QApplication, QComboBox

    from emerit import i18n
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from tests.test_discord_destinations_qt import HOOKS
    from tests.test_strategy import NOW, _history, _universe

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _universe(settings)
    _history(conn)
    conn.close()
    app = QApplication.instance() or QApplication([])
    for language in ("fr", "en"):
        i18n.install(language)
        engine = AppEngine(replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False)
        engine.clock = lambda: NOW
        engine.set_ui_state(i18n.LANGUAGE_KEY, language)
        for kind in ("powerplay", "bgs"):
            engine.set_webhook(kind, HOOKS[kind])
        assert engine.flush_writes()
        window = MainWindow(engine, engine.settings)
        try:
            window.show()
            window.show_settings("discord", "powerplay")
            app.processEvents()
            powerplay, bgs = window.auto_controls["powerplay"], window.auto_controls["bgs"]
            assert "reach" not in powerplay
            assert {"radius_ly", "center", "center_system", "window_hours", "powers", "squad_section"} <= set(powerplay)
            assert "faction" in bgs
            assert not powerplay["alerts"].isChecked() and not bgs["alerts"].isChecked()
            for name in ("radius_ly", "window_hours", "powers", "squad_section"):
                assert powerplay[name].isEnabled(), name
            # sans rayon, le centre ne sert pas : grisé avec son libellé, sa valeur gardée ; avec un rayon, actif
            around = powerplay["radius_ly"].currentData() is not None
            for widget in (powerplay["center"], powerplay["center_system"], window.auto_center_label):
                assert widget.isEnabled() is around
            assert bgs["faction"].isEnabled() and not bgs["gap_points"].isEnabled()
            for card in _discord_cards(window):
                combos = card.findChildren(QComboBox)
                assert not any("Stratégie" in combo.itemText(i) for combo in combos for i in range(combo.count()))
            phrase = window.auto_scope_texts["powerplay"].text()
            phrase_bgs = window.auto_scope_texts["bgs"].text()
            if language == "fr":
                assert "Alertes, rapport et synthèse : sans limite de distance · rythme" in phrase
                assert "faction des avertissements : M.A. Faction Corp. (carte BGS)" in phrase
                assert "Les filtres de l'écran Stratégie n'y changent rien." in phrase
                assert "systèmes contrôlés par M.A. Faction Corp." in phrase_bgs
                assert bgs["controlled_only"].isChecked() and bgs["where"].isHidden()
                assert powerplay["controlled_only"].isChecked()
                bgs["alerts"].click()
                assert bgs["where"].isHidden()
                bgs["controlled_only"].click()
                assert not bgs["where"].isHidden()
                bgs["where"].setCurrentIndex(bgs["where"].findData("all"))
                bgs["controlled_only"].click()
                assert bgs["where"].isHidden()
                assert engine.auto_share()["settings"]["bgs"]["where"] == "all"
                bgs["alerts"].click()
                powerplay["controlled_only"].click()
                current = engine.auto_share()["settings"]
                assert current["bgs"]["controlled_only"] and not current["powerplay"]["controlled_only"]
                powerplay["controlled_only"].click()
                assert bgs["faction"].placeholderText() == "celle de ton escadron (MA Faction Corp)"
                assert window.auto_faction_note.text() == "→ M.A. Faction Corp."
                # le rayon et son centre se règlent ici : la phrase suit, le système fixe n'apparaît qu'avec ce centre
                powerplay["radius_ly"].setCurrentIndex(powerplay["radius_ly"].findData(200.0))
                assert powerplay["center"].isEnabled() and window.auto_center_label.isEnabled()
                center = powerplay["center"]
                center.setCurrentIndex(center.findData("system"))
                assert not powerplay["center_system"].isHidden()
                assert "saisis le système fixe" in window.statusBar().currentMessage()
                powerplay["center_system"].setText("Fragile")
                powerplay["center_system"].editingFinished.emit()
                stored = engine.auto_share()["settings"]["powerplay"]
                assert (stored["radius_ly"], stored["center"], stored["center_system"]) == (200.0, "system", "Fragile")
                app.processEvents()
                assert "autour de Fragile (système fixe)" in window.auto_scope_texts["powerplay"].text()
                # un système inconnu est refusé, et le champ reprend sa valeur
                powerplay["center_system"].setText("Nulle Part")
                powerplay["center_system"].editingFinished.emit()
                assert "système inconnu localement : Nulle Part" in window.statusBar().currentMessage()
                assert powerplay["center_system"].text() == "Fragile"
                bgs["faction"].setText("Tierce")
                bgs["faction"].editingFinished.emit()
                assert engine.auto_share()["settings"]["bgs"]["faction"] == "Tierce"
                app.processEvents()
                assert "systèmes contrôlés par Tierce" in window.auto_scope_texts["bgs"].text()
            else:
                # les réglages enregistrés en français, dits en anglais
                assert "Alerts, report and digest: within 200&nbsp;LY of Fragile (fixed system)" in phrase
                assert "faction for jurisdiction warnings: Tierce (BGS card)." in phrase
                assert "Squadron targets are always included, even beyond the radius." in phrase
                assert "The Strategy screen's filters don't affect it." in phrase
                assert "systems controlled by Tierce" in phrase_bgs
                # un refus se dit dans la langue de la fenêtre
                powerplay["center_system"].setText("Nulle Part")
                powerplay["center_system"].editingFinished.emit()
                assert "system unknown locally: Nulle Part" in window.statusBar().currentMessage()
                # la signature du rapport personnel, dans la même boîte, est traduite aussi
                assert window.signature_edit.toolTip().startswith("The name that signs your personal report")
                assert window.signature_edit.placeholderText().startswith("empty: ")
                # les noms des langues d'un salon (C3) s'écrivent dans leur langue, comme ceux de l'interface
                french = [
                    text
                    for card in _discord_cards(window)
                    for text in _texts(card)
                    if (FRENCH_MARKS & set(text) or i18n.tr(text) != text) and text not in i18n.LANGUAGES.values()
                ]
                assert french == []
        finally:
            window.timer.stop()
            engine.unsubscribe(window.listener)
            window.close()
            engine.stop()
            app.processEvents()
            i18n.install("fr")


def test_enter_targets_for_the_squadron_only_when_one_is_known(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Décision 9 dans l'écran Stratégie : l'Entrée du champ crée une cible d'escadron si un escadron est reconnu,
    perso sinon (faction seule, ou nom effacé par LeftSquadron), avec l'invitation dans la barre d'état ; les boutons
    restent explicites ; sans escadron, les trois menus de l'écran et « ★ Escadron » portent l'invitation."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMenu

    from emerit.app import strategy_qt
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.app.strategy_qt import CardWidget
    from emerit.observations import ops_from_journal_event
    from emerit.storage import db, repo
    from tests.test_strategy import FRAGILE, NOW, _universe

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _universe(settings)  # l'escadron n'y a qu'une faction
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    window = MainWindow(engine, engine.settings)

    def tips(menu: QMenu | None) -> list[str]:
        assert menu is not None
        return [action.toolTip() for action in menu.actions()]

    invitation = "Aucun escadron reconnu : renseigne-le dans Réglages › Escadron"

    def kinds() -> dict[str, str]:
        conn = db.connect_readonly(settings.db_path)
        try:
            return {str(row["label"]): str(row["kind"]) for row in repo.strategy_targets(conn)}
        finally:
            conn.close()

    def enter(name: str) -> Any:
        """« + Cible… », le nom, Entrée : la sorte par défaut, celle que le dialogue coche à son ouverture."""
        dialog = page.open_add_target()
        dialog.field.setText(name)
        QTest.keyClick(dialog.field, Qt.Key.Key_Return)
        return dialog

    def journal(event: dict[str, Any]) -> None:
        conn = db.connect(settings.db_path)
        ops = ops_from_journal_event(event, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
        repo.apply_many(conn, ops)
        conn.close()

    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        dialog = enter("Cible")  # la faction seule ne fait pas un escadron
        assert dialog.perso.isChecked()
        assert kinds() == {"Cible": "perso"}
        assert window.statusBar().currentMessage() == (
            "Cible est une cible perso (☆). Renseigne ton escadron dans Réglages › Escadron pour créer des cibles ★ par défaut."
        )
        # l'invitation à la place de l'infobulle ordinaire, qu'elle contient déjà : pas les deux bout à bout
        assert dialog.squad.toolTip().startswith(invitation)
        assert "Cible d'escadron : partagée" not in dialog.squad.toolTip()
        # sans escadron, les trois menus de l'écran Stratégie et celui de l'écran Ici portent l'invitation
        card = next(card for card in page.findChildren(CardWidget) if card.address == FRAGILE)
        assert any(invitation in tip for tip in tips(card.menu()))
        page.open_table("power")
        assert any(invitation in tip for tip in tips(page.table_menu(0)))
        window.open_system(FRAGILE, "Fragile", facet="powerplay")  # la fiche consultée, plus celle de Stratégie
        window.consulted._fill_here_target_menu()
        assert any(invitation in action.toolTip() for action in window.consulted.here_target_menu.actions())
        window.here._fill_here_target_menu()
        assert any(invitation in action.toolTip() for action in window.here.here_target_menu.actions())
        page.show_dashboard()
        # la sorte reste un choix explicite
        dialog = page.open_add_target()
        dialog.field.setText("Forteresse")
        dialog.squad.setChecked(True)
        dialog.ok.click()
        assert kinds()["Forteresse"] == "squad"
        dialog = page.open_add_target()
        dialog.field.setText("Cible")
        dialog.perso.click()
        dialog.ok.click()
        assert kinds()["Cible"] == "perso" and "Réglages" not in window.statusBar().currentMessage()
        conn = db.connect(settings.db_path)
        try:
            repo.declare_no_squadron(conn, datetime(2026, 9, 20, tzinfo=UTC))
        finally:
            conn.close()
        dialog = enter("Cible")
        assert dialog.perso.isChecked() and "Réglages" not in window.statusBar().currentMessage()
        assert dialog.squad.toolTip() == "Cible d'escadron : partagée dans les messages Discord Powerplay"
        window.consulted._fill_here_target_menu()
        assert all("Réglages" not in action.toolTip() for action in window.consulted.here_target_menu.actions())
        assert kinds()["Forteresse"] == "squad"
        # un escadron lu dans tes journaux : l'Entrée fait une cible d'escadron, lu au moment du geste
        journal({"timestamp": "2026-09-21T15:25:00Z", "event": "JoinedSquadron", "SquadronName": "VALE SURVEY"})
        assert enter("Feuille").squad.isChecked()
        assert kinds()["Feuille"] == "squad"
        assert strategy_qt.squad_tips(engine.squadron()) == {}
        card = next(card for card in page.findChildren(CardWidget) if card.address == FRAGILE)
        assert not any(invitation in tip for tip in tips(card.menu()))
        # quitté (LeftSquadron efface le nom) : de nouveau perso
        journal({"timestamp": "2026-09-22T10:00:00Z", "event": "LeftSquadron", "SquadronName": "VALE SURVEY"})
        enter("Lointain")
        assert kinds()["Lointain"] == "perso"
        dialog = page.open_add_target()
        dialog.field.setText("Course")
        dialog.perso.setChecked(True)
        dialog.ok.click()
        assert kinds()["Course"] == "perso" and not dialog.isVisible()
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_the_recap_period_is_named_everywhere(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Décision 7 : « Période du bilan » dans l'écran Bilan, son infobulle dit ce qu'elle gouverne ; les Réglages disent
    « période du bilan », en français comme en anglais (la page « Ton bilan » de Stratégie est devenue l'écran Bilan)."""
    from PySide6.QtWidgets import QApplication, QLabel

    from emerit import i18n
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.collector import prepare_database

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    prepare_database(settings)
    app = QApplication.instance() or QApplication([])
    expected = {
        "fr": ("Période du bilan", "la tuile Bilan de Stratégie"),
        "en": ("Recap period", "the Strategy screen's Recap tile"),
    }
    for language, (label, tip) in expected.items():
        i18n.install(language)
        engine = AppEngine(
            settings,
            enable_journal=False,
            enable_eddn=False,
            clock=lambda: datetime(2026, 9, 14, 20, tzinfo=UTC),
        )
        window = MainWindow(engine, settings)
        try:
            labels = [widget.text() for widget in window.squad_page.findChildren(QLabel)]
            assert label in labels
            assert tip in window.squad_page.period_box.toolTip()
            settings_texts = _texts(window.settings_page)
            expected_note = {
                "fr": "période du bilan, ou une autre choisie dans l'aperçu ; aussi « Partager mon rapport » de"
                " l'écran Bilan et « Partager » de Stratégie",
                "en": 'the recap period, or another chosen in the preview; also "Share my report" of the Recap'
                ' screen and "Share" of Strategy',
            }
            assert expected_note[language] in settings_texts
            assert not any("période de l'écran Bilan" in t for t in settings_texts)
        finally:
            window.timer.stop()
            engine.unsubscribe(window.listener)
            window.close()
            engine.stop()
            app.processEvents()
            i18n.install("fr")


def test_the_discord_cards_show_and_keep_what_is_stored(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QLabel

    from emerit import alerts
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.storage import db, repo
    from tests.test_discord_destinations_qt import HOOKS
    from tests.test_strategy import NOW, _at, _history, _universe

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _universe(settings)
    _history(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, alerts.SETTINGS_META_KEY, json.dumps({"powerplay": {"window_hours": 12, "radius_ly": 200.0}}))
    conn.execute("COMMIT")
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)  # aucun départ choisi : le profil
    engine.clock = lambda: NOW
    engine.set_webhook("powerplay", HOOKS["powerplay"])
    assert engine.flush_writes()
    window = MainWindow(engine, engine.settings)
    window.show()
    window.show_settings("discord", "powerplay")
    app.processEvents()
    powerplay = window.auto_controls["powerplay"]

    def stored() -> dict[str, Any]:
        return dict(engine.auto_share()["settings"]["powerplay"])

    try:
        labels = [label.text() for label in window.settings_page.findChildren(QLabel)]
        assert "Rythme mesuré sur" in labels and not any(text.startswith("·") for text in labels)
        assert powerplay["powers"].text() == "toutes ▾"
        # la fenêtre hors des règles : montrée comme celle qui s'applique, gardée telle quelle par un autre réglage
        assert powerplay["window_hours"].currentData() == 24
        powerplay["min_severity"].setCurrentIndex(1)
        assert stored()["window_hours"] is None and stored()["min_severity"] == "critique"
        # « un système fixe » sans nom : la barre d'état demande le nom, rien ne bouge encore
        center = powerplay["center"]
        center.setCurrentIndex(center.findData("system"))
        assert window.statusBar().currentMessage() == "saisis le système fixe au centre du rayon"
        assert stored()["center"] == "departure" and not powerplay["center_system"].isHidden()
        # une case cochée pendant ce temps s'enregistre, et le centre revient à celui qui est gardé
        powerplay["alerts"].setChecked(True)
        assert stored()["alerts"] is True and stored()["center"] == "departure"
        assert center.currentData() == "departure" and powerplay["center_system"].isHidden()
        # quitter le champ vide : la liste revient au centre gardé, et la barre d'état le dit
        center.setCurrentIndex(center.findData("system"))
        window._fixed_left(Qt.FocusReason.MouseFocusReason)
        assert center.currentData() == "departure" and powerplay["center_system"].isHidden()
        assert window.statusBar().currentMessage() == "aucun système fixe saisi : le centre reste ton point de départ"
        # la fenêtre qui perd la main (le jeu au premier plan) ne compte pas
        center.setCurrentIndex(center.findData("system"))
        window._fixed_left(Qt.FocusReason.ActiveWindowFocusReason)
        assert center.currentData() == "system"
        # saisi en minuscules : gardé et montré sous son nom connu
        powerplay["center_system"].setText("fragile")
        powerplay["center_system"].editingFinished.emit()
        assert stored()["center_system"] == "Fragile" == powerplay["center_system"].text()
        # il perd ses coordonnées : régler autre chose n'est pas refusé
        conn = db.connect(settings.db_path)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET x = NULL, y = NULL, z = NULL WHERE name = 'Fragile'")
        conn.execute("COMMIT")
        conn.close()
        powerplay["window_hours"].setCurrentIndex(powerplay["window_hours"].findData(6))
        assert stored()["window_hours"] == 6 and "non enregistrés" not in window.statusBar().currentMessage()
        # ton point de départ, ta position : la phrase suit tes sauts quand l'écran Réglages est ouvert
        center.setCurrentIndex(center.findData("departure"))
        assert stored()["center"] == "departure"
        window.tabs.setCurrentWidget(window.settings_page)
        engine.live.feed_events([{"timestamp": _at(0.5), "event": "FSDJump", "StarSystem": "Feuille"}])
        window.on_engine_event("journal", {"rows": 1})
        assert "(ta position : Feuille ; il suit tes sauts)" in window.auto_scope_texts["powerplay"].text()
        engine.live.feed_events([{"timestamp": _at(0.4), "event": "FSDJump", "StarSystem": "Maison"}])
        window.on_engine_event("journal", {"rows": 1})
        assert "(ta position : Maison ; il suit tes sauts)" in window.auto_scope_texts["powerplay"].text()
        # sans rayon, le centre se grise, sa valeur gardée
        powerplay["radius_ly"].setCurrentIndex(powerplay["radius_ly"].findData(None))
        assert not center.isEnabled() and not window.auto_center_label.isEnabled()
        assert stored()["radius_ly"] is None and stored()["center"] == "departure"
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_the_cycle_tile_names_the_discord_centre(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """L'infobulle de la ligne d'état de Maintenant (← la tuile Cycle) dit le périmètre Discord quand il diffère de
    celui de l'écran, centre compris : même rayon et même fenêtre autour d'un autre centre, elle le dit ; avec les mots
    de la phrase des Réglages."""
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from tests.test_strategy import NOW, _history, _universe

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _universe(settings)
    _history(conn)
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    window = MainWindow(engine, engine.settings)
    page = window.strategy_page
    try:
        window.tabs.setCurrentWidget(page)
        engine.set_reference_system("Maison")
        engine.set_strategy_filters(200.0, 24)
        engine.set_auto_share("powerplay", {"radius_ly": 200.0})
        page.refresh(force=True)
        assert "Les cibles d’escadron sont toujours incluses, même hors rayon." in page.status_line.toolTip()
        engine.set_auto_share("powerplay", {"radius_ly": 200.0, "controlled_only": False})
        page.refresh(force=True)
        assert "Alertes et rapports Discord" not in page.status_line.toolTip()
        engine.set_auto_share("powerplay", {"radius_ly": 200.0, "center": "system", "center_system": "Fragile"})
        page.refresh(force=True)
        assert (
            "Alertes et rapports Discord : dans un rayon de 200 AL autour de Fragile (système fixe) · rythme de la déstabilisation"
            " mesuré sur 24 h (Réglages › Discord)."
        ) in page.status_line.toolTip()
        engine.set_auto_share("powerplay", {"radius_ly": None, "window_hours": 6})
        page.refresh(force=True)
        assert (
            "Alertes et rapports Discord : sans limite de distance · rythme de la déstabilisation mesuré sur 6 h"
            in (page.status_line.toolTip())
        )
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()
