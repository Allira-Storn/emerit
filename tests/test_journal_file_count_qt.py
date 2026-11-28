# SPDX-License-Identifier: GPL-3.0-or-later
"""Observe the physical journal-file count through an owned worker and real Qt gestures."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run_count_scenario(out: Path, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Keep local metadata separate from file contents, history and journal selection."""
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    import hashlib
    import threading
    import time
    from dataclasses import replace
    from datetime import UTC, datetime
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
    from PySide6.QtGui import QAccessible, QColor, QFont, QPalette, QRawFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit import collector, i18n
    from emerit.app import engine as engine_module
    from emerit.app import live, lock, qt
    from emerit.config import Settings
    from emerit.storage import db

    assert language in {"fr", "en"} and width in {944, 1520, 1920}
    assert Path(qt.__file__).resolve() == Path(__file__).resolve().parents[1] / "src/emerit/app/qt.py"
    out.mkdir(parents=True, exist_ok=False)
    journal = out / "journals &é"
    journal.mkdir()
    files = [journal / "Journal.A.log", journal / "Journal.B.log"]
    for item in files:
        item.write_text("Synthetic contents must not be needed by the count.", encoding="utf-8")
    (journal / "Status.json").write_text("{}", encoding="utf-8")
    (journal / "Journal.directory.log").mkdir()
    nested = journal / "nested"
    nested.mkdir()
    (nested / "Journal.C.log").write_text("Excluded nested synthetic content.", encoding="utf-8")
    settings = Settings(
        journal_dir=journal,
        data_dir=out / "data &é",
        jobs_enabled=False,
        offline_mode=True,
        update_check=False,
        eddn_enabled=False,
        power="Arissa Lavigny-Duval",
        reference_system="Synthetic home",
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
    metric = "Fichiers de journaux présents" if language == "fr" else "Journal files present"
    reading = "Relevé en cours…" if language == "fr" else "Checking files…"
    unavailable = "Nombre indisponible" if language == "fr" else "File count unavailable"
    key = "settings-journal-file-count"
    main_thread = threading.get_ident()
    windows, engines, gates, held = [], [], [], []
    calls, deliveries, states, pictures, qt_errors = [], [], [], {}, []
    control = {"result": "actual", "gate": None}

    def settle():
        for _ in range(4):
            app.processEvents()

    def wait_for(predicate):
        deadline = time.monotonic() + 10
        while not predicate():
            assert time.monotonic() < deadline, "The owned journal-count view did not finish"
            app.processEvents()
            QTest.qWait(5)
        settle()

    def gate():
        pair = (threading.Event(), threading.Event())
        gates.append(pair)
        return pair

    def barrier(window):
        done = threading.Event()
        window._request_view("journal-count-test-barrier", lambda: True, lambda _: done.set())
        wait_for(done.is_set)

    def make_window(*, background=True):
        engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: now)
        engines.append(engine)
        engine.set_ui_state("settings_section", "discord")
        window = qt.MainWindow(engine, settings, background_views=background)
        windows.append(window)
        window.timer.stop()
        window.resize(width, 900)
        window.show()
        settle()
        if background:
            barrier(window)
        return window

    def expose(window, result="actual", *, hold=None):
        control.update(result=result, gate=hold)
        window.show_settings("application")
        window.show_data_settings()
        serial = window._journal_file_count_serial
        if hold is None:
            wait_for(lambda: any(row["payload"].get("serial") == serial for row in deliveries))
        return serial

    def picture(window, name):
        window.settings_page.scrolls["data"].ensureWidgetVisible(window.journal_box)
        settle()
        geometry = {}
        widgets = (
            ("value", window.journal_file_count_value),
            ("note", window.journal_file_count_note),
            ("journal", window.journal_label),
            ("button", window.journal_button),
        )
        last_bottom = -1
        for title, widget in widgets:
            point = widget.mapTo(window, QPoint(0, 0))
            assert window.rect().contains(point) and window.rect().contains(point + widget.rect().bottomRight())
            assert QRawFont.fromFont(widget.font()).familyName() == "Segoe UI"
            if title in ("value", "note"):
                assert widget.height() >= max(0, widget.heightForWidth(widget.width()))
            if title == "journal":
                assert widget.document().size().height() <= widget.viewport().height()
            assert point.y() >= last_bottom
            last_bottom = point.y() + widget.height()
            geometry[title] = [point.x(), point.y(), widget.width(), widget.height()]
        assert window.journal_file_count_value.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert window.settings_page.scrolls["data"].horizontalScrollBar().maximum() == 0
        accessible = QAccessible.queryAccessibleInterface(window.journal_file_count_value)
        assert accessible is not None and accessible.role() == QAccessible.Role.StaticText
        assert accessible.text(QAccessible.Text.Name) == metric + "\n" + window.journal_file_count_value.text()
        path = out / (name + ".png")
        assert window.grab().save(str(path))
        pictures[name] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "geometry": geometry,
            "text": window.journal_file_count_value.text(),
            "note": window.journal_file_count_note.text(),
            "accessible_name": accessible.text(QAccessible.Text.Name),
            "accessible_role": "StaticText",
            "font": QRawFont.fromFont(window.journal_file_count_value.font()).familyName(),
            "page_vertical_scroll": window.settings_page.scrolls["data"].verticalScrollBar().value(),
        }

    with (
        patch.object(engine_module, "datetime", Frozen),
        patch.object(live, "datetime", Frozen),
        patch.object(lock, "datetime", Frozen),
        patch.object(qt, "datetime", Frozen),
        patch.object(sys, "excepthook", lambda kind, _value, _trace: qt_errors.append(kind.__name__)),
    ):
        collector.prepare_database(settings)
        try:
            window = make_window()
            engine = window.engine
            configuration = engine.settings_view()
            original = engine.journal_file_count

            def read(**kwargs):
                requested, hold = control["result"], control["gate"]
                actual_path = str(engine.settings.journal_dir)
                row = {"thread": threading.get_ident(), "actual": requested == "actual"}
                calls.append(row)
                if hold is not None:
                    hold[0].set()
                    assert hold[1].wait(10), "Synthetic journal-count gate was not released"
                if isinstance(requested, Exception):
                    raise requested
                result = original(**kwargs) if requested == "actual" else requested
                if type(result) is dict:
                    result = {"path": actual_path, **result}
                row["result"] = result
                return result

            engine.journal_file_count = read

            def observe(kind, payload):
                if kind == "view:" + key:
                    deliveries.append({"payload": payload, "painted": window.journal_file_count_value.text()})

            window.bridge.event.connect(observe)
            assert not calls
            states.append("hidden_no_acquisition")
            first = gate()
            expose(window, hold=first)
            wait_for(first[0].is_set)
            assert window.journal_file_count_value.text() == reading
            opaque = window.journal_label.toPlainText()
            window.journal_button.setFocus()
            QTest.keyClick(window.journal_button, Qt.Key.Key_Backtab)
            assert window.journal_label.hasFocus()
            QTest.keyClick(window.journal_label, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClick(window.journal_label, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            assert app.clipboard().text() == opaque
            selected = window.journal_label.textCursor().selectedText()
            first[1].set()
            wait_for(
                lambda: (
                    window.journal_file_count_value.text()
                    == ("2 fichiers de journaux" if language == "fr" else "2 journal files")
                )
            )
            assert window.journal_label.hasFocus() and window.journal_label.textCursor().selectedText() == selected
            assert window.journal_label.toPlainText() == opaque
            assert calls[0]["actual"] and calls[0]["result"]["count"] == 2
            QTest.keyClick(window.journal_label, Qt.Key.Key_Tab)
            assert window.journal_button.hasFocus()
            window.data_folder_button.setFocus()
            QTest.keyClick(window.data_folder_button, Qt.Key.Key_Backtab)
            assert window.database_file_size_value.hasFocus()
            QTest.keyClick(window.database_file_size_value, Qt.Key.Key_Tab)
            assert window.data_folder_button.hasFocus()
            states.extend(["actual_metadata_off_ui", "journal_selection_and_neighbours_unchanged"])
            picture(window, "known")
            before = len(calls)
            window._sync_journal_file_count_visibility()
            window.show_data_settings()
            window._render_data_locations()
            barrier(window)
            assert len(calls) == before
            states.append("same_exposure_render_and_health_do_not_rescan")
            files[0].unlink()
            expose(window)
            assert window.journal_file_count_value.text() == (
                "1 fichier de journal" if language == "fr" else "1 journal file"
            )
            files[1].unlink()
            expose(window)
            assert window.journal_file_count_value.text() == (
                "0 fichier de journal" if language == "fr" else "0 journal files"
            )
            picture(window, "empty")
            states.extend(["new_exposures_observe_removal", "measured_zero_not_unavailable"])

            if full:
                for value in (0, 1, 2, 100_000):
                    expose(window, {"status": "received", "count": value})
                    assert window._journal_file_count_receipt["count"] == value
                states.append("strict_received_counts_and_native_plural")
                logs = []
                with patch.object(qt.log, "exception", lambda *args, **kwargs: logs.append(args)):
                    for result, expected in (
                        (
                            {"status": "missing", "count": None},
                            "Dossier introuvable" if language == "fr" else "Folder not found",
                        ),
                        (
                            {"status": "interrupted", "count": None},
                            "Relevé interrompu" if language == "fr" else "File check interrupted",
                        ),
                        ({"status": "unavailable", "count": None}, unavailable),
                        ({"status": "received", "count": False}, unavailable),
                        ({"status": "received", "count": -1}, unavailable),
                        ({"status": "received", "count": 100_001}, unavailable),
                        ({"status": "received", "count": 1.0}, unavailable),
                        ({"status": "other", "count": None}, unavailable),
                        ({"status": "missing", "count": 0}, unavailable),
                        (None, unavailable),
                        (RuntimeError("PRIVATE_SYNTHETIC_COUNT"), unavailable),
                    ):
                        expose(window, result)
                        assert window.journal_file_count_value.text() == expected
                    assert not logs
                states.append("errors_private_failures_and_malformed_counts_are_unknown")
                expose(window, {"status": "received", "count": 2})
                current = window._appliers[key]
                owner, path = window._journal_file_count_exposure
                ticket = {"serial": window._journal_file_count_serial, "owner": owner, "path": path}
                for changes in ({}, {"serial": True}, {"serial": ticket["serial"] - 1}, {"owner": (0, 0)}):
                    payload = {**ticket, **changes, "status": "received", "count": 1}
                    if not changes:
                        payload.pop("serial")
                    before = window.journal_file_count_value.text()
                    current(payload)
                    assert window.journal_file_count_value.text() == before
                current({**ticket, "path": "foreign", "status": "received", "count": 1})
                assert (
                    window.journal_file_count_value.text() == unavailable and window._journal_file_count_receipt is None
                )
                states.append("foreign_or_old_transport_never_relabels_a_count")
                expose(window, {"status": "received", "count": 2})
                prior = len(calls)
                saved = engine.settings
                engine.settings = replace(saved, journal_dir=out / "foreign")
                window._render_data_locations()
                assert window.journal_file_count_value.text() == unavailable
                engine.settings = saved
                window._render_data_locations()
                assert window.journal_file_count_value.text() == unavailable and len(calls) == prior
                states.append("observed_path_change_then_return_never_resurrects_or_dispatches")

                old = gate()
                old_serial = expose(window, {"status": "received", "count": 1}, hold=old)
                wait_for(old[0].is_set)
                old_event = window._journal_file_count_cancel
                next_hold = gate()
                new_serial = expose(window, {"status": "received", "count": 2}, hold=next_hold)
                assert old_event.is_set()
                old[1].set()
                wait_for(next_hold[0].is_set)
                wait_for(lambda: any(row["payload"].get("serial") == old_serial for row in deliveries))
                assert window.journal_file_count_value.text() == reading
                next_hold[1].set()
                wait_for(
                    lambda: (
                        window._journal_file_count_receipt is not None
                        and window._journal_file_count_receipt["status"] == "received"
                    )
                )
                assert window._journal_file_count_receipt["serial"] == new_serial
                states.append("cancel_before_new_exposure_and_reject_late_result")

                translated = gate()
                expose(window, {"status": "received", "count": 0}, hold=translated)
                wait_for(translated[0].is_set)
                before = len(calls)
                i18n.install("en" if language == "fr" else "fr")
                translated[1].set()
                wait_for(lambda: window._journal_file_count_receipt["status"] == "received")
                assert window.journal_file_count_value.text() == (
                    "0 journal files" if language == "fr" else "0 fichier de journal"
                )
                assert len(calls) == before
                i18n.install(language)
                states.append("format_uses_received_interface_language_without_acquisition")

                expose(window, {"status": "received", "count": 2})
                old_worker = window.views
                extra = qt.ViewWorker(window._deliver_view, thread_name="emerit-count-replacement-test")
                held.append(extra._thread)
                window.views = extra
                window._render_data_locations()
                assert window.journal_file_count_value.text() == unavailable
                window.views = old_worker
                window._render_data_locations()
                assert window.journal_file_count_value.text() == unavailable
                extra.stop()
                states.append("worker_identity_change_cannot_resurrect")
                expose(window, {"status": "received", "count": 2})
                old_engine = window.engine
                replacement = engine_module.AppEngine(
                    settings, enable_journal=False, enable_eddn=False, clock=lambda: now
                )
                engines.append(replacement)
                window.engine = replacement
                window._render_data_locations()
                window.engine = old_engine
                window._render_data_locations()
                assert window.journal_file_count_value.text() == unavailable
                states.append("engine_identity_change_cannot_resurrect")

                stopping = gate()
                expose(window, {"status": "received", "count": 1}, hold=stopping)
                wait_for(stopping[0].is_set)
                old_event = window._journal_file_count_cancel
                original_stop = window.views.stop

                def stop():
                    assert window._journal_file_count_stopping and old_event.is_set()
                    stopping[1].set()
                    original_stop()

                with patch.object(window.views, "stop", stop):
                    window.stop_views()
                assert not window.views._thread.is_alive()
                before = len(calls)
                window.show_data_settings()
                assert len(calls) == before and key not in window.views._pending
                assert window._journal_file_count_receipt is None
                states.append("local_stop_cancels_before_join_and_blocks_new_dispatch")

                without = make_window(background=False)
                forbidden = []
                without.engine.journal_file_count = lambda **kwargs: forbidden.append(True)
                without.show_data_settings()
                assert not forbidden and without.journal_file_count_value.text() == unavailable
                assert key not in without._appliers
                states.append("no_worker_has_no_inline_acquisition")

                blocked = make_window()
                dispatched, attempted, acquired = [], [], []
                blocked.engine.journal_file_count = lambda **kwargs: acquired.append(True)
                real_render = blocked._render_journal_file_count
                real_request = blocked._request_view

                def stop_in_admission():
                    receipt = blocked._journal_file_count_receipt
                    if receipt is not None and receipt["status"] == "reading":
                        attempted.append(blocked._journal_file_count_cancel)
                        blocked.engine.stop_event.set()
                    real_render()

                def request(name, compute, apply):
                    if name == key:
                        dispatched.append(name)
                    real_request(name, compute, apply)

                with (
                    patch.object(blocked, "_render_journal_file_count", stop_in_admission),
                    patch.object(blocked, "_request_view", request),
                ):
                    blocked.show_data_settings()
                    settle()
                assert attempted and all(event.is_set() for event in attempted)
                assert not dispatched and not acquired
                assert key not in blocked._appliers and key not in blocked.views._pending
                assert blocked.journal_file_count_value.text() == unavailable
                states.append("stop_observed_in_admission_prevents_dispatch_itself")

            assert all(row["thread"] != main_thread for row in calls)
            assert engine.settings_view() == configuration and not qt_errors
        finally:
            for _, release in gates:
                release.set()
            for window in reversed(windows):
                for worker in (window.views, window.ground_views, window.merits_views):
                    if worker is not None:
                        held.append(worker._thread)
                window.stop_views()
                window.quitting = True
                window.close()
                window.deleteLater()
            for engine in reversed(engines):
                writer = getattr(engine._writes, "_thread", None)
                if isinstance(writer, threading.Thread):
                    held.append(writer)
                engine.stop()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            settle()
            i18n.install("fr")
    assert held and all(not thread.is_alive() for thread in held) and not qt_errors
    with db.connect_readonly(settings.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    result = {
        "passed": True,
        "language": language,
        "width": width,
        "dark": dark,
        "full_prototype_states": full,
        "states": states,
        "images": pictures,
        "api_calls": len(calls),
        "all_reads_off_ui": True,
        "actual_first_read": calls[0]["result"],
        "threads_terminated": True,
        "source_requests": 0,
        "scope": "Synthetic physical journal-count field and owned Qt worker only; no file-content reading by the count, atomic filesystem snapshot, global Main I/O or OS focus/palette certificate.",
    }
    (out / "receipt.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_physical_journal_count_in_owned_child(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_journal_file_count_qt import run_count_scenario;"
        "run_count_scenario(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,full=True)"
    )
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-B", "-c", code, str(root), str(tmp_path / "journal-count"), language],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    receipt = json.loads((tmp_path / "journal-count/receipt.json").read_text(encoding="utf-8"))
    assert receipt["passed"] and receipt["threads_terminated"] and receipt["source_requests"] == 0
    assert receipt["all_reads_off_ui"] and set(receipt["images"]) == {"known", "empty"}
