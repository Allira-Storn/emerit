from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from emerit import alerts, i18n, share

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("kind", "enabled", "conflicts", "expected"),
    [
        ("powerplay", False, False, []),
        ("powerplay", True, False, ["powerplay"]),
        ("bgs", False, False, []),
        ("bgs", True, False, ["bgs"]),
        ("bgs", False, True, ["bgs_conflict"]),
        ("bgs", True, True, ["bgs", "bgs_conflict"]),
    ],
)
def test_preview_reports_configuration_without_new_memory_or_network_access(
    monkeypatch, kind, enabled, conflicts, expected
):
    config = {
        "powerplay": alerts.PowerplayAuto(alerts=enabled),
        "bgs": alerts.BgsAuto(alerts=enabled, conflicts=conflicts),
    }
    snapshot = SimpleNamespace(defense=["defense"], approach=["approach"], conflicts=["conflict"])
    calls = []
    monkeypatch.setattr(alerts, "snapshot", lambda *args, **kwargs: snapshot)
    monkeypatch.setattr(alerts, "pending", lambda _conn, family, _current, _policy, _now: calls.append(family) or [])
    monkeypatch.setattr(alerts, "report_message", lambda *args, **kwargs: {"embeds": [{"title": "Report"}]})
    scope = SimpleNamespace(info=lambda: {"synthetic": True})
    result = alerts.preview(None, None, scope, config, kind, NOW, lang=share.channel_lang(kind, "en"))
    assert result["alerts_enabled"] is enabled
    assert calls == expected
    assert result["alerts"] is None
    assert result["report"] == {"embeds": [{"title": "Report"}]}
    if kind == "bgs":
        assert result["conflicts_enabled"] is conflicts
    else:
        assert "conflicts_enabled" not in result


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    ("kind", "enabled", "conflicts", "expected"),
    [
        ("powerplay", True, None, ("Alertes de défense Powerplay activées.",)),
        ("powerplay", False, None, ("Alertes de défense Powerplay désactivées.",)),
        ("powerplay", None, None, ("État des alertes de défense Powerplay indisponible.",)),
        ("powerplay", 1, None, ("État des alertes de défense Powerplay indisponible.",)),
        ("bgs", False, False, ("Alertes de rapprochement BGS désactivées.", "Alertes de conflit BGS désactivées.")),
        ("bgs", False, True, ("Alertes de rapprochement BGS désactivées.", "Alertes de conflit BGS activées.")),
        ("bgs", True, False, ("Alertes de rapprochement BGS activées.", "Alertes de conflit BGS désactivées.")),
        ("bgs", True, True, ("Alertes de rapprochement BGS activées.", "Alertes de conflit BGS activées.")),
        (
            "bgs",
            None,
            True,
            ("État des alertes de rapprochement BGS indisponible.", "Alertes de conflit BGS activées."),
        ),
        (
            "bgs",
            True,
            None,
            ("Alertes de rapprochement BGS activées.", "État des alertes de conflit BGS indisponible."),
        ),
    ],
)
def test_preview_describes_each_family_without_claiming_delivery(
    monkeypatch, language, kind, enabled, conflicts, expected
):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from emerit.app.settings_qt import AutoPreview

    app = QApplication.instance() or QApplication([])
    original = share.preview_html
    monkeypatch.setattr(share, "preview_html", lambda payload, *, lang: original(payload, NOW, lang=lang))
    i18n.install(language)
    data = {"language": language, "alerts": None, "current": 3, "report": {"embeds": [{"title": "Report"}]}}
    if enabled is not None:
        data["alerts_enabled"] = enabled
    if conflicts is not None:
        data["conflicts_enabled"] = conflicts
    parent = QWidget()
    dialog = AutoPreview(parent, kind, data)
    try:
        text = dialog.preview.toPlainText()
        assert all(i18n.tr(word) in text for word in expected)
        assert "déjà envoyée" not in text and "already sent" not in text
        assert "Report" in text
        if type(enabled) is not bool or (kind == "bgs" and type(conflicts) is not bool):
            assert i18n.tr("Aucune alerte en attente pour les observations disponibles.") not in text
    finally:
        dialog.close()
        dialog.deleteLater()
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_inconsistent_single_payload_and_batches_are_all_retained(monkeypatch, language):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from emerit.app.settings_qt import AutoPreview

    app = QApplication.instance() or QApplication([])
    original = share.preview_html
    monkeypatch.setattr(share, "preview_html", lambda payload, *, lang: original(payload, NOW, lang=lang))
    i18n.install(language)
    data = {
        "language": language,
        "alerts_enabled": True,
        "alerts": {"embeds": [{"title": "Legacy"}]},
        "alert_batches": [{"embeds": [{"title": "Batch"}]}],
        "report": {"embeds": [{"title": "Report"}]},
    }
    parent = QWidget()
    dialog = AutoPreview(parent, "powerplay", data)
    try:
        text = dialog.preview.toPlainText()
        assert i18n.tr("État des alertes incohérent ; aperçu conservé.") in text
        assert text.index("Legacy") < text.index("Batch") < text.index("Report")
    finally:
        dialog.close()
        dialog.deleteLater()
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    ("kind", "enabled", "conflicts"),
    [
        ("powerplay", False, False),
        ("powerplay", True, False),
        ("bgs", False, False),
        ("bgs", False, True),
        ("bgs", True, False),
        ("bgs", True, True),
    ],
)
def test_real_engine_preview_reaches_dialog_without_writes_or_requests(
    settings, monkeypatch, language, kind, enabled, conflicts
):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from emerit import net
    from emerit.app.engine import AppEngine
    from emerit.app.settings_qt import AutoPreview
    from emerit.storage import repo
    from tests.test_alerts import NOW as FIXTURE_NOW
    from tests.test_alerts import Discord, _history, _universe

    conn = _universe(settings)
    _history(conn)
    config = {
        # Both defence alerts in this universe are outside the faction's territory.
        "powerplay": alerts.PowerplayAuto(alerts=enabled if kind == "powerplay" else False, controlled_only=False),
        "bgs": alerts.BgsAuto(alerts=enabled if kind == "bgs" else False, conflicts=conflicts),
    }
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, alerts.SETTINGS_META_KEY, alerts.dump_settings(config))
    conn.execute("COMMIT")
    conn.close()
    app = QApplication.instance() or QApplication([])
    i18n.install(language)
    engine = AppEngine(
        replace(settings, reference_system="Maison"),
        enable_journal=False,
        enable_eddn=False,
        clock=lambda: FIXTURE_NOW,
    )
    original_read = engine._read
    statements = []

    def observed_read():
        connection = original_read()
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(engine, "_read", observed_read)
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    original = share.preview_html
    monkeypatch.setattr(share, "preview_html", lambda payload, *, lang: original(payload, NOW, lang=lang))
    parent = QWidget()
    dialog = None
    try:
        result = engine.auto_preview(kind)
        assert result["alerts_enabled"] is enabled
        if kind == "powerplay" or enabled or not conflicts:
            assert result["current"] > 0
        if kind == "bgs":
            assert result["conflicts_enabled"] is conflicts
        dialog = AutoPreview(parent, kind, result)
        text = dialog.preview.toPlainText()
        assert i18n.tr("Rapport de la semaine") in text
        assert "déjà envoyée" not in text and "already sent" not in text
        assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")) for sql in statements)
        assert discord.requests == []
    finally:
        if dialog is not None:
            dialog.close()
            dialog.deleteLater()
        parent.deleteLater()
        engine.stop()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_disabled_preview_preserves_batches_and_refusals_when_legacy_first_payload_is_absent(monkeypatch, language):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from emerit.app.settings_qt import AutoPreview

    app = QApplication.instance() or QApplication([])
    original = share.preview_html
    monkeypatch.setattr(share, "preview_html", lambda payload, *, lang: original(payload, NOW, lang=lang))
    i18n.install(language)
    first = {"embeds": [{"title": "Alpha"}]}
    second = {"embeds": [{"title": "Beta"}]}
    data = {
        "language": language,
        "alerts_enabled": False,
        "alerts": None,
        "alert_batches": [first, second],
        "alert_refusals": ["Refused"],
        "report": {"embeds": [{"title": "Report"}]},
    }
    parent = QWidget()
    dialog = AutoPreview(parent, "powerplay", data)
    try:
        text = dialog.preview.toPlainText()
        assert i18n.tr("État des alertes incohérent ; aperçu conservé.") in text
        assert text.index("Alpha") < text.index("Beta") < text.index("Refused") < text.index("Report")
        assert i18n.tr("Aucune alerte en attente pour les observations disponibles.") not in text
    finally:
        dialog.close()
        dialog.deleteLater()
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_preview_report_copy_and_close_remain_keyboard_accessible(monkeypatch, language):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton, QWidget

    from emerit.app.settings_qt import AutoPreview

    app = QApplication.instance() or QApplication([])
    original = share.preview_html
    monkeypatch.setattr(share, "preview_html", lambda payload, *, lang: original(payload, NOW, lang=lang))
    i18n.install(language)
    data = {
        "language": language,
        "alerts_enabled": False,
        "alerts": None,
        "report": {"embeds": [{"title": "Synthetic copied report"}]},
    }
    parent = QWidget()
    dialog = AutoPreview(parent, "powerplay", data)
    try:
        dialog.show()
        app.processEvents()
        buttons = dialog.findChildren(QPushButton)
        copy = next(button for button in buttons if button.text() == i18n.tr("Copier le rapport pour Discord"))
        close = next(button for button in buttons if button.text() == i18n.tr("Fermer"))
        copy.setFocus()
        QTest.keyClick(copy, Qt.Key.Key_Space)
        assert "Synthetic copied report" in app.clipboard().text()
        close.setFocus()
        QTest.keyClick(close, Qt.Key.Key_Space)
        assert not dialog.isVisible()
    finally:
        dialog.close()
        dialog.deleteLater()
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")
