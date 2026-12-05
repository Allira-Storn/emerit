# SPDX-License-Identifier: GPL-3.0-or-later
"""Local update presentation and focus with an explicitly synthetic release service."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run_update_scenario(out: Path, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Exercise real widgets; update availability and installation detection are synthetic."""
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    import hashlib
    import threading
    from dataclasses import replace
    from datetime import UTC, datetime
    from types import MethodType, SimpleNamespace
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
    from PySide6.QtGui import QColor, QFont, QPalette, QRawFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit import PROJECT_URL, collector, i18n, update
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
        update_check=True,
        update_url="https://example.invalid/latest.json",
        jobs_enabled=False,
        offline_mode=True,
        eddn_enabled=False,
        power="Arissa Lavigny-Duval",
        reference_system="Kamadhenu",
    )
    now = datetime(2026, 9, 14, 20, tzinfo=UTC)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("No update service, download or installer is allowed in this presentation proof")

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
    installed = {"value": True}
    release = update.Release(
        "99.1.2", "https://example.invalid/setup.exe", "0" * 64, None, "2026-09-14", "https://example.invalid/notes"
    )
    windows, engines, held = [], [], []
    pictures, states = {}, []
    expected_causes = (
        ("La vérification automatique des mises à jour est désactivée.", "Automatic update checks are disabled."),
        (
            "Aucune adresse de vérification des mises à jour n'est configurée.",
            "No address is configured for update checks.",
        ),
        ("Mode hors ligne : les mises à jour ne sont pas vérifiées.", "Offline mode: updates are not checked."),
    )

    def make_window(available=None):
        engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: now)
        engines.append(engine)
        engine.available_update = available
        window = qt.MainWindow(engine, settings, background_views=True)
        windows.append(window)
        window.timer.stop()
        window.resize(width, 900)
        return window

    def picture(window, widget, key):
        app.processEvents()
        point = widget.mapTo(window, QPoint(0, 0))
        assert window.rect().contains(point) and window.rect().contains(point + widget.rect().bottomRight())
        assert window.settings_page.scrolls["application"].horizontalScrollBar().maximum() == 0
        font = QRawFont.fromFont(widget.font())
        assert font.familyName() == "Segoe UI"
        path = out / f"{key}.png"
        assert window.grab().save(str(path))
        pictures[key] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "geometry": [point.x(), point.y(), widget.width(), widget.height()],
            "text": widget.text(),
            "font": font.familyName(),
        }

    with (
        patch.object(engine_module, "datetime", Frozen),
        patch.object(live, "datetime", Frozen),
        patch.object(lock, "datetime", Frozen),
        patch.object(qt, "datetime", Frozen),
        patch.object(update, "installed_copy", lambda executable=None: installed["value"]),
        patch.object(update, "check", forbidden),
        patch.object(update, "download", forbidden),
        patch.object(update, "launch_installer", forbidden),
        patch.object(engine_module.AppEngine, "download_update", forbidden),
    ):
        collector.prepare_database(settings)
        try:
            if full:
                allowed = replace(settings, update_check=True, jobs_enabled=True, offline_mode=False)
                cases = [
                    (replace(allowed, update_check=False), 0),
                    (replace(allowed, update_url=""), 1),
                    (replace(allowed, jobs_enabled=False), 0),
                    (replace(allowed, offline_mode=True), 2),
                    (replace(allowed, update_check=False, update_url="", jobs_enabled=False, offline_mode=True), 1),
                ]
                for effective, index in cases:
                    host = SimpleNamespace(
                        settings=effective, engine=SimpleNamespace(available_update=None), install_update=forbidden
                    )
                    host._show_update = MethodType(qt.MainWindow._show_update, host)
                    box = qt.MainWindow._update_box(host)
                    assert host.update_label.text().startswith(expected_causes[index][language == "en"])
                    assert "EMERIT_" not in host.update_label.text()
                    if effective.update_url:
                        assert effective.update_url not in host.update_label.text()
                    assert PROJECT_URL in host.update_label.text()
                    assert host.update_button.isHidden() and not host.update_button.isEnabled()
                    assert host.check_update_button.isEnabled() == (
                        bool(effective.update_url) and not effective.offline_mode
                    )
                    box.deleteLater()
                host = SimpleNamespace(
                    settings=allowed, engine=SimpleNamespace(available_update=None), install_update=forbidden
                )
                host._show_update = MethodType(qt.MainWindow._show_update, host)
                box = qt.MainWindow._update_box(host)
                scheduled = "cinq minutes" if language == "fr" else "five minutes"
                assert scheduled in host.update_label.text() and host.update_button.isHidden()
                host._check_for_updates = MethodType(qt.MainWindow._check_for_updates, host)
                host.engine.request_update_check = lambda: True
                assert host.check_update_button.text() == (
                    "Rechercher des mises à jour" if language == "fr" else "Check for updates"
                )
                host.check_update_button.click()
                assert not host.check_update_button.isEnabled() and not host.check_update_status.isHidden()
                for status in ("failed", "recent", "ok"):
                    qt.MainWindow._finish_update_check(host, {"status": status, "next": now})
                    assert host.check_update_button.isEnabled() and host.check_update_status.isHidden() == (
                        status == "ok"
                    )
                    if status == "recent":
                        assert i18n.interface().date_time(now.astimezone()) in host.check_update_status.text()
                box.deleteLater()
                states.extend(["four_isolated_causes", "combined_priority", "scheduled_without_success"])
                cached = make_window(release)
                assert not cached.update_button.isHidden() and cached.update_button.isEnabled()
                assert cached.pending_installer is None
                states.append("cached_announcement_before_settings_page")
            window = make_window()
            window.show()
            window.activateWindow()
            app.processEvents()
            before_settings = window.engine.settings_view()
            navigation = window.settings_page.navigation
            window.show_settings("profile")
            navigation.setFocus()
            QTest.keyClick(navigation, Qt.Key.Key_End)
            QTest.keyClick(navigation, Qt.Key.Key_Up)
            app.processEvents()
            assert window.settings_page.section == "application"
            window.show_settings("application", "update")
            app.processEvents()
            assert navigation.hasFocus() and not window.update_button.isVisible()
            assert window.update_label.text().startswith(expected_causes[2][language == "en"])
            picture(window, window.update_label, "cause_navigation")
            states.append("cause_link_real_navigation_focus")
            notices = []
            window.tray = SimpleNamespace(showMessage=lambda *args: notices.append(args))
            payload = {"current": "0.2.0", "version": release.version, "notes": release.notes_url}
            window.on_engine_event("update", payload)
            window.on_engine_event("update", payload)
            app.processEvents()
            assert len(notices) == 1 and window.update_button.isVisible() and window.update_button.isEnabled()
            window.show_settings("application", "update")
            app.processEvents()
            assert window.update_button.hasFocus()
            QTest.keyClick(window.update_button, Qt.Key.Key_Backtab)
            QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
            app.processEvents()
            assert window.update_button.hasFocus()
            picture(window, window.update_button, "announced_install_focus")
            states.append("announced_installed_real_tab_focus")
            if full:
                window.on_engine_event("update", {"version": None, "notes": None})
                app.processEvents()
                assert window.update_button.isHidden() and not window.update_button.isEnabled()
                assert navigation.hasFocus()
                window.on_engine_event("update", payload)
                assert len(notices) == 1
                window.show_settings("application", "update")
                app.processEvents()
                assert window.update_button.hasFocus()
                installed["value"] = False
                window.on_engine_event("update", {**payload, "version": "99.1.3"})
                app.processEvents()
                assert (
                    navigation.hasFocus() and window.update_button.isHidden() and not window.update_button.isEnabled()
                )
                assert "99.1.3" in window.update_label.text() and PROJECT_URL in window.update_label.text()
                official_page = update.github_release_url("99.1.3")
                window.on_engine_event("update", {"version": "99.1.3", "notes": official_page})
                assert official_page in window.update_label.text() and window.update_button.isHidden()
                window.show_settings("data")
                window.settings_page.ensureWidgetVisible(window.data_folder_button)
                window.data_folder_button.setFocus()
                app.processEvents()
                assert window.data_folder_button.isVisible() and window.data_folder_button.hasFocus()
                window.on_engine_event("update", {"version": None, "notes": None})
                app.processEvents()
                assert window.settings_page.section == "data" and window.data_folder_button.hasFocus()
                window.show_settings("application", "update")
                app.processEvents()
                assert navigation.hasFocus() and window.update_label.isVisible()
                states.extend(
                    [
                        "announcement_to_current_focus",
                        "notice_once_per_version_after_current",
                        "portable_hidden_navigation_focus",
                        "callback_without_focus_theft",
                        "portable_link_fallback",
                    ]
                )
            assert window.engine.settings_view() == before_settings
            assert all(item.pending_installer is None for item in windows)
        finally:
            for window in reversed(windows):
                for name in ("views", "merits_views", "ground_views"):
                    worker = getattr(window, name)
                    if worker is not None:
                        held.append((name, worker._thread))
                window.timer.stop()
                window.stop_views()
                window.engine.unsubscribe(window.listener)
                window.hide()
                window.deleteLater()
            for engine in reversed(engines):
                thread = getattr(engine._writes, "_thread", None)
                if isinstance(thread, threading.Thread):
                    held.append(("window-writes", thread))
                engine.stop()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            i18n.install("fr")
    assert held and all(not thread.is_alive() for _, thread in held)
    with db.connect_readonly(settings.db_path) as connection:
        assert connection.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    assert not list(journal.iterdir())
    result = {
        "passed": True,
        "language": language,
        "width": width,
        "dark": dark,
        "full_prototype_states": full,
        "states": states,
        "images": pictures,
        "threads": [{"name": name, "alive": thread.is_alive()} for name, thread in held],
        "source_requests": 0,
        "synthetic_service": True,
        "installer_requested": False,
        "scope": "Local update presentation and owned Qt workers only; no update service or collector lifecycle admission",
    }
    (out / "receipt.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    return result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_local_update_states_and_focus_in_owned_child(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_settings_update_status import run_update_scenario;"
        "run_update_scenario(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,full=True)"
    )
    child = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, str(root), str(tmp_path / "update"), language],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    receipt = json.loads((tmp_path / "update/receipt.json").read_text("utf8"))
    assert receipt["passed"] and len(receipt["images"]) == 2 and receipt["full_prototype_states"]
