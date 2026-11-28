# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Conflict controls keep automatic sending explicit and separate from influence approaches."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from itertools import product

import pytest

from emerit import i18n, share
from emerit.app import present

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)


@pytest.fixture
def window(settings, conn, monkeypatch, request):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    parameter = getattr(request, "param", "fr")
    first_open_width = isinstance(parameter, tuple)
    language, width = parameter if first_open_width else (parameter, 944)
    i18n.install(language)
    app = QApplication.instance() or QApplication([])
    settings = replace(settings, offline_mode=True, jobs_enabled=False, seed_url="")
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_webhook("bgs", "https://discord.com/api/webhooks/123456789012345678/synthetic-token")
    engine.set_webhook("powerplay", "https://discord.com/api/webhooks/223456789012345678/synthetic-token")
    shown = MainWindow(engine, settings)
    shown.timer.stop()
    hooks = engine.webhooks(include_saved=True)
    monkeypatch.setattr(engine, "webhooks", lambda *, include_saved=False: hooks)
    if first_open_width:
        shown.resize(width, 640)
        shown.show()
        app.processEvents()
        assert shown.width() == width
    shown.show_settings("discord")
    shown.discord_channels.setCurrentIndex(share.KINDS.index("bgs"))
    if not first_open_width:
        shown.resize(width, 640)
        shown.show()
    shown.refresh_auto_share(hooks)
    app.processEvents()
    try:
        yield shown
    finally:
        shown.timer.stop()
        shown.stop_views()
        shown.close()
        engine.stop()
        app.processEvents()
        shown.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")


@pytest.mark.parametrize("window", ["fr", "en"], indirect=True)
def test_conflict_checkbox_is_independent_and_persists_only_its_explicit_choice(window):
    controls = window.auto_controls["bgs"]
    assert controls["gap_points"].suffix() == (" pt infl." if i18n.current() == "fr" else " inf. pts")
    assert not controls["alerts"].isChecked()
    assert not controls["conflicts"].isChecked()
    assert controls["conflicts"].isEnabled()
    assert not controls["quiet_hours"].isEnabled()
    controls["conflicts"].setChecked(True)
    saved = window.engine.auto_share_settings()["bgs"]
    assert saved.conflicts is True and saved.alerts is False
    assert controls["quiet_hours"].isEnabled()
    for name in ("gap_points", "trend_days", "where"):
        assert not controls[name].isEnabled(), name
    controls["conflicts"].setChecked(False)
    controls["alerts"].setChecked(True)
    saved = window.engine.auto_share_settings()["bgs"]
    assert saved.alerts is True and saved.conflicts is False
    assert controls["quiet_hours"].isEnabled()
    for name in ("gap_points", "trend_days", "where"):
        assert controls[name].isEnabled(), name
    assert controls["conflicts"].isEnabled()


def test_missing_bgs_channel_disables_the_new_option_without_changing_it(window):
    before = window.engine.auto_share_settings()["bgs"]
    window.refresh_auto_share({"bgs": {"configured": False}})
    check = window.auto_controls["bgs"]["conflicts"]
    assert not check.isEnabled()
    check.click()
    assert window.engine.auto_share_settings()["bgs"] == before
    assert window.auto_conflict_state.text() == "Relie un salon BGS pour activer les alertes de conflit."


def test_refreshing_controls_never_submits_an_automatic_setting(window, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Reading the Settings screen attempted to save an automatic setting")

    monkeypatch.setattr(window.engine, "set_auto_share", unexpected)
    window.refresh_auto_share()
    assert not window.auto_controls["bgs"]["conflicts"].isChecked()
    assert window.auto_controls["bgs"]["conflicts"].isEnabled()


@pytest.mark.parametrize("window", ["fr", "en"], indirect=True)
def test_uncertain_alert_stays_visible_and_decision_never_sends(window, conn, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from emerit import net
    from emerit.storage import repo

    conn.execute("BEGIN IMMEDIATE")
    repo.reserve_discord_alert(
        conn,
        attempt_id="attempt",
        channel="bgs",
        webhook_id="123?thread_id=9",
        kind="conflict",
        key="1",
        address=1,
        label="<System>",
        headline="Faction vs Rival",
        level=2,
        cycle=None,
        reason="nouvelle",
        attempted_at="2026-09-14T20:00:00Z",
    )
    conn.execute("COMMIT")
    monkeypatch.setattr(net, "_default_opener", lambda *_args, **_kwargs: pytest.fail("Unexpected network request"))
    window.refresh_auto_share({"bgs": {"configured": False}})
    label, seen, absent = window.auto_uncertain["bgs"]
    assert label.isVisible() and seen.isVisible() and absent.isVisible()
    assert "123" in label.text() and "9" in label.text() and "Faction vs Rival" in label.text()
    seen.click()
    assert window.engine.flush_writes()
    QApplication.processEvents()
    window.refresh_auto_share({"bgs": {"configured": False}})
    assert not label.isVisible() and not repo.discord_alert_intents(conn)
    assert repo.share_alerts(conn, "conflict")[0]["notified_at"] == "2026-09-14T20:00:00Z"


@pytest.mark.parametrize("window", ["fr", "en"], indirect=True)
@pytest.mark.parametrize("seen", [False, True])
def test_uncertain_final_report_is_visible_and_decision_never_sends(window, conn, monkeypatch, seen):
    from PySide6.QtWidgets import QApplication

    from emerit import alerts, net

    attempt = {"id": "a" * 32, "at": "2026-09-14T20:00:00Z", "cycle": 123, "webhook_id": "123?thread_id=9"}
    state = alerts.ReportState(message_id="321", cycle=123, last={"content": "Synthetic"}, final_attempt=attempt)
    conn.execute("BEGIN IMMEDIATE")
    alerts.save_report(conn, "bgs", state)
    conn.execute("COMMIT")
    monkeypatch.setattr(net, "_default_opener", lambda *_args, **_kwargs: pytest.fail("Unexpected network request"))
    window.refresh_auto_share({"bgs": {"configured": False}})
    label, yes, no = window.auto_uncertain_final["bgs"]
    assert label.isVisible() and yes.isVisible() and no.isVisible()
    assert "123" in label.text() and "9" in label.text()
    assert not window.auto_buttons["bgs"].isEnabled()
    (yes if seen else no).click()
    assert window.engine.flush_writes()
    QApplication.processEvents()
    window.refresh_auto_share({"bgs": {"configured": False}})
    saved = alerts.load_report(conn, "bgs")
    if seen:
        assert not label.isVisible() and saved.final_attempt is None
    else:
        assert label.isVisible() and saved.final_attempt["decision"] == "absent"
    assert (saved.last is None) is seen


def test_invalid_final_report_state_never_displays_opaque_values(window, conn):
    from emerit import alerts

    state = alerts.ReportState(final_attempt={"id": "Synthetic secret", "at": "bad", "webhook_id": "Synthetic secret"})
    conn.execute("BEGIN IMMEDIATE")
    alerts.save_report(conn, "bgs", state)
    conn.execute("COMMIT")
    window.refresh_auto_share({"bgs": {"configured": False}})
    label, seen, absent = window.auto_uncertain_final["bgs"]
    assert label.isVisible() and "Synthetic secret" not in label.text()
    assert not seen.isVisible() and not absent.isVisible()


@pytest.mark.parametrize("window", ["fr", "en"], indirect=True)
@pytest.mark.parametrize("seen", [False, True])
def test_unconfirmed_weekly_report_choice_never_sends(window, conn, monkeypatch, seen):
    from PySide6.QtWidgets import QApplication

    from emerit import alerts, net

    payload = {"content": "Synthetic public report"}
    attempt = {
        "id": "a" * 32,
        "at": "2026-09-14T20:00:00Z",
        "cycle": 123,
        "webhook_id": "123?thread_id=9",
        "language": "fr",
        "payload": payload,
    }
    attempt["payload_digest"] = alerts._report_creation_digest(attempt)
    conn.execute("BEGIN IMMEDIATE")
    alerts.save_report(conn, "bgs", alerts.ReportState(creation_attempt=attempt))
    conn.execute("COMMIT")
    monkeypatch.setattr(net, "_default_opener", lambda *_args, **_kwargs: pytest.fail("Unexpected network request"))
    window.refresh_auto_share({"bgs": {"configured": False}})
    label, yes, no = window.auto_uncertain_creation["bgs"]
    assert label.isVisible() and yes.isVisible() and no.isVisible()
    assert not window.auto_buttons["bgs"].isEnabled()
    (yes if seen else no).click()
    assert window.engine.flush_writes()
    QApplication.processEvents()
    window.refresh_auto_share({"bgs": {"configured": False}})
    saved = alerts.load_report(conn, "bgs")
    assert saved.creation_attempt["decision"] == ("seen" if seen else "absent")
    assert label.isVisible() and (not yes.isVisible()) is seen
    assert saved.message_id is None


def test_final_report_public_state_masks_malformed_metadata():
    from emerit import alerts

    state = alerts.ReportState(
        final_attempt={"id": "a" * 32, "at": "SyntheticSecret", "cycle": 123, "webhook_id": "123"},
        final_message_id="SyntheticSecret",
        final_cycle="SyntheticSecret",
    )
    exposed = state.public()
    assert exposed["final_attempt"] == {"invalid": True}
    assert exposed["final_message_id"] is None and exposed["final_cycle"] is None
    assert "SyntheticSecret" not in str(exposed)


@pytest.mark.parametrize("window", ["fr", "en"], indirect=True)
def test_approach_status_names_its_family_only_when_bgs_conflicts_are_enabled(window, monkeypatch):
    from emerit import net
    from emerit.app import theme

    hooks = {kind: {"configured": True} for kind in ("bgs", "powerplay", "activity")}

    def unexpected(*args, **kwargs):
        pytest.fail("Refreshing alert statuses attempted a save or outbound request")

    for approaches, conflicts in product((False, True), repeat=2):
        window.engine.set_auto_share("bgs", {"alerts": approaches, "conflicts": conflicts})
        data = window.engine.auto_share()
        assert data["settings"]["bgs"]["alerts"] is approaches
        assert data["settings"]["bgs"]["conflicts"] is conflicts
        with monkeypatch.context() as guarded:
            guarded.setattr(window.engine, "set_auto_share", unexpected)
            guarded.setattr(net, "_default_opener", unexpected)
            window.refresh_auto_share(hooks)
            approach_options, reminder_options = window.auto_alert_options["bgs"]
            assert approach_options.isHidden() is not approaches
            assert reminder_options.isHidden() is not (approaches or conflicts)
            assert window.auto_conflict_coverage.isHidden() is not conflicts
            for kind in ("bgs", "powerplay"):
                original = present.auto_alert_text(
                    data["alerts"][kind],
                    bool(data["settings"][kind]["alerts"]),
                    True,
                    NOW,
                    (data.get("errors") or {}).get(kind),
                    danger=theme.color("danger"),
                )
                context = (approaches, conflicts, kind)
                if kind == "bgs" and conflicts:
                    prefix = "Alertes de rapprochement : " if i18n.current() == "fr" else "Rival approach alerts: "
                    assert window.auto_alert_states[kind].text() == prefix + original, context
                else:
                    assert window.auto_alert_states[kind].text() == original, context


@pytest.mark.parametrize("language", ["fr", "en"])
def test_sent_conflict_memory_is_escaped_and_never_presented_as_a_current_count(language):
    i18n.install(language)
    try:
        text = present.auto_conflict_text(
            {"signalled": 2, "last_label": "<img src=x> · Public faction", "last_at": "2026-09-14T19:00:00Z"},
            True,
            True,
            NOW,
        )
        assert "&lt;img src=x&gt;" in text and "<img" not in text
        assert ("Conflits signalés : 2" if language == "fr" else "Conflicts reported: 2") in text
        assert ("Dernière alerte de conflit" if language == "fr" else "Latest conflict alert") in text
        assert "en cours" not in text and "under way" not in text
    finally:
        i18n.install("fr")


@pytest.mark.parametrize("window", ["fr", "en"], indirect=True)
def test_coverage_is_visible_and_uses_the_canonical_powerplay_section_titles(window):
    from emerit import strategy

    expected = i18n.tr(present.POWERPLAY_ALERT_COVERAGE_WORDS).format(
        strategy.section_title("defend_now", None, i18n.tr),
        strategy.section_title("verify_now", None, i18n.tr),
    )
    assert window.auto_powerplay_coverage.text() == expected
    assert window.auto_conflict_coverage.text() == i18n.tr(present.CONFLICT_COVERAGE_WORDS)
    assert window.auto_conflict_memory.text() == i18n.tr(present.CONFLICT_MEMORY_WORDS)
    window.discord_channels.setCurrentIndex(share.KINDS.index("powerplay"))
    assert not window.auto_powerplay_coverage.isVisible()
    window.auto_controls["powerplay"]["alerts"].setChecked(True)
    assert window.auto_powerplay_coverage.isVisible()
    assert not window.auto_conflict_coverage.isVisible()
    window.discord_channels.setCurrentIndex(share.KINDS.index("bgs"))
    assert not window.auto_conflict_coverage.isVisible()
    window.auto_controls["bgs"]["conflicts"].setChecked(True)
    assert window.auto_conflict_coverage.isVisible()
    assert window.auto_conflict_memory.isVisible()


@pytest.mark.parametrize("window", ["fr", "en"], indirect=True)
def test_empty_conflict_preview_does_not_infer_that_current_alerts_were_sent(window):
    from emerit.app.settings_qt import AutoPreview

    dialog = AutoPreview(
        window,
        "bgs",
        {
            "language": i18n.current(),
            "alerts": None,
            "current": 2,
            "alerts_enabled": False,
            "conflicts_enabled": True,
            "report": {"embeds": [{"title": "Public report", "description": "Synthetic public facts"}]},
        },
    )
    try:
        text = dialog.preview.toPlainText()
        assert i18n.tr("Aucune alerte en attente pour les observations disponibles.") in text
        assert "déjà envoyées" not in text and "already sent" not in text
    finally:
        dialog.close()
        dialog.deleteLater()


def test_conflict_option_accepts_a_real_keyboard_toggle(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QScrollArea

    check = window.auto_controls["bgs"]["conflicts"]
    parent = check.parentWidget()
    while parent is not None:
        if isinstance(parent, QScrollArea):
            parent.ensureWidgetVisible(check)
        parent = parent.parentWidget()
    check.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.instance().processEvents()
    assert check.hasFocus()
    QTest.keyClick(check, Qt.Key.Key_Space)
    assert window.engine.auto_share_settings()["bgs"].conflicts is True


@pytest.mark.parametrize(
    "window", [(language, width) for language in ("fr", "en") for width in (944, 1520, 1920)], indirect=True
)
def test_discord_content_keeps_full_text_on_first_open_resize_and_text_restore(window):
    """The capped Discord form must reserve its painted text height automatically."""
    import math

    from PySide6.QtGui import QTextDocument
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    content = window.settings_page.contents["discord"]
    labels = (
        window.auto_scope_texts["bgs"],
        window.auto_conflict_coverage,
        window.auto_conflict_state,
        window.auto_conflict_memory,
        window.auto_alert_states["bgs"],
    )

    def receive_layout():
        for _ in range(8):
            app.processEvents()

    def assert_full_text():
        receive_layout()
        for label in labels:
            document = QTextDocument()
            document.setDocumentMargin(0)
            document.setDefaultFont(label.font())
            document.setHtml(label.text())
            width = label.contentsRect().width() - 2 * label.margin() - max(label.indent(), 0)
            assert width > 0
            document.setTextWidth(width)
            needed = math.ceil(document.size().height())
            available = label.contentsRect().height() - 2 * label.margin()
            assert available >= needed, (label.text(), label.width(), available, needed)
            assert label.height() >= label.heightForWidth(label.width())
        required = content.layout().heightForWidth(content.width())
        assert required > 0
        assert content.height() >= required

    # No manual fit, height override, layout activation or class assertion: the
    # first outcome must be true from the normal Main constructor and events.
    assert_full_text()
    initial_width = window.width()
    for width in (944, 1520, 1920, initial_width):
        window.resize(width, 640)
        assert_full_text()

    label = window.auto_conflict_state
    original = label.text()
    original_height = content.height()
    label.setText("Synthetic conflict observation and faction detail " * 45)
    assert_full_text()
    grown_height = content.height()
    assert grown_height > original_height
    label.setText(original)
    assert_full_text()
    assert content.height() < grown_height
    stable = (content.minimumHeight(), content.height())
    receive_layout()
    assert (content.minimumHeight(), content.height()) == stable
    window.discord_channels.setCurrentIndex(share.KINDS.index("powerplay"))
    receive_layout()
    window.discord_channels.setCurrentIndex(share.KINDS.index("bgs"))
    assert_full_text()


def test_completed_jobs_refresh_only_the_visible_settings_sections(window, monkeypatch, caplog):
    from PySide6.QtWidgets import QApplication

    window.tabs.setCurrentWidget(window.strategy_page)
    calls = []
    auto = window.refresh_auto_share
    monkeypatch.setattr(window, "refresh_squadron", lambda: calls.append("squadron"))
    monkeypatch.setattr(window, "refresh_auto_scope", lambda: calls.append("scope"))

    def refresh():
        calls.append("discord")
        return auto()

    monkeypatch.setattr(window, "refresh_auto_share", refresh)
    caplog.set_level("INFO", logger="emerit.navigation")
    notice = {"name": "discord", "status": "ok", "running": False, "summary": "synthetic-private-summary"}
    for _ in range(2):
        window.on_engine_event("job", notice)
    assert not calls
    handled = [r.getMessage() for r in caplog.records if "event=job_handled " in r.getMessage()]
    assert len(handled) == 2 and all("component=discord" in line and "thread_cpu_ms=" in line for line in handled)
    assert not any(notice["summary"] in line for line in handled)

    window.show_settings("profile")
    assert not calls
    window.show_settings("squadron")
    assert calls == ["squadron"]
    window.show_settings("discord")
    assert calls == ["squadron", "discord", "scope"]
    calls.clear()
    window.hide()
    window.on_engine_event("job", notice)
    assert not calls
    window.show()
    QApplication.processEvents()
    assert calls == ["discord", "scope"]
    calls.clear()
    window.discord_channels.setCurrentIndex(share.CURRENT_WEBHOOK_KINDS.index("activity_bgs"))
    for _ in range(2):
        window.on_engine_event("job", notice)
    window.discord_channels.setCurrentIndex(share.CURRENT_WEBHOOK_KINDS.index("activity_powerplay"))
    assert not calls
    window.discord_channels.setCurrentIndex(share.KINDS.index("bgs"))
    assert calls == ["discord", "scope"]
    window.discord_channels.setCurrentIndex(share.KINDS.index("powerplay"))
    assert calls == ["discord", "scope", "squadron", "scope"]


def test_periodic_status_preserves_the_faction_being_typed(window, monkeypatch):
    from PySide6.QtTest import QTest

    controls = window.auto_controls["bgs"]
    field = controls["faction"]
    field.setFocus()
    field.selectAll()
    QTest.keyClicks(field, "Synthetic faction draft")
    assert field.isModified()
    monkeypatch.setattr(
        window.engine, "set_auto_share", lambda *_args: pytest.fail("Periodic notification saved a draft")
    )
    window.on_engine_event("job", {"name": "discord", "status": "ok", "running": False})
    assert field.text() == "Synthetic faction draft" and field.isModified()


@pytest.mark.parametrize("window", ["fr", "en"], indirect=True)
def test_return_to_discord_rechecks_the_attempt_before_an_uncertain_decision(window, monkeypatch):
    from copy import deepcopy

    packet = window.engine.auto_share()
    attempt = {
        "id": "first",
        "at": "2026-09-14T20:00:00Z",
        "labels": ["Synthetic"],
        "webhook_id": "123?thread_id=9",
    }
    packet["uncertain"] = {"bgs": [attempt]}
    monkeypatch.setattr(window.engine, "auto_share", lambda: deepcopy(packet))
    window.refresh_auto_share()
    label, seen, absent = window.auto_uncertain["bgs"]
    assert seen.isEnabled() and "123" in label.text()
    window.tabs.setCurrentWidget(window.strategy_page)
    window.on_engine_event("job", {"name": "discord", "status": "ok", "running": False})

    def unavailable():
        raise OSError

    window.discord_channels.setCurrentIndex(share.KINDS.index("powerplay"))
    with monkeypatch.context() as failed:
        failed.setattr(window.engine, "squadron", unavailable)
        failed.setattr(window.engine, "auto_share", unavailable)
        window.show_settings("discord")
        assert window._deferred_settings == {"squadron", "discord"}
    window.discord_channels.setCurrentIndex(share.KINDS.index("bgs"))
    assert seen.isEnabled()
    # A failed explicit receipt must also schedule a retry, with no intervening job.
    assert "discord" not in window._deferred_settings
    monkeypatch.setattr(window.engine, "auto_share", unavailable)
    window.on_engine_event("auto_share", {})
    assert not seen.isEnabled() and not absent.isEnabled()
    attempt.update(id="second", webhook_id="456?thread_id=8")
    monkeypatch.setattr(window.engine, "auto_share", lambda: deepcopy(packet))
    window.tabs.setCurrentWidget(window.strategy_page)
    window.show_settings("discord")
    assert "456" in label.text() and "123" not in label.text() and seen.isEnabled()
    decisions = []
    monkeypatch.setattr(
        window.engine, "resolve_uncertain_discord_alert", lambda ident, *, seen: decisions.append((ident, seen))
    )
    seen.click()
    assert decisions == [("second", True)]
