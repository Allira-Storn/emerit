# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Daily Recap actions in the actual preview, with offscreen Qt and synthetic Discord."""

from __future__ import annotations

from contextlib import closing
from datetime import timedelta

import pytest

from emerit import contribution, net, share
from emerit.storage import db
from tests.test_daily_report import AFTERNOON, THREAD, Discord, receipts
from tests.test_share import HOOK, TOKEN
from tests.test_share_report import Deferred, _window

pytest.importorskip("PySide6")


def configure(window, discord, monkeypatch, language="fr"):
    monkeypatch.setattr(net, "_default_opener", discord)
    monkeypatch.setattr(window.engine, "clock", lambda: discord.now)
    window.engine.forget_recap()
    window.engine.set_webhook("activity_bgs", THREAD)
    window.engine.set_webhook_language("activity_bgs", language)
    window.engine.flush_writes()
    window.squad_page.set_period("today")


def open_preview(window):
    from PySide6.QtWidgets import QApplication

    window.squad_page.share("bgs")
    QApplication.processEvents()
    return window.squad_page.share_dialog


@pytest.mark.parametrize("language", ["fr", "en"])
def test_publish_update_and_separate_in_the_real_preview(settings, monkeypatch, language):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app.strategy_qt import SEND_VIEW

    discord = Discord()
    other = "en" if language == "fr" else "fr"
    with _window(settings, monkeypatch, language=language) as window:
        configure(window, discord, monkeypatch, other)
        dialog = open_preview(window)
        assert dialog.lang.code == other
        assert dialog.send_button.text() == ("Publier" if language == "fr" else "Publish")
        assert "…5678" in dialog.destination.text() and "678" in dialog.destination.text()
        assert TOKEN not in dialog.destination.text() and "123456789" not in dialog.destination.text()
        assert [dialog.period_box.itemData(i) for i in range(dialog.period_box.count())] == list(contribution.PERIODS)
        assert dialog.separate_button.text() == ("Envoyer séparément" if language == "fr" else "Send separately")
        assert not dialog.separate_button.autoDefault()
        assert not dialog.separate_button.isDefault()
        assert dialog.choice() == ("today", "all", "bgs")
        dialog.send_button.setFocus()
        QTest.keyClick(dialog.send_button, Qt.Key.Key_Tab)
        assert dialog.separate_button.hasFocus()
        QTest.keyClick(dialog.separate_button, Qt.Key.Key_Tab)
        assert dialog.copy_button.hasFocus()
        QTest.keyClick(dialog.copy_button, Qt.Key.Key_Space)
        assert QApplication.clipboard().text() == share.to_markdown(dialog.payload, lang=dialog.lang)
        assert not discord.calls and not receipts(settings)
        deferred = Deferred(window, (SEND_VIEW,))
        monkeypatch.setattr(window, "_request_view", deferred)
        QTest.keyClick(dialog.send_button, Qt.Key.Key_Space)
        dialog.send_button.click()
        dialog.separate_button.click()
        assert len(deferred.waiting) == 1 and not discord.calls
        assert not dialog.send_button.isEnabled() and not dialog.separate_button.isEnabled()
        assert dialog.copy_button.isEnabled()
        deferred.run(0)
        assert discord.calls == [("POST", THREAD + "&wait=true", dialog.payload)]
        first = receipts(settings)
        discord.now = AFTERNOON + timedelta(hours=7)
        dialog = open_preview(window)
        for width in (944, 1536, 1920):
            window.resize(width, 768)
            QApplication.processEvents()
            assert dialog.width() <= width and 0 < dialog.height() <= 768
            assert dialog.preview.height() > 100
            assert dialog.choice_hint.width() >= dialog.choice_hint.sizeHint().width()
            buttons = [dialog.send_button, dialog.separate_button, dialog.copy_button]
            for i, button in enumerate(buttons):
                assert dialog.rect().contains(button.geometry())
                assert button.width() >= button.sizeHint().width()
                assert all(not button.geometry().intersects(other.geometry()) for other in buttons[i + 1 :])
            assert dialog.note.height() >= dialog.note.heightForWidth(dialog.note.width())
        for period in contribution.PERIODS:
            dialog.period_box.setCurrentIndex(dialog.period_box.findData(period))
            assert dialog.payload and dialog.send_button.text() == ("Mettre à jour" if language == "fr" else "Update")
            assert "15:00" in dialog.note.text()
        dialog.period_box.setCurrentIndex(dialog.period_box.findData("7d"))
        dialog.scope_box.setCurrentIndex(dialog.scope_box.findData("targets"))
        assert dialog.choice() == ("7d", "targets", "bgs")
        discord.body = b'{"id":"55"}'
        QTest.mouseClick(dialog.separate_button, Qt.MouseButton.LeftButton)
        deferred.run(1)
        assert discord.calls[-1] == ("POST", THREAD + "&wait=true", dialog.payload) and receipts(settings) == first
        discord.body = b'{"id":"42"}'
        dialog = open_preview(window)
        assert "15:00" in dialog.note.text()
        dialog.send_button.click()
        deferred.run(2)
        assert discord.calls[-1][:2] == ("PATCH", HOOK + "/messages/42?thread_id=678")
        assert (
            "mise à jour" in window.statusBar().currentMessage()
            if language == "fr"
            else "update" in window.statusBar().currentMessage()
        )
        dialog = open_preview(window)
        assert "22:00" in dialog.note.text()
        discord.now += timedelta(hours=2)
        dialog._expire()
        assert not dialog.send_button.isEnabled() and not dialog.separate_button.isEnabled()
        dialog.send()
        assert len(deferred.waiting) == 3
        dialog.reject()
        dialog = open_preview(window)
        assert dialog.send_button.text() == ("Publier" if language == "fr" else "Publish")
        dialog.reject()


def test_unidentified_commander_can_copy_or_send_separately_only(settings, monkeypatch):
    discord = Discord()
    with _window(settings, monkeypatch) as window:
        with closing(db.connect(settings.db_path)) as conn, db.write_transaction(conn):
            conn.execute("UPDATE journal_files SET commander_scope=NULL")
        configure(window, discord, monkeypatch)
        dialog = open_preview(window)
        assert "Commandant non identifié" in dialog.note.text()
        assert dialog.copy_button.isEnabled() and dialog.separate_button.isEnabled()
        assert not dialog.send_button.isEnabled()
        dialog.send()
        assert not discord.calls
        dialog.separate_button.click()
        assert len(discord.calls) == 1 and not receipts(settings)


@pytest.mark.parametrize("failure", ["lost", "deleted"])
def test_a_failed_daily_click_never_causes_an_implicit_publication(settings, monkeypatch, failure):
    discord = Discord()
    with _window(settings, monkeypatch) as window:
        configure(window, discord, monkeypatch)
        if failure == "deleted":
            open_preview(window).send_button.click()
            discord.status, discord.body = 404, b'{"code":10008}'
        else:
            discord.status = 0
        dialog = open_preview(window)
        dialog.send_button.click()
        assert not dialog.send_button.isEnabled() and dialog.copy_button.isEnabled()
        assert dialog.isVisible() and TOKEN not in dialog.status.text()
        assert ("supprimé" if failure == "deleted" else "Vérifie") in dialog.status.text()
        count = len(discord.calls)
        dialog.send()
        dialog.reject()
        dialog = open_preview(window)
        assert len(discord.calls) == count
        assert dialog.send_button.isEnabled() is (failure == "deleted")
        assert ("supprimé" if failure == "deleted" else "Vérifie") in dialog.note.text()
        dialog.reject()
