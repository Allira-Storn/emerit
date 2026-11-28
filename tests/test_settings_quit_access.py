# SPDX-License-Identifier: GPL-3.0-or-later
"""Application access delegates to the real, owned run_ui shutdown path."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run_quit_scenario(out: Path, *, language: str, width: int, dark: bool, gesture: str) -> dict:
    """Run one isolated event loop; success requires a native button action."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_QPA_FONTDIR"] = "C:/Windows/Fonts"
    os.environ["EMERIT_ENV_FILE"] = ""
    import hashlib
    import threading
    from datetime import UTC, datetime
    from unittest.mock import patch

    from PySide6.QtCore import QPoint, Qt, QTimer
    from PySide6.QtGui import QColor, QFont, QPalette, QRawFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit import __version__, collector
    from emerit.app import engine as engine_module
    from emerit.app import live, lock, qt
    from emerit.config import Settings
    from emerit.storage import db, repo
    from tests.conftest import write_journal
    from tests.test_trials import journey

    assert language in {"fr", "en"} and width in {944, 1520, 1920}
    assert gesture in {"click", "keyboard", "close", "close_no_tray"}
    assert Path(qt.__file__).resolve() == Path(__file__).resolve().parents[1] / "src/emerit/app/qt.py"
    out.mkdir(parents=True, exist_ok=False)
    journal = out / "journal"
    journal.mkdir()
    journal_file = write_journal(journal, "Journal.2026-09-14T175900.01.log", journey())

    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    before_journal = sha(journal_file)
    settings = Settings(
        journal_dir=journal,
        data_dir=out / "data",
        offline_mode=True,
        jobs_enabled=False,
        update_check=False,
        eddn_enabled=False,
        journal_poll_seconds=0.01,
        power="Arissa Lavigny-Duval",
        reference_system="Kamadhenu",
    )
    now = datetime(2026, 9, 14, 20, tzinfo=UTC)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    app = QApplication.instance() or QApplication([])
    app.setFont(QFont("Segoe UI", 9))
    app.setStyle("Fusion")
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
    events, errors, held_threads, windows = [], [], [], []
    original_engine, original_window = qt.AppEngine, qt.MainWindow
    result = {"language": language, "width": width, "dark": dark, "gesture": gesture, "clicked": 0}

    def retain(name, obj):
        thread = obj if isinstance(obj, threading.Thread) else getattr(obj, "_thread", None)
        if thread is not None and all(thread is not old for _, old in held_threads):
            held_threads.append((name, thread))

    class ObservedEngine(original_engine):
        def stop(self):
            events.append("engine.stop.enter")
            retain("writer", self.writer)
            retain("window-writes", self._writes)
            for index, thread in enumerate(self.threads):
                retain(f"collector-{index}", thread)
            value = super().stop()
            events.append("engine.stop.return")
            return value

    class ObservedWindow(original_window):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            windows.append(self)
            app.aboutToQuit.connect(lambda: events.append("aboutToQuit"))
            QTimer.singleShot(0, self.exercise)

        def save_before_quit(self):
            events.append("save_before_quit.enter")
            value = super().save_before_quit()
            events.append("save_before_quit.return")
            return value

        def stop_views(self):
            events.append("stop_views.enter")
            assert not self.timer.isActive()
            for name in ("views", "merits_views", "ground_views"):
                worker = getattr(self, name)
                assert worker is not None
                retain(name, worker)
            value = super().stop_views()
            events.append("stop_views.return")
            return value

        def exercise(self):
            try:
                self.resize(width, 900)
                self.show_settings("application")
                self.settings_page.ensureWidgetVisible(self.quit_application_button)
                app.processEvents()
                heartbeat = lock.read_heartbeat(settings.data_dir)
                assert heartbeat is not None and heartbeat["pid"] == os.getpid() and heartbeat["role"] == "app"
                assert self.engine.collecting and self.engine.writer is not None
                assert self.pending_installer is None
                result["heartbeat_before"] = heartbeat
                button = self.quit_application_button
                expected = "Quitter (arrête la collecte)" if language == "fr" else "Quit (stops the collection)"
                assert button.text() == expected and button.isVisible() and button.isEnabled()
                self.about_button.setFocus()
                QTest.keyClick(self.about_button, Qt.Key.Key_Tab)
                app.processEvents()
                assert button.hasFocus()
                point = button.mapTo(self, QPoint(0, 0))
                assert self.rect().contains(point) and self.rect().contains(point + button.rect().bottomRight())
                assert self.settings_page.scrolls["application"].horizontalScrollBar().maximum() == 0
                font = QRawFont.fromFont(button.font())
                assert font.familyName() == "Segoe UI"
                assert all(font.supportsCharacter(ord(char)) for char in expected if not char.isspace())
                picture = out / "application_focus.png"
                assert self.grab().save(str(picture))
                result.update(
                    text=button.text(),
                    about=self.about_button.text(),
                    focus_before=True,
                    geometry=[point.x(), point.y(), button.width(), button.height()],
                    image={"path": str(picture), "sha256": sha(picture)},
                    font=font.familyName(),
                )
                self.engine.set_ui_state("synthetic_quit_proof", "requested-before-native-quit")
                button.clicked.connect(lambda: result.__setitem__("clicked", result["clicked"] + 1))
                events.append("native.gesture")
                if gesture == "click":
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                elif gesture == "keyboard":
                    QTest.keyClick(button, Qt.Key.Key_Space)
                else:
                    if gesture == "close":
                        self.tray = type("SyntheticTray", (), {"showMessage": lambda *_args: None})()
                    else:
                        self.tray = None
                    result["clicked"] += 1
                    self.close()
                assert result["clicked"] == 1 and self.quitting
                events.append("native.return")
            except BaseException as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
                app.exit(1)  # Failure only; a successful exit must come from the native button.

    def exception_hook(kind, exc, _traceback):
        errors.append(f"{kind.__name__}: {exc}")
        app.exit(1)

    with (
        patch.object(engine_module, "datetime", Frozen),
        patch.object(live, "datetime", Frozen),
        patch.object(lock, "datetime", Frozen),
        patch.object(qt, "datetime", Frozen),
        patch.object(qt, "AppEngine", ObservedEngine),
        patch.object(qt, "MainWindow", ObservedWindow),
        patch.object(sys, "excepthook", exception_hook),
    ):
        collector.prepare_database(settings)
        with db.connect(settings.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            repo.set_meta(connection, "ui:welcomed", __version__)
            repo.set_meta(connection, "ui:language", language)
            connection.execute("COMMIT")
        code = qt.run_ui(settings, enable_eddn=False, enable_journal=True, smoke=None, chosen_journal_dir=False)
    assert code == 0 and errors == [] and result["clicked"] == 1
    assert events in (
        [
            "native.gesture",
            "native.return",
            "aboutToQuit",
            "save_before_quit.enter",
            "save_before_quit.return",
            "stop_views.enter",
            "stop_views.return",
            "engine.stop.enter",
            "engine.stop.return",
        ],
        [
            "native.gesture",
            "aboutToQuit",
            "save_before_quit.enter",
            "save_before_quit.return",
            "native.return",
            "stop_views.enter",
            "stop_views.return",
            "engine.stop.enter",
            "engine.stop.return",
        ],
    )
    assert len(windows) == 1 and windows[0].listener not in windows[0].engine.listeners
    assert not windows[0].timer.isActive() and not windows[0]._back_filter_installed
    assert held_threads and all(not thread.is_alive() for _, thread in held_threads)
    assert not (settings.data_dir / "collector.lock").exists()
    assert sha(journal_file) == before_journal
    with db.connect_readonly(settings.db_path) as connection:
        assert repo.get_meta(connection, "ui:synthetic_quit_proof") == "requested-before-native-quit"
        assert connection.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    result.update(
        passed=True,
        events=events,
        source_requests=0,
        journal_unchanged=True,
        lock_released=True,
        threads=[{"name": name, "alive": thread.is_alive()} for name, thread in held_threads],
        run_ui_return=code,
        errors=errors,
        scope="Local Application quit access and owned synthetic shutdown only",
    )
    (out / "receipt.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    return result


@pytest.mark.parametrize(
    "language,gesture", [("fr", "click"), ("en", "keyboard"), ("fr", "close"), ("en", "close_no_tray")]
)
def test_application_quit_traverses_real_run_ui_in_an_owned_child(tmp_path, language, gesture):
    root = Path(__file__).resolve().parents[1]
    out = tmp_path / "native-quit"
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_settings_quit_access import run_quit_scenario;"
        "run_quit_scenario(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,gesture=sys.argv[4])"
    )
    process = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, str(root), str(out), language, gesture],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    receipt = json.loads((out / "receipt.json").read_text("utf8"))
    assert receipt["passed"] and receipt["clicked"] == 1 and receipt["lock_released"]
