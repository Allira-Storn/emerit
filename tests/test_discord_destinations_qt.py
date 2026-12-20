# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Exercise four distinct synthetic endpoints through their real preview controls."""

from __future__ import annotations

import copy

import pytest

from emerit import i18n, net, share
from tests.test_share import HOOK, Capture
from tests.test_share_report import Deferred, _window

HOOKS = {
    "powerplay": HOOK.replace("123456789012345678", "223456789012345678"),
    "bgs": HOOK.replace("123456789012345678", "323456789012345678"),
    "activity_powerplay": HOOK.replace("123456789012345678", "423456789012345678"),
    "activity_bgs": HOOK.replace("123456789012345678", "523456789012345678"),
}


@pytest.mark.parametrize("kind", share.CURRENT_WEBHOOK_KINDS)
def test_an_unlinked_preview_opens_only_its_own_destination(settings, monkeypatch, kind):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    with _window(settings, monkeypatch) as window:
        capture = Capture()
        monkeypatch.setattr(net, "_default_opener", capture)
        window.show()
        if kind in share.KINDS:
            page = window.strategy_page
            page.refresh(force=True)
            page.share_digest(kind)
        else:
            page = window.squad_page
            page.share("powerplay")
            if kind == "activity_bgs":
                preview = page.share_dialog
                preview.part_box.setCurrentIndex(preview.part_box.findData("bgs"))
        preview = page.share_dialog
        assert preview.kind == kind and preview.payload is not None
        assert (
            preview.copy_button.isEnabled() and not preview.send_button.isEnabled() and preview.link_button.isVisible()
        )
        assert not any(
            button.autoDefault() or button.isDefault()
            for button in (preview.send_button, preview.copy_button, preview.link_button)
        )
        preview.link_button.setFocus()
        QTest.keyClick(preview.link_button, Qt.Key.Key_Space)
        QApplication.processEvents()
        assert not preview.isVisible() and window.tabs.currentWidget() is window.settings_page
        assert window.settings_page.section == "discord"
        assert window.discord_channels.currentIndex() == share.CURRENT_WEBHOOK_KINDS.index(kind)
        assert window.focusWidget() is window.webhook_edits[kind]
        window.activateWindow()
        QApplication.processEvents()
        assert window.webhook_edits[kind].hasFocus()
        assert capture.requests == [] and not window.engine.webhooks()[kind]["configured"]


@pytest.mark.parametrize("failure", ("invalid", "io", "lease"))
def test_unreadable_public_link_offers_copy(settings, monkeypatch, failure):
    from emerit.storage import db, repo

    with _window(settings, monkeypatch) as window:
        page = window.strategy_page
        page.refresh(force=True)

        ordinary = repo.get_meta

        def unavailable(conn, key):
            if key == share.WEBHOOK_META_KEYS["powerplay"]:
                if failure == "io":
                    raise OSError("synthetic status read failure")
                if failure == "lease":
                    raise db.UsageError("synthetic database lease failure")
                return "synthetic invalid link"
            return ordinary(conn, key)

        monkeypatch.setattr(repo, "get_meta", unavailable)
        page.share_digest("powerplay")
        preview = page.share_dialog
        assert preview.note.text() == "État du lien indisponible."
        assert (
            preview.copy_button.isEnabled() and preview.link_button.isHidden() and not preview.send_button.isEnabled()
        )
        preview._open_destination_settings()
        assert preview.isVisible()


def test_recap_changed_before_linking_keeps_the_stale_preview_open(settings, monkeypatch):
    with _window(settings, monkeypatch) as window:
        page = window.squad_page
        page.share("powerplay")
        preview = page.share_dialog
        assert preview.link_button.isVisible()
        window.engine.forget_recap()
        preview.link_button.click()
        assert preview.isVisible() and preview.link_button.isHidden() and not preview.copy_button.isEnabled()
        assert "Le bilan a changé" in preview.status.text()


@pytest.mark.parametrize("change", ("replace", "remove", "language", "thread"))
def test_public_preview_keeps_its_message_when_the_destination_changes_before_dispatch(settings, monkeypatch, change):
    from PySide6.QtWidgets import QApplication

    with _window(settings, monkeypatch) as window:
        engine, page = window.engine, window.strategy_page
        capture = Capture()
        monkeypatch.setattr(net, "_default_opener", capture)
        deferred = Deferred(window, ("share_send",))
        monkeypatch.setattr(window, "_request_view", deferred)
        engine.set_webhook("powerplay", HOOK)
        engine.set_webhook_language("powerplay", "fr")
        page.share_digest("powerplay")
        old = page.share_dialog
        text = share.to_markdown(old.payload, lang=old.lang)
        old.send_button.click()
        new_url = HOOKS["powerplay"] if change == "replace" else HOOK + "?thread_id=42" if change == "thread" else HOOK
        if change == "language":
            engine.set_webhook_language("powerplay", "en")
            old.reject()
        else:
            engine.set_webhook("powerplay", None if change == "remove" else new_url)
        deferred.run(0)
        assert not capture.requests and not old.send_button.isEnabled() and old.copy_button.isEnabled()
        if change == "language":
            assert window.statusBar().currentMessage().startswith("Message non envoyé.")
        old.copy()
        assert QApplication.clipboard().text() == text
        old.send()
        assert len(deferred.waiting) == 1
        old.reject()
        if change == "remove":
            page.share_digest("powerplay")
            assert page.share_dialog.link_button.isVisible() and not page.share_dialog.send_button.isEnabled()
            page.share_dialog.reject()
            engine.set_webhook("powerplay", new_url)
        page.share_digest("powerplay")
        fresh = page.share_dialog
        assert fresh.send_button.isEnabled()
        engine.set_webhook("bgs", HOOKS["bgs"])
        fresh.send_button.click()
        deferred.run(1)
        separator = "&" if "?" in new_url else "?"
        assert capture.requests == [("POST", new_url + separator + "wait=true", fresh.payload)]


@pytest.mark.parametrize("kind", ("digest", "bgs_card", "unlinked"))
def test_public_preparation_keeps_the_destination_and_language_of_the_first_click(settings, monkeypatch, kind):
    from PySide6.QtWidgets import QApplication

    with _window(settings, monkeypatch) as window:
        engine, page = window.engine, window.strategy_page
        capture = Capture()
        monkeypatch.setattr(net, "_default_opener", capture)
        if kind != "unlinked":
            engine.set_webhook("bgs", HOOK)
            engine.set_webhook_language("bgs", "fr")
        deferred = Deferred(window, ("share_detail", "public_preview"))
        monkeypatch.setattr(window, "_request_view", deferred)
        if kind != "bgs_card":
            expected = engine.digest_payload("bgs")
            page.share_digest("bgs")
        else:
            card = {"kind": "bgs", "address": 101}
            monkeypatch.setattr(engine, "strategy_detail", lambda address: {"address": address})
            monkeypatch.setattr(share, "card_message", lambda card, detail, *, lang: {"content": lang.code})
            expected = {"content": "fr"}
            page.share_card(card)
        engine.set_webhook("bgs", HOOKS["bgs"])
        engine.set_webhook_language("bgs", "en")
        deferred.run(0)
        old = page.share_dialog
        assert old.lang.code == "fr" and old.payload == expected and "Rouvre l’aperçu" in old.note.text()
        assert not old.send_button.isEnabled() and old.copy_button.isEnabled()
        assert old.link_button.isHidden()
        old.copy()
        assert QApplication.clipboard().text() == share.to_markdown(expected, lang=old.lang)
        old.send()
        assert not capture.requests


def test_settings_names_four_roles_without_reusing_the_saved_legacy_link(settings, monkeypatch):
    with _window(settings, monkeypatch) as window:
        assert [window.discord_channels.tabText(i) for i in range(4)] == [
            "Bot Powerplay · non relié",
            "Bot BGS · non relié",
            "Bilan Powerplay · non relié",
            "Bilan BGS · non relié",
        ]
        assert not window.discord_channels.usesScrollButtons()
        assert all(window.discord_channels.tabToolTip(i) == window.discord_channels.tabText(i) for i in range(4))
        assert set(window.webhook_edits) == set(HOOKS)
        assert set(window.webhook_languages) == set(HOOKS)
        assert set(window.auto_controls) == {"powerplay", "bgs"}
        assert window.legacy_recap_notice.isHidden()
        window.engine.set_webhook("activity", HOOK)
        window.engine.flush_writes()
        window.refresh_webhooks()
        assert not window.legacy_recap_notice.isHidden()
        assert not window.engine.webhooks()["activity_powerplay"]["configured"]
        assert not window.engine.webhooks()["activity_bgs"]["configured"]
        for index in range(4):
            window.discord_channels.setCurrentIndex(index)
            assert window.personal_signature.isHidden() is (index < 2)
        assert len(window.report_preview_buttons) == 2
        window.report_preview_buttons["bgs"].click()
        preview = window.squad_page.share_dialog
        assert preview.kind == "activity_bgs" and preview.choice()[2] == "bgs"
        assert not preview.configured
        preview.send()
        assert "Aucun webhook" in preview.status.text()
        preview.reject()


def test_each_public_and_personal_preview_posts_once_to_its_own_endpoint(settings, monkeypatch):
    with _window(settings, monkeypatch) as window:
        for kind, url in HOOKS.items():
            window.webhook_edits[kind].setText(url)
            window.save_webhook(kind)
        window.engine.set_webhook_language("activity_powerplay", "fr")
        window.engine.set_webhook_language("activity_bgs", "en")
        window.engine.flush_writes()
        capture = Capture()
        monkeypatch.setattr(net, "_default_opener", capture)
        for part, expected_language in (("powerplay", "fr"), ("bgs", "en")):
            window.squad_page.share(part)
            preview = window.squad_page.share_dialog
            kind = share.PERSONAL_KINDS[part]
            assert preview.kind == kind and preview.lang.code == expected_language
            label = "Destination : " + share.destination_label(kind, i18n.interface())
            assert preview.destination.text() == label + " · webhook n° …5678"
            assert preview.send_button.text() == "Publier"
            assert preview.separate_box.text() == "Créer un message séparé"
            assert not preview.separate_box.isChecked()
            shown = copy.deepcopy(preview.payload)
            before = len(capture.requests)
            preview.send_button.click()
            assert capture.requests[before:] == [("POST", HOOKS[kind] + "?wait=true", shown)]
        for kind in ("powerplay", "bgs"):
            window.strategy_page.refresh(force=True)
            window.strategy_page.share_digest(kind)
            preview = window.strategy_page.share_dialog
            shown = copy.deepcopy(preview.payload)
            before = len(capture.requests)
            preview.send_button.click()
            assert capture.requests[before:] == [("POST", HOOKS[kind] + "?wait=true", shown)]
        assert len(capture.requests) == 4
        assert {url for _, url, _ in capture.requests} == {hook + "?wait=true" for hook in HOOKS.values()}


@pytest.mark.parametrize("part", ("powerplay", "bgs"))
@pytest.mark.parametrize("scope", ("all", "targets"))
def test_copy_uses_only_the_selected_received_part(settings, monkeypatch, part, scope):
    from PySide6.QtWidgets import QApplication

    with _window(settings, monkeypatch) as window:
        window.squad_page.share(part)
        preview = window.squad_page.share_dialog
        preview.scope_box.setCurrentIndex(preview.scope_box.findData(scope))
        context = copy.deepcopy(preview.personal_context)
        assert preview.choice() == ("tick", scope, part)
        with monkeypatch.context() as guard:
            guard.setattr(window.engine, "_read", lambda: pytest.fail("copy uses received data only"))
            guard.setattr(net, "_default_opener", lambda *_a, **_k: pytest.fail("copy never sends"))
            preview.copy_button.click()
        assert QApplication.clipboard().text() == share.to_markdown(context["payload"], lang=context["report_lang"])
        assert preview.kind == share.PERSONAL_KINDS[part]
        preview.reject()


def test_inline_report_contains_both_received_documents_without_another_reader(settings, monkeypatch):
    with _window(settings, monkeypatch) as window:
        for kind in share.PERSONAL_KINDS.values():
            window.engine.set_webhook(kind, HOOKS[kind])
        window.engine.flush_writes()
        window.engine.set_webhook_language("activity_powerplay", "fr")
        window.engine.set_webhook_language("activity_bgs", "en")
        window.engine.flush_writes()
        window.show_recap("merits")
        page = window.squad_page
        page.refresh(force=True)
        documents = copy.deepcopy(page.personal_reports)
        for part in documents:
            documents[part]["report_lang"] = page.personal_reports[part]["report_lang"]
        with monkeypatch.context() as guard:
            guard.setattr(window.engine, "_read", lambda: pytest.fail("inline rendering is RAM only"))
            guard.setattr(window.engine, "channel_lang", lambda *_a: pytest.fail("language is received"))
            page._show_report()
        shown = page.report.toPlainText()
        assert "Destination : Bilan Powerplay" in shown and "Destination : Bilan BGS" in shown
        assert documents["powerplay"]["payload"]["embeds"][0]["title"] in shown
        assert documents["bgs"]["payload"]["embeds"][0]["title"] in shown
        assert page.personal_reports == documents


def test_a_part_a_b_a_choice_rejects_the_first_a_result(settings, monkeypatch):
    from emerit.app.strategy_qt import REPORT_VIEW

    with _window(settings, monkeypatch) as window:
        pending = Deferred(window, (REPORT_VIEW,))
        monkeypatch.setattr(window, "_request_view", pending)
        window.squad_page.share("powerplay")
        preview = window.squad_page.share_dialog
        first = pending.waiting[0][1]()
        preview.part_box.setCurrentIndex(preview.part_box.findData("bgs"))
        preview.part_box.setCurrentIndex(preview.part_box.findData("powerplay"))
        preview.apply_report(first)
        assert preview.payload is None and not preview.send_button.isEnabled()
        pending.run(1)
        assert preview.payload is None
        pending.run(2)
        assert preview.kind == "activity_powerplay" and preview.payload is not None
        preview.reject()


@pytest.mark.parametrize("change", ("address", "language"))
def test_a_queued_personal_send_refuses_a_changed_destination(settings, monkeypatch, change):
    from emerit.app.strategy_qt import SEND_VIEW

    with _window(settings, monkeypatch) as window:
        window.engine.set_webhook("activity_bgs", HOOKS["activity_bgs"])
        window.engine.flush_writes()
        capture = Capture()
        monkeypatch.setattr(net, "_default_opener", capture)
        pending = Deferred(window, (SEND_VIEW,))
        monkeypatch.setattr(window, "_request_view", pending)
        window.squad_page.share("bgs")
        preview = window.squad_page.share_dialog
        preview.send_button.click()
        assert len(pending.waiting) == 1 and capture.requests == []
        if change == "address":
            window.engine.set_webhook("activity_bgs", HOOKS["activity_powerplay"])
        else:
            window.engine.set_webhook_language("activity_bgs", "en")
        window.engine.flush_writes()
        pending.run(0)
        assert capture.requests == [] and preview.isVisible()
        assert preview.payload is None and not preview.send_button.isEnabled()
        assert preview.status.text()
        preview.reject()


def test_an_invalidated_personal_document_cannot_be_copied_or_sent(settings, monkeypatch):
    from PySide6.QtWidgets import QApplication

    with _window(settings, monkeypatch) as window:
        window.squad_page.share("bgs")
        preview = window.squad_page.share_dialog
        QApplication.clipboard().setText("unchanged synthetic clipboard")
        window.engine.forget_recap()
        with monkeypatch.context() as guard:
            guard.setattr(window.engine, "_read", lambda: pytest.fail("stale action refuses in RAM"))
            preview.copy_button.click()
            preview.send_button.click()
        assert preview.payload is None
        assert QApplication.clipboard().text() == "unchanged synthetic clipboard"
        assert not preview.send_button.isEnabled() and not preview.copy_button.isEnabled()
        preview.reject()


@pytest.mark.parametrize("mismatch", ("opposite_part", "identity", "date", "language", "revision", "missing_part"))
def test_recap_refuses_uncoupled_personal_companions(settings, monkeypatch, mismatch):
    with _window(settings, monkeypatch) as window:
        window.show_recap("merits")
        page = window.squad_page
        received = copy.deepcopy(window.engine.recap_for_ui(page.period()))
        document = received["personal_reports"]["powerplay"]
        if mismatch == "opposite_part":
            received["personal_reports"]["powerplay"] = copy.deepcopy(received["personal_reports"]["bgs"])
        elif mismatch == "identity":
            document["identity"]["snapshot_id"] += 1
        elif mismatch == "date":
            document["computed_at"] = "2026-09-01T00:00:00+00:00"
        elif mismatch == "language":
            document["report_lang"] = None
        elif mismatch == "revision":
            document["route_revision"] = "not a received revision"
        else:
            del received["personal_reports"]["powerplay"]
        page.apply(received)
        assert page.personal_reports == {} and page.bgs_data is None
        assert page.report.toPlainText() == "" and not page.card_faction.isEnabled()
