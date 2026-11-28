# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Admitted market and ground values preserve native reads, commands and reading positions."""

from __future__ import annotations

import copy
from dataclasses import replace
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication

from emerit.app import ground_qt, markets_qt, markets_view
from emerit.app.sheet_cache import ProjectionKey, SheetCache
from tests.test_ground_same_location import ADDRESS, BODY
from tests.test_ground_same_location import survey as survey  # noqa: F401
from tests.test_markets_location import around
from tests.test_markets_location import panel as panel  # noqa: F401


def _markets(
    panel: Any, monkeypatch: pytest.MonkeyPatch, *, source_limit: int = 32
) -> tuple[Any, Any, Any, dict[str, Any], list[Any]]:
    main, found, *_ = panel
    original = main.engine.markets_here
    calls: list[Any] = []
    state = {"address": 42, "now": 100.0, "generation": 0}
    cache = SheetCache(max_source_addresses=source_limit)

    def here(address: int, name: str | None = None) -> dict[str, Any]:
        calls.append(("here", address))
        data = copy.deepcopy(original(42, name))
        data["address"] = address
        data["market_selection"]["system_address"] = address
        return data

    def elsewhere(address: int, radius: int, **kwargs: Any) -> Any:
        calls.append(("cache" if kwargs.get("cached") else "around", address, radius))
        return replace(around(), address=address, radius=radius)

    monkeypatch.setattr(main.engine, "markets_here", here)
    monkeypatch.setattr(main.engine, "markets_around", elsewhere, raising=False)
    monkeypatch.setattr(main, "_hurry_view", lambda _name: None, raising=False)
    monkeypatch.setattr(markets_qt.time, "monotonic", lambda: state["now"])
    found.set_cache(cache, lambda: ProjectionKey(state["address"], "test", source=(state["generation"],)))
    found.show_system(42, "Synthetic 42")
    calls.clear()
    return main, found, cache, state, calls


def test_market_estimate_follows_its_donor_selection_and_source_revision(panel, monkeypatch):
    from tests.test_markets_location import STAMP, here_result

    main, found, cache, _, _ = _markets(panel, monkeypatch)
    here = {
        **found.data,
        "sale_estimate_exclusions": frozenset(),
        "sale_estimates": {
            (1, "uranium"): {
                "station": "Surface Port",
                "sell_price": 8100,
                "direct_price": 9000,
                "observed_at": STAMP,
                "sibling_price": {
                    "station": "Orbital Hub",
                    "market_id": 2,
                    "price": 8100,
                    "seen_price": 9000,
                    "seen_at": STAMP,
                },
            }
        },
    }

    def shown():
        row = next(i for i in range(found.table.rowCount()) if found.table.row_key(i) == "uranium")
        return found.table.item(row, found.table.keys.index(markets_view.SELL_ESTIMATE)).key

    assert found._apply_here(here_result(found, here))
    assert shown() == 8100
    key = found._cache_key
    cache.invalidate(42, sections=("markets:here",))
    assert not found._restore_cached(key) and shown() is None
    assert found._apply_here(here_result(found, here)) and shown() == 8100
    monkeypatch.setattr(main, "_request_view", lambda *_: None)
    found.set_market(2, False)
    assert found.excluded == frozenset({2}) and shown() is None
    assert not found._restore_cached(key) and shown() is None
    assert next(line for line in found.lines if line.commodity == "uranium").sell.price == 9000


def test_market_fresh_return_has_no_read_and_keeps_items_selection_and_column(
    panel: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _main, found, _cache, _state, calls = _markets(panel, monkeypatch)
    table = found.table
    row = next(row for row in range(table.rowCount()) if table.row_key(row) == "lithium")
    column = table.keys.index(markets_view.SELL_LOCATION)
    table.setCurrentCell(row, column)
    table.setFocus()
    retained = table.item(row, column)
    found.show_system(42, "Synthetic 42")
    QApplication.processEvents()
    assert calls == []
    assert table.item(row, column) is retained
    assert table.row_key(table.currentRow()) == "lithium" and table.currentColumn() == column


@pytest.mark.parametrize("section", ["markets:here", "markets:around:50"])
def test_market_column_sizing_and_copy_actions_check_cache_state_without_restoring_prices(
    panel: Any, monkeypatch: pytest.MonkeyPatch, section: str
) -> None:
    _main, found, cache, _state, calls = _markets(panel, monkeypatch)
    table = found.table
    row = next(row for row in range(table.rowCount()) if table.row_key(row) == "lithium")
    table.setCurrentCell(row, table.keys.index(markets_view.SELL_LOCATION))
    action = found._resolve_elsewhere(row, "sell")[0]
    restores = []
    get = cache.get

    def observed(key, name, **kwargs):
        restores.append(name)
        return get(key, name, **kwargs)

    monkeypatch.setattr(cache, "get", observed)
    found._measure()
    assert found._commands_current(around=True) and found._valid_elsewhere(action)
    assert calls == [] and restores == []
    cache.invalidate(42, sections=(section,))
    assert not found._commands_current(around=True)
    assert not found._valid_elsewhere(action)
    assert table.row_key(table.currentRow()) == "lithium"


def test_market_aba_restores_reading_and_rejects_previous_offer_menu(
    panel: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _main, found, _cache, state, calls = _markets(panel, monkeypatch)
    table = found.table
    row = next(row for row in range(table.rowCount()) if table.row_key(row) == "lithium")
    table.setCurrentCell(row, table.keys.index(markets_view.SELL_LOCATION))
    old_action = found._resolve_elsewhere(row, "sell")[0]
    state["address"] = 43
    found.show_system(43, "Synthetic 43")
    state["address"] = 42
    calls.clear()
    found.show_system(42, "Synthetic 42")
    QApplication.processEvents()
    assert calls == [("cache", 42, 50)]
    assert found.data["address"] == 42 and table.row_key(table.currentRow()) == "lithium"
    assert table.keys[table.currentColumn()] == markets_view.SELL_LOCATION
    assert not found._valid_elsewhere(old_action)


def test_market_due_and_dirty_return_retains_data_and_deduplicates_native_read(
    panel: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, cache, state, calls = _markets(panel, monkeypatch)
    requests: list[Any] = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    cache.invalidate(42, sections=("markets:here",))
    state["now"] = 161.0
    found.show_system(42, "Synthetic 42")
    found.show_system(42, "Synthetic 42")
    assert len(requests) == 1 and calls == []
    assert found.data["address"] == 42 and found.table.rowCount() > 0
    assert not found._cache_commands_current and found._here_pending
    _, compute, apply = requests[0]
    apply(compute())
    assert found._cache_commands_current and not found._here_pending
    assert calls == [("here", 42), ("cache", 42, 50)]


def test_market_old_profile_result_cannot_enter_after_a_new_captured_context(
    panel: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, cache, state, _calls = _markets(panel, monkeypatch)
    requests: list[Any] = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    cache.invalidate(42)
    found.show_system(42, "Synthetic 42")
    old = requests[0][1]()
    state["generation"] = 1
    found.show_system(42, "Synthetic 42")
    assert len(requests) == 2
    assert not found._apply_here(old)
    assert found._apply_here(requests[1][1]())
    key = ProjectionKey(42, "test", source=(1,))
    assert cache.get(key, "markets:here").value["address"] == 42


def _ground(
    survey: Any, monkeypatch: pytest.MonkeyPatch, *, source_limit: int = 32
) -> tuple[Any, Any, Any, dict[str, int], list[int]]:
    main, found, *_ = survey
    original = main.engine.ground_view
    calls: list[int] = []
    state = {"address": ADDRESS}
    cache = SheetCache(max_source_addresses=source_limit)

    def read(address: int) -> dict[str, Any]:
        calls.append(address)
        return original(address)

    monkeypatch.setattr(main.engine, "ground_view", read)
    found.set_cache(cache, lambda: ProjectionKey(state["address"], "test"))
    found.mark_stale()
    found.show_system(ADDRESS, "Synthetic")
    calls.clear()
    return main, found, cache, state, calls


def test_ground_fresh_return_keeps_items_without_survey_or_rig_reads(
    survey: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, _cache, _state, calls = _ground(survey, monkeypatch)
    retained = found.table.item(0, ground_qt.NUMBER_COLUMN)

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("fresh ground presentation attempted an owner read or route mutation")

    monkeypatch.setattr(main.engine, "rig_range", forbidden)
    monkeypatch.setattr(main.engine, "rigs_recovered", forbidden)
    monkeypatch.setattr(main.engine, "refresh_route_spots", forbidden)
    found.show_system(ADDRESS, "Synthetic")
    assert calls == [] and found.table.item(0, ground_qt.NUMBER_COLUMN) is retained


def test_ground_aba_keeps_body_unfolded_selection_and_the_separate_entry_draft(
    survey: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _main, found, _cache, state, calls = _ground(survey, monkeypatch)
    entry = next(entry for entry in found.rows if entry.get("number") == 17)
    found.toggle(entry["key"])
    found._select_line(entry["key"])
    found.note.setText("Separate draft survives the warm return")
    state["address"] = ADDRESS + 1
    found.show_system(ADDRESS + 1, "Other synthetic system")
    state["address"] = ADDRESS
    calls.clear()
    found.show_system(ADDRESS, "Synthetic")
    QApplication.processEvents()
    assert calls == [] and found.body == BODY and entry["key"] in found.unfolded
    assert found._line(found.table.currentRow())[0]["key"] == entry["key"]
    assert found.note.text() == "Separate draft survives the warm return"


def test_ground_dirty_return_keeps_dated_rows_and_requests_once(survey: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    main, found, cache, _state, calls = _ground(survey, monkeypatch)
    requests: list[Any] = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    cache.invalidate(ADDRESS, sections=("ground:survey",))
    found.show_system(ADDRESS, "Synthetic")
    found.show_system(ADDRESS, "Synthetic")
    assert len(requests) == 1 and calls == []
    assert found.rows and found.read_message.isVisible()
    assert found._read_pending and not found._cache_commands_current
    _, compute, apply = requests[0]
    apply(compute())
    assert calls == [ADDRESS] and found._cache_commands_current and found._read_status == "ready"


def test_ground_error_cannot_be_replaced_by_a_cached_success_or_prove_a_missing_body(
    survey: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, _cache, state, calls = _ground(survey, monkeypatch)
    original = main.engine.ground_view

    def failing(address: int) -> dict[str, Any]:
        if address == ADDRESS:
            raise RuntimeError("Synthetic local read failure")
        return original(address)

    monkeypatch.setattr(main.engine, "ground_view", failing)
    found.mark_stale()
    found.show_system(ADDRESS, "Synthetic")
    assert found._read_status == "error" and found.data is not None
    state["address"] = ADDRESS + 1
    found.show_system(ADDRESS + 1, "Other synthetic system")
    state["address"] = ADDRESS
    calls.clear()
    found.show_system(ADDRESS, "Synthetic", preferred_body="Missing synthetic body")
    assert calls == [] and found._read_status == "error" and found.data is not None
    assert found._missing_navigation_body is None and not found._cache_commands_current
    assert found.retry_read.isVisible() and found.read_message.isVisible()
    assert not found.edit_button.isEnabled()


@pytest.mark.parametrize("elsewhere", [False, True])
def test_market_source_changed_during_native_read_cannot_restore_freshness_or_acknowledge_selection(
    panel: Any, monkeypatch: pytest.MonkeyPatch, elsewhere: bool
) -> None:
    main, found, cache, state, _calls = _markets(panel, monkeypatch)
    requests: list[Any] = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    if elsewhere:
        found.request_around(force=True)
    else:
        state["now"] = 161.0
        found.show_system(42, "Synthetic 42")
    _, compute, apply = requests[-1]
    result = compute()
    previous_data, previous_around = found.data, found.around
    cache.invalidate(42)
    apply(result)
    key = ProjectionKey(42, "test", source=(0,))
    assert cache.get(key, "markets:here") is None
    assert found.data is previous_data and found.around is previous_around
    assert not found._here_pending and found._around_wanted is None
    assert found._here_error is None and found._around_error is None
    assert not found._cache_commands_current and found._selection_ui.feedback.get(42) is None
    assert markets_qt.tr(markets_view.PREVIOUS_DATA_TIP) in found.status.text()


def test_ground_source_changed_during_native_read_keeps_dated_facts_without_a_new_error(
    survey: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, cache, _state, _calls = _ground(survey, monkeypatch)
    requests: list[Any] = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    found._load_survey(force=True)
    _, compute, apply = requests[-1]
    result = compute()
    previous = found.data
    cache.invalidate(ADDRESS)
    apply(result)
    key = ProjectionKey(ADDRESS, "test")
    assert found.data is previous and found._read_status == "stale" and not found._read_pending
    assert cache.get(key, "ground:survey") is None
    assert cache.get(key, "ground:error", allow_dirty=True).value is False
    assert found.retry_read.isVisible() and not found._cache_commands_current


def _guide_for_menu(main: Any, found: Any, monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    from emerit.app.guide_qt import GuideActions

    monkeypatch.setattr(main, "_ui_state", lambda _key: None, raising=False)
    found.guide = GuideActions(main)
    for name in ("go_to", "add", "copy"):
        monkeypatch.setattr(found.guide, name, lambda _target, name=name: calls.append(name))

    class Menu(ground_qt.QMenu):
        def exec(self, *_args: Any) -> None:
            pytest.fail("cache command test attempted a modal menu")

    monkeypatch.setattr(ground_qt, "QMenu", Menu)


@pytest.mark.parametrize("transition", ["current", "dirty", "aba", "new_read"])
def test_ground_actions_keep_their_capture_until_triggered(
    survey: Any, monkeypatch: pytest.MonkeyPatch, transition: str
) -> None:
    main, found, cache, state, _calls = _ground(survey, monkeypatch)
    actions: list[str] = []
    _guide_for_menu(main, found, monkeypatch, actions)
    for name in ("edit_line", "new_deposit", "delete_spot"):
        monkeypatch.setattr(found, name, lambda *_args, name=name: actions.append(name))
    row = next(row for row, line in enumerate(found.lines) if line[0].get("number") == 17 and line[1] is None)
    menu = found.row_menu(row)
    assert menu is not None
    if transition == "dirty":
        cache.invalidate(ADDRESS)
        found.invalidate_commands()
    elif transition == "aba":
        state["address"] = ADDRESS + 1
        found.show_system(ADDRESS + 1, "Other synthetic system")
        state["address"] = ADDRESS
        found.show_system(ADDRESS, "Synthetic")
    elif transition == "new_read":
        found._load_survey(force=True)
    for action in menu.actions():
        if not action.isSeparator():
            action.trigger()
    if transition == "current":
        assert actions == ["go_to", "add", "copy", "edit_line", "new_deposit", "delete_spot"]
    else:
        assert actions == []
    menu.deleteLater()


def test_ground_confirmation_cannot_use_the_replaced_presentation_after_aba(
    survey: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, _cache, state, _calls = _ground(survey, monkeypatch)
    spot = next(entry["spot"] for entry in found.rows if entry.get("number") == 17)
    writes: list[Any] = []
    monkeypatch.setattr(main.engine, "delete_ground_spot", lambda *args: writes.append(args))

    class MessageBox(ground_qt.QMessageBox):
        @staticmethod
        def question(*_args: Any, **_kwargs: Any) -> Any:
            state["address"] = ADDRESS + 1
            found.show_system(ADDRESS + 1, "Other synthetic system")
            state["address"] = ADDRESS
            found.show_system(ADDRESS, "Synthetic")
            return MessageBox.StandardButton.Yes

    monkeypatch.setattr(ground_qt, "QMessageBox", MessageBox)
    found.delete_spot(spot)
    assert writes == [] and found.address == ADDRESS


def test_ground_invalidated_table_cannot_open_editing_from_click_or_double_click(
    survey: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _main, found, cache, _state, _calls = _ground(survey, monkeypatch)
    row = next(row for row, line in enumerate(found.lines) if line[0].get("number") == 17 and line[1] is None)
    draft = found._draft_signature()
    cache.invalidate(ADDRESS)
    found.invalidate_commands()
    found._cell_clicked(row, ground_qt.NUMBER_COLUMN)
    assert not found._edit_row(row, ground_qt.NUMBER_COLUMN)
    assert found._draft_signature() == draft and not found.edit_button.isEnabled()


def test_market_forgetting_source_scope_keeps_facts_but_rejects_deferred_offer_gestures(
    panel: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, cache, _state, _calls = _markets(panel, monkeypatch, source_limit=2)
    row = next(row for row in range(found.table.rowCount()) if found.table.row_key(row) == "lithium")
    action = found._resolve_elsewhere(row, "sell")[0]
    gestures: list[Any] = []
    monkeypatch.setattr(main, "_copy_name", lambda value: gestures.append(("copy", value)), raising=False)
    monkeypatch.setattr(main, "open_system", lambda *args, **kwargs: gestures.append(("open", args)), raising=False)
    cache.source_revision(1001, "guide")
    cache.source_revision(1002, "guide")
    assert found._cache_commands_current  # No invalidation callback changed this old UI flag.
    found._copy_elsewhere(action)
    found._open_elsewhere(action)
    assert gestures == [] and found.data["address"] == 42 and found.table.rowCount() > 0
    key = ProjectionKey(42, "test", source=(0,))
    assert cache.get(key, "markets:here", allow_dirty=True).dirty


def test_ground_forgetting_source_scope_rejects_a_retained_native_menu_without_losing_the_draft(
    survey: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, cache, _state, _calls = _ground(survey, monkeypatch, source_limit=2)
    gestures: list[str] = []
    _guide_for_menu(main, found, monkeypatch, gestures)
    for name in ("edit_line", "new_deposit", "delete_spot"):
        monkeypatch.setattr(found, name, lambda *_args, name=name: gestures.append(name))
    found.note.setText("Draft retained while source qualification expires")
    draft = found._draft_signature()
    row = next(row for row, line in enumerate(found.lines) if line[0].get("number") == 17 and line[1] is None)
    menu = found.row_menu(row)
    assert menu is not None
    cache.source_revision(1001, "guide")
    cache.source_revision(1002, "guide")
    assert found._cache_commands_current  # Book eviction has no UI callback.
    for action in menu.actions():
        if not action.isSeparator():
            action.trigger()
    assert gestures == [] and found.rows and found._draft_signature() == draft
    assert cache.get(ProjectionKey(ADDRESS, "test"), "ground:survey", allow_dirty=True).dirty
    menu.deleteLater()


def test_scoped_powerplay_change_does_not_discard_a_current_market_read(
    panel: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, cache, state, _calls = _markets(panel, monkeypatch)
    requests: list[Any] = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    state["now"] = 161.0
    found.show_system(42, "Synthetic 42")
    _, compute, apply = requests[-1]
    result = compute()
    cache.invalidate(sections=("powerplay",))
    assert apply(result)
    assert not found._here_pending and found._cache_commands_current
    assert cache.get(ProjectionKey(42, "test", source=(0,)), "markets:here") is not None


def test_scoped_other_system_change_does_not_discard_a_current_ground_read(
    survey: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, found, cache, _state, _calls = _ground(survey, monkeypatch)
    requests: list[Any] = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    found._load_survey(force=True)
    _, compute, apply = requests[-1]
    result = compute()
    cache.invalidate(ADDRESS + 1, sections=("ground:survey",))
    apply(result)
    assert found._read_status == "ready" and not found._read_pending and found._cache_commands_current
    assert cache.get(ProjectionKey(ADDRESS, "test"), "ground:survey") is not None


def test_confirmed_market_choice_read_is_not_invalidated_by_its_own_saved_ui_notification(
    panel: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _main, found, cache, _state, _calls = _markets(panel, monkeypatch)
    found.set_market(1, False)
    feedback = found._selection_ui.feedback[42]
    assert feedback.committed and feedback.phase == "saved" and 1 in found.excluded
    cached = cache.get(ProjectionKey(42, "test", source=(0,)), "markets:here")
    assert cached is not None and 1 in cached.value["market_selection"]["ids"]
    assert found._commands_current()


def test_active_market_commit_reads_here_under_hidden_qt_host_without_replacing_around(
    panel: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use a real Qt host with the fixture's synthetic Engine and committed write handle."""
    main, found, cache, state, calls = _markets(panel, monkeypatch)
    assert isinstance(main, markets_qt.QWidget) and main.isAncestorOf(found)
    key = ProjectionKey(42, "test", source=(0,))
    before_here = cache.get(key, "markets:here")
    before_around = cache.get(key, "markets:around:50")
    assert before_here is not None and before_around is not None
    writes: list[Any] = []
    save = main.engine.set_markets_excluded

    def write(address: int, chosen: frozenset[int]) -> Any:
        writes.append((address, chosen))
        return save(address, chosen)

    monkeypatch.setattr(main.engine, "set_markets_excluded", write)
    main.hide()
    assert not found.isVisible() and not found.isHidden()
    state["now"] = 101.0
    found.set_market(1, False)
    feedback = found._selection_ui.feedback[42]
    admitted = cache.get(key, "markets:here")
    assert feedback.committed and feedback.phase == "saved"
    assert found.excluded == frozenset({1}) and found._commands_current()
    assert admitted is not None and admitted.value["market_selection"] == feedback.facts
    assert admitted.received_at == 101.0 and admitted.admission != before_here.admission
    assert admitted.admission[2] == cache.source_revision(42, "markets:here")
    assert calls == [("here", 42)] and writes == [(42, frozenset({1}))]
    assert cache.get(key, "markets:around:50") == before_around

    state["now"] = 102.0
    found.restore_all()
    found.side_buttons["buy"].click()
    state["now"] = 103.0
    chip = next(widget for widget in found._chips if widget.property("market_id") == 1)
    chip.click()
    admitted = cache.get(key, "markets:here")
    assert found._selection_ui.feedback[42].phase == "saved" and found._commands_current()
    assert found.side == "buy" and found.excluded == frozenset({1})
    assert admitted is not None and admitted.received_at == 103.0
    assert admitted.value["market_selection"]["revision"] == before_here.value["market_selection"]["revision"] + 3
    assert calls == [("here", 42)] * 3
    assert writes == [(42, frozenset({1})), (42, frozenset()), (42, frozenset({1}))]
    assert cache.get(key, "markets:around:50") == before_around


@pytest.mark.parametrize("inactive", ["panel", "parent"])
def test_explicitly_inactive_market_commit_stays_dated_until_regular_open_under_hidden_qt_host(
    panel: Any, monkeypatch: pytest.MonkeyPatch, inactive: str
) -> None:
    """An explicitly hidden Qt panel stays inactive with the fixture's synthetic Engine."""
    main, found, cache, state, calls = _markets(panel, monkeypatch)
    assert isinstance(main, markets_qt.QWidget) and main.isAncestorOf(found)
    key = ProjectionKey(42, "test", source=(0,))
    before_here = cache.get(key, "markets:here")
    before_around = cache.get(key, "markets:around:50")
    assert before_here is not None and before_around is not None
    if inactive == "panel":
        inactive_widget = found
    else:
        from PySide6.QtWidgets import QVBoxLayout, QWidget

        assert main.takeCentralWidget() is found
        inactive_widget = QWidget()
        QVBoxLayout(inactive_widget).addWidget(found)
        main.setCentralWidget(inactive_widget)
        found.show()
    inactive_widget.hide()
    main.hide()
    assert inactive_widget.isHidden() and not found.isVisible()
    assert found.isHidden() == (inactive == "panel")
    state["now"] = 101.0
    found.set_market(1, False)
    feedback = found._selection_ui.feedback[42]
    assert feedback.committed and feedback.phase == "reading" and calls == []
    found.selection_changed(found._selection_ui.confirmed[42])
    dated = cache.get(key, "markets:here", allow_dirty=True)
    assert calls == [] and not found._commands_current()
    assert dated is not None and dated.dirty and dated.value == before_here.value
    assert (dated.admission, dated.received_at) == (before_here.admission, before_here.received_at)
    assert cache.get(key, "markets:around:50") == before_around

    state["now"] = 102.0
    inactive_widget.show()
    found.show()
    assert not found.isVisible() and not found.isHidden()
    found.show_system(42, "Synthetic 42")
    current = cache.get(key, "markets:here")
    assert current is not None and current.received_at == 102.0
    assert current.value["market_selection"]["ids"] == [1]
    assert feedback.phase == "saved" and found._commands_current()
    assert calls == [("here", 42), ("cache", 42, 50)]


@pytest.mark.parametrize("transition", ["source", "provider_key"])
def test_hidden_host_market_commit_rejects_obsolete_held_read_without_promoting_old_cache(
    panel: Any, monkeypatch: pytest.MonkeyPatch, transition: str
) -> None:
    """Hold a real panel read; synthetic Engine/handle facts cannot bypass the cache guards."""
    main, found, cache, state, calls = _markets(panel, monkeypatch)
    assert isinstance(main, markets_qt.QWidget) and main.isAncestorOf(found)
    key = ProjectionKey(42, "test", source=(0,))
    before_here = cache.get(key, "markets:here")
    before_around = cache.get(key, "markets:around:50")
    assert before_here is not None and before_around is not None
    writes: list[Any] = []
    save = main.engine.set_markets_excluded

    def write(address: int, chosen: frozenset[int]) -> Any:
        writes.append((address, chosen))
        return save(address, chosen)

    requests: list[Any] = []
    monkeypatch.setattr(main.engine, "set_markets_excluded", write)
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    main.hide()
    assert not found.isVisible() and not found.isHidden()
    state["now"] = 101.0
    found.set_market(1, False)
    feedback = found._selection_ui.feedback[42]
    assert feedback.committed and feedback.phase == "reading"
    assert len(requests) == 1 and requests[0][0] == "markets_selection"
    assert calls == [] and not found._commands_current()
    _, compute, apply = requests[0]
    result = compute()
    assert calls == [("here", 42)]
    if transition == "source":
        cache.invalidate(42, sections=("markets:here",))
    else:
        state["generation"] = 1
    state["now"] = 102.0
    apply(result)
    dated = cache.get(key, "markets:here", allow_dirty=True)
    assert feedback.phase == "read_failed" and feedback.committed
    assert not found._cache_commands_current and not found._commands_current()
    assert dated is not None and dated.dirty and dated.value == before_here.value
    assert (dated.admission, dated.received_at) == (before_here.admission, before_here.received_at)
    assert cache.get(key, "markets:around:50") == before_around
    assert writes == [(42, frozenset({1}))] and calls == [("here", 42)] and len(requests) == 1
