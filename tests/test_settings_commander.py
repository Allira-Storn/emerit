# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Recognised identity uses the active reader, its cache and a real view worker."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import i18n
from emerit.config import Settings

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
LONG_NAME = "Étoile <Orion>& " + "Commander synthétique " * 12 + "Zénith"


def write_identity(folder: Path, name: str, *, sequence: int = 1) -> Path:
    """Write only a synthetic native identity event, preserving client characters."""
    path = folder / f"Journal.2026-09-{14 + sequence:02d}T200000.01.log"
    event = {"timestamp": "2026-09-14T20:00:00Z", "event": "Commander", "Name": name, "FID": "F-SYNTHETIC"}
    path.write_text(json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def wait_for(predicate: Any, *, timeout: float = 10) -> None:
    """Keep the real Qt event loop moving until an observed result arrives."""
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "The observed native view did not complete"
        QApplication.processEvents()
        QTest.qWait(5)
    QApplication.processEvents()


@contextmanager
def commander_window(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str | None = LONG_NAME,
    language: str = "fr",
    background: bool = True,
) -> Iterator[Any]:
    """Build a complete synthetic window with clocks fixed before both constructors."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from emerit.app import engine as engine_module
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    if name is not None:
        write_identity(settings.journal_dir, name)
    app = QApplication.instance() or QApplication([])
    qt_errors: list[str] = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, _value, _trace: qt_errors.append(kind.__name__))
    app.setFont(QFont("Segoe UI", 9))
    i18n.install(language)
    options = replace(settings, offline_mode=True, jobs_enabled=False, update_check=False)
    from emerit.storage import db, schema

    options.data_dir.mkdir(parents=True, exist_ok=True)
    with db.connect(options.db_path) as connection:
        schema.initialize(connection)
    engine = AppEngine(options, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_ui_state("settings_section", "discord")
    window = MainWindow(engine, options, background_views=background)
    window.timer.stop()
    window.resize(944, 800)
    window.show()
    app.processEvents()
    if background:
        ready = threading.Event()
        window._request_view("commander-test-initial-barrier", lambda: True, lambda _: ready.set())
        wait_for(ready.is_set)
    original = engine.commander_name
    reader = engine_module.identity.commander_name
    calls: list[tuple[int, Path | None]] = []
    reads: list[tuple[int, Path | None]] = []
    offset = [0.0]

    class Clock:
        def monotonic(self) -> float:
            return time.monotonic() + offset[0]

        def __getattr__(self, key: str) -> Any:
            return getattr(time, key)

    def observed() -> str | None:
        calls.append((threading.get_ident(), engine.settings.journal_dir))
        return original()

    def observed_reader(path: Path | None) -> str | None:
        reads.append((threading.get_ident(), path))
        return reader(path)

    monkeypatch.setattr(engine_module, "time", Clock())
    monkeypatch.setattr(engine_module.identity, "commander_name", observed_reader)
    monkeypatch.setattr(engine, "commander_name", observed)
    window.identity_calls = calls
    window.identity_reads = reads
    window.identity_offset = offset
    window.identity_original = original
    try:
        yield window
    finally:
        window.quitting = True
        window.stop_views()
        window.close()
        engine.stop()
        # Drain callbacks owned by the still-live widgets before deferred deletion.
        from PySide6.QtTest import QTest

        app.processEvents()
        QTest.qWait(20)
        app.processEvents()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")
        assert qt_errors == [], "A queued Qt callback raised during the native fixture lifecycle"


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("name", [LONG_NAME, None], ids=["known", "unknown"])
def test_identity_is_read_off_thread_and_cached_even_when_absent(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    name: str | None,
) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    with commander_window(settings, monkeypatch, name=name, language=language) as window:
        window.identity_offset[0] += 61
        window.show_settings("profile")
        expected = (
            name
            if name is not None
            else ("Aucun commandant reconnu" if language == "fr" else "No commander recognised")
        )
        wait_for(lambda: window.recognised_commander_value.text() == expected)
        assert len(window.identity_calls) == len(window.identity_reads) == 1
        assert window.identity_calls[0][0] != threading.get_ident()
        assert window.identity_reads[0][0] != threading.get_ident()
        assert window.recognised_commander_value.textFormat() == Qt.TextFormat.PlainText
        assert window.recognised_commander_value.accessibleName() == (
            "Commandant reconnu" if language == "fr" else "Recognised commander"
        )
        assert window.commander_identity_note.text() == (
            "Nom lu dans les journaux utilisés pour cette session."
            if language == "fr"
            else "Name read from the journals used for this session."
        )
        assert window.commander_identity_note.isVisible()
        window.show_settings("profile")
        QApplication.processEvents()
        assert len(window.identity_calls) == 1
        window.show_settings("discord")
        window.show_settings("profile")
        wait_for(lambda: len(window.identity_calls) == 2 and window.recognised_commander_value.text() == expected)
        assert len(window.identity_reads) == 1
        assert window.engine.settings.journal_dir == settings.journal_dir
        from emerit.storage import db

        with db.connect_readonly(settings.db_path) as conn:
            assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM journal_events").fetchone()[0] == 0
            if name:
                assert conn.execute("SELECT count(*) FROM meta WHERE instr(value, ?)", (name,)).fetchone()[0] == 0


def test_no_worker_never_reads_identity_inline(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    with commander_window(settings, monkeypatch, background=False) as window:
        window.identity_offset[0] += 61
        window.show_settings("profile")
        QApplication.processEvents()
        assert window.recognised_commander_value.text() == "Lecture indisponible"
        assert window.identity_calls == window.identity_reads == []


def test_obsolete_payload_cannot_reach_the_new_exposure(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with commander_window(settings, monkeypatch, name="Ancien <synthétique>") as window:
        entered = threading.Event()
        release = threading.Event()
        original = window.engine.commander_name
        first = [True]
        received: list[str] = []

        def held() -> str | None:
            result = original()
            if first[0]:
                first[0] = False
                entered.set()
                assert release.wait(10)
            return result

        monkeypatch.setattr(window.engine, "commander_name", held)
        window.bridge.event.connect(
            lambda kind, _: (
                received.append(window.recognised_commander_value.text()) if kind == "view:settings-commander" else None
            )
        )
        try:
            window.show_settings("profile")
            wait_for(entered.is_set)
            assert window.recognised_commander_value.text() == "Lecture du nom…"
            window.show_settings("discord")
            write_identity(settings.journal_dir, "Nouveau & synthétique", sequence=2)
            window.identity_offset[0] += 61
            window.show_settings("profile")
            release.set()
            wait_for(lambda: window.recognised_commander_value.text() == "Nouveau & synthétique")
            assert received == ["Lecture du nom…", "Nouveau & synthétique"]
            assert len(window.identity_calls) == 2
        finally:
            release.set()


@pytest.mark.parametrize("leave", ["section", "tab", "hide", "close", "language"])
def test_a_read_in_flight_cannot_repaint_after_its_context_ends(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    leave: str,
) -> None:
    from PySide6.QtWidgets import QApplication

    with commander_window(settings, monkeypatch, name="Nom synthétique") as window:
        entered = threading.Event()
        release = threading.Event()
        original = window.engine.commander_name
        done = threading.Event()

        def held() -> str | None:
            value = original()
            entered.set()
            assert release.wait(10)
            return value

        monkeypatch.setattr(window.engine, "commander_name", held)
        window.bridge.event.connect(lambda kind, _: done.set() if kind == "view:settings-commander" else None)
        try:
            window.show_settings("profile")
            wait_for(entered.is_set)
            if leave == "section":
                window.show_settings("discord")
            elif leave == "tab":
                window.tabs.setCurrentWidget(window.candidates_page)
            elif leave == "hide":
                window.hide()
            elif leave == "close":
                window.close()
            else:
                i18n.install("en")
            QApplication.processEvents()
            release.set()
            wait_for(done.is_set)
            assert window.recognised_commander_value.text() == "Lecture du nom…"
        finally:
            release.set()


def test_unexpected_reader_failure_has_no_exception_or_name_in_ui_or_logs(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with commander_window(settings, monkeypatch) as window:
        from emerit.app import engine as engine_module

        def fail(_: Path | None) -> None:
            raise RuntimeError("SYNTHETIC_PRIVATE_EXCEPTION")

        monkeypatch.setattr(engine_module.identity, "commander_name", fail)
        window.identity_offset[0] += 61
        window.show_settings("profile")
        wait_for(lambda: window.recognised_commander_value.text() == "Lecture indisponible")
        assert "SYNTHETIC_PRIVATE_EXCEPTION" not in caplog.text
        assert LONG_NAME not in caplog.text


def test_pending_folder_is_used_only_by_the_next_engine(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from emerit.app.engine import AppEngine

    with commander_window(settings, monkeypatch, name="Actif synthétique") as window:
        pending = settings.journal_dir.parent / "next-journal"
        pending.mkdir()
        write_identity(pending, "Prochain synthétique")
        window.engine.set_journal_dir(pending)
        window.identity_offset[0] += 61
        window.show_settings("profile")
        wait_for(lambda: window.recognised_commander_value.text() == "Actif synthétique")
        assert window.engine.settings.journal_dir == settings.journal_dir
        second = AppEngine(
            replace(settings, journal_dir=pending, data_dir=settings.data_dir.parent / "next-data", offline_mode=True),
            enable_journal=False,
            enable_eddn=False,
            clock=lambda: NOW,
        )
        try:
            assert second.commander_name() == "Prochain synthétique"
        finally:
            second.stop()
