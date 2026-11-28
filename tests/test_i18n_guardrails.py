# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""E0: monotone source coverage, portable review packets and a strict offscreen English window."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import i18n, terms
from emerit.config import Settings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import messages  # noqa: E402


def _registry(path: Path, files: dict[str, dict[str, int]]) -> None:
    path.write_text(json.dumps({"version": 1, "files": files}), encoding="utf-8")


def test_source_discovery_includes_new_clean_and_dirty_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "src" / "emerit"
    source.mkdir(parents=True)
    monkeypatch.setattr(messages, "ROOT", tmp_path)
    monkeypatch.setattr(messages, "SRC", source)
    (source / "clean.py").write_text('label = tr("Prêt")\n', encoding="utf-8")
    baseline = messages.lint_snapshot()
    assert baseline == {"src/emerit/clean.py": {}}
    (source / "new.py").write_text('label = "Nouveau gisement"\n', encoding="utf-8")
    assert "unregistered" in messages.registry_violations(messages.lint_snapshot(), baseline)[0]
    (source / "new.py").write_text('label = "Un nouveau gisement"\n', encoding="utf-8")
    current = messages.lint_snapshot()
    assert current["src/emerit/new.py"] == {"Un nouveau gisement": 1}
    errors = messages.registry_violations(current, baseline, register_clean=True)
    assert len(errors) == 2 and "new French" in errors[1]
    (source / "new.py").write_text('label = tr("Un nouveau gisement")\n', encoding="utf-8")
    assert messages.registry_violations(messages.lint_snapshot(), baseline)
    assert messages.registry_violations(messages.lint_snapshot(), baseline, register_clean=True) == []


def test_registry_locks_decreases_and_cannot_trade_or_restore_debt(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    baseline = {"src/emerit/a.py": {"Une mesure": 2, "Un détail": 1}, "src/emerit/clean.py": {}}
    _registry(registry, baseline)
    assert messages.registry_violations(baseline, messages.read_registry(registry)) == []
    replacement = {"src/emerit/a.py": {"Une mesure": 2, "Un autre détail": 1}}
    assert messages.registry_violations(replacement, baseline)
    original = registry.read_bytes()
    with pytest.raises(ValueError, match="new French"):
        messages.accept_decreases(replacement, registry)
    assert registry.read_bytes() == original
    reduced = {"src/emerit/a.py": {"Une mesure": 1}, "src/emerit/clean.py": {}, "src/emerit/new.py": {}}
    assert messages.registry_violations(reduced, baseline, register_clean=True) == []
    messages.accept_decreases(reduced, registry)
    assert messages.read_registry(registry) == reduced
    with pytest.raises(ValueError, match="new French"):
        messages.accept_decreases(baseline, registry)
    messages.accept_decreases({"src/emerit/clean.py": {}}, registry)
    assert messages.read_registry(registry)["src/emerit/a.py"] == {}
    with pytest.raises(ValueError, match="new French"):
        messages.accept_decreases(reduced, registry)


def test_repository_debt_cannot_increase() -> None:
    current = messages.lint_snapshot()
    previous = messages.read_registry()
    assert messages.registry_violations(current, previous) == []
    assert set(current) == set(messages.source_files())
    assert current["src/emerit/share.py"] == {}
    assert current["src/emerit/cli.py"] == {}  # the explicit terminal exception, never an implicit omission


def test_exact_technical_exceptions_do_not_exempt_french_prose(tmp_path, monkeypatch):
    source = tmp_path / "src/emerit/storage"
    source.mkdir(parents=True)
    path = source / "usage.py"
    path.write_text('codec = "utf-16-le"\nlabel = "Une donnée inconnue"\n', encoding="utf-8")
    monkeypatch.setattr(messages, "ROOT", tmp_path)
    found = messages.lint(("src/emerit/storage/usage.py",))
    assert [text for _file, _line, text in found] == ["Une donnée inconnue"]


def test_exact_prospect_sql_exception_keeps_display_prose_checked(tmp_path, monkeypatch):
    source = tmp_path / "src/emerit"
    source.mkdir(parents=True)
    path = source / "trials.py"
    sql = "CASE WHEN length(CAST(prospect_event_summary AS BLOB)) <= ? THEN prospect_event_summary END"
    path.write_text(f"query = {sql!r}\nlabel = 'Une donnée inconnue'\n", encoding="utf-8")
    monkeypatch.setattr(messages, "ROOT", tmp_path)
    found = messages.lint(("src/emerit/trials.py",))
    assert [text for _file, _line, text in found] == ["Une donnée inconnue"]


def test_review_packet_preserves_context_plural_and_references(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "src" / "emerit"
    source.mkdir(parents=True)
    module = source / "sample.py"
    module.write_text(
        'tr("Un <test>")\npgettext("action", "Annuler")\nntr("Un item", "Des items", 2)\n', encoding="utf-8"
    )
    monkeypatch.setattr(messages, "ROOT", tmp_path)
    monkeypatch.setattr(messages, "SRC", source)
    monkeypatch.setattr(messages, "RULES_FILE", tmp_path / "missing.toml")
    monkeypatch.setattr(messages, "read_po", lambda path: {})
    rows = messages.review_rows(("src/emerit/sample.py",))
    assert len(rows) == 3
    assert rows[1]["context"] == "action" and rows[1]["references"] == ["src/emerit/sample.py:2"]
    assert rows[2]["plural"] == "Des items"
    contextual = messages.review_rows(shared_short=True)
    assert len(contextual) == 1 and contextual[0]["context"] == "action"
    output = tmp_path / "review.html"
    assert messages.write_review(output, ("src/emerit/sample.py",)) == 3
    rendered = output.read_text(encoding="utf-8")
    assert "Un &lt;test&gt;" in rendered and "[MISSING TRANSLATION]" in rendered
    assert messages.review_rows(("src/emerit/elsewhere.py",)) == []


class _StrictCatalogue:
    """Exercise already-imported tr/ntr aliases as well as explicit interface Lang instances."""

    def __init__(self, language: i18n.Lang) -> None:
        self.language = language
        self.seen: list[str] = []

    def gettext(self, text: str) -> str:
        # Shared column builders also pass these two language-neutral action glyphs through tr().
        if text in {"+", "➤"}:
            return text
        result = self.language.tr(text)
        self.seen.append(result)
        return result

    def ngettext(self, singular: str, plural: str, count: int) -> str:
        result = self.language.ntr(singular, plural, count)
        self.seen.append(result)
        return result

    def pgettext(self, context: str, text: str) -> str:
        result = self.language.pgettext(context, text)
        self.seen.append(result)
        return result


def _widget_texts(window: Any) -> list[str]:
    from PySide6.QtCore import QModelIndex, Qt
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import (
        QAbstractButton,
        QAbstractItemView,
        QComboBox,
        QLabel,
        QListWidget,
        QPlainTextEdit,
        QTabBar,
        QTextEdit,
        QWidget,
    )

    result = []
    for action in window.findChildren(QAction):
        result.extend((action.text(), action.toolTip(), action.statusTip()))
    for widget in [window, *window.findChildren(QWidget)]:
        result.extend((widget.toolTip(), widget.statusTip(), widget.windowTitle()))
        if isinstance(widget, (QLabel, QAbstractButton)):
            result.append(widget.text())
        elif isinstance(widget, QComboBox):
            result.extend(widget.itemText(index) for index in range(widget.count()))
        elif isinstance(widget, QListWidget):
            # QListWidget's private C++ model does not expose columnCount through PySide.
            for row in range(widget.count()):
                item = widget.item(row)
                result.extend((item.text(), item.toolTip()))
        elif isinstance(widget, (QTextEdit, QPlainTextEdit)):
            result.append(widget.toPlainText())
        elif isinstance(widget, QTabBar):
            for index in range(widget.count()):
                result.extend((widget.tabText(index), widget.tabToolTip(index)))
        if isinstance(widget, QAbstractItemView) and not isinstance(widget, QListWidget) and widget.model() is not None:
            model = widget.model()
            for column in range(model.columnCount(QModelIndex())):
                result.append(str(model.headerData(column, Qt.Orientation.Horizontal) or ""))
                for row in range(model.rowCount(QModelIndex())):
                    index = model.index(row, column)
                    for role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
                        result.append(str(model.data(index, role) or ""))
    return result


def test_english_window_uses_strict_catalogue_offscreen(
    settings: Settings, conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing marked translations fail on actual widgets; unmarked debt remains explicitly tracked by the lint."""
    pytest.importorskip("PySide6")
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication, QLabel

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    old_font = app.font()
    if sys.platform == "win32":
        for name in ("segoeui.ttf", "segoeuib.ttf", "seguisym.ttf"):
            assert QFontDatabase.addApplicationFont(str(Path("C:/Windows/Fonts") / name)) >= 0
        app.setFont(QFont("Segoe UI", 9))
    # The engine is never started; every visible component receives only the temporary fixture's local state.
    i18n.install("en")
    terms.install("en")
    english = i18n.lang("en", strict=True)
    assert english.code == "en"
    strict = _StrictCatalogue(english)
    app_engine = AppEngine(
        settings, enable_journal=False, enable_eddn=False, clock=lambda: datetime(2026, 10, 7, 12, tzinfo=UTC)
    )
    window = None
    try:
        with monkeypatch.context() as language_patch:
            language_patch.setattr(i18n, "_active", strict)
            language_patch.setattr(i18n, "interface", lambda: english)
            window = MainWindow(app_engine, settings)
            window.timer.stop()
            window.resize(944, 850)
            window.show()
            app.processEvents()
            texts = _widget_texts(window) + strict.seen
            assert len(texts) > 100
            missing_translations = sorted({text for text in texts if "⟦" in text})
            assert missing_translations == []
            assert window.tabs.tabText(0) == "Here"
            assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
            # Prove the rendered-widget detector catches a missing translation, including an imported alias.
            from emerit.i18n import tr as imported_tr

            missing = QLabel(imported_tr("Un libellé synthétique absent du catalogue"), window)
            assert missing.text().startswith("⟦")
            assert any("⟦" in text for text in _widget_texts(window))
    finally:
        if window is not None:
            window.timer.stop()
            app_engine.unsubscribe(window.listener)
            window.close()
        app_engine.stop()
        app.setFont(old_font)
        i18n.install("fr")
        terms.install("fr")
