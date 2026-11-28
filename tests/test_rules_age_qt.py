# SPDX-License-Identifier: GPL-3.0-or-later
"""Age only the admitted Rules label from the frame's existing clock sample."""

from __future__ import annotations

import builtins
import io
import json
import sqlite3
from dataclasses import replace
from datetime import timedelta, timezone
from pathlib import Path

import pytest

from emerit import i18n
from tests import test_rules_document_qt as document_tests
from tests import test_rules_find_qt as find_tests
from tests.test_rules_document_qt import DATE_EN, DATE_FR, NOW, B, select_rules
from tests.test_rules_find_qt import bundle, highlighted, observe_restore, receive

app = document_tests.app
host = document_tests.host
native_window = find_tests.window


def ready(host, monkeypatch, language="fr"):
    i18n.install(language)
    monkeypatch.setattr(host.engine, "clock", lambda: host.engine.now)
    select_rules(host)
    host.finish()
    assert host.rules_status.text() == (DATE_FR if language == "fr" else DATE_EN)
    return host._rules_received


def cadence(host, now):
    token = host._capture_rules_age_cadence(host.engine, host.engine.clock)
    assert token is not None
    host._receive_rules_age_cadence(token, now)
    return token


def reading(host):
    view = host.rules_view
    cursor = view.textCursor()
    return (
        host._rules_received,
        host._rules_render_generation,
        host._rules_revision,
        host._rules_base_html,
        host._rules_combat_html,
        view.document(),
        view.document().revision(),
        host._rules_find_presentation,
        host._rules_find_projection,
        host._rules_find_matches,
        host._rules_find_index,
        host._rules_find_highlight,
        host.rules_find_entry.text(),
        host.rules_find_status.text(),
        cursor.position(),
        cursor.anchor(),
        view.verticalScrollBar().value(),
        view.horizontalScrollBar().value(),
        host.rules_outline.currentItem(),
        host._rules_navigation_serial,
        tuple(
            (item.cursor.selectionStart(), item.cursor.selectionEnd(), item.cursor.selectedText())
            for item in view.extraSelections()
        ),
    )


@pytest.mark.parametrize(
    "language,expected3,expected7",
    [
        (
            "fr",
            "Calcul du document des règles terminé le 28/10/2026 16:00 UTC (il y a 3 min).",
            "Calcul du document des règles terminé le 28/10/2026 16:00 UTC (il y a 7 min).",
        ),
        (
            "en",
            "Rules document calculation completed on 28 Oct 2026 16:00 UTC (3 min ago).",
            "Rules document calculation completed on 28 Oct 2026 16:00 UTC (7 min ago).",
        ),
    ],
)
def test_age_changes_only_the_label_without_acquiring_or_representing(
    host, monkeypatch, language, expected3, expected7
):
    ready(host, monkeypatch, language)
    before = reading(host)
    calls = list(host.history), list(host.engine.calls), host.engine.clocks

    def forbidden(*args, **kwargs):
        raise AssertionError("Age label must not acquire or repaint the document")

    monkeypatch.setattr(host, "_render_rules_document", forbidden)
    monkeypatch.setattr(host, "_request_view", forbidden)
    monkeypatch.setattr(host.engine, "rules_document_for_ui", forbidden)
    monkeypatch.setattr(host.rules_view, "setHtml", forbidden)
    # Stable callable identity, whose invocation is forbidden during label rendering.
    monkeypatch.setattr(host.engine, "clock", forbidden)
    with monkeypatch.context() as no_io:
        for owner, name in (
            (builtins, "open"),
            (io, "open"),
            (sqlite3, "connect"),
            (Path, "open"),
            (Path, "resolve"),
            (Path, "stat"),
            (i18n, "interface"),
        ):
            no_io.setattr(owner, name, forbidden)
        cadence(host, NOW + timedelta(minutes=3))
        assert host.rules_status.text() == expected3
        cadence(host, NOW + timedelta(minutes=7))
        assert host.rules_status.text() == expected7
        assert reading(host) == before
    assert (host.history, host.engine.calls, host.engine.clocks) == calls


@pytest.mark.parametrize("language,age", [("fr", "il y a 3 min"), ("en", "3 min ago")])
def test_previous_A_keeps_its_own_date_and_age_through_pending_and_failed_B(host, monkeypatch, language, age):
    original = ready(host, monkeypatch, language)
    cadence(host, NOW + timedelta(minutes=3))
    completed = host.rules_status.text()
    assert age in completed
    host.refresh_rules()
    first = "Calcul du document des règles…" if language == "fr" else "Calculating the rules document…"
    previous = (
        "Le dernier document des règles calculé reste affiché."
        if language == "fr"
        else "The last calculated rules document is still shown."
    )
    assert host.rules_status.text() == first + "\n" + previous + "\n" + completed
    host.engine.body = RuntimeError("Synthetic failure B")
    host.finish()
    failed = (
        "Calcul du document des règles impossible." if language == "fr" else "Could not calculate the rules document."
    )
    assert host.rules_status.text() == failed + "\n" + previous + "\n" + completed
    assert host._rules_received is original and host.rules_view.toPlainText().endswith("RULES_A")
    cadence(host, NOW + timedelta(minutes=7))
    assert host.rules_status.text().startswith(failed + "\n" + previous + "\n")
    assert ("il y a 7 min" if language == "fr" else "7 min ago") in host.rules_status.text()


def test_new_B_after_last_sample_has_date_only_until_a_nonnegative_sample(host, monkeypatch):
    ready(host, monkeypatch)
    cadence(host, NOW + timedelta(minutes=3))
    host.engine.body, host.engine.now = B, NOW + timedelta(minutes=8)
    host.refresh_rules()
    host.finish()
    assert host.rules_status.text() == "Calcul du document des règles terminé le 28/10/2026 16:08 UTC."
    cadence(host, NOW + timedelta(minutes=11))
    assert host.rules_status.text() == "Calcul du document des règles terminé le 28/10/2026 16:08 UTC (il y a 3 min)."


@pytest.mark.parametrize("moment", [None, "2026-10-28T16:03:00Z", NOW.replace(tzinfo=None), NOW - timedelta(seconds=1)])
def test_unknown_naive_or_negative_age_preserves_exact_date(host, monkeypatch, moment):
    ready(host, monkeypatch)
    cadence(host, NOW + timedelta(minutes=3))
    cadence(host, moment)
    assert host.rules_status.text() == DATE_FR


@pytest.mark.parametrize(
    "delta,fr,en",
    [
        (timedelta(seconds=1), "il y a 0 min", "0 min ago"),
        (timedelta(hours=7), "il y a 7 h", "7 h ago"),
        (timedelta(hours=62), "il y a 2 j 14 h", "2 d 14 h ago"),
    ],
)
@pytest.mark.parametrize("language", ["fr", "en"])
def test_existing_duration_units_are_composed_once_with_the_captured_language(
    host, monkeypatch, delta, fr, en, language
):
    ready(host, monkeypatch, language)
    cadence(host, NOW + delta)
    date = DATE_FR if language == "fr" else DATE_EN
    assert host.rules_status.text() == date[:-1] + f" ({fr if language == 'fr' else en})."


def test_offset_time_is_normalized_before_age_composition(host, monkeypatch):
    ready(host, monkeypatch)
    cadence(host, (NOW + timedelta(minutes=3)).astimezone(timezone(timedelta(hours=5))))
    assert host.rules_status.text().endswith("(il y a 3 min).")


def test_same_rounded_age_does_not_repeat_label_setters(host, monkeypatch):
    ready(host, monkeypatch)
    cadence(host, NOW + timedelta(minutes=3))
    writes = []
    for name in ("setText", "setVisible"):
        original = getattr(host.rules_status, name)
        monkeypatch.setattr(
            host.rules_status,
            name,
            lambda value, name=name, original=original: (writes.append((name, value)), original(value)),
        )
    cadence(host, NOW + timedelta(minutes=3, seconds=1))
    assert writes == []


@pytest.mark.parametrize("change", ["owner", "clock", "context", "language", "interest", "hide", "stop"])
def test_changed_cadence_owner_context_or_exposure_cannot_admit_the_sample(host, monkeypatch, change):
    ready(host, monkeypatch)
    token = host._capture_rules_age_cadence(host.engine, host.engine.clock)
    assert token is not None
    if change == "owner":
        host.engine = replace_owner = type("Other", (), {})()
        replace_owner.stop_event = token.owner.stop_event
    elif change == "clock":
        monkeypatch.setattr(host.engine, "clock", lambda: NOW + timedelta(minutes=99))
    elif change == "context":
        host._rules_context_held = replace(host._rules_context_held)
    elif change == "language":
        i18n.install("en")
    elif change == "interest":
        host._rules_interest = (host._rules_interest[0] + 1, True)
    elif change == "hide":
        host.hide()
        host._sync_rules_interest(hidden=True)
    else:
        host._stop_rules_document()
    host._receive_rules_age_cadence(token, NOW + timedelta(minutes=3))
    assert host._rules_age_sample is None
    assert "il y a" not in host.rules_status.text() and " ago" not in host.rules_status.text()


def test_nested_capture_keeps_the_newer_sample(host, monkeypatch):
    ready(host, monkeypatch)
    old = host._capture_rules_age_cadence(host.engine, host.engine.clock)
    cadence(host, NOW + timedelta(minutes=7))
    current = host._rules_age_sample
    host._receive_rules_age_cadence(old, NOW + timedelta(minutes=3))
    assert host._rules_age_sample is current and host.rules_status.text().endswith("(il y a 7 min).")


def test_hide_and_return_show_only_date_until_new_cadence(host, app, monkeypatch):
    ready(host, monkeypatch)
    cadence(host, NOW + timedelta(hours=7))
    host.tabs.setCurrentWidget(host.other)
    assert host._rules_age_sample is None
    host.tabs.setCurrentWidget(host.rules_page)
    assert host.rules_status.text() == DATE_FR
    cadence(host, NOW + timedelta(hours=8))
    assert host.rules_status.text().endswith("(il y a 8 h).")
    host.hide()
    host._sync_rules_interest(hidden=True)
    host.show()
    app.processEvents()
    host._sync_rules_interest()
    assert host.rules_status.text() == DATE_FR


@pytest.mark.parametrize("setter", ["setText", "setVisible"])
@pytest.mark.parametrize("change", ["received", "failed", "nested_cadence"])
def test_reentrant_status_setters_never_restore_older_state(host, monkeypatch, setter, change):
    ready(host, monkeypatch)
    if setter == "setVisible":
        host.rules_status.hide()
    original = getattr(host.rules_status, setter)
    entered = []

    def reenter(value):
        original(value)
        if entered:
            return
        entered.append(True)
        if change == "received":
            host._rules_received = replace(
                host._rules_received,
                document=replace(host._rules_received.document, html=B),
                completed_at=NOW + timedelta(minutes=8),
            )
            host._render_rules_document()
        elif change == "failed":
            host._rules_failed_revision = host._rules_revision
            host._render_rules_document()
        else:
            cadence(host, NOW + timedelta(minutes=7))

    monkeypatch.setattr(host.rules_status, setter, reenter)
    cadence(host, NOW + timedelta(minutes=3))
    assert entered == [True]
    if change == "received":
        assert host.rules_status.text() == "Calcul du document des règles terminé le 28/10/2026 16:08 UTC."
    elif change == "failed":
        assert (
            host.rules_status.text()
            == "Calcul du document des règles impossible.\nLe dernier document des règles calculé reste affiché.\nCalcul du document des règles terminé le 28/10/2026 16:00 UTC (il y a 3 min)."
        )
    else:
        assert host.rules_status.text().endswith("(il y a 7 min).")


def test_real_Main_refresh_frame_reuses_its_single_existing_clock_call(native_window, monkeypatch):
    from emerit.app.qt import MainWindow
    from emerit.powerplay import cycle_id

    window = native_window
    moment = window._rules_received.completed_at + timedelta(minutes=3)
    clock_calls = []

    def clock():
        clock_calls.append(True)
        return moment

    monkeypatch.setattr(window.engine, "clock", clock)
    window._context_asked = (cycle_id(moment), window.rules.focus.day(moment))
    for name in ("_show_context", "_show_health", "show_strategy_badge"):
        monkeypatch.setattr(window, name, lambda: None)

    def forbidden(*args, **kwargs):
        raise AssertionError("The frame cadence must not request a document or database")

    for owner, name in (
        (window, "_request_view"),
        (window.engine, "_read"),
        (window, "_render_rules_document"),
        (window.rules_view, "setHtml"),
    ):
        monkeypatch.setattr(owner, name, forbidden)
    before = reading(window)
    MainWindow.refresh_frame(window)
    assert clock_calls == [True]
    assert window.rules_status.text().endswith("(il y a 3 min).")
    assert reading(window) == before


@pytest.mark.parametrize("change", ["clock", "context", "hide"])
def test_real_frame_clock_mutation_cannot_admit_an_earlier_capture(native_window, monkeypatch, change):
    from emerit.app.qt import MainWindow
    from emerit.powerplay import cycle_id

    window = native_window
    moment = window._rules_received.completed_at + timedelta(minutes=3)
    calls = []

    def clock():
        calls.append(True)
        if change == "clock":
            monkeypatch.setattr(window.engine, "clock", lambda: moment)
        elif change == "context":
            monkeypatch.setattr(window, "_rules_context_held", replace(window._rules_context_held))
        else:
            window.hide()
        return moment

    monkeypatch.setattr(window.engine, "clock", clock)
    window._context_asked = (cycle_id(moment), window.rules.focus.day(moment))
    for name in ("_show_context", "_show_health", "show_strategy_badge"):
        monkeypatch.setattr(window, name, lambda: None)
    MainWindow.refresh_frame(window)
    assert calls == [True] and window._rules_age_sample is None
    assert "il y a" not in window.rules_status.text()


@pytest.mark.parametrize("gesture", ["find", "anchor", "clear"])
def test_age_between_real_gesture_and_actual_deferred_restore_keeps_reading(
    native_window, app, monkeypatch, gesture, request
):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    window = native_window
    receive(window, monkeypatch, bundle())
    app.processEvents()
    observed = observe_restore(window, monkeypatch)
    received = receive(window, monkeypatch, bundle("B"))
    assert observed == {"scheduled": 1, "entered": 0, "done": 0}
    if gesture == "find":
        window.rules_find_entry.setText("OMEGA_TARGET")
        QTest.keyClick(window.rules_find_entry, Qt.Key.Key_Return, delay=0)
    elif gesture == "anchor":
        tree = window.rules_outline
        item = tree.topLevelItem(0).child(1)
        tree.scrollToItem(item)
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=tree.visualItemRect(item).center(), delay=0)
    else:
        cursor = window.rules_view.document().find("OMEGA_TARGET")
        window.rules_view.setTextCursor(cursor)
        window.rules_view.ensureCursorVisible()
        window.rules_find_entry.setText("cafe")
        QTest.mouseClick(
            window.rules_find_clear, Qt.MouseButton.LeftButton, pos=window.rules_find_clear.rect().center(), delay=0
        )
    assert observed == {"scheduled": 1, "entered": 0, "done": 0}
    before = reading(window)
    before_viewport = window.rules_view.viewport().size()
    before_label_height = window.rules_status.height()
    before_focus = app.focusWidget()

    def forbidden(*args, **kwargs):
        raise AssertionError("A received label cadence must not acquire or repaint")

    with monkeypatch.context() as denied:
        for owner, name in (
            (window.engine, "clock"),
            (window.engine, "rules_document_for_ui"),
            (window.engine, "_read"),
            (window, "_render_rules_document"),
            (window.rules_view, "setHtml"),
            (Path, "open"),
            (Path, "resolve"),
            (Path, "stat"),
        ):
            denied.setattr(owner, name, forbidden)
        cadence(window, received.completed_at + timedelta(minutes=3))
        assert window.rules_status.text().endswith("(il y a 3 min).")
        assert reading(window) == before and observed == {"scheduled": 1, "entered": 0, "done": 0}
    app.processEvents()
    assert observed == {"scheduled": 1, "entered": 1, "done": 1}
    assert app.focusWidget() is before_focus
    if gesture == "find":
        from PySide6.QtGui import QTextCursor

        after = reading(window)
        assert after[:16] + after[17:] == before[:16] + before[17:]
        viewport = window.rules_view.viewport()
        assert viewport.width() == before_viewport.width()
        lost_height = before_viewport.height() - viewport.height()
        movement = after[16] - before[16]
        assert 0 <= movement <= max(lost_height, 0)
        extra_selection = highlighted(window)[0]
        extra = QTextCursor(extra_selection.cursor)
        assert extra.selectedText() == "OMEGA_TARGET"
        endpoint_rectangles = []
        for position in (extra.selectionStart(), extra.selectionEnd()):
            endpoint = QTextCursor(extra)
            endpoint.setPosition(position)
            rectangle = window.rules_view.cursorRect(endpoint)
            assert viewport.rect().contains(rectangle.topLeft()) and viewport.rect().contains(rectangle.bottomRight())
            endpoint_rectangles.append([rectangle.x(), rectangle.y(), rectangle.width(), rectangle.height()])
        request.node.user_properties.append(
            (
                "rules_age_geometry",
                json.dumps(
                    {
                        "label_height_before": before_label_height,
                        "label_height_after": window.rules_status.height(),
                        "viewport_width_before": before_viewport.width(),
                        "viewport_width_after": viewport.width(),
                        "viewport_height_before": before_viewport.height(),
                        "viewport_height_after": viewport.height(),
                        "vertical_before": before[16],
                        "vertical_after": after[16],
                        "vertical_movement": movement,
                        "lost_viewport_height": lost_height,
                        "endpoint_rectangles_after": endpoint_rectangles,
                        "other_reading_fields_focus_and_horizontal_exact": True,
                        "immediate_age_preserved_every_reading_field": True,
                        "actual_restore_scheduled_entered_done": observed,
                    }
                ),
            )
        )
    else:
        assert reading(window) == before
