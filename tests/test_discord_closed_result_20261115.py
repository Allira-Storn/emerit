"""Synthetic manual-sharing results after an already-open preview is closed."""

from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QWidget
from shiboken6 import isValid

from emerit import i18n, share
from emerit.app.engine import RecapSuperseded
from emerit.app.strategy_qt import SharePreview


@pytest.fixture(scope="session")
def qt_application():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qt_application):
    app = qt_application
    main = QMainWindow()
    page = QWidget(main)
    page.main = main
    page.engine = SimpleNamespace(channel_lang=lambda _kind: i18n.lang("fr"))
    main.setCentralWidget(page)
    main.show()
    app.processEvents()
    yield main, page
    try:
        dialogs = main.findChildren(QDialog)
        for dialog in dialogs:
            dialog.close()
            dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert all(not isValid(dialog) for dialog in dialogs)
    finally:
        try:
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            assert not isValid(main) and not isValid(page)
        finally:
            i18n.install("fr")


class Unprintable(Exception):
    def __str__(self):
        raise AssertionError("A closed preview must not format the exception")


@pytest.mark.parametrize(
    ("kind", "french", "english"),
    [
        ("powerplay", "Bot Powerplay", "Powerplay bot"),
        ("bgs", "Bot BGS", "BGS bot"),
        ("activity_powerplay", "Bilan Powerplay", "Powerplay recap"),
        ("activity_bgs", "Bilan BGS", "BGS recap"),
        ("activity", "Bilan", "Recap"),
    ],
)
@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("error", [Unprintable(), RuntimeError("fictional-secret-token")])
def test_closed_failure_is_safe_and_names_actual_destination(window, kind, french, english, language, error):
    i18n.install(language)
    main, page = window
    preview = SharePreview(page, kind, None, True)
    preview.status.setText("unchanged")
    preview.show()
    preview.reject()
    preview.sending = True
    preview.sent(error)
    name = french if language == "fr" else english
    expected = (
        f"Envoi non confirmé ({name}). Vérifie dans Discord avant de renvoyer."
        if language == "fr"
        else f"Send not confirmed ({name}). Check Discord before sending again."
    )
    assert main.statusBar().currentMessage() == expected
    assert preview.status.text() == "unchanged"
    assert not preview.sending
    assert "fictional-secret-token" not in main.statusBar().currentMessage()


@pytest.mark.parametrize("language", ["fr", "en"])
def test_closed_superseded_personal_preview_clears_its_context(window, language):
    i18n.install(language)
    main, page = window
    preview = SharePreview(page, "activity_bgs", None, True)
    preview.payload = {"content": "synthetic"}
    preview.personal_context = {"synthetic": True}
    preview.show()
    preview.reject()
    preview.sent(RecapSuperseded())
    expected = (
        "Envoi non effectué (Bilan BGS) : le bilan a changé. Réouvre l'aperçu."
        if language == "fr"
        else "Message not sent (BGS recap): the recap has changed. Reopen the preview."
    )
    assert main.statusBar().currentMessage() == expected
    assert preview.payload is None and preview.personal_context is None
    assert not preview.send_button.isEnabled() and not preview.copy_button.isEnabled()


def test_visible_preview_retains_the_existing_error_detail(window):
    _main, page = window
    preview = SharePreview(page, "bgs", None, True)
    preview.show()
    QApplication.processEvents()
    assert preview.isVisible()
    preview.sent(RuntimeError("synthetic visible detail"))
    assert "synthetic visible detail" in preview.status.text()


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("fr", "Le message a peut-être été publié. Vérifie dans Discord avant de renvoyer."),
        ("en", "The message may have been posted. Check Discord before sending again."),
    ],
)
def test_visible_unconfirmed_send_uses_only_fixed_text(window, language, expected):
    class UnsafeText(share.ManualSendUnconfirmed):
        def __str__(self):
            raise AssertionError("The exception must not be stringified")

    i18n.install(language)
    _main, page = window
    preview = SharePreview(page, "bgs", None, True)
    preview.show()
    QApplication.processEvents()
    preview.sent(UnsafeText("FAKE_TOKEN"))
    assert expected in preview.status.text()
    assert "FAKE_TOKEN" not in preview.status.text()
