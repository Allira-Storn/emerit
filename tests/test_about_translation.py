# SPDX-License-Identifier: GPL-3.0-or-later
"""The real About dialog translates complete blocks and uses native intercepted links."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest


def test_build_identity_distinguishes_source_and_packaged_copies(tmp_path, monkeypatch):
    from emerit import build_info

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert build_info._read_identity() == ("source", None)
    monkeypatch.setattr(sys, "frozen", True)
    monkeypatch.setitem(sys.modules, "emerit_build_identity", None)
    assert build_info._read_identity() == ("unavailable", None)
    packaged = ModuleType("emerit_build_identity")
    packaged.BUILT_AT_UTC = "2026-11-17T21:31:45.123456Z"
    packaged.BUILD_ID = "a" * 32
    monkeypatch.setitem(sys.modules, "emerit_build_identity", packaged)
    assert build_info._read_identity() == ("built", "2026-11-17 21:31:45 UTC · " + "a" * 32)
    # An unrelated adjacent file cannot change the identity of the loaded code.
    (tmp_path / "emerit-build.json").write_text('{"built_at_utc":"different"}', encoding="utf-8")
    assert build_info._read_identity() == ("built", "2026-11-17 21:31:45 UTC · " + "a" * 32)
    monkeypatch.setattr(build_info, "_IDENTITY", build_info._read_identity())
    packaged.BUILD_ID = "b" * 32
    assert build_info._read_identity() == ("built", "2026-11-17 21:31:45 UTC · " + "b" * 32)
    assert build_info.identity() == ("built", "2026-11-17 21:31:45 UTC · " + "a" * 32)


@pytest.mark.parametrize(
    "timestamp,build_id",
    [(None, "a" * 32), ("not-a-date", "a" * 32), ("x" * 1025, "a" * 32), ("2026-11-17T21:31:45.123456Z", "invalid")],
)
def test_bad_packaged_build_identity_is_unavailable(monkeypatch, timestamp, build_id):
    from emerit import build_info

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    packaged = ModuleType("emerit_build_identity")
    packaged.BUILT_AT_UTC, packaged.BUILD_ID = timestamp, build_id
    monkeypatch.setitem(sys.modules, "emerit_build_identity", packaged)
    assert build_info._read_identity() == ("unavailable", None)


def test_packaged_build_import_failure_does_not_stop_the_window(monkeypatch):
    from emerit import build_info

    monkeypatch.setattr(sys, "frozen", True, raising=False)

    def failed_import(_name):
        raise SystemExit("synthetic archive failure")

    monkeypatch.setattr(build_info.importlib, "import_module", failed_import)
    assert build_info._read_identity() == ("unavailable", None)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("kind", ["built", "source", "unavailable"])
def test_about_shows_the_build_identity_in_both_languages(monkeypatch, language, kind):
    from PySide6.QtWidgets import QApplication, QLabel

    from emerit import i18n
    from emerit.app import qt

    app = QApplication.instance() or QApplication([])
    previous = i18n.current()
    i18n.install(language)
    monkeypatch.setattr(qt.build_info, "identity", lambda: (kind, "2026-11-17 21:31:45 UTC · " + "a" * 32))
    try:
        dialog = qt.AboutDialog()
        label = dialog.findChild(QLabel, "buildIdentity")
        assert label is not None
        if kind == "built":
            assert label.text().startswith("Construction :" if language == "fr" else "Build:")
            assert "2026-11-17 21:31:45 UTC" in label.text()
            assert "a" * 32 in label.text()
        else:
            expected = {
                ("source", "fr"): "Exécution depuis les sources",
                ("source", "en"): "Running from source",
                ("unavailable", "fr"): "Construction non identifiée",
                ("unavailable", "en"): "Build identity unavailable",
            }
            assert label.text() == expected[kind, language]
        dialog.close()
    finally:
        i18n.install(previous)
        app.processEvents()


def run_about_scenario(out: Path, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Exercise only direct dialogs; the native HTTPS opener records instead of opening URLs."""
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    import hashlib
    import html
    from html.parser import HTMLParser
    from types import SimpleNamespace
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, Qt, QUrl, Slot
    from PySide6.QtGui import QColor, QDesktopServices, QFont, QPalette, QRawFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QWidget

    from emerit import PROJECT_URL, SOURCE_URL, __version__, i18n, update
    from emerit.app import qt

    assert language in {"fr", "en"} and width in {944, 1520, 1920}
    assert Path(qt.__file__).resolve() == Path(__file__).resolve().parents[1] / "src/emerit/app/qt.py"
    out.mkdir(parents=True, exist_ok=False)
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

    class Parsed(HTMLParser):
        def __init__(self, text):
            super().__init__(convert_charrefs=True)
            self.paragraphs, self.links, self.tags = [], [], []
            self._paragraph = None
            self.feed(text)

        def handle_starttag(self, tag, attrs):
            self.tags.append(tag)
            if tag == "p":
                assert self._paragraph is None
                self._paragraph = []
            if tag == "a":
                self.links.append(dict(attrs)["href"])

        def handle_data(self, data):
            if self._paragraph is not None:
                self._paragraph.append(data)

        def handle_endtag(self, tag):
            if tag == "p":
                assert self._paragraph is not None
                self.paragraphs.append("".join(self._paragraph))
                self._paragraph = None

    def expected(project):
        if language == "fr":
            return [
                "Compagnon local d'Elite Dangerous pour le Powerplay 2.0 : minage de mérites, BGS et stratégie d'escadron. Il lit tes journaux sans jamais les modifier ; aucune donnée personnelle ne quitte cette machine, sauf ce que tu choisis de partager sur Discord après un aperçu.",
                "Logiciel libre sous licence GNU GPL v3 ou ultérieure, avec des termes additionnels sur les noms Emerit et Allira (fichier LICENSE). Code source : "
                f"{SOURCE_URL}. Site du projet : {project}. Elite Dangerous est une marque de Frontier Developments plc ; Emerit est un outil indépendant.",
                "Données : EDDN (relayées par les joueurs), Spansh, Ardent Insight, les archives EDDN d'EDGalaxyData, la table de minage du wiki Elite Dangerous (CC BY-SA 3.0) ; règles citées du wiki Elite Dangerous et des forums Frontier. Composants : Python, Qt via PySide6 (LGPL v3), pyzmq, PyInstaller. Les licences et notices complètes sont dans le dossier de l'application (LICENSE, THIRD_PARTY_NOTICES.md, DATA_SOURCES.md).",
            ]
        return [
            "Local Elite Dangerous companion for Powerplay 2.0: mining for merits, BGS and squadron strategy. It reads your journals without ever modifying them; no personal data leaves this computer except what you choose to share on Discord after a preview.",
            "Free software under the GNU GPL v3 or later, with additional terms for the names Emerit and Allira (see LICENSE). Source code: "
            f"{SOURCE_URL}. Project website: {project}. Elite Dangerous is a trademark of Frontier Developments plc; Emerit is an independent tool.",
            "Data: EDDN (relayed by players), Spansh, Ardent Insight, EDGalaxyData's EDDN archives, the Elite Dangerous Wiki mining table (CC BY-SA 3.0); rules cited from the Elite Dangerous Wiki and Frontier forums. Components: Python, Qt via PySide6 (LGPL v3), pyzmq, PyInstaller. The full licences and notices are in the application folder (LICENSE, THIRD_PARTY_NOTICES.md, DATA_SOURCES.md).",
        ]

    class Receiver(QObject):
        def __init__(self):
            super().__init__()
            self.opened = []

        @Slot(QUrl)
        def record(self, url):
            self.opened.append(url.toString())

    receiver = Receiver()
    parent = QWidget()
    parent.setFixedWidth(width)
    parent.show()
    dialogs, images, states = [], {}, []
    release = update.Release(
        "99.1.2", "https://example.invalid/setup.exe", "0" * 64, None, "2026-09-14", "https://example.invalid/notes"
    )

    def construct(available=None, *, version=__version__, project=PROJECT_URL, show=True):
        with patch.object(qt, "__version__", version), patch.object(qt, "PROJECT_URL", project):
            dialog = qt.AboutDialog(parent, available=available)
        dialogs.append(dialog)
        labels = dialog.findChildren(QLabel)
        assert len(labels) == 3
        head, identity, body = labels
        assert identity.objectName() == "buildIdentity"
        assert identity.text() == ("Exécution depuis les sources" if language == "fr" else "Running from source")
        parsed = Parsed(body.text())
        assert parsed.paragraphs[:3] == expected(project)
        assert len(parsed.paragraphs) == (4 if available is not None else 3)
        assert parsed.links == [SOURCE_URL, project] + ([available.notes_url] if available is not None else [])
        assert set(parsed.tags) <= {"p", "b", "i", "a"}
        assert head.text() == "<h2 style='margin:0'>Emerit " + html.escape(version) + "</h2>"
        assert body.wordWrap() and body.openExternalLinks()
        flags = Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        assert body.textInteractionFlags() == flags and body.focusPolicy() == Qt.FocusPolicy.StrongFocus
        buttons = dialog.findChild(QDialogButtonBox)
        assert buttons.standardButtons() == QDialogButtonBox.StandardButton.Close
        close = buttons.button(QDialogButtonBox.StandardButton.Close)
        assert close.text() == ("Fermer" if language == "fr" else "Close")
        if show:
            dialog.adjustSize()
            dialog.show()
            dialog.activateWindow()
            app.processEvents()
            assert close.isVisible() and close.isEnabled() and close.hasFocus()
            assert dialog.width() <= width
        return dialog, body, close

    def enter(body, href, dialog):
        assert body.hasFocus()
        assert body.hasSelectedText() and body.selectedText() == href
        before = len(receiver.opened)
        QTest.keyClick(body, Qt.Key.Key_Return)
        app.processEvents()
        assert receiver.opened[before:] == [href]
        assert dialog.isVisible() and parent.isVisible()

    def capture(dialog, body, close, key, href):
        assert body.hasFocus() and receiver.opened[-1] == href
        for widget in (body, close):
            point = widget.mapTo(dialog, QPoint(0, 0))
            assert dialog.rect().contains(point) and dialog.rect().contains(point + widget.rect().bottomRight())
        font = QRawFont.fromFont(body.font())
        assert font.familyName() == "Segoe UI"
        path = out / (key + ".png")
        assert dialog.grab().save(str(path))
        images[key] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "size": [dialog.width(), dialog.height()],
            "body_focus": True,
            "activated_href": href,
            "html": body.text(),
            "font": font.familyName(),
        }

    def rejected(dialog):
        app.processEvents()
        assert not dialog.isVisible() and dialog.result() == QDialog.DialogCode.Rejected
        assert parent.isVisible()

    QDesktopServices.setUrlHandler("https", receiver, "record")
    try:
        base, body, close = construct()
        QTest.keyClick(close, Qt.Key.Key_Tab)
        app.processEvents()
        QTest.keyClick(body, Qt.Key.Key_Tab)
        app.processEvents()
        enter(body, SOURCE_URL, base)
        QTest.keyClick(body, Qt.Key.Key_Tab)
        app.processEvents()
        enter(body, PROJECT_URL, base)
        capture(base, body, close, "base_project_focus", PROJECT_URL)
        QTest.keyClick(body, Qt.Key.Key_Tab)
        app.processEvents()
        assert close.hasFocus()
        QTest.keyClick(close, Qt.Key.Key_Space)
        rejected(base)
        states.extend(
            [
                "base_three_complete_blocks",
                "initial_close_focus",
                "project_tab_enter",
                "close_space_rejects_only_dialog",
            ]
        )

        announced, body, close = construct(release)
        QTest.keyClick(close, Qt.Key.Key_Tab)
        app.processEvents()
        QTest.keyClick(body, Qt.Key.Key_Tab)
        app.processEvents()
        enter(body, SOURCE_URL, announced)
        QTest.keyClick(body, Qt.Key.Key_Tab)
        app.processEvents()
        enter(body, PROJECT_URL, announced)
        QTest.keyClick(body, Qt.Key.Key_Tab)
        app.processEvents()
        enter(body, release.notes_url, announced)
        capture(announced, body, close, "announced_notes_focus", release.notes_url)
        QTest.keyClick(body, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
        app.processEvents()
        enter(body, PROJECT_URL, announced)
        QTest.keyClick(body, Qt.Key.Key_Tab)
        QTest.keyClick(body, Qt.Key.Key_Tab)
        app.processEvents()
        assert close.hasFocus()
        QTest.keyClick(close, Qt.Key.Key_Escape)
        rejected(announced)
        states.extend(
            [
                "announcement_fourth_block",
                "notes_tab_enter",
                "project_shift_tab_enter",
                "return_to_close",
                "escape_rejects_only_dialog",
            ]
        )

        if full:
            window_close, _body, _close = construct()
            assert window_close.close()
            rejected(window_close)
            hostile_version = '0.2.0<em>"version"</em>'
            hostile_project = "https://example.invalid/project?x='\"<img>&"
            hostile_notes = "https://example.invalid/notes?x='\"<script>&"
            hostile = update.Release(
                "<em>release</em>", release.setup_url, release.sha256, None, release.published, hostile_notes
            )
            _dialog, hostile_body, _close = construct(
                hostile, version=hostile_version, project=hostile_project, show=False
            )
            parsed = Parsed(hostile_body.text())
            assert set(parsed.tags) <= {"p", "b", "i", "a"}
            assert "<em>release</em>" in parsed.paragraphs[-1]
            assert hostile_notes in parsed.paragraphs[-1]
            assert parsed.links == [SOURCE_URL, hostile_project, hostile_notes]
            sentinel, calls = object(), []

            class DialogDouble:
                def __init__(self, owner, *, available):
                    calls.append((owner, available))

                def exec(self):
                    calls.append("exec")

            owner = SimpleNamespace(engine=SimpleNamespace(available_update=sentinel))
            with patch.object(qt, "AboutDialog", DialogDouble):
                qt.MainWindow.show_about(owner)
            assert calls == [(owner, sentinel), "exec"]
            states.extend(
                [
                    "window_close_rejects_only_dialog",
                    "hostile_html_values_escaped",
                    "show_about_transports_announcement_without_engine",
                ]
            )
    finally:
        QDesktopServices.unsetUrlHandler("https")
        for dialog in reversed(dialogs):
            dialog.hide()
            dialog.deleteLater()
        parent.hide()
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")
    result = {
        "passed": True,
        "language": language,
        "width": width,
        "dark": dark,
        "full_prototype_states": full,
        "states": states,
        "images": images,
        "opened_urls": receiver.opened,
        "url_handler_removed": True,
        "database_used": False,
        "engine_constructed": False,
        "native_geometry": True,
        "scope": "Direct real About dialogs with synthetic parent and intercepted native HTTPS; no service or main-window lifecycle claim",
    }
    (out / "receipt.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    return result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_about_blocks_links_and_dialog_only_closure_in_owned_child(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("EMERIT_") and key != "PYTHONPATH"}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path[:0]=[sys.argv[1]+'/src',sys.argv[1]];"
        "from tests.test_about_translation import run_about_scenario;"
        "run_about_scenario(Path(sys.argv[2]),language=sys.argv[3],width=944,dark=True,full=True)"
    )
    child = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, str(root), str(tmp_path / "about"), language],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    receipt = json.loads((tmp_path / "about/receipt.json").read_text("utf8"))
    assert receipt["passed"] and len(receipt["images"]) == 2 and receipt["url_handler_removed"]
