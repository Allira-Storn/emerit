# SPDX-License-Identifier: GPL-3.0-or-later
"""Receive automatic-offer refusals through the existing owned download thread."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run_automatic_offer_scenario(out: Path, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Exercise real pre-network refusals, not prefilled error labels."""
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    import hashlib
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
    messages = {
        "fr": {
            "protected": "Des données locales doivent être conservées. Rien n'a été remplacé.",
            "unknown": "La conservation des données locales n'a pas pu être vérifiée. Rien n'a été remplacé.",
            "settled": "Une trace d'installation ou de refus existe déjà. Rien n'a été remplacé.",
        },
        "en": {
            "protected": "Local data must be kept. Nothing has been replaced.",
            "unknown": "Could not verify that local data would be preserved. Nothing has been replaced.",
            "settled": "An installation or decline record already exists. Nothing has been replaced.",
        },
    }[language]
    introduction = {
        "fr": "La base de départ contient les systèmes, stations, anneaux et derniers prix publics. Elle pèse quelques centaines de Mo. Si tu as reçu les fichiers, ouvre seed.json et garde l’archive dans le même dossier. Tu peux aussi commencer avec une base vide qui se remplira au fil de la collecte.",
        "en": "The starter database includes systems, stations, rings and the latest public market prices. It is a few hundred MB. If you already have the files, open seed.json and keep the archive in the same folder. You can also start with an empty database. The collector fills it as new data arrives.",
    }[language]
    prefix = "échec : " if language == "fr" else "failed: "
    skip_text = "Continuer sans" if language == "fr" else "Continue without"
    ui_thread = threading.get_ident()
    dialogs, held, fetches, clients, pictures, states, qt_errors, qt_warnings = [], [], [], [], {}, [], [], []
    original_fetch = seed.fetch

    def qt_message(kind, _context, text):
        (qt_errors if kind in {QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg} else qt_warnings).append(text)

    def no_network(*args, **kwargs):
        clients.append(True)
        raise AssertionError("A rejected automatic offer must not construct an HTTP client")

    def tracked_fetch(*args, **kwargs):
        fetches.append((threading.get_ident(), kwargs.get("force"), kwargs.get("automatic_offer")))
        return original_fetch(*args, **kwargs)

    def settle():
        for _ in range(4):
            app.processEvents()

    def wait_for(predicate):
        until = time.monotonic() + 10
        while not predicate():
            assert time.monotonic() < until, "The owned automatic-offer thread did not finish"
            app.processEvents()
            QTest.qWait(5)
        settle()

    def write_marker(key=None):
        with closing(db.connect(settings.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM meta")
                if key is not None:
                    conn.execute("INSERT INTO meta(key,value) VALUES (?,?)", (key, ""))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def local_rows():
        with closing(db.connect_readonly(settings.db_path)) as conn:
            return [
                tuple(row) for row in conn.execute("SELECT typeof(key),key,typeof(value),value FROM meta ORDER BY key")
            ]

    def fit(dialog):
        labels = [label for label in dialog.findChildren(QLabel) if label.text()]
        assert len(labels) == 2
        for label in labels:
            area = label.contentsRect()
            needed = label.fontMetrics().boundingRect(
                QRect(0, 0, area.width(), 10000), Qt.TextFlag.TextWordWrap, label.text()
            )
            assert needed.height() <= area.height() + 2
            assert dialog.rect().contains(label.geometry())
        assert labels[0].text() == introduction
        assert labels[0].geometry().bottom() < dialog.status.geometry().top()
        for button in (dialog.download, dialog.local_file, dialog.skip):
            rect = QRect(button.mapTo(dialog, QPoint(0, 0)), button.size())
            assert dialog.rect().contains(rect) and dialog.status.geometry().bottom() < rect.top()
        assert dialog.skip.isEnabled() and dialog.download.isEnabled()
        assert dialog.skip.text() == skip_text and not dialog.bar.isVisible()

    previous_handler = qInstallMessageHandler(qt_message)
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(seed, "now_iso", lambda: "2026-09-14T20:00:00Z"))
            stack.enter_context(patch.object(seed, "HttpClient", no_network))
            stack.enter_context(patch.object(seed, "fetch", tracked_fetch))
            for state, marker in (
                ("protected", "journal_context"),
                ("unknown", "unknown:synthetic"),
                ("settled", "seed:declined"),
            ):
                write_marker()
                assert seed.automatic_offer_status(settings).state == "eligible"
                dialog = welcome_qt.SeedDialog(settings)
                dialogs.append(dialog)
                dialog.resize(width, 260)
                dialog.show()
                settle()
                write_marker(marker)
                before = local_rows()
                QTest.mouseClick(dialog.download, Qt.MouseButton.LeftButton)
                wait_for(lambda dialog=dialog: dialog.error is not None and dialog.download.isEnabled())
                assert dialog._thread is not None
                held.append(dialog._thread)
                dialog._thread.join(1)
                assert not dialog._thread.is_alive()
                assert dialog.error == messages[state] and dialog.status.text() == prefix + messages[state]
                assert local_rows() == before and not clients
                if full:
                    dialog.resize(560, 360)
                    settle()
                    fit(dialog)
                    dialog.resize(width, 260)
                    settle()
                fit(dialog)
                accessible = QAccessible.queryAccessibleInterface(dialog.status)
                assert accessible is not None and accessible.role() == QAccessible.Role.StaticText
                assert accessible.text(QAccessible.Text.Name) == dialog.status.text()
                path = out / (state + ".png")
                assert dialog.grab().save(str(path))
                pictures[state] = {
                    "path": str(path),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "text": dialog.status.text(),
                    "introduction": introduction,
                    "geometry": {
                        "dialog": [dialog.width(), dialog.height()],
                        "status": list(dialog.status.geometry().getRect()),
                    },
                    "accessible_name": accessible.text(QAccessible.Text.Name),
                    "accessible_role": "StaticText",
                    "font": dialog.status.font().family(),
                }
                if full and state == "protected":
                    prior = len(fetches)
                    QTest.mouseClick(dialog.download, Qt.MouseButton.LeftButton)
                    wait_for(
                        lambda prior=prior, dialog=dialog: len(fetches) == prior + 1 and dialog.download.isEnabled()
                    )
                    assert dialog._thread is not None
                    held.append(dialog._thread)
                    dialog._thread.join(1)
                    assert not dialog._thread.is_alive() and local_rows() == before and not clients
                    assert dialog.error == messages[state]
                    states.append("retry_is_requalified_without_network")
                QTest.mouseClick(dialog.skip, Qt.MouseButton.LeftButton)
                assert not dialog.isVisible() and dialog.result() == QDialog.DialogCode.Rejected
                assert local_rows() == before
                if full:

                    class NoOffer:
                        def __init__(self, *args, **kwargs):
                            raise AssertionError("Protected or unknown data must not open an automatic offer")

                    with patch.object(welcome_qt, "SeedDialog", NoOffer):
                        assert welcome_qt.offer_seed(settings) is False
                    assert local_rows() == before and not clients
            states.extend(
                [
                    "fresh_admission_before_each_click",
                    "three_real_pre_network_refusals",
                    "automatic_flag_and_owned_download_thread",
                    "http_client_not_constructed",
                    "local_rows_unchanged_by_refusal_or_continue",
                    "existing_actions_and_accessible_status",
                ]
            )
            if full:
                states.extend(["minimum_width_560_fits", "protected_unknown_and_settled_are_not_offered"])
                write_marker()

                class PlainDecline(welcome_qt.SeedDialog):
                    def exec(self):
                        return QDialog.DialogCode.Rejected

                with patch.object(welcome_qt, "SeedDialog", PlainDecline):
                    assert welcome_qt.offer_seed(settings) is False
                with closing(db.connect_readonly(settings.db_path)) as conn:
                    assert (
                        conn.execute("SELECT value FROM meta WHERE key='seed:declined'").fetchone()[0]
                        == "2026-09-14T20:00:00Z"
                    )
                assert not seed.offer_wanted(settings.db_path) and not clients
                states.append("plain_decline_is_still_remembered")
    finally:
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
    assert fetches and all(
        ident != ui_thread and force is True and automatic is True for ident, force, automatic in fetches
    )
    with closing(db.connect_readonly(settings.db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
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
        "scope": "Owned synthetic automatic-offer refusal paths only; no global Main I/O, OS focus/palette or whole onboarding certificate.",
    }
    (out / "receipt.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_automatic_offer_refusals_in_owned_child(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_seed_automatic_offer_qt import run_automatic_offer_scenario;"
        "run_automatic_offer_scenario(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,full=True)"
    )
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-B", "-c", code, str(root), str(tmp_path / "automatic-offer"), language],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    receipt = json.loads((tmp_path / "automatic-offer/receipt.json").read_text(encoding="utf-8"))
    assert receipt["passed"] and receipt["threads_terminated"] and receipt["source_requests"] == 0
    assert receipt["all_fetches_off_ui"] and set(receipt["images"]) == {"protected", "unknown", "settled"}


def test_received_manifest_waits_for_the_owned_thread_before_late_reject(settings, monkeypatch):
    """A synthetic receipt wins only after the real owned thread has terminated."""
    import threading

    from PySide6.QtWidgets import QApplication, QDialog

    from emerit import seed
    from emerit.app import welcome_qt

    monkeypatch.setattr(seed, "now_iso", lambda: "2026-09-14T20:00:00Z")
    app = QApplication.instance() or QApplication([])
    entered, finish = threading.Event(), threading.Event()

    def hold():
        entered.set()
        finish.wait(5)

    dialog = welcome_qt.SeedDialog(settings)
    dialog.result_manifest = object()
    dialog._thread = threading.Thread(target=hold, name="synthetic-seed-receipt")
    dialog.show()
    dialog._thread.start()
    try:
        assert entered.wait(1)
        dialog.reject()
        assert dialog.cancelled and dialog.isVisible() and dialog._thread.is_alive()
        finish.set()
        dialog._thread.join(1)
        assert not dialog._thread.is_alive()
        dialog.reject()
        assert dialog.result() == QDialog.DialogCode.Accepted and not dialog.isVisible()
    finally:
        finish.set()
        dialog._thread.join(2)
        dialog.timer.stop()
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_received_manifest_prevents_a_decline_even_after_rejected_exec(settings, monkeypatch):
    """The UI receipt is authoritative; no second installation is simulated here."""
    from dataclasses import replace

    from PySide6.QtWidgets import QApplication, QDialog

    from emerit import seed
    from emerit.app import welcome_qt

    monkeypatch.setattr(seed, "now_iso", lambda: "2026-09-14T20:00:00Z")
    app = QApplication.instance() or QApplication([])
    seeded = replace(settings, seed_url="https://allira.space/synthetic/seed.json", offline_mode=False)
    dialogs, declines = [], []

    class LateRejected(welcome_qt.SeedDialog):
        def exec(self):
            dialogs.append(self)
            self.result_manifest = object()
            self.cancelled = True
            self.error = "SYNTHETIC_LATE_CLEANUP"
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(welcome_qt, "SeedDialog", LateRejected)
    monkeypatch.setattr(seed, "decline", lambda *_args: declines.append(True))
    try:
        assert welcome_qt.offer_seed(seeded) is True
        assert len(dialogs) == 1 and not declines and not seeded.db_path.exists()
    finally:
        for dialog in dialogs:
            dialog.timer.stop()
            dialog.close()
            dialog.deleteLater()
        app.processEvents()
