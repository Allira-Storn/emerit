# SPDX-License-Identifier: GPL-3.0-or-later
"""Previously acquired journal facts stay distinct from local folder choices."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run_locations_scenario(out: Path, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Exercise synthetic Settings controls with fixed business clocks."""
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    import hashlib
    import threading
    from dataclasses import replace
    from datetime import UTC, datetime
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
    from PySide6.QtGui import QColor, QFont, QPalette, QRawFont, QTextCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit import collector, i18n
    from emerit.app import engine as engine_module
    from emerit.app import frame_view, live, lock, qt
    from emerit.config import Settings
    from emerit.storage import db

    assert language in {"fr", "en"} and width in {944, 1520, 1920}
    assert Path(qt.__file__).resolve() == Path(__file__).resolve().parents[1] / "src/emerit/app/qt.py"
    out.mkdir(parents=True, exist_ok=False)
    journal = out / "journals &é"
    chosen = out / "chosen &é"
    journal.mkdir()
    chosen.mkdir()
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
    states, pictures, qt_errors, held = [], {}, [], []
    labels = (
        {
            "enabled": "Lecture activée pour cette session",
            "off": "Lecture désactivée pour cette session",
            "missing": "Dossier des journaux introuvable",
            "other": "Un autre Emerit collecte déjà : cette fenêtre ne lit pas les journaux",
            "unknown": "État de lecture inconnu",
            "date": "Dernier événement de journal connu : 03/02/2024 03:05 UTC",
            "unknown_date": "Dernier événement de journal connu : date inconnue",
            "note": "Cette date peut venir de cette session ou de l'historique. Elle n'indique pas une lecture récente du dossier affiché.",
            "path": "Dossier actuel des journaux : ",
            "data": "Dossier des données : ",
            "pending": "Dossier choisi : {0}. Il sera lu au prochain lancement d'Emerit.",
        }
        if language == "fr"
        else {
            "enabled": "Journal reading enabled for this session",
            "off": "Journal reading disabled for this session",
            "missing": "Journal folder not found",
            "other": "Another Emerit is already collecting: this window does not read journals",
            "unknown": "Journal reading status unknown",
            "date": "Latest known journal event: 3 Feb 2024 03:05 UTC",
            "unknown_date": "Latest known journal event: date unknown",
            "note": "This date may come from this session or historical records. It does not mean the folder shown has been read recently.",
            "path": "Current journal folder: ",
            "data": "Data folder: ",
            "pending": "Folder chosen: {0}. It will be read the next time Emerit starts.",
        }
    )
    engine = window = None

    def picture(name):
        scroll = window.settings_page.scrolls["data"]
        scroll.verticalScrollBar().setValue(0)
        # Native document resizing posts layout requests for the following event-loop turn.
        for _ in range(4):
            app.processEvents()
        geometry = {}
        for key in (
            "journal_status_text",
            "journal_known_event_text",
            "journal_known_event_note",
            "journal_label",
            "data_folder_value",
        ):
            widget = getattr(window, key)
            point = widget.mapTo(window, QPoint(0, 0))
            assert window.rect().contains(point) and window.rect().contains(point + widget.rect().bottomRight())
            assert QRawFont.fromFont(widget.font()).familyName() == "Segoe UI"
            geometry[key] = [point.x(), point.y(), widget.width(), widget.height()]
        journal_bottom = window.journal_label.mapTo(window, window.journal_label.rect().bottomLeft()).y()
        button_top = window.journal_button.mapTo(window, QPoint(0, 0)).y()
        button_bottom = window.journal_button.mapTo(window, window.journal_button.rect().bottomLeft()).y()
        box_bottom = window.journal_box.mapTo(window, window.journal_box.rect().bottomLeft()).y()
        assert journal_bottom < button_top <= button_bottom <= box_bottom < geometry["data_folder_value"][1]
        for value in (window.journal_label, window.data_folder_value):
            assert value.document().size().height() <= value.viewport().height()
            assert value.horizontalScrollBar().maximum() == value.verticalScrollBar().maximum() == 0
        scroll = window.settings_page.scrolls["data"]
        assert scroll.horizontalScrollBar().maximum() == 0
        assert scroll.verticalScrollBar().value() == 0
        path = out / f"{name}.png"
        assert window.grab().save(str(path))
        pictures[name] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "geometry": geometry,
            "status": window.journal_status_text.text(),
            "date": window.journal_known_event_text.text(),
            "note": window.journal_known_event_note.text(),
            "journal": window.journal_label.text(),
            "data": window.data_folder_value.text(),
            "font": "Segoe UI",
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
            engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: now)
            engine.set_ui_state("settings_section", "discord")
            window = qt.MainWindow(engine, settings, background_views=False)
            window.timer.stop()
            window.resize(width, 900)
            window.show()
            app.processEvents()
            configuration = engine.settings_view()
            base = engine.health()

            def facts(reading=True, why=None, stamp="2024-02-03T04:05:06+01:00", choice=None):
                return {
                    **base,
                    "journal": {"reading": reading, "why": why, "path": str(engine.settings.journal_dir)},
                    "last_journal_at": stamp,
                    "journal_choice": choice,
                }

            def receive(value):
                window._receive_data_locations_health(
                    value, owner=engine, context=window._data_locations_current_context()
                )

            def forbidden(*_args, **_kwargs):
                raise AssertionError("The received-fact renderer must not acquire resources")

            initial = facts()
            health_calls, shared = [], []
            health_view, banners = frame_view.health_view, frame_view.banners

            def health():
                health_calls.append(True)
                return initial

            def footer(value, moment):
                shared.append(value)
                return health_view(value, moment)

            def banner(value, **kwargs):
                shared.append(value)
                return banners(value, **kwargs)

            with (
                patch.object(engine, "health", health),
                patch.object(engine, "journal_status", forbidden),
                patch.object(frame_view, "health_view", footer),
                patch.object(frame_view, "banners", banner),
            ):
                window._show_health()
            # The footer also projects banners internally; both banner calls share the same acquired facts.
            assert len(health_calls) == 1 and len(shared) == 3 and all(item is initial for item in shared)
            states.append("one_full_snapshot_shared_with_existing_frame")
            window.show_data_settings()
            app.processEvents()
            assert window.journal_status_text.text() == labels["enabled"]
            assert window.journal_known_event_text.text() == labels["date"]
            assert window.journal_known_event_note.text() == labels["note"]
            assert window.journal_label.text() == labels["path"] + str(journal)
            assert window.data_folder_value.text() == labels["data"] + str(settings.data_dir)
            picture("current")
            states.append("historical_date_does_not_claim_current_folder_acquisition")

            value = window.journal_label
            window.journal_button.setFocus()
            QTest.keyClick(window.journal_button, Qt.Key.Key_Backtab)
            assert value.hasFocus()
            QTest.keyClick(value, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClick(value, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            assert app.clipboard().text() == labels["path"] + str(journal)
            before = value.text()
            QTest.keyClicks(value, "must not be written")
            assert value.text() == before and value.isReadOnly() and value.tabChangesFocus()
            cursor = value.textCursor()
            selection = (cursor.anchor(), cursor.position())
            with (
                patch.object(engine, "health", forbidden),
                patch.object(engine, "journal_status", forbidden),
                patch.object(Path, "stat", forbidden),
                patch.object(Path, "glob", forbidden),
                patch.object(db, "connect", forbidden),
                patch.object(engine, "clock", forbidden),
            ):
                receive(facts(False, "off"))
                window._show_journal_setting()
            assert value.hasFocus() and (value.textCursor().anchor(), value.textCursor().position()) == selection
            QTest.keyClick(value, Qt.Key.Key_Tab)
            assert window.journal_button.hasFocus()
            states.append("pure_receive_preserves_selection_and_neighbor_focus")

            window._show_journal_setting("Synthetic refusal <&é>: no change")
            pending = facts(False, "off", choice=str(chosen))
            receive(pending)
            expected_pending = (
                labels["path"]
                + str(journal)
                + "\n"
                + labels["pending"].format(chosen)
                + "\nSynthetic refusal <&é>: no change"
            )
            assert value.text() == expected_pending
            assert window.journal_status_text.text() == labels["off"]
            picture("pending")
            states.append("current_pending_and_refusal_are_distinct_plain_text")

            data_value = window.data_folder_value
            data_value.setFocus()
            QTest.keyClick(data_value, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClick(data_value, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            assert app.clipboard().text() == labels["data"] + str(settings.data_dir)
            QTest.keyClicks(data_value, "must not be written")
            assert data_value.text() == labels["data"] + str(settings.data_dir)
            states.append("data_folder_exact_copy_and_read_only")

            if full:
                for reading, why, expected in (
                    (True, None, "enabled"),
                    (False, "off", "off"),
                    (False, "missing", "missing"),
                    (False, "other", "other"),
                    (1, None, "unknown"),
                ):
                    for stamp, expected_date in (
                        ("2024-02-03T04:05:06+01:00", "date"),
                        (None, "unknown_date"),
                        ("not-a-date", "unknown_date"),
                    ):
                        receive(facts(reading, why, stamp, str(chosen)))
                        assert window.journal_status_text.text() == labels[expected]
                        assert window.journal_known_event_text.text() == labels[expected_date]
                        assert value.text() == expected_pending
                states.append("five_modes_and_known_missing_malformed_dates")
                incomplete = facts(choice=str(chosen))
                del incomplete["journal"]["why"]
                receive(incomplete)
                assert window.journal_status_text.text() == labels["unknown"]
                assert window.journal_known_event_text.text() == labels["date"]
                assert value.text() == expected_pending
                states.append("incomplete_mode_keeps_missing_reason_unknown")
                foreign = facts(choice=str(chosen))
                foreign["journal"]["path"] = "Foreign path must never be substituted"
                receive(foreign)
                assert window.journal_status_text.text() == labels["unknown"]
                assert window.journal_known_event_text.text() == labels["date"]
                assert (
                    value.text()
                    == labels["path"] + "—\n" + labels["pending"].format(chosen) + "\nSynthetic refusal <&é>: no change"
                )
                states.append("foreign_journal_subobject_unknown_without_old_cache_merge")
                for invalid in (
                    None,
                    {},
                    {"journal": []},
                    {"journal": {"path": True}, "journal_choice": 0, "last_journal_at": False},
                ):
                    receive(invalid)
                    assert window.journal_status_text.text() == labels["unknown"]
                    assert window.journal_known_event_text.text() == labels["unknown_date"]
                    assert value.text() == labels["path"] + "—\nSynthetic refusal <&é>: no change"
                states.append("malformed_snapshot_keeps_only_same_context_refusal")
                receive(pending)
                pending["journal"]["path"] = "mutated input"
                window._show_journal_setting()
                assert value.text() == expected_pending
                states.append("journal_input_mapping_is_detached")
                cursor = value.textCursor()
                cursor.setPosition(3)
                cursor.setPosition(14, QTextCursor.MoveMode.KeepAnchor)
                value.setTextCursor(cursor)
                before_selection = value.textCursor().selectedText()
                window.show_settings("application")
                window.show_settings("data")
                assert value.textCursor().selectedText() == before_selection
                opaque = "Opaque component fixture <&é>\nNo forced navigation repaint"
                value.setText(opaque)
                window.show_settings("application")
                window.show_settings("data")
                receive(facts(False, "missing", choice=str(chosen)))
                assert value.text() == opaque
                states.append("semantic_document_deduplication_and_passive_navigation")
                window._show_journal_setting("Replacement refusal")
                assert "Replacement refusal" in value.text() and "Synthetic refusal" not in value.text()
                with patch.object(window, "_pick_directory", lambda _: ""):
                    window.choose_journal_dir()
                assert "Replacement refusal" in value.text()
                with patch.object(window, "_pick_directory", lambda _: str(settings.data_dir)):
                    window.choose_journal_dir()
                assert "Replacement refusal" not in value.text() and str(settings.data_dir) in value.text()
                engine._emit = lambda *_args: None
                with patch.object(window, "_pick_directory", lambda _: str(chosen)):
                    window.choose_journal_dir()
                assert window._journal_refusal_note == "" and engine.journal_choice == str(chosen)
                assert window.journal_label.text() == labels["path"] + str(journal) + "\n" + labels["pending"].format(
                    chosen
                )
                states.append("cancel_preserves_refusal_rejection_replaces_valid_choice_clears")
                old_context = window._data_locations_current_context()
                old_settings = engine.settings
                engine.settings = replace(old_settings, journal_dir=chosen)
                window._show_journal_setting("New context refusal")
                window._receive_data_locations_health(initial, owner=engine, context=old_context)
                assert value.text() == labels["path"] + "—\nNew context refusal"
                assert window.journal_status_text.text() == labels["unknown"]
                receive(facts())
                assert value.text() == labels["path"] + str(chosen) + "\nNew context refusal"
                window._receive_data_locations_health(
                    initial, owner=object(), context=window._data_locations_current_context()
                )
                assert value.text() == labels["path"] + str(chosen) + "\nNew context refusal"
                engine.settings = old_settings
                receive(facts())
                assert value.text() == labels["path"] + str(journal) and not window._journal_refusal_note
                states.append("context_change_clears_old_refusal_and_rejects_old_owner_receipt")
                opened = []
                with patch.object(window, "_open_path", lambda path: opened.append(path)):
                    window.data_folder_button.click()
                assert opened == [settings.data_dir]
                states.append("existing_folder_action_uses_configured_data_directory")
                before_stop = value.text()
                window.stop_views()
                receive(facts(False, "missing"))
                window._show_journal_setting("Late refusal")
                assert value.text() == before_stop and window._data_locations_stopping
                states.append("stop_guard_precedes_joins_and_blocks_late_paint")

            assert not qt_errors
            assert engine.settings_view() == configuration
        finally:
            if window is not None:
                for worker in (window.views, window.ground_views, window.merits_views):
                    if worker is not None:
                        held.append(worker._thread)
                window.stop_views()
                window.quitting = True
                window.close()
                window.deleteLater()
            if engine is not None:
                writes = getattr(engine._writes, "_thread", None)
                if isinstance(writes, threading.Thread):
                    held.append(writes)
                engine.stop()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            i18n.install("fr")
    assert held and all(not thread.is_alive() for thread in held)
    assert not qt_errors and not list(journal.iterdir()) and not list(chosen.iterdir())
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
        "threads_terminated": True,
        "source_requests": 0,
        "scope": "Synthetic Settings Data controls and local keyboard gestures only; health acquisition itself and general Main I/O are outside this pure-render claim.",
    }
    (out / "receipt.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    return result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_journal_locations_in_owned_child(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_data_locations_qt import run_locations_scenario;"
        "run_locations_scenario(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,full=True)"
    )
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-B", "-c", code, str(root), str(tmp_path / "locations"), language],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    receipt = json.loads((tmp_path / "locations/receipt.json").read_text("utf8"))
    assert receipt["passed"] and len(receipt["images"]) == 2 and receipt["full_prototype_states"]
