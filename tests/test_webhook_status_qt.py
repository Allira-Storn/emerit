# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Settings confirms the real asynchronous writer without a later manual read."""

import copy
import json
import sqlite3
import threading
from contextlib import contextmanager

import pytest
from PySide6.QtWidgets import QApplication, QLineEdit

from emerit import i18n, net
from emerit.app.engine import AppEngine
from emerit.app.qt import MainWindow
from emerit.storage import db
from tests.test_contribution import NOW, _prepare
from tests.test_discord_destinations_qt import HOOKS


@contextmanager
def window(settings, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from emerit.app import settings_qt

    class ConfirmUnlink(QMessageBox):
        @staticmethod
        def question(*_args):
            return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(settings_qt, "QMessageBox", ConfirmUnlink)
    _prepare(settings).close()
    app = QApplication.instance() or QApplication([])
    i18n.install("fr")
    armed = threading.Event()
    real = db.connect

    class Connection:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, statement, *args):
            if statement == "COMMIT" and armed.is_set() and threading.current_thread().name == "emerit-window-writes":
                armed.clear()
                raise sqlite3.OperationalError("Synthetic commit refusal")
            return self.conn.execute(statement, *args)

        def __getattr__(self, name):
            return getattr(self.conn, name)

    monkeypatch.setattr(db, "connect", lambda *args, **kwargs: Connection(real(*args, **kwargs)))
    monkeypatch.setattr(net, "_default_opener", lambda *_a, **_kw: pytest.fail("No real HTTP"))
    engine = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False, background_writes=True)
    events = []
    engine.subscribe(lambda kind, data: events.append(copy.deepcopy(data)) if kind == "webhook_write" else None)
    host = MainWindow(engine, settings, background_views=False)
    host.timer.stop()
    assert engine.flush_writes()
    app.processEvents()
    host.coalesce.stop()
    host.pending.clear()
    try:
        yield app, engine, host, events, armed
    finally:
        armed.clear()
        host.timer.stop()
        engine.unsubscribe(host.listener)
        host.close()
        engine.stop()
        app.processEvents()
        assert engine._writes._thread is None


@contextmanager
def held(engine):
    entered, release = threading.Event(), threading.Event()

    def block(_conn):
        entered.set()
        assert release.wait(10), "Release the owned synthetic transaction"

    handle = engine._writes.submit("synthetic hold", block)
    assert entered.wait(3)
    try:
        yield
    finally:
        release.set()
        handle.result(10)


def deliver(app, engine, host, monkeypatch):
    assert engine.flush_writes()
    with monkeypatch.context() as guard:
        guard.setattr(engine, "_read", lambda: pytest.fail("Receipt rendering must not acquire another reader"))
        guard.setattr(engine, "webhooks", lambda **_kw: pytest.fail("No manual webhook refresh after commit"))
        guard.setattr(engine, "auto_share", lambda: pytest.fail("No automatic-settings read while rendering"))
        app.processEvents()
    host.coalesce.stop()
    host.pending.clear()


def save(app, engine, host, monkeypatch, kind):
    host.webhook_edits[kind].setText(HOOKS[kind])
    host._webhook_actions[kind][0].click()
    deliver(app, engine, host, monkeypatch)


def test_replace_cancel_and_refused_unlink_preserve_the_connected_channel(settings, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from emerit.app import settings_qt

    class RefuseUnlink(QMessageBox):
        @staticmethod
        def question(*_args):
            return QMessageBox.StandardButton.No

    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        kind = "powerplay"
        save(app, engine, host, monkeypatch, kind)
        edit = host.webhook_edits[kind]
        replace_button = host._webhook_replace_buttons[kind]
        assert edit.isHidden() and not replace_button.isHidden()
        replace_button.click()
        assert not edit.isHidden() and not host._webhook_actions[kind][1].isEnabled()
        edit.setText(HOOKS["bgs"])
        replace_button.click()
        assert edit.isHidden() and not edit.text() and engine.webhooks()[kind]["configured"]
        monkeypatch.setattr(settings_qt, "QMessageBox", RefuseUnlink)
        host._webhook_actions[kind][2].click()
        assert engine.webhooks()[kind]["configured"]


def test_unlink_does_not_erase_a_channel_replaced_before_its_commit(settings, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from emerit.app import settings_qt

    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        kind = "powerplay"
        save(app, engine, host, monkeypatch, kind)

        class ReplaceDuringConfirmation(QMessageBox):
            @staticmethod
            def question(*_args):
                engine.set_webhook(kind, HOOKS["bgs"])
                return QMessageBox.StandardButton.Yes

        monkeypatch.setattr(settings_qt, "QMessageBox", ReplaceDuringConfirmation)
        with held(engine):
            host._webhook_actions[kind][2].click()
        deliver(app, engine, host, monkeypatch)
        assert engine.webhooks()[kind]["configured"]
        assert "323456789012345678" in engine.webhooks()[kind]["hint"]


def test_failed_language_commit_does_not_request_a_report(settings, monkeypatch):
    with window(settings, monkeypatch) as (app, engine, host, _events, armed):
        kind = "powerplay"
        save(app, engine, host, monkeypatch, kind)
        engine.set_auto_share(kind, {"report": True})
        assert engine.flush_writes()
        armed.set()
        engine.set_webhook_language(kind, "en")
        assert engine.flush_writes()
        app.processEvents()
        assert not engine.report_pending(kind)
        assert not engine.webhooks()[kind]["language_set"]


def test_language_change_does_not_apply_to_a_replaced_channel(settings, monkeypatch):
    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        kind = "powerplay"
        save(app, engine, host, monkeypatch, kind)
        engine.set_auto_share(kind, {"report": True})
        assert engine.flush_writes()
        with held(engine):
            engine.set_webhook(kind, HOOKS["bgs"])
            engine.set_webhook_language(kind, "en")
        assert engine.flush_writes()
        app.processEvents()
        assert not engine.report_pending(kind)
        assert not engine.webhooks()[kind]["language_set"]
        assert "323456789012345678" in engine.webhooks()[kind]["hint"]


def test_language_change_refuses_a_stale_displayed_channel(settings, monkeypatch):
    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        kind = "powerplay"
        save(app, engine, host, monkeypatch, kind)
        engine.set_webhook(kind, HOOKS["bgs"])
        assert engine.flush_writes()
        host.webhook_languages[kind].setCurrentIndex(host.webhook_languages[kind].findData("en"))
        assert engine.flush_writes()
        app.processEvents()
        assert not engine.webhooks()[kind]["language_set"]
        assert not engine.report_pending(kind)
        assert "323456789012345678" in host._webhook_received[kind]["hint"]
        assert "…5678" in host.webhook_states[kind].text()
        assert host.webhook_languages[kind].currentData() == ""
        host.webhook_languages[kind].setCurrentIndex(host.webhook_languages[kind].findData("en"))
        deliver(app, engine, host, monkeypatch)
        assert engine.webhooks()[kind]["language"] == "en"


@pytest.mark.parametrize("kind", tuple(HOOKS))
def test_language_choice_waits_for_its_real_commit(settings, monkeypatch, kind):
    with window(settings, monkeypatch) as (app, engine, host, events, _armed):
        box = host.webhook_languages[kind]
        host.show_settings("discord", kind)
        assert not box.isVisibleTo(host.discord_channels)
        save(app, engine, host, monkeypatch, kind)
        assert box.isVisibleTo(host.discord_channels)
        with held(engine):
            box.setCurrentIndex(box.findData("en"))
            assert not box.isEnabled() and host.webhook_states[kind].text() == "Enregistrement en cours…"
            assert not engine.webhooks()[kind]["language_set"]
        deliver(app, engine, host, monkeypatch)
        assert box.isEnabled() and box.currentData() == "en"
        assert engine.webhooks()[kind]["language"] == "en"
        assert events[-1]["operation"] == "language" and events[-1]["status"] == "committed"


@pytest.mark.parametrize("kind", tuple(HOOKS))
def test_refused_language_commit_restores_the_received_choice(settings, monkeypatch, kind):
    with window(settings, monkeypatch) as (app, engine, host, events, armed):
        save(app, engine, host, monkeypatch, kind)
        box = host.webhook_languages[kind]
        before = box.currentData()
        armed.set()
        box.setCurrentIndex(box.findData("en"))
        deliver(app, engine, host, monkeypatch)
        assert box.isEnabled() and box.currentData() == before
        assert not engine.webhooks()[kind]["language_set"]
        assert events[-1]["operation"] == "language" and events[-1]["status"] == "failed"
        assert "Modification non enregistrée" in host.webhook_states[kind].text()


@pytest.mark.parametrize("kind", ("powerplay", "bgs"))
def test_automatic_setting_waits_for_commit_and_restores_a_refused_disable(settings, monkeypatch, kind):
    with window(settings, monkeypatch) as (app, engine, host, events, armed):
        save(app, engine, host, monkeypatch, kind)
        checkbox = host.auto_controls[kind]["alerts"]
        with held(engine):
            checkbox.setChecked(True)
            assert not checkbox.isEnabled()
            assert host.webhook_states[kind].text() == "Enregistrement en cours…"
            assert not engine.auto_share_settings()[kind].alerts
        deliver(app, engine, host, monkeypatch)
        assert checkbox.isChecked() and engine.auto_share_settings()[kind].alerts
        assert events[-1]["operation"] == "auto" and events[-1]["status"] == "committed"
        armed.set()
        checkbox.setChecked(False)
        deliver(app, engine, host, monkeypatch)
        assert checkbox.isChecked() and engine.auto_share_settings()[kind].alerts
        assert events[-1]["operation"] == "auto" and events[-1]["status"] == "failed"
        assert "Modification non enregistrée" in host.webhook_states[kind].text()


@pytest.mark.parametrize("kind", ("powerplay", "bgs"))
def test_automatic_setting_cannot_apply_to_a_replaced_channel(settings, monkeypatch, kind):
    with window(settings, monkeypatch) as (app, engine, host, events, _armed):
        save(app, engine, host, monkeypatch, kind)
        newer = HOOKS["bgs" if kind == "powerplay" else "powerplay"]
        with held(engine):
            engine.set_webhook(kind, newer)
            host.auto_controls[kind]["alerts"].setChecked(True)
        deliver(app, engine, host, monkeypatch)
        assert not engine.auto_share_settings()[kind].alerts
        assert not host.auto_controls[kind]["alerts"].isChecked()
        assert newer.split("/")[-2] in host._webhook_received[kind]["hint"]
        assert "…" + newer.split("/")[-2][-4:] in host.webhook_states[kind].text()
        assert events[-1]["operation"] == "auto" and events[-1]["status"] == "failed"


@pytest.mark.parametrize("kind", ("powerplay", "bgs"))
def test_stale_automatic_card_cannot_reenable_alerts_changed_elsewhere(settings, monkeypatch, kind):
    with window(settings, monkeypatch) as (app, engine, host, events, _armed):
        save(app, engine, host, monkeypatch, kind)
        host.auto_controls[kind]["alerts"].setChecked(True)
        deliver(app, engine, host, monkeypatch)
        assert engine.auto_share_settings()[kind].alerts
        with held(engine):
            engine.set_auto_share(kind, {"alerts": False})
            host.auto_controls[kind]["report"].setChecked(True)
        deliver(app, engine, host, monkeypatch)
        current = engine.auto_share_settings()[kind]
        assert not current.alerts and not current.report
        assert not host.auto_controls[kind]["alerts"].isChecked()
        assert not host.auto_controls[kind]["report"].isChecked()
        assert events[-1]["operation"] == "auto" and events[-1]["status"] == "failed"
        host.auto_controls[kind]["report"].setChecked(True)
        deliver(app, engine, host, monkeypatch)
        assert not engine.auto_share_settings()[kind].alerts and engine.auto_share_settings()[kind].report


def test_language_receipt_uses_report_setting_at_commit(settings, monkeypatch):
    with window(settings, monkeypatch) as (app, engine, host, events, _armed):
        kind = "powerplay"
        save(app, engine, host, monkeypatch, kind)
        engine.set_auto_share(kind, {"report": True})
        assert engine.flush_writes()
        app.processEvents()
        with held(engine):
            engine.set_auto_share(kind, {"report": False})
            host.webhook_languages[kind].setCurrentIndex(host.webhook_languages[kind].findData("en"))
        deliver(app, engine, host, monkeypatch)
        assert engine.webhooks()[kind]["language"] == "en"
        assert not engine.auto_share_settings()[kind].report and not engine.report_pending(kind)
        assert events[-1]["operation"] == "language" and not events[-1]["state"]["rewrite"]
        assert "réécriture" not in host.statusBar().currentMessage()


@pytest.mark.parametrize("kind", tuple(HOOKS))
@pytest.mark.parametrize("initially_linked", [False, True])
def test_link_or_replacement_cannot_overwrite_a_newer_channel(settings, monkeypatch, kind, initially_linked):
    with window(settings, monkeypatch) as (app, engine, host, events, _armed):
        if initially_linked:
            save(app, engine, host, monkeypatch, kind)
            host._webhook_replace_buttons[kind].click()
        draft = HOOKS["activity_powerplay"]
        newer = next(value for value in HOOKS.values() if value not in {HOOKS[kind], draft})
        host.webhook_edits[kind].setText(draft)
        with held(engine):
            engine.set_webhook(kind, newer)
            host._webhook_actions[kind][0].click()
        deliver(app, engine, host, monkeypatch)
        assert engine.webhooks()[kind]["hint"].endswith(newer.split("/")[-2])
        assert host.webhook_edits[kind].text() == draft
        assert host.webhook_edits[kind].echoMode() == QLineEdit.EchoMode.Password
        assert events[-1]["status"] == "failed" and events[-1]["operation"] == "save"
        assert draft not in json.dumps(events) and newer not in json.dumps(events)
        assert newer.split("/")[-2] in host._webhook_received[kind]["hint"]
        assert "…" + newer.split("/")[-2][-4:] in host.webhook_states[kind].text()
        host._webhook_actions[kind][0].click()
        deliver(app, engine, host, monkeypatch)
        assert engine.webhooks()[kind]["hint"].endswith(draft.split("/")[-2])
        assert not host.webhook_edits[kind].text()


@pytest.mark.parametrize("kind", tuple(HOOKS))
def test_link_confirmation_follows_actual_async_commit(settings, monkeypatch, kind):
    with window(settings, monkeypatch) as (app, engine, host, events, _armed):
        with held(engine):
            host.webhook_edits[kind].setText(HOOKS[kind])
            assert "Adresse saisie, non enregistrée." in host.webhook_states[kind].text()
            host._webhook_actions[kind][0].click()
            assert host.webhook_states[kind].text() == "Enregistrement en cours…"
            assert host.webhook_edits[kind].text() == HOOKS[kind]
            assert host.webhook_edits[kind].echoMode() == QLineEdit.EchoMode.Password
            assert not host.webhook_edits[kind].isEnabled()
            assert all(not button.isEnabled() for button in host._webhook_actions[kind])
            assert not host.webhook_languages[kind].isEnabled()
            assert engine.webhooks()[kind]["configured"] is False and events == []
        deliver(app, engine, host, monkeypatch)
        number = HOOKS[kind].split("/")[-2]
        assert host.webhook_states[kind].text() == "Salon relié · webhook n° …" + number[-4:]
        assert host.webhook_edits[kind].text() == "" and host.webhook_languages[kind].isEnabled()
        assert host._webhook_actions[kind][1].isEnabled()
        assert engine.webhooks()[kind]["configured"] is True
        assert len(events) == 1 and events[0]["status"] == "committed"
        assert HOOKS[kind] not in json.dumps(events) and HOOKS[kind].split("/")[-1] not in json.dumps(events)


@pytest.mark.parametrize("kind", tuple(HOOKS))
def test_clear_confirmation_follows_commit_without_resurrecting_the_old_link(settings, monkeypatch, kind):
    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        save(app, engine, host, monkeypatch, kind)
        with held(engine):
            host._webhook_actions[kind][2].click()
            assert host.webhook_states[kind].text() == "Effacement en cours…"
            assert engine.webhooks()[kind]["configured"] is True
        deliver(app, engine, host, monkeypatch)
        assert host.webhook_states[kind].text() == "Salon non relié"
        assert not host.webhook_languages[kind].isEnabled() and not host._webhook_actions[kind][1].isEnabled()
        assert engine.webhooks()[kind]["configured"] is False


@pytest.mark.parametrize("operation", ("save", "clear"))
def test_a_real_commit_failure_preserves_the_received_state_and_masked_draft(settings, monkeypatch, operation):
    with window(settings, monkeypatch) as (app, engine, host, events, armed):
        kind = "activity_bgs"
        save(app, engine, host, monkeypatch, kind)
        previous = engine.webhooks()[kind]
        if operation == "save":
            host.webhook_edits[kind].setText(HOOKS["activity_powerplay"])
        armed.set()
        host._webhook_actions[kind][0 if operation == "save" else 2].click()
        deliver(app, engine, host, monkeypatch)
        assert events[-1]["status"] == "failed"
        assert engine.webhooks()[kind] == previous
        assert host.webhook_states[kind].text().startswith("Salon relié · webhook n° …5678")
        assert "Modification non enregistrée. Réessaie." in host.webhook_states[kind].text()
        assert host.webhook_edits[kind].text() == (HOOKS["activity_powerplay"] if operation == "save" else "")
        assert host.webhook_edits[kind].isEnabled()


def test_invalid_fixed_center_explains_refusal_without_putting_input_in_receipt(settings, monkeypatch):
    with window(settings, monkeypatch) as (app, engine, host, events, _armed):
        kind = "powerplay"
        save(app, engine, host, monkeypatch, kind)
        controls = host.auto_controls[kind]
        controls["radius_ly"].setCurrentIndex(controls["radius_ly"].findData(200.0))
        deliver(app, engine, host, monkeypatch)
        controls["center"].setCurrentIndex(controls["center"].findData("system"))
        private_input = "Synthetic unknown system"
        controls["center_system"].setText(private_input)
        controls["center_system"].editingFinished.emit()
        deliver(app, engine, host, monkeypatch)
        assert events[-1]["status"] == "failed" and events[-1]["validation_error"] == "unknown_system"
        assert private_input not in json.dumps(events[-1])
        assert private_input in host.statusBar().currentMessage()
        assert controls["center"].currentData() == "departure"


def test_two_pending_roles_survive_an_old_general_refresh_and_receive_only_their_own_results(settings, monkeypatch):
    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        kinds = ("activity_powerplay", "activity_bgs")
        with held(engine):
            for kind in kinds:
                host.webhook_edits[kind].setText(HOOKS[kind])
                host._webhook_actions[kind][0].click()
            host.refresh_webhooks()
            for kind in kinds:
                assert host.webhook_states[kind].text() == "Enregistrement en cours…"
                assert host.webhook_edits[kind].text() == HOOKS[kind]
            assert host._webhook_actions["bgs"][0].isEnabled()
        deliver(app, engine, host, monkeypatch)
        for kind in kinds:
            assert HOOKS[kind].split("/")[-2] in host._webhook_received[kind]["hint"]
            assert host.webhook_states[kind].text().endswith("…" + HOOKS[kind].split("/")[-2][-4:])


@pytest.mark.parametrize("field", ("owner", "request_id", "kind", "operation"))
def test_foreign_or_obsolete_receipts_cannot_complete_the_current_operation(settings, monkeypatch, field):
    with window(settings, monkeypatch) as (app, engine, host, events, _armed):
        kind = "activity_bgs"
        save(app, engine, host, monkeypatch, kind)
        old = copy.deepcopy(events[-1])
        with held(engine):
            host.webhook_edits[kind].setText(HOOKS["activity_powerplay"])
            host._webhook_actions[kind][0].click()
            forged = {**old, "request_id": host._webhook_pending[kind][0]}
            forged[field] = {"owner": id(engine) + 1, "request_id": -1, "kind": "bgs", "operation": "clear"}[field]
            host.receive_webhook_result(forged)
            host.receive_webhook_result(old)
            assert host.webhook_states[kind].text() == "Enregistrement en cours…"
            assert host.webhook_edits[kind].text() == HOOKS["activity_powerplay"]
        deliver(app, engine, host, monkeypatch)
        assert "423456789012345678" in host._webhook_received[kind]["hint"]
        assert host.webhook_states[kind].text().endswith("…5678")
        host.receive_webhook_result(old)
        assert "423456789012345678" in host._webhook_received[kind]["hint"]
        assert host.webhook_states[kind].text().endswith("…5678")


def test_draft_and_unknown_state_never_enable_a_test_of_another_stored_link(settings, monkeypatch):
    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        kind = "activity_bgs"
        save(app, engine, host, monkeypatch, kind)
        host.webhook_edits[kind].setText(HOOKS["activity_powerplay"])
        assert not host._webhook_actions[kind][1].isEnabled() and not host.webhook_languages[kind].isEnabled()
        host.test_webhook(kind)
        host.webhook_edits[kind].clear()
        assert host._webhook_actions[kind][1].isEnabled()
        with monkeypatch.context() as guard:
            guard.setattr(
                engine, "webhooks", lambda **_kw: (_ for _ in ()).throw(sqlite3.OperationalError("Unreadable"))
            )
            host.refresh_webhooks()
        assert host.webhook_states[kind].text() == "État du lien indisponible."
        assert not host._webhook_actions[kind][1].isEnabled()
        assert engine.webhooks()[kind]["configured"] is True


def test_unknown_public_clear_qualifies_dependent_status_without_resetting_the_chosen_alert(settings, monkeypatch):
    with window(settings, monkeypatch) as (app, engine, host, events, _armed):
        kind = "bgs"
        save(app, engine, host, monkeypatch, kind)
        conflicts = host.auto_controls[kind]["conflicts"]
        conflicts.setChecked(True)
        assert engine.flush_writes()
        app.processEvents()
        host.coalesce.stop()
        host.pending.clear()
        assert conflicts.isChecked() and conflicts.isEnabled()
        monkeypatch.setattr(engine, "_webhook_write_state", lambda _conn, _kind: None)
        host._webhook_actions[kind][2].click()
        deliver(app, engine, host, monkeypatch)
        assert events[-1]["status"] == "committed" and events[-1]["state"] is None
        assert conflicts.isChecked() and not conflicts.isEnabled()
        assert host.webhook_states[kind].text() == "État du lien indisponible."
        assert host.auto_conflict_state.text() == "État du lien indisponible."
        assert host.auto_alert_states[kind].text() == "État du lien indisponible."
        assert host.auto_report_states[kind].text() == "État du lien indisponible."
        assert not host._webhook_actions[kind][1].isEnabled()
        assert engine.webhooks()[kind]["configured"] is False


@pytest.mark.parametrize("change", ["link", "language", "double"])
def test_queued_channel_tests_keep_the_clicked_link_and_language(settings, monkeypatch, change):
    from emerit import share

    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        first, second = "activity_bgs", "powerplay"
        for kind in (first, second):
            save(app, engine, host, monkeypatch, kind)
        queued, deliveries = [], []
        monkeypatch.setattr(host, "_request_view", lambda name, work, done: queued.append((name, work, done)))

        def dispatched(client, url, message):
            deliveries.append((url, message))
            return share.ManualSendReceipt("ok", "121")

        monkeypatch.setattr(share, "send_manual", dispatched)
        monkeypatch.setattr(engine, "_client", lambda _conn: None)
        host.test_webhook(first)
        host.test_webhook(second)
        if change == "double":
            host.test_webhook(first)
        elif change == "link":
            engine.set_webhook(first, HOOKS["bgs"])
        else:
            language = engine.channel_lang(first).code
            engine.set_webhook_language(first, "en" if language == "fr" else "fr")
        assert engine.flush_writes()
        for _, work, done in queued:
            try:
                result = work()
            except Exception as exc:
                result = exc
            done(result)
        expected = [HOOKS[first], HOOKS[second]] if change == "double" else [HOOKS[second]]
        assert [url for url, _ in deliveries] == expected
        assert len({name for name, _, _ in queued}) == len(queued) == 2
        assert deliveries[-1][1] == share.hello_message(second, lang=engine.channel_lang(second))
        assert host._webhook_actions[second][1].isEnabled()
        assert "Message d’essai envoyé." in host.webhook_states[second].text()
        if change == "double":
            assert "Message d’essai envoyé." in host.webhook_states[first].text()


def test_channel_tests_use_the_saved_interface_language_without_a_game_language(settings, monkeypatch):
    from emerit import share
    from emerit.storage import repo

    monkeypatch.setattr(repo, "journal_language", lambda _conn: None)

    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        engine.set_ui_state(i18n.LANGUAGE_KEY, "en")
        assert engine.flush_writes()
        received = []
        monkeypatch.setattr(engine, "_client", lambda _conn: None)

        def dispatched(_client, url, payload):
            received.append((url, payload))
            return share.ManualSendReceipt("ok", "234")

        monkeypatch.setattr(share, "send_manual", dispatched)
        for kind in (*share.KINDS, *share.PERSONAL_KINDS.values()):
            save(app, engine, host, monkeypatch, kind)
            state = host._webhook_received[kind]
            assert state["language"] == "en" and state["game_language"] is None and not state["language_set"]
            assert "English" in host.webhook_languages[kind].currentText()
            assert engine.webhooks(include_saved=True)[kind]["language"] == "en"
            host.test_webhook(kind)
            assert received[-1] == (HOOKS[kind], share.hello_message(kind, lang=share.channel_lang(kind, "en")))
        assert len(received) == 4


@pytest.mark.parametrize("language", ["fr", "en"])
def test_closed_previews_keep_only_the_safe_dated_result_on_the_matching_card(settings, monkeypatch, language):
    from emerit import share
    from emerit.app.engine import RecapSuperseded
    from emerit.app.strategy_qt import SharePreview

    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        i18n.install(language)
        callbacks = []
        monkeypatch.setattr(host, "_request_once", lambda _name, _work, done: callbacks.append(done))
        after = {
            "powerplay": share.ManualSendUnconfirmed("synthetic-private-marker"),
            "bgs": share.ManualSendReceipt("ok", "123"),
            "activity_powerplay": RecapSuperseded(),
            "activity_bgs": share.ManualSendReceipt("ok", "456"),
        }

        def prepare(kind):
            context = None
            payload = {"content": "synthetic-private-marker"}
            if kind not in share.KINDS:
                context = engine.recap_for_ui("today")["personal_reports"][kind.removeprefix("activity_")]
                payload = context["payload"]
            preview = SharePreview(host.strategy_page, kind, payload, True, personal_context=context)
            preview.show()
            preview.send_button.click()
            preview.reject()
            return preview

        previews = []
        for kind in after:
            save(app, engine, host, monkeypatch, kind)
            previews.append(prepare(kind))
        assert len(callbacks) == 4
        for callback, result in zip(callbacks, after.values(), strict=True):
            callback(result)
        host.statusBar().showMessage("new unrelated notification")
        host.refresh_webhooks()
        for kind, expected in zip(after, ("Discord", "Discord", "non envoyé", "Discord"), strict=True):
            words = host.webhook_states[kind].text()
            assert ("Dernier partage" if language == "fr" else "Last share") in words
            assert ("not sent" if expected == "non envoyé" and language == "en" else expected) in words
            assert i18n.lang(language).date_time(NOW.astimezone()) in words
            assert "synthetic-private-marker" not in words
        assert ("avant de renvoyer" if language == "fr" else "before sending again") in host.webhook_states[
            "powerplay"
        ].text()
        assert ("avant de renvoyer" if language == "fr" else "before sending again") not in host.webhook_states[
            "bgs"
        ].text()
        previews.extend([prepare("bgs"), prepare("bgs")])
        callbacks[-1](after["bgs"])
        callbacks[-2](after["powerplay"])
        assert ("avant de renvoyer" if language == "fr" else "before sending again") not in host.webhook_states[
            "bgs"
        ].text()
        engine.set_webhook("bgs", HOOKS["powerplay"])
        assert engine.flush_writes()
        host.refresh_webhooks()
        assert ("Dernier partage" if language == "fr" else "Last share") not in host.webhook_states["bgs"].text()
        # A definitive refusal on the same address differs from an uncertain delivery.
        previews.append(prepare("powerplay"))
        callbacks[-1](share.ShareError("synthetic-private-marker"))
        words = host.webhook_states["powerplay"].text()
        assert ("non envoyé" if language == "fr" else "not sent") in words
        assert "synthetic-private-marker" not in words
        for preview in previews:
            preview.close()


def test_profile_replaced_before_manual_dispatch_cannot_send_or_announce_an_old_result(settings, monkeypatch):
    from emerit.app.engine import PublicDestinationChanged
    from emerit.app.strategy_qt import SharePreview

    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        save(app, engine, host, monkeypatch, "powerplay")
        queued = []
        monkeypatch.setattr(host, "_request_once", lambda _name, work, done: queued.append((work, done)))
        monkeypatch.setattr(engine, "share_send", lambda *_args, **_kwargs: pytest.fail("wrong profile"))
        preview = SharePreview(host.strategy_page, "powerplay", {"content": "synthetic"}, True)
        preview.show()
        preview.send_button.click()
        preview.reject()
        assert len(queued) == 1
        with monkeypatch.context() as changed:
            changed.setattr(host, "engine", object())
            host.statusBar().showMessage("new profile")
            result = queued[0][0]()
            assert isinstance(result, PublicDestinationChanged)
            queued[0][1](result)
            assert host.statusBar().currentMessage() == "new profile"
            assert not preview.send_button.isEnabled()


@pytest.mark.parametrize("kind", ["powerplay", "bgs", "activity_powerplay", "activity_bgs"])
def test_route_replaced_during_dispatch_keeps_confirmation_with_the_original_preview(settings, monkeypatch, kind):
    from emerit import share
    from emerit.app.strategy_qt import SharePreview

    with window(settings, monkeypatch) as (app, engine, host, _events, _armed):
        save(app, engine, host, monkeypatch, kind)
        calls, queued = [], []
        monkeypatch.setattr(host, "_request_once", lambda _name, work, done: queued.append((work, done)))
        monkeypatch.setattr(engine, "_client", lambda _conn: None)

        def posted(_client, address, _payload):
            calls.append(address)
            engine.set_webhook(kind, HOOKS["bgs" if kind != "bgs" else "powerplay"])
            assert engine.flush_writes()
            return share.ManualSendReceipt("synthetic", "123")

        monkeypatch.setattr(share, "send_manual", posted)
        context = None
        payload = {"content": "synthetic"}
        if kind not in share.KINDS:
            context = engine.recap_for_ui("today")["personal_reports"][kind.removeprefix("activity_")]
            payload = context["payload"]
        preview = SharePreview(host.strategy_page, kind, payload, True, personal_context=context)
        preview.show()
        preview.send_button.click()
        preview.reject()
        assert len(queued) == 1
        work, done = queued[0]
        receipt = work()
        assert isinstance(receipt, share.ManualSendReceipt) and calls == [HOOKS[kind]]
        host.refresh_webhooks()
        done(receipt)
        assert preview._confirmed_send_receipt is receipt
        assert "depuis l’aperçu" in host.statusBar().currentMessage()
        assert "Dernier partage" not in host.webhook_states[kind].text()
