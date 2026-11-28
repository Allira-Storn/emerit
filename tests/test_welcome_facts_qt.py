# SPDX-License-Identifier: GPL-3.0-or-later
"""Receive the existing Welcome form's facts and commands in an owned child."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run_native_welcome_case(out: Path, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Exercise admitted status reception; images never prefill the product labels."""
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    import hashlib
    import socket
    from contextlib import ExitStack, closing
    from dataclasses import replace
    from datetime import UTC, datetime
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt, QtMsgType, qInstallMessageHandler
    from PySide6.QtGui import QAccessible, QColor, QFont, QPalette, QRawFont, QTextOption
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel

    from emerit import __version__, i18n, seed
    from emerit.app import engine as engine_module
    from emerit.app import welcome_qt
    from emerit.app.engine import AppEngine
    from emerit.config import Settings
    from emerit.storage import db, repo

    assert language in {"fr", "en"} and width in {944, 1520, 1920}
    root = Path(__file__).resolve().parents[1]
    assert Path(welcome_qt.__file__).resolve() == root / "src/emerit/app/welcome_qt.py"
    assert Path(engine_module.__file__).resolve() == root / "src/emerit/app/engine.py"
    out.mkdir(parents=True, exist_ok=False)
    fixed = datetime(2026, 9, 14, 20, tzinfo=UTC)
    power, changed_power = "Aisling Duval", "Zemina Torval"
    settings = Settings(
        journal_dir=out / "empty synthetic journals",
        data_dir=out / "data &é",
        power=power,
        jobs_enabled=False,
        offline_mode=True,
        update_check=False,
        eddn_enabled=False,
    )
    settings.journal_dir.mkdir()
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
    words = {
        "fr": {
            "enabled": "Lecture activée pour cette session",
            "off": "Lecture désactivée pour cette session",
            "missing": "Dossier des journaux introuvable",
            "other": "Un autre Emerit collecte déjà : cette fenêtre ne lit pas les journaux",
            "unknown": "État de lecture inconnu",
            "selected": "Puissance présélectionnée : Aisling Duval",
            "unselected": "Aucune puissance présélectionnée : choisis-la",
            "begin": "Commencer",
            "later": "Plus tard",
            "data": "Données",
        },
        "en": {
            "enabled": "Journal reading enabled for this session",
            "off": "Journal reading disabled for this session",
            "missing": "Journal folder not found",
            "other": "Another Emerit is already collecting: this window does not read journals",
            "unknown": "Journal reading status unknown",
            "selected": "Preselected power: Aisling Duval",
            "unselected": "No power preselected: choose one",
            "begin": "Start",
            "later": "Later",
            "data": "Data",
        },
    }[language]
    dialogs, states, calls, clients, pictures, qt_errors, qt_warnings = [], [], [], [], {}, [], []
    engine = None
    owned_threads = []
    foreign_path = False

    def no_acquisition(*_args, **_kwargs):
        raise AssertionError("Welcome facts never use a legacy scan, health or fallback reader")

    def no_network(*_args, **_kwargs):
        clients.append(True)
        raise AssertionError("The synthetic Welcome scenario never uses the network")

    def qt_message(kind, _context, message):
        (qt_errors if kind in {QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg} else qt_warnings).append(message)

    def settle():
        for _ in range(4):
            app.processEvents()

    def data_document(dialog):
        value = dialog.data_value
        expected = str(engine.settings.data_dir)
        assert value.toPlainText() == expected and value.isReadOnly()
        assert value.focusPolicy() == Qt.FocusPolicy.NoFocus and value.tabChangesFocus()
        assert value.wordWrapMode() == QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
        assert value.accessibleName() == words["data"]
        accessible = QAccessible.queryAccessibleInterface(value)
        assert accessible is not None and accessible.text(QAccessible.Text.Name) == words["data"]
        assert accessible.state().readOnly
        assert accessible.text(QAccessible.Text.Value) == expected
        document, viewport = value.document(), value.viewport()
        size = document.documentLayout().documentSize()
        assert size.height() <= viewport.height() + 2 and size.width() <= viewport.width() + 2
        assert value.horizontalScrollBar().maximum() == value.verticalScrollBar().maximum() == 0
        lines = []
        block = document.begin()
        while block.isValid():
            layout = block.layout()
            for index in range(layout.lineCount()):
                line = layout.lineAt(index)
                rect = line.rect().translated(layout.position())
                assert line.naturalTextWidth() <= line.width() + 2
                assert rect.left() >= -2 and rect.top() >= -2
                assert rect.right() <= viewport.width() + 2 and rect.bottom() <= viewport.height() + 2
                lines.append([rect.x(), rect.y(), rect.width(), rect.height(), line.naturalTextWidth()])
            block = block.next()
        assert lines
        value.selectAll()
        value.copy()
        assert app.clipboard().text() == expected
        QTest.keyClicks(value, "must not be written")
        assert value.toPlainText() == expected
        cursor = value.textCursor()
        cursor.clearSelection()
        value.setTextCursor(cursor)
        return {
            "text": expected,
            "read_only": True,
            "no_focus": True,
            "copy_exact": True,
            "accessible_name": accessible.text(QAccessible.Text.Name),
            "accessible_read_only": accessible.state().readOnly,
            "accessible_value": accessible.text(QAccessible.Text.Value),
            "document": [size.width(), size.height()],
            "viewport": [viewport.width(), viewport.height()],
            "lines": lines,
        }

    def fit(dialog):
        rectangles = []
        for label in dialog.findChildren(QLabel):
            if not label.text():
                continue
            area = label.contentsRect()
            flags = Qt.TextFlag.TextWordWrap if label.wordWrap() else Qt.TextFlag.TextSingleLine
            needed = label.fontMetrics().boundingRect(QRect(0, 0, area.width(), 10000), flags, label.text())
            assert needed.height() <= area.height() + 2 and needed.width() <= area.width() + 2
            rect = QRect(label.mapTo(dialog, QPoint(0, 0)), label.size())
            assert dialog.rect().contains(rect)
            assert all(not rect.intersects(previous) for previous in rectangles)
            rectangles.append(rect)
        data_info = data_document(dialog)
        data_rect = QRect(dialog.data_value.mapTo(dialog, QPoint(0, 0)), dialog.data_value.size())
        assert dialog.rect().contains(data_rect)
        assert all(not data_rect.intersects(previous) for previous in rectangles)
        for widget in (dialog.power_box, dialog.faction_edit, dialog.buttons):
            rect = QRect(widget.mapTo(dialog, QPoint(0, 0)), widget.size())
            assert dialog.rect().contains(rect)
            assert not rect.intersects(data_rect)
        assert dialog.journal_status_label.styleSheet() == ""
        return data_info

    def local_meta():
        with closing(db.connect_readonly(settings.db_path)) as conn:
            return [
                tuple(row) for row in conn.execute("SELECT typeof(key),key,typeof(value),value FROM meta ORDER BY key")
            ]

    def new_dialog(mode, *, selected=True):
        nonlocal foreign_path
        foreign_path = mode == "unknown"
        folder = settings.journal_dir if mode != "missing" else out / "missing synthetic journals"
        engine.settings = replace(
            settings, journal_dir=folder, power=power if selected else "SYNTHETIC_POWER_NOT_IN_OPTIONS"
        )
        engine.enable_journal = mode == "enabled"
        engine.other_collector = {"pid": 777, "role": "synthetic"} if mode == "other" else None
        prior = len(calls)
        with patch.object(Path, "glob", no_acquisition), patch.object(Path, "iterdir", no_acquisition):
            dialog = welcome_qt.WelcomeDialog(engine)
        dialogs.append(dialog)
        assert len(calls) == prior + 1
        dialog.resize(width, 500)
        dialog.show()
        settle()
        assert dialog.journal_status_label.text() == words[mode]
        assert dialog.power_hint_label.text() == words["selected" if selected else "unselected"]
        assert dialog.power_box.currentData() == (power if selected else "")
        assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).text() == words["begin"]
        assert dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel).text() == words["later"]
        assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled() is selected
        return dialog

    def capture(dialog, name):
        settle()
        data_info = fit(dialog)
        names = {}
        for label, key in ((dialog.journal_status_label, "status"), (dialog.power_hint_label, "power")):
            accessible = QAccessible.queryAccessibleInterface(label)
            assert accessible is not None and accessible.role() == QAccessible.Role.StaticText
            assert accessible.text(QAccessible.Text.Name) == label.text()
            names[key] = accessible.text(QAccessible.Text.Name)
        path = out / (name + ".png")
        assert dialog.grab().save(str(path))
        pictures[name] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "status": dialog.journal_status_label.text(),
            "power_hint": dialog.power_hint_label.text(),
            "selected_power": dialog.power_box.currentData(),
            "accessible_names": names,
            "accessible_role": "StaticText",
            "data_document": data_info,
            "geometry": {
                "dialog": [dialog.width(), dialog.height()],
                "status": list(dialog.journal_status_label.geometry().getRect()),
                "power_hint": list(dialog.power_hint_label.geometry().getRect()),
                "data": list(dialog.data_value.geometry().getRect()),
            },
            "font": dialog.journal_status_label.font().family(),
        }

    previous_handler = qInstallMessageHandler(qt_message)
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(repo, "now_iso", lambda: "2026-09-14T20:00:00Z"))
            stack.enter_context(patch.object(seed, "HttpClient", no_network))
            stack.enter_context(patch.object(socket, "socket", no_network))
            stack.enter_context(patch.object(socket, "create_connection", no_network))
            stack.enter_context(patch.object(welcome_qt, "journal_status", no_acquisition))
            engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: fixed)
            engine.start()
            original = engine.journal_status

            def status():
                raw = original()
                calls.append(dict(raw))
                return {**raw, "path": str(out / "FOREIGN")} if foreign_path else raw

            stack.enter_context(patch.object(engine, "journal_status", status))
            stack.enter_context(patch.object(engine, "health", no_acquisition))
            for name, selected in (("other", True), ("unknown", False)):
                dialog = new_dialog(name, selected=selected)
                if full:
                    dialog.resize(640, 600)
                    settle()
                    fit(dialog)
                    dialog.resize(width, 500)
                    settle()
                capture(dialog, name)
                before = local_meta()
                QTest.mouseClick(
                    dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel), Qt.MouseButton.LeftButton
                )
                assert not dialog.isVisible() and dialog.result() == QDialog.DialogCode.Rejected
                assert local_meta() == before
            states.extend(
                [
                    "other_from_the_owned_engine_and_unknown_from_a_foreign_returned_path",
                    "actual_initial_selection_and_unselectable_engine_power_are_distinct",
                    "one_status_acquisition_no_legacy_scan_or_health_fallback",
                    "two_accessible_neutral_fact_labels",
                    "later_preserves_all_local_values",
                ]
            )
            if full:
                for mode in ("enabled", "off", "missing"):
                    dialog = new_dialog(mode)
                    fit(dialog)
                    dialog.reject()
                states.extend(["five_whole_statuses", "minimum_width_640_fits"])
                dialog = new_dialog("off", selected=False)
                dialog.activateWindow()
                dialog.power_box.setFocus(Qt.FocusReason.TabFocusReason)
                settle()
                assert dialog.power_box.hasFocus()
                QTest.keyClick(dialog.power_box, Qt.Key.Key_Tab)
                assert dialog.faction_edit.hasFocus()
                QTest.keyClick(dialog.faction_edit, Qt.Key.Key_Tab)
                assert dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel).hasFocus()
                QTest.keyClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel), Qt.Key.Key_Backtab)
                assert dialog.faction_edit.hasFocus()
                QTest.keyClick(dialog.faction_edit, Qt.Key.Key_Backtab)
                assert dialog.power_box.hasFocus()
                hint = dialog.power_hint_label.text()
                dialog.power_box.setCurrentIndex(dialog.power_box.findData(changed_power))
                assert dialog.power_hint_label.text() == hint
                assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
                dialog.faction_edit.setText("SYNTHETIC_NATIVE_FACTION")
                QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Ok), Qt.MouseButton.LeftButton)
                assert dialog.result() == QDialog.DialogCode.Accepted and not dialog.isVisible()
                assert engine.power == changed_power and engine.squadron()["faction"] == "SYNTHETIC_NATIVE_FACTION"
                with closing(db.connect_readonly(settings.db_path)) as conn:
                    assert repo.get_meta(conn, "ui:power") == changed_power
                    assert repo.get_meta(conn, "ui:welcomed") == __version__
                states.extend(
                    [
                        "existing_keyboard_neighbours_and_validation",
                        "initial_hint_is_not_a_live_confirmation",
                        "begin_keeps_the_real_power_faction_and_welcomed_writes",
                    ]
                )
    finally:
        for dialog in reversed(dialogs):
            dialog.close()
            dialog.deleteLater()
        if engine is not None:
            owned_threads.extend(engine.threads)
            if engine._writes._thread is not None:
                owned_threads.append(engine._writes._thread)
            engine.stop()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        settle()
        i18n.install("fr")
        qInstallMessageHandler(previous_handler)
    assert engine is not None and engine.stop_event.is_set() and engine._job_conn is None
    assert all(not thread.is_alive() for thread in owned_threads)
    assert not qt_errors and not clients and set(pictures) == {"other", "unknown"}
    with closing(db.connect_readonly(settings.db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    result = {
        "passed": True,
        "pid": os.getpid(),
        "language": language,
        "width": width,
        "dark": dark,
        "full_prototype_states": full,
        "primary": "other",
        "states": states,
        "images": pictures,
        "journal_status_calls": len(calls),
        "engine_stopped": True,
        "threads_terminated": True,
        "source_requests": 0,
        "qt_warnings": qt_warnings,
        "scope": (
            "Owned synthetic Welcome status/initial-selection/commands only; no seed download, "
            "global Main I/O, OS focus/palette or whole onboarding certificate."
        ),
    }
    (out / "receipt.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_welcome_facts_in_owned_child(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_welcome_facts_qt import run_native_welcome_case;"
        "run_native_welcome_case(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,full=True)"
    )
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-B", "-c", code, str(root), str(tmp_path / "welcome-facts"), language],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    receipt = json.loads((tmp_path / "welcome-facts/receipt.json").read_text(encoding="utf-8"))
    assert receipt["passed"] and receipt["engine_stopped"] and receipt["threads_terminated"]
    assert receipt["source_requests"] == 0 and receipt["primary"] == "other"
    assert set(receipt["images"]) == {"other", "unknown"}
