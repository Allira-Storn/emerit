from __future__ import annotations

from datetime import UTC, datetime

import pytest

from emerit import i18n, share

NOW = datetime(2026, 11, 10, 7, 0, tzinfo=UTC)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_preview_shows_each_message_and_refusal_without_network(language, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from emerit.app.settings_qt import AutoPreview

    app = QApplication.instance() or QApplication([])
    original = share.preview_html
    monkeypatch.setattr(share, "preview_html", lambda payload, *, lang: original(payload, NOW, lang=lang))
    i18n.install(language)
    first = {"embeds": [{"title": "Synthetic Alpha", "description": "First alert"}]}
    second = {"embeds": [{"title": "Synthetic Beta", "description": "Second alert"}]}
    data = {
        "language": language,
        "scope": {},
        "alerts": first,
        "alert_batches": [first, second],
        "alert_refusals": ["Synthetic <refused>"],
        "report": {"embeds": [{"title": "Weekly report"}]},
    }
    parent = QWidget()
    dialog = AutoPreview(parent, "powerplay", data)
    try:
        dialog.show()
        app.processEvents()
        text = dialog.preview.toPlainText()
        assert "Synthetic Alpha" in text and "Synthetic Beta" in text and "Synthetic <refused>" in text
        assert text.index("Synthetic Alpha") < text.index("Synthetic Beta") < text.index("Synthetic <refused>")
        assert "Weekly report" in text
    finally:
        dialog.close()
        dialog.deleteLater()
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_preview_refused_only_does_not_claim_no_pending_alerts(language, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from emerit.app.settings_qt import AutoPreview

    app = QApplication.instance() or QApplication([])
    original = share.preview_html
    monkeypatch.setattr(share, "preview_html", lambda payload, *, lang: original(payload, NOW, lang=lang))
    i18n.install(language)
    parent = QWidget()
    data = {
        "language": language,
        "scope": {},
        "alerts": None,
        "alert_refusals": ["Synthetic refusal"],
        "report": {"embeds": [{"title": "Weekly report"}]},
        "current": 1,
    }
    dialog = AutoPreview(parent, "powerplay", data)
    try:
        dialog.show()
        app.processEvents()
        text = dialog.preview.toPlainText()
        assert "Synthetic refusal" in text
        assert "Aucune alerte en attente" not in text and "No alerts pending" not in text
    finally:
        dialog.close()
        dialog.deleteLater()
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")
