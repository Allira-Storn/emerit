# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the existing SeedDialog commands with owned synthetic workers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run_native_cancel_case(out: Path, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Receive visible cancellation and retry; no download or installation is performed."""
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    import hashlib
    import queue
    import threading
    import time
    from contextlib import ExitStack, closing
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt, QtMsgType, qInstallMessageHandler
    from PySide6.QtGui import QAccessible, QColor, QFont, QPalette, QRawFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QLabel

    from emerit import i18n, seed
    from emerit.app import welcome_qt
    from emerit.config import Settings
    from emerit.storage import db, schema

    assert language in {"fr", "en"} and width in {944, 1520, 1920}
    root = Path(__file__).resolve().parents[1]
    assert Path(welcome_qt.__file__).resolve() == root / "src/emerit/app/welcome_qt.py"
    assert Path(seed.__file__).resolve() == root / "src/emerit/seed.py"
    out.mkdir(parents=True, exist_ok=False)
    settings = Settings(
        journal_dir=out / "empty synthetic journals",
        data_dir=out / "data &é",
        seed_url="https://allira.space/synthetic/seed.json",
        jobs_enabled=False,
        offline_mode=False,
        update_check=False,
        eddn_enabled=False,
    )
    settings.journal_dir.mkdir()
    with closing(db.connect(settings.db_path)) as conn:
        schema.initialize(conn)

    app = QApplication.instance() or QApplication([])
    app.setFont(QFont("Segoe UI", 9))
    assert QRawFont.fromFont(app.font()).isValid()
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
    text = {
        "fr": {
            "download": "Télécharger",
            "skip": "Sans",
            "cancel": "Annuler",
            "pending": "annulation…",
            "reading": "lecture du manifeste…",
            "continue": "Continuer sans",
            "error": "échec : SYNTHETIC_DOWNLOAD_FAILURE",
            "progress": (
                "téléchargement : 13 Mo / 50 Mo",
                "téléchargement : 19 Mo",
                "installation : 33 Mo / 80 Mo",
                "installation : 22 Mo",
                "installation : 91 Mo / 80 Mo",
            ),
        },
        "en": {
            "download": "Download",
            "skip": "Skip",
            "cancel": "Cancel",
            "pending": "cancelling…",
            "reading": "reading the manifest…",
            "continue": "Continue without",
            "error": "failed: SYNTHETIC_DOWNLOAD_FAILURE",
            "progress": (
                "download: 13 MB / 50 MB",
                "download: 19 MB",
                "installation: 33 MB / 80 MB",
                "installation: 22 MB",
                "installation: 91 MB / 80 MB",
            ),
        },
    }[language]
    ui_thread = threading.get_ident()
    dialogs, attempts, held, finished, clients, pictures, states = [], [], [], [], [], {}, []
    qt_errors, qt_warnings = [], []

    def qt_message(kind, _context, message):
        (qt_errors if kind in {QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg} else qt_warnings).append(message)

    def no_network(*_args, **_kwargs):
        clients.append(True)
        raise AssertionError("The owned synthetic worker must never construct an HTTP client")

    def synthetic_fetch(_settings, _url, *, progress, force, automatic_offer):
        commands = queue.Queue()
        attempts.append((threading.get_ident(), force, automatic_offer, commands))
        while True:
            command = commands.get(timeout=10)
            if command == "fail":
                raise seed.SeedError("SYNTHETIC_DOWNLOAD_FAILURE")
            progress(*command)

    def settle():
        for _ in range(4):
            app.processEvents()

    def wait_for(predicate):
        until = time.monotonic() + 10
        while not predicate():
            assert time.monotonic() < until, "The owned synthetic worker did not reach the expected state"
            app.processEvents()
            QTest.qWait(5)
        settle()

    def fit(dialog):
        for label in dialog.findChildren(QLabel):
            if not label.text():
                continue
            area = label.contentsRect()
            needed = label.fontMetrics().boundingRect(
                QRect(0, 0, area.width(), 10000), Qt.TextFlag.TextWordWrap, label.text()
            )
            assert needed.height() <= area.height() + 2 and dialog.rect().contains(label.geometry())
        for button in (dialog.download, dialog.skip):
            rect = QRect(button.mapTo(dialog, QPoint(0, 0)), button.size())
            assert dialog.rect().contains(rect) and dialog.status.geometry().bottom() < rect.top()

    def capture(dialog, name):
        settle()
        fit(dialog)
        accessible = QAccessible.queryAccessibleInterface(dialog.status)
        assert accessible is not None and accessible.role() == QAccessible.Role.StaticText
        assert accessible.text(QAccessible.Text.Name) == dialog.status.text()
        action = QAccessible.queryAccessibleInterface(dialog.skip)
        assert action is not None and action.text(QAccessible.Text.Name) == dialog.skip.text()
        path = out / (name + ".png")
        assert dialog.grab().save(str(path))
        pictures[name] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "text": dialog.status.text(),
            "action": dialog.skip.text(),
            "action_enabled": dialog.skip.isEnabled(),
            "download_enabled": dialog.download.isEnabled(),
            "accessible_name": accessible.text(QAccessible.Text.Name),
            "accessible_role": "StaticText",
            "geometry": {
                "dialog": [dialog.width(), dialog.height()],
                "status": list(dialog.status.geometry().getRect()),
            },
            "font": dialog.status.font().family(),
        }

    def new_dialog():
        dialog = welcome_qt.SeedDialog(settings)
        dialogs.append(dialog)
        dialog.finished.connect(lambda result: finished.append(result))
        dialog.resize(width, 280)
        dialog.show()
        settle()
        assert dialog.skip.text() == text["skip"] and dialog.skip.isEnabled()
        assert dialog.download.text() == text["download"] and dialog.download.isEnabled()
        dialog.download.setFocus(Qt.FocusReason.TabFocusReason)
        settle()
        assert dialog.download.hasFocus()
        return dialog

    def start(dialog, *, keyboard=False):
        count = len(attempts)
        if keyboard:
            QTest.keyClick(dialog.download, Qt.Key.Key_Space)
        else:
            QTest.mouseClick(dialog.download, Qt.MouseButton.LeftButton)
        wait_for(lambda: len(attempts) == count + 1)
        assert dialog._thread is not None and dialog._thread.is_alive()
        held.append(dialog._thread)
        assert not dialog.download.isEnabled() and dialog.skip.isEnabled()
        assert dialog.skip.text() == text["cancel"] and dialog.skip.hasFocus()
        assert dialog.error is None and not dialog.cancelled and dialog._state == ("", 0, None)
        assert dialog.status.text() == text["reading"] and dialog.bar.isVisible()
        assert (dialog.bar.minimum(), dialog.bar.maximum()) == (0, 100)
        original = dialog._thread
        dialog.start()
        assert dialog._thread is original and len(attempts) == count + 1 and not dialog.cancelled
        return attempts[-1][3]

    def emit(dialog, commands, value, expected, bar):
        commands.put(value)
        wait_for(lambda: dialog._state == value)
        dialog._poll()
        assert dialog.status.text() == expected
        assert (dialog.bar.minimum(), dialog.bar.maximum()) == bar[:2]
        if bar[1]:
            assert dialog.bar.value() == bar[2]

    def cancel_and_receive(dialog, commands, *, keyboard=False, photograph=False):
        prior_finished, prior_attempts = len(finished), len(attempts)
        original = dialog._thread
        if keyboard:
            QTest.keyClick(dialog.skip, Qt.Key.Key_Space)
        else:
            QTest.mouseClick(dialog.skip, Qt.MouseButton.LeftButton)
        assert dialog.cancelled and dialog.status.text() == text["pending"]
        assert not dialog.skip.isEnabled() and not dialog.download.isEnabled()
        for _ in range(4):
            dialog.start()
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            dialog._poll()
            settle()
            assert dialog.isVisible() and dialog._thread is original and original.is_alive()
            assert dialog.cancelled and dialog.status.text() == text["pending"]
            assert len(finished) == prior_finished and len(attempts) == prior_attempts
        if photograph:
            capture(dialog, "cancelling")
        commands.put(("download", 14_000_000, 50_000_000))
        wait_for(lambda: not original.is_alive())
        original.join(1)
        if dialog.isVisible():
            dialog._poll()
        assert not dialog.isVisible() and dialog.result() == QDialog.DialogCode.Rejected
        assert len(finished) == prior_finished + 1

    previous_handler = qInstallMessageHandler(qt_message)
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(seed, "now_iso", lambda: "2026-09-14T20:00:00Z"))
            stack.enter_context(patch.object(seed, "HttpClient", no_network))
            stack.enter_context(patch.object(seed, "fetch", synthetic_fetch))
            dialog = new_dialog()
            commands = start(dialog, keyboard=full)
            emit(dialog, commands, ("download", 12_600_000, 50_000_000), text["progress"][0], (0, 100, 25))
            capture(dialog, "working")
            if full:
                for value, expected, bar in (
                    (("download", 18_600_000, None), text["progress"][1], (0, 0)),
                    (("install", 32_600_000, 80_000_000), text["progress"][2], (0, 100, 40)),
                    (("install", 21_600_000, None), text["progress"][3], (0, 0)),
                    (("install", 90_600_000, 80_000_000), text["progress"][4], (0, 100, 100)),
                ):
                    emit(dialog, commands, value, expected, bar)
                dialog.resize(560, 360)
                settle()
                fit(dialog)
                dialog.resize(width, 280)
                settle()
                states.extend(["four_whole_progress_forms_and_clamp_unchanged", "minimum_width_560_fits"])
            cancel_and_receive(dialog, commands, photograph=True)
            states.extend(
                [
                    "visible_cancel_action_and_local_focus_transfer",
                    "repeated_start_has_one_owned_worker",
                    "pending_cancellation_survives_old_progress_and_repeated_reject",
                    "no_early_close_before_owned_thread_ends",
                ]
            )
            failed = new_dialog()
            commands = start(failed)
            emit(failed, commands, ("install", 32_600_000, 80_000_000), text["progress"][2], (0, 100, 40))
            commands.put("fail")
            wait_for(lambda: failed.download.isEnabled())
            assert failed._thread is not None and not failed._thread.is_alive()
            failed._thread.join(1)
            assert failed.status.text() == text["error"] and failed.skip.text() == text["continue"]
            assert failed.skip.isEnabled() and not failed.bar.isVisible()
            capture(failed, "error")
            states.append("failure_actions_are_visible_and_reachable")
            if full:
                failed.download.setFocus(Qt.FocusReason.TabFocusReason)
                settle()
                commands = start(failed, keyboard=True)
                emit(failed, commands, ("download", 12_600_000, 50_000_000), text["progress"][0], (0, 100, 25))
                cancel_and_receive(failed, commands, keyboard=True)
                states.extend(["retry_clears_prior_error_and_progress", "keyboard_cancel_waits_for_real_thread_end"])
            else:
                QTest.mouseClick(failed.skip, Qt.MouseButton.LeftButton)
                assert not failed.isVisible() and failed.result() == QDialog.DialogCode.Rejected
            states.append("automatic_fetch_flags_remain_explicit")
    finally:
        for _ident, _force, _automatic, commands in attempts:
            commands.put("fail")
        for dialog in reversed(dialogs):
            if dialog._thread is not None:
                dialog._thread.join(2)
            dialog.timer.stop()
            dialog.close()
            dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        settle()
        i18n.install("fr")
        qInstallMessageHandler(previous_handler)
    assert held and all(not thread.is_alive() for thread in held) and not qt_errors and not clients
    assert attempts and all(
        ident != ui_thread and force is True and automatic is True for ident, force, automatic, _ in attempts
    )
    with closing(db.connect_readonly(settings.db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM meta WHERE key='seed:declined'").fetchone()[0] == 0
    result = {
        "passed": True,
        "language": language,
        "width": width,
        "dark": dark,
        "full_prototype_states": full,
        "states": states,
        "images": pictures,
        "threads_terminated": True,
        "all_fetches_off_ui": True,
        "source_requests": 0,
        "qt_warnings": qt_warnings,
        "scope": "Owned SeedDialog synthetic progress/cancel/error/retry only; no actual download, exchange, global Main I/O, OS focus/palette or whole onboarding certificate.",
    }
    (out / "receipt.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_seed_dialog_cancel_in_owned_child(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_seed_dialog_cancel_qt import run_native_cancel_case;"
        "run_native_cancel_case(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,full=True)"
    )
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-B", "-c", code, str(root), str(tmp_path / "seed-cancel"), language],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    receipt = json.loads((tmp_path / "seed-cancel/receipt.json").read_text(encoding="utf-8"))
    assert receipt["passed"] and receipt["threads_terminated"] and receipt["source_requests"] == 0
    assert receipt["all_fetches_off_ui"] and set(receipt["images"]) == {"working", "cancelling", "error"}
