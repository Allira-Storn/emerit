# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Committed market choices, scoped asynchronous receipts and real offscreen keyboard gestures."""

from __future__ import annotations

import copy
import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton, QVBoxLayout, QWidget

from emerit import i18n, market_selection, markets
from emerit.app import markets_qt, markets_view, theme
from emerit.i18n import tr

ADDRESS = 50_000_000_000
OTHER = ADDRESS + 1
NOW = "2026-10-08T13:00:00Z"


def _facts(address: int = ADDRESS, ids: frozenset[int] = frozenset(), revision: int = 0) -> dict[str, Any]:
    snapshot = market_selection.Snapshot({address: ids}, revision)
    names = {51: "Ore Dock", 52: "Tin Yard", 53: "Rust Hall", 54: "QAFC"}
    return {
        "system_address": address,
        "revision": revision,
        "signature": snapshot.signature,
        "stamp": snapshot.stamp,
        "ids": sorted(ids),
        "names": sorted(names[key] for key in ids if key in names),
        "unknown_count": len(ids - names.keys()),
    }


def _here(facts: dict[str, Any]) -> dict[str, Any]:
    return {
        "address": facts["system_address"],
        "system_name": "Copper Town" if facts["system_address"] == ADDRESS else "Iron Gate",
        "now": NOW,
        "market_selection": copy.deepcopy(facts),
        "excluded": list(facts["ids"]),
        "markets": [
            markets.Market(51, "Ore Dock", "Outpost", "L", 400, seen_at=NOW),
            markets.Market(52, "Tin Yard", "Outpost", "L", 1200, seen_at=NOW),
            markets.Market(53, "Rust Hall", "Outpost", "L", 900, seen_at="2026-09-01T13:00:00Z"),
            markets.Market(54, "QAFC", "FleetCarrier", "L", carrier=True, seen_at=NOW),
        ],
        "listings": [
            markets.Listing(51, "platinum", 250_000, 270_000, 300, 100, seen_at=NOW),
            markets.Listing(52, "platinum", 260_000, 280_000, 300, 100, seen_at=NOW),
            markets.Listing(53, "platinum", 240_000, 265_000, 300, 100, seen_at="2026-09-01T13:00:00Z"),
            markets.Listing(54, "platinum", 900_000, 275_000, 300, 100, seen_at=NOW),
        ],
        "required_pad": "L",
        "max_age_hours": 24,
        "hold": {"platinum": 12},
        "position": (0, 0, 0),
    }


def _around(address: int) -> markets.Around:
    return markets.Around(address, 50, "L", 24, NOW, 0.001, 1, 0, 0, {}, {})


class _Handle:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.error: Exception | None = None
        self.committed = False
        self.callback_error: Exception | None = None
        self.selection_receipt: dict[str, Any] | None = None

    def complete(
        self,
        facts: dict[str, Any] | None = None,
        *,
        committed: bool = True,
        error: Exception | None = None,
        callback_error: Exception | None = None,
    ) -> None:
        self.committed, self.error, self.callback_error = committed, error, callback_error
        self.selection_receipt = (
            {"system_address": facts["system_address"], "changed": True, "selection": copy.deepcopy(facts)}
            if facts is not None
            else None
        )
        self.done.set()


class _Engine:
    def __init__(self) -> None:
        self.writes: list[tuple[int, frozenset[int], _Handle]] = []
        self.refreshes: list[int] = []
        self.write_error: Exception | None = None
        self.refresh_error: Exception | None = None
        self.reads: list[int] = []
        self.payload: dict[str, Any] = _here(_facts())

    def set_markets_excluded(self, address: int, ids: frozenset[int]) -> _Handle:
        if self.write_error is not None:
            raise self.write_error
        handle = _Handle()
        self.writes.append((address, ids, handle))
        return handle

    def request_market_selection_refresh(self, address: int) -> None:
        if self.refresh_error is not None:
            raise self.refresh_error
        self.refreshes.append(address)

    def markets_here(self, address: int, name: str | None) -> dict[str, Any]:
        self.reads.append(address)
        return copy.deepcopy(self.payload)


class _Main(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.engine = _Engine()
        self.state: dict[str, str] = {}
        self.requests: list[tuple[str, Callable[[], Any], Callable[[Any], Any]]] = []
        self.market_contexts: list[tuple[markets_qt._MarketContext, markets_qt._MarketContext] | None] = []
        self.hurried: list[str] = []
        self.request_error: Exception | None = None
        self.column = QVBoxLayout(self)

    def _ui_state(self, key: str) -> str | None:
        return self.state.get(key)

    def _persist(self, key: str, value: str) -> None:
        self.state[key] = value

    def _request_view(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], Any]) -> None:
        if self.request_error is not None:
            raise self.request_error
        panel = getattr(apply, "__self__", None)
        self.market_contexts.append(
            (panel._market_context(), panel._market_context(around=True))
            if isinstance(panel, markets_qt.MarketsPanel) and name.endswith(":markets")
            else None
        )
        self.requests.append((name, compute, apply))

    def _hurry_view(self, name: str) -> None:
        self.hurried.append(name)

    def add_panel(self, name: str = "one") -> markets_qt.MarketsPanel:
        panel = markets_qt.MarketsPanel(self, view_name=lambda view: f"{name}:{view}")
        self.column.addWidget(panel)
        _show(panel, _facts())
        self.show()
        self.activateWindow()
        QApplication.processEvents()
        return panel


@pytest.fixture
def main(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Main]:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    original_palette = QPalette(app.palette())
    app.setFont(QFont("Segoe UI", 9))
    i18n.install("fr")
    window = _Main()
    window.resize(944, 800)
    yield window
    if hasattr(window, "_market_selection_ui"):
        window._market_selection_ui.timer.stop()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    app.setPalette(original_palette)
    i18n.install("fr")


def _show(panel: markets_qt.MarketsPanel, facts: dict[str, Any]) -> None:
    panel.address, panel.system_name = facts["system_address"], "Copper Town"
    assert panel._apply_here(
        markets_qt._HereResult(
            panel._market_context(), _here(facts), panel._market_context(around=True), _around(panel.address)
        )
    )


def _chip(panel: markets_qt.MarketsPanel, market_id: int = 52) -> QToolButton:
    return next(widget for widget in panel._chips if widget.property("market_id") == market_id)


def _phase(panel: markets_qt.MarketsPanel, address: int = ADDRESS) -> str:
    return panel._selection_ui.feedback[address].phase


def _poll(panel: markets_qt.MarketsPanel) -> None:
    panel._selection_ui.poll()
    QApplication.processEvents()


def _sell(panel: markets_qt.MarketsPanel) -> int | None:
    return next(
        line.sell.price if line.sell is not None else None for line in panel.lines if line.commodity == "platinum"
    )


def _reply(main: _Main, payload: Any, index: int = -1) -> None:
    context = main.market_contexts[index]
    if context is not None and isinstance(payload, dict) and "here" in payload:
        payload = markets_qt._HereResult(context[0], payload["here"], context[1], payload.get("around"))
    main.requests[index][2](payload)
    QApplication.processEvents()


def _visible(main: _Main, widget: QWidget) -> None:
    main.show()
    main.activateWindow()
    QApplication.processEvents()
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert QApplication.focusWidget() is widget


def test_prices_and_checks_wait_for_commit_even_when_a_read_observes_the_write(main: _Main) -> None:
    panel = main.add_panel()
    original = panel.around
    _chip(panel).click()
    assert main.engine.writes[0][:2] == (ADDRESS, frozenset({52}))
    assert panel.excluded == frozenset() and _chip(panel).isChecked()
    assert _chip(panel).text().startswith("✓ ") and _chip(panel).text().count("✓") == 1
    assert _sell(panel) == 260_000 and _phase(panel) == "writing"
    assert "…" in _chip(panel).text()
    # Database visibility is not the same as an acknowledged COMMIT.
    _show(panel, _facts(ids=frozenset({52}), revision=1))
    assert panel.excluded == frozenset() and _sell(panel) == 260_000
    main.engine.writes[0][2].complete(_facts(ids=frozenset({52}), revision=1))
    _poll(panel)
    assert panel.excluded == frozenset({52}) and not _chip(panel).isChecked()
    assert not _chip(panel).text().startswith("✓ ") and _chip(panel).font().strikeOut()
    assert _sell(panel) == 250_000 and _phase(panel) == "reading"
    assert main.requests[-1][0] == "one:markets_selection"
    _reply(main, _here(_facts(ids=frozenset({52}), revision=1)))
    assert _phase(panel) == "saved" and panel.selection_message.text() == tr(markets_qt.SELECTION_SAVED)
    # The subsequent scoped read preserves the cached object present when it was requested.
    assert panel.around is not None and panel.around.address == original.address
    assert all("markets_around" not in request[0] for request in main.requests)


@pytest.mark.parametrize("synchronous", [False, True])
def test_failed_write_keeps_confirmed_prices_and_can_be_retried_without_raw_exception(
    main: _Main, synchronous: bool
) -> None:
    panel = main.add_panel()
    secret_error = RuntimeError("private SQL/path detail")
    if synchronous:
        main.engine.write_error = secret_error
    _chip(panel).click()
    if not synchronous:
        main.engine.writes[-1][2].complete(committed=False, error=secret_error)
        _poll(panel)
    assert _phase(panel) == "failed" and ADDRESS not in panel._selection_ui.pending
    assert panel.excluded == frozenset() and _chip(panel).isChecked() and _sell(panel) == 260_000
    assert _chip(panel).text().startswith("✓ ") and not _chip(panel).font().strikeOut()
    assert panel.selection_message.text() == tr(markets_qt.SELECTION_FAILED)
    assert "private" not in panel.selection_message.text() and panel.selection_retry is None
    main.engine.write_error = None
    count = len(main.engine.writes)
    _chip(panel).click()
    assert len(main.engine.writes) == count + 1 and _phase(panel) == "writing"


def test_post_commit_callback_failure_is_not_sql_failure_and_repair_does_not_repeat_write(main: _Main) -> None:
    panel = main.add_panel()
    cached = panel.around
    _chip(panel).click()
    facts = _facts(ids=frozenset({52}), revision=1)
    main.engine.writes[-1][2].complete(facts, callback_error=RuntimeError("raw projection failure"))
    _poll(panel)
    assert _phase(panel) == "read_failed" and panel.excluded == frozenset({52})
    assert _sell(panel) == 250_000 and not _chip(panel).isChecked()
    assert panel.selection_retry is not None and not main.requests
    _visible(main, panel.selection_retry)
    QTest.keyClick(panel.selection_retry, Qt.Key.Key_Space)
    QApplication.processEvents()
    assert main.engine.refreshes == [ADDRESS] and len(main.engine.writes) == 1
    assert _phase(panel) == "reading" and panel.around is cached
    assert QApplication.focusWidget() is panel.side_buttons[panel.side]
    _reply(main, _here(facts))
    assert _phase(panel) == "saved" and panel.selection_retry is None and panel.around is cached


@pytest.mark.parametrize("bad_receipt", ["missing", "wrong_address", "wrong_ids", "missing_stamp"])
def test_committed_but_unusable_receipt_requires_new_local_read_of_the_intention(main: _Main, bad_receipt: str) -> None:
    panel = main.add_panel()
    _chip(panel).click()
    facts = _facts(ids=frozenset({52}), revision=1)
    handle = main.engine.writes[-1][2]
    handle.complete(facts)
    if bad_receipt == "missing":
        handle.selection_receipt = None
    elif bad_receipt == "wrong_address":
        handle.selection_receipt["system_address"] = OTHER
    elif bad_receipt == "wrong_ids":
        handle.selection_receipt["selection"]["ids"] = [51]
    else:
        handle.selection_receipt["selection"].pop("stamp")
    _poll(panel)
    assert _phase(panel) == "read_failed" and panel.excluded == frozenset()
    panel.retry_selection_read()
    _reply(main, _here(_facts()))
    assert _phase(panel) == "read_failed" and panel.excluded == frozenset()
    panel.retry_selection_read()
    _reply(main, _here(facts))
    assert _phase(panel) == "saved" and panel.excluded == frozenset({52}) and len(main.engine.writes) == 1


@pytest.mark.parametrize(
    "old_read", ["equal_ids_old_revision", "equal_revision_wrong_stamp", "wrong_address", "exception"]
)
def test_unacknowledged_read_does_not_claim_prices_updated(main: _Main, old_read: str) -> None:
    panel = main.add_panel()
    _chip(panel).click()
    facts = _facts(ids=frozenset({52}), revision=3)
    main.engine.writes[-1][2].complete(facts)
    _poll(panel)
    payload = _here(facts)
    if old_read == "equal_ids_old_revision":
        payload = _here(_facts(ids=frozenset({52}), revision=1))
    elif old_read == "equal_revision_wrong_stamp":
        payload["market_selection"]["stamp"] += "-stale"
    elif old_read == "wrong_address":
        payload["address"] = OTHER
    else:
        payload = RuntimeError("unescaped raw error <path>")
    _reply(main, payload)
    assert panel.excluded == frozenset({52}) and _phase(panel) == "read_failed"
    assert panel.selection_message.text() == tr(markets_qt.SELECTION_READ_FAILED)
    assert "path" not in panel.selection_message.text() and panel.selection_retry is not None
    panel.retry_selection_read()
    _reply(main, _here(facts))
    assert _phase(panel) == "saved" and len(main.engine.writes) == 1


def test_one_address_is_serialized_across_sheets_but_navigation_and_display_controls_are_free(main: _Main) -> None:
    first, second = main.add_panel("one"), main.add_panel("two")
    _chip(first).click()
    _chip(second, 51).click()
    assert len(main.engine.writes) == 1 and first.excluded == second.excluded == frozenset()
    assert _chip(second, 51).isChecked() and _phase(second) == "writing"
    second.set_carriers(True)
    second.set_side("buy")
    second.set_ores(True)
    second.tools.filter_edit.setText("Platine")
    second.toggle_old()
    assert len(main.engine.writes) == 1 and second.carriers and second.old_open and second.ores
    facts = _facts(ids=frozenset({52}), revision=1)
    main.engine.writes[0][2].complete(facts)
    _poll(first)
    assert first.excluded == second.excluded == frozenset({52})
    assert {request[0] for request in main.requests} == {"one:markets_selection", "two:markets_selection"}


def test_unknown_exclusions_survive_a_market_gesture_and_only_restore_all_clears_them(main: _Main) -> None:
    panel = main.add_panel()
    _show(panel, _facts(ids=frozenset({999}), revision=1))
    assert panel.restore_button is not None and "1" in panel.restore_button.text()
    assert "sans nom" in panel.restore_button.toolTip()
    _chip(panel).click()
    assert main.engine.writes[-1][1] == frozenset({999, 52})
    main.engine.writes[-1][2].complete(_facts(ids=frozenset({999, 52}), revision=2))
    _poll(panel)
    _reply(main, _here(_facts(ids=frozenset({999, 52}), revision=2)))
    assert panel.restore_button is not None and "2" in panel.restore_button.text()
    panel.restore_all()
    assert main.engine.writes[-1][1] == frozenset()
    assert panel.excluded == frozenset({999, 52})


def test_late_receipt_for_another_address_never_retargets_focus_or_hides_its_failure(main: _Main) -> None:
    panel = main.add_panel()
    _chip(panel).click()
    panel.show_system(OTHER, "Iron Gate")
    _reply(main, {"here": _here(_facts(OTHER)), "around": _around(OTHER)})
    _visible(main, panel.tools.filter_edit)
    main.engine.writes[0][2].complete(committed=False, error=RuntimeError("SQL failed"))
    _poll(panel)
    assert panel.address == OTHER and QApplication.focusWidget() is panel.tools.filter_edit
    assert panel.selection_message is None and _phase(panel, ADDRESS) == "failed"
    _chip(panel).click()
    facts = _facts(OTHER, frozenset({52}), 1)
    main.engine.writes[-1][2].complete(facts)
    _poll(panel)
    _reply(main, _here(facts))
    assert _phase(panel, OTHER) == "saved" and _phase(panel, ADDRESS) == "failed"
    panel.show_system(ADDRESS, "Copper Town")
    _reply(main, {"here": _here(_facts(revision=1)), "around": _around(ADDRESS)})
    assert panel.selection_message.text() == tr(markets_qt.SELECTION_FAILED)
    assert panel.excluded == frozenset() and _sell(panel) == 260_000


def test_late_read_cannot_acknowledge_a_new_intention_or_move_focus_from_the_filter(main: _Main) -> None:
    panel = main.add_panel()
    _chip(panel).click()
    first = _facts(ids=frozenset({52}), revision=1)
    main.engine.writes[-1][2].complete(first)
    _poll(panel)
    old_callback = main.requests[-1][2]
    _chip(panel, 51).click()
    second = _facts(ids=frozenset({51, 52}), revision=2)
    main.engine.writes[-1][2].complete(second)
    _poll(panel)
    _visible(main, panel.tools.filter_edit)
    old_callback(_here(first))
    assert panel.excluded == frozenset({51, 52}) and _phase(panel) == "reading"
    assert QApplication.focusWidget() is panel.tools.filter_edit
    _reply(main, _here(second))
    assert _phase(panel) == "saved" and QApplication.focusWidget() is panel.tools.filter_edit


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("dark", [False, True])
def test_real_space_tab_and_backtab_keep_the_same_market_after_each_phase(
    main: _Main, language: str, dark: bool
) -> None:
    i18n.install(language)
    palette = QPalette(QApplication.palette())
    palette.setColor(QPalette.ColorRole.Window, QColor(theme.DARK.card if dark else theme.LIGHT.card))
    QApplication.setPalette(palette)
    panel = main.add_panel()
    _visible(main, _chip(panel))
    QTest.keyClick(_chip(panel), Qt.Key.Key_Space)
    QApplication.processEvents()
    assert _phase(panel) == "writing" and _chip(panel).isChecked()
    assert QApplication.focusWidget() is _chip(panel)
    QTest.keyClick(_chip(panel), Qt.Key.Key_Space)
    assert len(main.engine.writes) == 1 and _chip(panel).isChecked()
    facts = _facts(ids=frozenset({52}), revision=1)
    main.engine.writes[-1][2].complete(facts)
    _poll(panel)
    assert QApplication.focusWidget() is _chip(panel) and not _chip(panel).isChecked()
    _reply(main, _here(facts))
    assert QApplication.focusWidget() is _chip(panel) and _phase(panel) == "saved"
    QTest.keyClick(_chip(panel), Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is panel.old_toggle
    QTest.keyClick(panel.old_toggle, Qt.Key.Key_Backtab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is _chip(panel)


def test_global_selection_event_requests_stamped_read_without_optimistic_adoption(main: _Main) -> None:
    panel = main.add_panel()
    facts = _facts(ids=frozenset({52}), revision=3)
    _visible(main, panel.tools.filter_edit)
    panel.selection_changed(facts)
    assert panel.excluded == frozenset() and _sell(panel) == 260_000
    assert not main.engine.writes and len(main.requests) == 1
    _reply(main, _here(facts))
    assert panel.excluded == frozenset({52}) and _sell(panel) == 250_000
    assert QApplication.focusWidget() is panel.tools.filter_edit
    requests = len(main.requests)
    panel.selection_changed(_facts(ids=frozenset({52}), revision=1))
    assert len(main.requests) == requests


@pytest.mark.parametrize("failure", ["schedule", "refresh"])
def test_local_read_repair_failures_do_not_repeat_sql_or_expose_errors(main: _Main, failure: str) -> None:
    panel = main.add_panel()
    _chip(panel).click()
    facts = _facts(ids=frozenset({52}), revision=1)
    if failure == "schedule":
        main.request_error = RuntimeError("private dispatcher")
        main.engine.writes[-1][2].complete(facts)
    else:
        main.engine.refresh_error = RuntimeError("private projection")
        main.engine.writes[-1][2].complete(facts, callback_error=RuntimeError("private callback"))
    _poll(panel)
    panel.retry_selection_read()
    assert _phase(panel) == "read_failed" and len(main.engine.writes) == 1
    assert "private" not in panel.selection_message.text()


def test_old_widget_cannot_toggle_a_same_numbered_market_in_a_new_system(main: _Main) -> None:
    panel = main.add_panel()
    old_chip = _chip(panel)
    panel.show_system(OTHER, "Iron Gate")
    _reply(main, {"here": _here(_facts(OTHER)), "around": _around(OTHER)})
    old_chip.click()
    assert not main.engine.writes and panel.excluded == frozenset()


def test_aba_same_ids_need_the_current_global_stamp_and_newer_snapshot_may_supersede_receipt(main: _Main) -> None:
    panel = main.add_panel()
    _show(panel, _facts(ids=frozenset({52}), revision=1))
    panel.restore_all()
    facts = _facts(revision=2)
    main.engine.writes[-1][2].complete(facts)
    _poll(panel)
    panel.selection_changed(_facts(ids=frozenset({52}), revision=3))
    _reply(main, _here(_facts(ids=frozenset({52}), revision=1)))
    assert panel.excluded == frozenset() and _phase(panel) == "read_failed"
    panel.retry_selection_read()
    _reply(main, _here(_facts(ids=frozenset({52}), revision=3)))
    assert panel.excluded == frozenset({52}) and _phase(panel) == "saved"


def test_no_markets_and_writing_title_are_separate_in_the_same_head_flow(main: _Main) -> None:
    panel = main.add_panel()
    _chip(panel).click()
    assert any("4" in widget.text() for widget in panel._chips if hasattr(widget, "text"))
    empty = _here(_facts())
    empty["markets"], empty["listings"] = [], []
    assert panel._apply_here(
        markets_qt._HereResult(panel._market_context(), empty, panel._market_context(around=True), panel.around)
    )
    labels = [widget.text() for widget in panel._chips if hasattr(widget, "text")]
    assert labels == [tr(markets_view.NO_MARKET_WORDS), tr(markets_qt.SELECTION_WRITING)]


def test_hidden_same_address_sheet_waits_for_its_next_show_without_requesting_a_projection(main: _Main) -> None:
    visible, hidden = main.add_panel("one"), main.add_panel("two")
    hidden.hide()
    _chip(visible).click()
    facts = _facts(ids=frozenset({52}), revision=1)
    main.engine.writes[-1][2].complete(facts)
    _poll(visible)
    assert [request[0] for request in main.requests] == ["one:markets_selection"]
    hidden.selection_changed(facts)
    assert [request[0] for request in main.requests] == ["one:markets_selection"]
    _reply(main, _here(facts))
    hidden.show_system(ADDRESS, "Copper Town")
    assert main.requests[-1][0] == "two:markets"
    _reply(main, {"here": _here(facts), "around": _around(ADDRESS)})
    hidden.show()
    assert hidden.excluded == frozenset({52}) and _sell(hidden) == 250_000
    assert not any(request[0] == "two:markets_selection" for request in main.requests)


def test_global_event_only_invalidates_a_hidden_sheet_until_its_next_regular_read(main: _Main) -> None:
    panel = main.add_panel()
    panel.hide()
    facts = _facts(ids=frozenset({52}), revision=1)
    panel.selection_changed(facts)
    assert not main.requests and panel.excluded == frozenset() and _sell(panel) == 260_000
    panel.show_system(ADDRESS, "Copper Town")
    _reply(main, {"here": _here(facts), "around": _around(ADDRESS)})
    assert panel.excluded == frozenset({52}) and _phase(panel) == "saved"


@pytest.mark.parametrize(
    "invalid",
    ["revision_bool", "revision_negative", "stamp_missing", "signature_missing", "revision_stamp_conflict", "ids_bool"],
)
def test_receipt_facts_with_inconsistent_version_or_identity_cannot_be_adopted(main: _Main, invalid: str) -> None:
    panel = main.add_panel()
    _chip(panel).click()
    facts = _facts(ids=frozenset({52}), revision=1)
    handle = main.engine.writes[-1][2]
    handle.complete(facts)
    receipt = handle.selection_receipt["selection"]
    if invalid == "revision_bool":
        receipt["revision"] = True
    elif invalid == "revision_negative":
        receipt["revision"] = -1
    elif invalid == "stamp_missing":
        receipt["stamp"] = ""
    elif invalid == "signature_missing":
        receipt.pop("signature")
    elif invalid == "revision_stamp_conflict":
        receipt["revision"] = 2
    else:
        receipt["ids"] = [True, 52]
    _poll(panel)
    assert panel.excluded == frozenset() and _phase(panel) == "read_failed"
    assert panel.selection_retry is not None and _sell(panel) == 260_000


def test_newer_global_invalidation_before_receipt_is_not_replaced_by_the_older_receipt(main: _Main) -> None:
    panel = main.add_panel()
    _chip(panel).click()
    committed = _facts(ids=frozenset({52}), revision=1)
    newer = _facts(ids=frozenset({51}), revision=2)
    panel.selection_changed(newer)
    assert not main.requests
    main.engine.writes[-1][2].complete(committed)
    _poll(panel)
    assert panel._selection_ui.expected[ADDRESS]["stamp"] == newer["stamp"]
    _reply(main, _here(committed))
    assert _phase(panel) == "read_failed"
    panel.retry_selection_read()
    _reply(main, _here(newer))
    assert panel.excluded == frozenset({51}) and _sell(panel) == 260_000 and _phase(panel) == "saved"


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("dark", [False, True])
def test_price_success_keeps_guide_failure_and_keyboard_repair_until_matching_guide_is_ready(
    main: _Main, language: str, dark: bool
) -> None:
    i18n.install(language)
    palette = QPalette(QApplication.palette())
    palette.setColor(QPalette.ColorRole.Window, QColor(theme.DARK.card if dark else theme.LIGHT.card))
    QApplication.setPalette(palette)
    panel = main.add_panel()
    _chip(panel).click()
    facts = _facts(ids=frozenset({52}), revision=1)
    main.engine.writes[-1][2].complete(facts)
    _poll(panel)
    _reply(main, _here(facts))
    assert _phase(panel) == "saved"
    _visible(main, _chip(panel))
    panel.local_calculation_failed(facts["stamp"])
    QApplication.processEvents()
    assert panel.selection_message.text() == tr(markets_qt.SELECTION_CALCULATION_FAILED)
    assert QApplication.focusWidget() is _chip(panel)
    assert panel.selection_retry is not None
    _visible(main, panel.selection_retry)
    QTest.keyClick(panel.selection_retry, Qt.Key.Key_Space)
    QApplication.processEvents()
    _reply(main, _here(facts))
    assert _phase(panel) == "saved" and panel.selection_retry is not None
    assert panel.selection_message.text() == tr(markets_qt.SELECTION_CALCULATION_FAILED)
    assert len(main.engine.writes) == 1 and main.engine.refreshes == [ADDRESS]
    assert QApplication.focusWidget() is panel.selection_retry
    panel.local_calculation_ready(_facts(ids=frozenset({52}), revision=0)["stamp"])
    assert panel.selection_retry is not None
    panel.local_calculation_ready(facts["stamp"])
    QApplication.processEvents()
    assert panel.selection_retry is None and _phase(panel) == "saved"
    assert panel.selection_message.text() == tr(markets_qt.SELECTION_SAVED)
    assert QApplication.focusWidget() is panel.side_buttons[panel.side]


def test_explicit_guide_failure_before_first_market_open_is_shared_and_needs_no_invented_facts(main: _Main) -> None:
    panel = markets_qt.MarketsPanel(main, view_name=lambda name: "first:" + name)
    main.column.addWidget(panel)
    facts = _facts(ids=frozenset({52}), revision=1)
    assert panel.address is None and not panel._selection_ui.confirmed
    panel.local_calculation_failed(facts["stamp"], address=ADDRESS)
    assert not main.requests and not main.engine.writes and not panel._selection_ui.confirmed
    second = markets_qt.MarketsPanel(main, view_name=lambda name: "two:" + name)
    main.column.addWidget(second)
    main.show()
    main.activateWindow()
    second.show_system(ADDRESS, "Copper Town")
    _reply(main, {"here": _here(facts), "around": _around(ADDRESS)})
    assert second.selection_message.text() == tr(markets_qt.SELECTION_CALCULATION_FAILED)
    assert second.selection_retry is not None and not main.engine.writes
    second.retry_selection_read()
    _reply(main, _here(facts))
    assert second.selection_retry is not None and main.engine.refreshes == [ADDRESS]
    panel.local_calculation_ready(facts["stamp"], address=ADDRESS)
    assert second.selection_retry is None


def test_newer_correlated_guide_for_another_choice_clears_only_the_obsolete_calculation_failure(main: _Main) -> None:
    panel = main.add_panel()
    facts = _facts(ids=frozenset({52}), revision=1)
    panel.selection_changed(facts)
    _reply(main, _here(facts))
    panel.local_calculation_failed(facts["stamp"])
    assert panel.selection_retry is not None
    wrong_hash = _facts(ids=frozenset({51}), revision=1)
    panel.local_calculation_ready(wrong_hash["stamp"])
    assert panel.selection_retry is not None
    newer = _facts(OTHER, frozenset({51}), revision=2)
    panel.local_calculation_ready(newer["stamp"], address=ADDRESS)
    assert ADDRESS not in panel._selection_ui.calculation_errors and panel.selection_retry is None
    assert panel.excluded == frozenset({52}) and panel.data["market_selection"]["stamp"] == facts["stamp"]


def test_guide_success_does_not_clear_a_price_read_failure_and_failure_is_idempotent(main: _Main) -> None:
    panel = main.add_panel()
    _chip(panel).click()
    facts = _facts(ids=frozenset({52}), revision=1)
    main.engine.writes[-1][2].complete(facts)
    _poll(panel)
    _reply(main, RuntimeError("price read refused"))
    requests = len(main.requests)
    panel.local_calculation_failed(facts["stamp"])
    message = panel.selection_message
    panel.local_calculation_failed(facts["stamp"])
    assert panel.selection_message is message and len(main.requests) == requests
    assert tr(markets_qt.SELECTION_READ_FAILED) in panel.selection_message.text()
    assert tr(markets_qt.SELECTION_CALCULATION_FAILED) in panel.selection_message.text()
    panel.local_calculation_ready(facts["stamp"])
    assert _phase(panel) == "read_failed" and panel.selection_retry is not None
    assert panel.selection_message.text() == tr(markets_qt.SELECTION_READ_FAILED)


def test_new_choice_makes_only_its_older_guide_failure_obsolete(main: _Main) -> None:
    panel = main.add_panel()
    first = _facts(ids=frozenset({52}), revision=1)
    panel.selection_changed(first)
    _reply(main, _here(first))
    panel.local_calculation_failed(first["stamp"])
    panel.local_calculation_failed(_facts(OTHER, revision=1)["stamp"], address=OTHER)
    _chip(panel, 51).click()
    assert panel.selection_message.text() == tr(markets_qt.SELECTION_WRITING) and panel.selection_retry is None
    second = _facts(ids=frozenset({51, 52}), revision=2)
    main.engine.writes[-1][2].complete(second)
    _poll(panel)
    assert ADDRESS not in panel._selection_ui.calculation_errors
    assert OTHER in panel._selection_ui.calculation_errors
    panel.local_calculation_failed(first["stamp"])
    assert ADDRESS not in panel._selection_ui.calculation_errors
    _reply(main, _here(second))
    assert _phase(panel) == "saved" and panel.selection_retry is None
