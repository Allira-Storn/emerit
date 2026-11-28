# SPDX-License-Identifier: GPL-3.0-or-later
"""The acquired local record crosses the real frame without becoming an installation action."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run_starter_scenario(out: Path, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Exercise the local Starter data group with synthetic clocks before Engine and Main."""
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    import hashlib
    import threading
    from dataclasses import replace
    from datetime import UTC, datetime
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
    from PySide6.QtGui import QColor, QFont, QPalette, QRawFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton

    from emerit import collector, i18n, seed
    from emerit.app import engine as engine_module
    from emerit.app import frame_view, live, lock, qt
    from emerit.config import Settings
    from emerit.net import HttpClient
    from emerit.storage import db, repo

    assert language in {"fr", "en"} and width in {944, 1520, 1920}
    assert Path(qt.__file__).resolve() == Path(__file__).resolve().parents[1] / "src/emerit/app/qt.py"
    out.mkdir(parents=True, exist_ok=False)
    journal = out / "journals &é"
    journal.mkdir()
    settings = Settings(
        journal_dir=journal,
        data_dir=out / "data &é",
        jobs_enabled=False,
        offline_mode=False,
        update_check=False,
        eddn_enabled=False,
        power="Arissa Lavigny-Duval",
        reference_system="Synthetic home",
        seed_url="https://allira.space/emerit/seed/seed.json",
    )
    now = datetime(2026, 9, 14, 20, tzinfo=UTC)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    app = QApplication.instance() or QApplication([])
    app.setFont(QFont("Segoe UI", 9))
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    palette = app.palette()
    for role, value in (
        (QPalette.ColorRole.Window, "#20242c" if dark else "#f4f6f8"),
        (QPalette.ColorRole.WindowText, "#eeeeee" if dark else "#202020"),
        (QPalette.ColorRole.Base, "#272b33" if dark else "#ffffff"),
        (QPalette.ColorRole.Text, "#eeeeee" if dark else "#202020"),
        (QPalette.ColorRole.Button, "#303640" if dark else "#e8edf2"),
        (QPalette.ColorRole.ButtonText, "#eeeeee" if dark else "#202020"),
    ):
        palette.setColor(role, QColor(value))
    app.setPalette(palette)
    i18n.install(language)
    known_status = (
        "Traces d'installation et de refus enregistrées"
        if language == "fr"
        else "Installation and decline records found"
    )
    unknown = "Informations locales indisponibles" if language == "fr" else "Local information unavailable"
    empty = "Aucune trace locale enregistrée" if language == "fr" else "No local record"
    known_dates = (
        "Date de construction déclarée : 03/02/2024 03:05 UTC\nRefus enregistré le 02/01/2023 00:00 UTC"
        if language == "fr"
        else "Declared build date: 3 Feb 2024 03:05 UTC\nDeclined on 2 Jan 2023 00:00 UTC"
    )
    states, pictures, qt_errors, threads = [], {}, [], []
    engine = window = None

    def settle():
        for _ in range(4):
            app.processEvents()

    def picture(name):
        box = window.starter_data_box
        window.settings_page.ensureWidgetVisible(box)
        settle()
        scroll = window.settings_page.scrolls["data"]
        assert scroll.horizontalScrollBar().maximum() == 0
        geometry, previous_bottom = {}, None
        for key, widget in window.starter_data_labels.items():
            if not widget.isVisible():
                assert key == "dates_text" and not widget.text()
                continue
            point = widget.mapTo(window, QPoint(0, 0))
            assert window.rect().contains(point) and window.rect().contains(point + widget.rect().bottomRight())
            assert QRawFont.fromFont(widget.font()).familyName() == "Segoe UI"
            assert widget.textFormat() == Qt.TextFormat.PlainText
            assert widget.hasHeightForWidth() and widget.heightForWidth(widget.width()) <= widget.height()
            if previous_bottom is not None:
                assert previous_bottom < point.y()
            previous_bottom = point.y() + widget.height() - 1
            geometry[key] = [point.x(), point.y(), widget.width(), widget.height()]
        assert box.layout().count() == 5 and not box.findChildren(QPushButton)
        viewport = scroll.viewport()
        start = box.mapTo(viewport, QPoint(0, 0))
        assert viewport.rect().contains(start) and viewport.rect().contains(start + box.rect().bottomRight())
        path = out / f"{name}.png"
        assert window.grab().save(str(path))
        pictures[name] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "geometry": geometry,
            "texts": {key: label.text() for key, label in window.starter_data_labels.items()},
            "font": "Segoe UI",
            "page_vertical_scroll": scroll.verticalScrollBar().value(),
        }

    with (
        patch.object(engine_module, "datetime", Frozen),
        patch.object(live, "datetime", Frozen),
        patch.object(lock, "datetime", Frozen),
        patch.object(qt, "datetime", Frozen),
        patch.object(sys, "excepthook", lambda kind, _value, _trace: qt_errors.append(kind.__name__)),
    ):
        collector.prepare_database(settings)
        conn = db.connect(settings.db_path)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, seed.INSTALLED_META_KEY, "2024-02-03T04:05:06+01:00")
        repo.set_meta(conn, seed.DECLINED_META_KEY, "2023-01-02T00:00:00Z")
        repo.set_meta(conn, "import:galaxy_dump:at", "2026-09-14T19:59:59Z")
        conn.execute("COMMIT")
        conn.close()
        try:
            engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: now)
            assert engine.health()["starter_data"] is None
            engine.start()
            base = engine.health()
            assert len(base["starter_data"]["markers"]) == 2
            states.append("actual_startup_record_without_spansh_provenance")
            queries = []
            engine._job_conn.set_trace_callback(queries.append)
            window = qt.MainWindow(engine, settings, background_views=False)
            window.timer.stop()
            window.resize(width, 900)
            window.show()
            settle()
            configuration = engine.settings_view()
            window.show_settings("data")
            settle()
            labels = window.starter_data_labels
            assert labels["status_text"].text() == known_status and labels["dates_text"].text() == known_dates
            assert "2026" not in labels["dates_text"].text()
            picture("known")
            states.append("two_independent_records_with_declared_build_date")
            window.data_folder_button.setFocus()
            QTest.keyClick(window.data_folder_button, Qt.Key.Key_Tab)
            assert labels["status_text"].hasFocus()
            QTest.keyClick(labels["status_text"], Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClick(labels["status_text"], Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            assert app.clipboard().text() == known_status
            selected = labels["status_text"].selectedText()
            window._receive_data_locations_health(base, owner=engine, context=window._data_locations_current_context())
            assert labels["status_text"].hasFocus() and labels["status_text"].selectedText() == selected
            QTest.keyClick(labels["status_text"], Qt.Key.Key_Tab)
            assert labels["dates_text"].hasFocus()
            QTest.keyClick(labels["dates_text"], Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClick(labels["dates_text"], Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            assert app.clipboard().text() == known_dates
            selected_dates = labels["dates_text"].selectedText()
            window._receive_data_locations_health(base, owner=engine, context=window._data_locations_current_context())
            assert labels["dates_text"].hasFocus() and labels["dates_text"].selectedText() == selected_dates
            QTest.keyClick(labels["dates_text"], Qt.Key.Key_Backtab)
            assert labels["status_text"].hasFocus()
            QTest.keyClick(labels["status_text"], Qt.Key.Key_Backtab)
            assert window.data_folder_button.hasFocus()
            QTest.keyClick(window.data_folder_button, Qt.Key.Key_Backtab)
            assert window.database_file_size_value.hasFocus()
            states.append("native_copy_selection_and_existing_keyboard_neighbours")
            states.append("native_multiline_dates_copy_and_selection")

            def receive(snapshot):
                window._receive_data_locations_health(
                    snapshot, owner=engine, context=window._data_locations_current_context()
                )

            def forbidden(*_args, **_kwargs):
                raise AssertionError("The local record renderer must not acquire resources")

            with (
                patch.object(engine, "_connection", forbidden),
                patch.object(engine, "_read", forbidden),
                patch.object(engine, "health", forbidden),
                patch.object(db, "connect", forbidden),
                patch.object(db, "connect_readonly", forbidden),
                patch.object(Path, "stat", forbidden),
                patch.object(Path, "is_dir", forbidden),
                patch.object(HttpClient, "request", forbidden),
            ):
                receive(base)
                window._render_data_locations()
            states.append("detached_receiver_and_projection_without_resource_acquisition")
            if full:
                altered = {
                    **base,
                    "starter_data": {"path": str(settings.db_path), "markers": {seed.INSTALLED_META_KEY: ""}},
                }
                receive(altered)
                altered["starter_data"]["markers"].clear()
                window._render_data_locations()
                assert labels["status_text"].text() != empty and labels["dates_text"].text()
                states.append("mutable_input_cannot_clear_received_presence")
                for malformed in (
                    None,
                    {},
                    {"path": "Foreign", "markers": {}},
                    {"path": str(settings.db_path), "markers": []},
                ):
                    receive({**base, "starter_data": malformed})
                    assert labels["status_text"].text() == unknown and not labels["dates_text"].isVisible()
                    assert window.journal_status_text.text() != ""
                states.append("malformed_or_foreign_seed_does_not_merge_old_record")
                receive(base)
                engine.settings = replace(settings, data_dir=out / "foreign-base")
                window._render_data_locations()
                assert labels["status_text"].text() == unknown
                engine.settings = settings
                window._render_data_locations()
                assert labels["status_text"].text() == unknown
                states.append("engine_path_change_then_return_cannot_resurrect_old_seed")
                receive(base)
                window.settings = replace(settings, data_dir=out / "foreign-ui")
                window._render_data_locations()
                assert labels["status_text"].text() == unknown
                window.settings = settings
                window._render_data_locations()
                assert labels["status_text"].text() == unknown
                states.append("settings_path_change_then_return_remains_unknown")
                receive(base)
                window._receive_data_locations_health(
                    base, owner=object(), context=window._data_locations_current_context()
                )
                assert labels["status_text"].text() == known_status
                states.append("foreign_owner_rejected_without_new_facts")
                before = len(queries)
                window.show_settings("application")
                window.show_settings("data")
                assert len(queries) == before
                assert labels["status_text"].text() == known_status
                states.append("navigation_keeps_record_without_new_marker_query")
                shared, acquired = [], []
                project = frame_view.starter_data_view

                def health():
                    acquired.append(True)
                    return base

                def projected(snapshot):
                    shared.append(snapshot)
                    return project(snapshot)

                with patch.object(engine, "health", health), patch.object(frame_view, "starter_data_view", projected):
                    window._show_health()
                assert acquired == [True] and len(shared) == 1
                assert shared[0]["starter_data"] == base["starter_data"]
                states.append("one_existing_health_snapshot_for_the_frame")
            receive({**base, "starter_data": {"path": str(settings.db_path), "markers": {}}})
            assert labels["status_text"].text() == empty and not labels["dates_text"].isVisible()
            picture("empty")
            states.append("acquired_empty_is_distinct_from_unavailable_and_never_installed")
            assert not [query for query in queries if "SELECT key, value FROM meta" in query]
            assert engine.settings_view() == configuration
            if full:
                before = labels["status_text"].text()
                window.stop_views()
                receive(base)
                assert labels["status_text"].text() == before and window._data_locations_stopping
                states.append("shutdown_rejects_late_record")
            assert not qt_errors
        finally:
            if window is not None:
                for worker in (window.views, window.ground_views, window.merits_views):
                    if worker is not None:
                        threads.append(worker._thread)
                window.stop_views()
                window.quitting = True
                window.close()
                window.deleteLater()
            if engine is not None:
                writer = getattr(engine._writes, "_thread", None)
                if isinstance(writer, threading.Thread):
                    threads.append(writer)
                engine.stop()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            i18n.install("fr")
    assert threads and all(not thread.is_alive() for thread in threads)
    assert not qt_errors and not list(journal.iterdir())
    with db.connect_readonly(settings.db_path) as conn:
        requests = conn.execute("SELECT count(*) FROM source_requests").fetchone()[0]
    assert requests == 0
    result = {
        "passed": True,
        "language": language,
        "width": width,
        "dark": dark,
        "full_prototype_states": full,
        "states": states,
        "images": pictures,
        "threads_terminated": True,
        "source_requests": 0,
        "scope": "Synthetic Starter data group and local keyboard gestures; no extra marker query after start. Existing health and navigation I/O, OS focus and general R3 are not certified.",
    }
    (out / "receipt.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    return result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_starter_data_in_owned_child(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_starter_data_qt import run_starter_scenario;"
        "run_starter_scenario(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,full=True)"
    )
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-B", "-c", code, str(root), str(tmp_path / "starter"), language],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    receipt = json.loads((tmp_path / "starter/receipt.json").read_text("utf8"))
    assert receipt["passed"] and receipt["threads_terminated"] and receipt["source_requests"] == 0
    assert set(receipt["images"]) == {"known", "empty"}
