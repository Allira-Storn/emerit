# SPDX-License-Identifier: GPL-3.0-or-later
"""Local file metadata crosses the real view worker and never repaints an old exposure."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run_size_scenario(out: Path, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Exercise only synthetic windows and files, retaining actual native observations."""
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    import hashlib
    import threading
    import time
    from dataclasses import replace
    from datetime import UTC, datetime
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
    from PySide6.QtGui import QColor, QFont, QPalette, QRawFont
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
    journal = out / "journal"
    journal.mkdir()
    settings = Settings(
        journal_dir=journal,
        data_dir=out / "data",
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
    main_thread = threading.get_ident()
    windows, engines, gates, held = [], [], [], []
    pictures, states, calls, deliveries, qt_errors = {}, [], [], [], []
    control = {"result": "actual", "gate": None}
    key = "settings-database-file-size"
    reading = "Lecture de la taille…" if language == "fr" else "Reading file size…"
    unavailable = "Taille indisponible" if language == "fr" else "File size unavailable"
    missing = "Fichier introuvable" if language == "fr" else "File not found"
    large = 9007199254740993
    large_text = (
        "9\u202f007\u202f199\u202f254\u202f740\u202f993 octets" if language == "fr" else "9,007,199,254,740,993 bytes"
    )

    def wait_for(predicate):
        deadline = time.monotonic() + 10
        while not predicate():
            assert time.monotonic() < deadline, "The observed local file view did not complete"
            app.processEvents()
            QTest.qWait(5)
        app.processEvents()

    def gate():
        pair = (threading.Event(), threading.Event())
        gates.append(pair)
        return pair

    def barrier(window):
        ready = threading.Event()
        window._request_view("database-size-test-barrier", lambda: True, lambda _: ready.set())
        wait_for(ready.is_set)

    def make_window(*, background=True):
        engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: now)
        engines.append(engine)
        engine.set_ui_state("settings_section", "discord")
        window = qt.MainWindow(engine, settings, background_views=background)
        windows.append(window)
        window.timer.stop()
        window.resize(width, 900)
        window.show()
        app.processEvents()
        if background:
            barrier(window)
        return window

    def expose(window, result, *, hold=None):
        control.update(result=result, gate=hold)
        window.show_settings("application")
        window.show_data_settings()
        serial = window._database_file_size_serial
        if hold is None:
            wait_for(lambda: window._database_file_size_receipt is not None)
        return serial

    def picture(window, name):
        app.processEvents()
        value = window.database_file_size_value
        geometry = {}
        for label, widget in (("value", value), ("note", window.database_file_size_note)):
            point = widget.mapTo(window, QPoint(0, 0))
            assert window.rect().contains(point) and window.rect().contains(point + widget.rect().bottomRight())
            assert QRawFont.fromFont(widget.font()).familyName() == "Segoe UI"
            geometry[label] = [point.x(), point.y(), widget.width(), widget.height()]
        scroll = window.settings_page.scrolls["data"]
        assert scroll.horizontalScrollBar().maximum() == scroll.verticalScrollBar().maximum() == 0
        path = out / f"{name}.png"
        assert window.grab().save(str(path))
        pictures[name] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "geometry": geometry,
            "text": value.text(),
            "note": window.database_file_size_note.text(),
            "value_focus": value.hasFocus(),
            "font": QRawFont.fromFont(value.font()).familyName(),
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
            original = engine.database_file_size

            def read():
                requested, hold = control["result"], control["gate"]
                result = original() if requested == "actual" else requested
                if type(result) is dict:
                    result = {"path": str(engine.settings.db_path), **result}
                calls.append({"thread": threading.get_ident(), "actual": requested == "actual", "result": result})
                if hold is not None:
                    hold[0].set()
                    assert hold[1].wait(10), "Synthetic file-size gate was not released"
                if isinstance(result, Exception):
                    raise result
                return result

            engine.database_file_size = read

            def observe(kind, payload):
                if kind == "view:" + key:
                    deliveries.append({"payload": payload, "painted": window.database_file_size_value.text()})

            window.bridge.event.connect(observe)
            assert not calls
            states.append("hidden_no_read")
            first = gate()
            expose(window, "actual", hold=first)
            wait_for(first[0].is_set)
            assert window.database_file_size_value.text() == reading
            assert window.data_folder_button.hasFocus()
            QTest.keyClick(window.data_folder_button, Qt.Key.Key_Backtab)
            assert window.database_file_size_value.hasFocus()
            picture(window, "reading")
            first[1].set()
            wait_for(lambda: window._database_file_size_receipt is not None)
            assert window._database_file_size_receipt["status"] == "received"
            assert calls[0]["actual"] and calls[0]["result"]["status"] == "received"
            assert calls[0]["thread"] != main_thread and window.database_file_size_value.hasFocus()
            states.extend(["reading", "real_worker_metadata", "receipt_keeps_focus"])
            expose(window, {"status": "received", "size_bytes": large})
            value = window.database_file_size_value
            assert value.text() == large_text and window.data_folder_button.hasFocus()
            QTest.keyClick(window.data_folder_button, Qt.Key.Key_Backtab)
            assert value.hasFocus()
            QTest.keyClick(value, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClick(value, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            assert app.clipboard().text() == large_text
            picture(window, "measured")
            QTest.keyClick(value, Qt.Key.Key_Tab)
            assert window.data_folder_button.hasFocus()
            count = len(calls)
            window._sync_database_file_size_visibility()
            window.show_data_settings()
            barrier(window)
            assert len(calls) == count
            states.extend(["exact_large_integer", "native_copy_and_tab", "one_read_per_exposure"])

            if full:
                for number, fr, en in ((0, "0 octet", "0 bytes"), (1, "1 octet", "1 byte"), (2, "2 octets", "2 bytes")):
                    expose(window, {"status": "received", "size_bytes": number})
                    assert value.text() == (fr if language == "fr" else en)
                states.append("zero_one_two_plurals")
                log_calls = []
                with patch.object(qt.log, "exception", lambda *args, **kwargs: log_calls.append(args)):
                    for result, expected in (
                        ({"status": "missing", "size_bytes": None}, missing),
                        ({"status": "unavailable", "size_bytes": None}, unavailable),
                        ({"status": "received", "size_bytes": True}, unavailable),
                        ({"status": "received", "size_bytes": -1}, unavailable),
                        ({"status": "received", "size_bytes": 1.5}, unavailable),
                        ({"status": "unknown", "size_bytes": None}, unavailable),
                        (None, unavailable),
                        (RuntimeError("PRIVATE_SYNTHETIC_EXCEPTION"), unavailable),
                    ):
                        expose(window, result)
                        assert value.text() == expected
                    assert not log_calls
                states.append("missing_unavailable_malformed_and_private_error")
                current = window._appliers[key]
                owner, path = window._database_file_size_exposure
                ticket = {"serial": window._database_file_size_serial, "owner": owner, "path": path}
                for foreign in (
                    {},
                    {**ticket, "serial": True},
                    {**ticket, "serial": ticket["serial"] - 1},
                    {**ticket, "path": "foreign"},
                    {**ticket, "owner": (0, 0)},
                ):
                    before = value.text()
                    current({**foreign, "status": "received", "size_bytes": 1})
                    assert value.text() == before
                current({**ticket, "status": "received", "size_bytes": 0})
                assert value.text() == ("0 octet" if language == "fr" else "0 bytes")
                current({**ticket, "status": "received", "size_bytes": False})
                assert value.text() == unavailable
                states.append("foreign_ticket_ignored_current_bad_value_unavailable")

                translated = gate()
                expose(window, {"status": "received", "size_bytes": 2}, hold=translated)
                wait_for(translated[0].is_set)
                before = len(calls)
                i18n.install("en" if language == "fr" else "fr")
                translated[1].set()
                wait_for(lambda: window._database_file_size_receipt is not None)
                assert value.text() == ("2 bytes" if language == "fr" else "2 octets")
                assert len(calls) == before
                i18n.install(language)
                states.append("format_uses_receipt_language")

                old = gate()
                old_serial = expose(window, {"status": "received", "size_bytes": 1}, hold=old)
                wait_for(old[0].is_set)
                old_callback = window._appliers[key]
                new_serial = expose(window, {"status": "received", "size_bytes": 2}, hold=gate())
                new_hold = control["gate"]
                assert window._appliers[key] is not old_callback
                old[1].set()
                wait_for(new_hold[0].is_set)
                wait_for(lambda: any(row["payload"]["serial"] == old_serial for row in deliveries))
                assert value.text() == reading
                assert all(row["painted"] == reading for row in deliveries if row["payload"]["serial"] == old_serial)
                new_hold[1].set()
                wait_for(lambda: window._database_file_size_receipt is not None)
                assert window._database_file_size_receipt["serial"] == new_serial
                assert value.text() == ("2 octets" if language == "fr" else "2 bytes")
                states.append("real_old_delivery_rejected_by_latest_callback")

                for departure in ("section", "tab", "hide", "close", "quit"):
                    held_read = gate()
                    serial = expose(window, {"status": "received", "size_bytes": 1}, hold=held_read)
                    wait_for(held_read[0].is_set)
                    if departure == "section":
                        window.show_settings("application")
                    elif departure == "tab":
                        window.tabs.setCurrentIndex(0)
                    elif departure == "hide":
                        window.hide()
                    elif departure == "close":
                        window.close()
                    else:
                        window.quit()
                    before = value.text()
                    held_read[1].set()
                    wait_for(lambda serial=serial: any(row["payload"]["serial"] == serial for row in deliveries))
                    assert value.text() == before and window._database_file_size_receipt is None
                    window.quitting = False
                    window.show()
                    app.processEvents()
                    window.show_settings("application")
                    barrier(window)
                    states.append("reject_after_" + departure)

                for changed in ("engine", "path"):
                    changing = gate()
                    serial = expose(window, {"status": "received", "size_bytes": 1}, hold=changing)
                    wait_for(changing[0].is_set)
                    owned_settings = engine.settings
                    if changed == "engine":
                        other = engine_module.AppEngine(
                            settings, enable_journal=False, enable_eddn=False, clock=lambda: now
                        )
                        engines.append(other)
                        window.engine = other
                    else:
                        engine.settings = replace(settings, data_dir=out / "foreign-base")
                    before = value.text()
                    changing[1].set()
                    wait_for(lambda serial=serial: any(row["payload"]["serial"] == serial for row in deliveries))
                    assert value.text() == before and window._database_file_size_receipt is None
                    window.engine = engine
                    engine.settings = owned_settings
                    window._sync_database_file_size_visibility(hidden=True)
                    window.show_settings("application")
                    states.append("reject_changed_" + changed)

                foreign = gate()
                serial = expose(window, {"status": "received", "size_bytes": 1, "path": "foreign-path"}, hold=foreign)
                wait_for(foreign[0].is_set)
                foreign[1].set()
                wait_for(lambda: any(row["payload"]["serial"] == serial for row in deliveries))
                assert value.text() == reading and window._database_file_size_receipt is None
                states.append("actual_returned_path_is_not_overwritten")

                stopping = gate()
                serial = expose(window, {"status": "received", "size_bytes": 1}, hold=stopping)
                wait_for(stopping[0].is_set)
                original_stop = window.views.stop

                def stop():
                    assert window._database_file_size_stopping
                    stopping[1].set()
                    original_stop()

                with patch.object(window.views, "stop", stop):
                    window.stop_views()
                assert window.views is not None and not window.views._thread.is_alive()
                wait_for(lambda: any(row["payload"]["serial"] == serial for row in deliveries))
                before = len(calls)
                window.show_settings("application")
                window.show_data_settings()
                assert len(calls) == before and key not in window.views._pending
                assert window._database_file_size_receipt is None
                states.append("stop_before_joins_and_no_post_stop_request")

                without = make_window(background=False)
                no_worker_calls = []
                without.engine.database_file_size = lambda: no_worker_calls.append(True)
                without.show_data_settings()
                assert without.database_file_size_value.text() == unavailable
                assert not no_worker_calls and key not in without._appliers
                states.append("no_worker_never_reads_inline")

            assert not qt_errors
            assert engine.settings_view() == configuration
            assert all(row["thread"] != main_thread for row in calls)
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
                writes = getattr(engine._writes, "_thread", None)
                if isinstance(writes, threading.Thread):
                    held.append(writes)
                engine.stop()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            i18n.install("fr")
    assert held and all(not thread.is_alive() for thread in held)
    assert not qt_errors and not list(journal.iterdir())
    with db.connect_readonly(settings.db_path) as connection:
        assert connection.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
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
        "scope": "Synthetic Data-section field, local focus and owned view worker only; no global Main I/O or OS visibility claim.",
    }
    (out / "receipt.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    return result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_local_file_size_exposure_and_focus_in_owned_child(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_settings_database_file_size import run_size_scenario;"
        "run_size_scenario(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,full=True)"
    )
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-B", "-c", code, str(root), str(tmp_path / "file-size"), language],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    receipt = json.loads((tmp_path / "file-size/receipt.json").read_text("utf8"))
    assert receipt["passed"] and len(receipt["images"]) == 2 and receipt["full_prototype_states"]
