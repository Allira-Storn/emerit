# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Delayed local market computations retain their original owner and safe visible states."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import pytest
from PySide6.QtCore import Qt

from emerit import i18n, sheet
from emerit.app import destinations_view, markets_qt, markets_view, present
from emerit.candidates import Candidate
from emerit.i18n import tr
from emerit.rules import load_rules
from tests.test_markets_location import NOW, around
from tests.test_markets_location import panel as panel  # noqa: F401


@dataclass
class Delayed:
    main: Any
    panel: markets_qt.MarketsPanel
    state: dict[str, Any]
    requests: list[tuple[str, Callable[[], Any], Callable[[Any], Any]]]
    calls: list[tuple[str, int, Any]]

    def here(self, address: int = 42) -> markets_qt._HereResult:
        self.panel.show_system(address, "Synthetic " + str(address))
        return self.requests[-1][1]()

    def elsewhere(self) -> markets_qt._AroundResult:
        self.panel.request_around(force=True)
        return self.requests[-1][1]()


@pytest.fixture
def delayed(panel: Any, monkeypatch: pytest.MonkeyPatch) -> Delayed:
    main, found, _language, _mode = panel
    monkeypatch.setattr(found, "_now", lambda: NOW)
    requests: list[tuple[str, Callable[[], Any], Callable[[Any], Any]]] = []
    calls: list[tuple[str, int, Any]] = []
    original = copy.deepcopy(found.data)
    state: dict[str, Any] = {"cached": True}

    def here(address: int, _name: str | None) -> dict[str, Any]:
        calls.append(("here", address, None))
        if state.get("here_error") is not None:
            raise state["here_error"]
        result = copy.deepcopy(original)
        result["address"] = address
        result["market_selection"]["system_address"] = address
        if state.get("no_position"):
            result["position"] = None
        if state.get("empty"):
            result["markets"], result["listings"] = [], []
        return result

    def elsewhere(
        address: int,
        radius: int,
        *,
        cached: bool = False,
        force: bool = False,
        required_pad_override: str | None = None,
    ) -> Any:
        calls.append(("cache" if cached else "around", address, radius))
        error = state.get("cache_error" if cached else "around_error")
        if error is not None:
            raise error
        if cached and not state["cached"]:
            return None
        return replace(around(), address=address, radius=radius, required_pad=required_pad_override)

    monkeypatch.setattr(main.engine, "markets_here", here)
    monkeypatch.setattr(main.engine, "markets_around", elsewhere, raising=False)
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    monkeypatch.setattr(main, "_hurry_view", lambda _name: None, raising=False)
    return Delayed(main, found, state, requests, calls)


def cells(found: markets_qt.MarketsPanel) -> dict[str, tuple[Any, ...]]:
    return {
        found.table.row_key(row): tuple(
            (found.table.item(row, column).text(), found.table.item(row, column).key)
            for column in range(found.table.columnCount())
        )
        for row in range(found.table.rowCount())
    }


@pytest.mark.parametrize("message", ["", "<b>Synthetic & failure</b>", "SQL synthetic/path " * 120])
def test_exceptions_are_safe_states_and_one_technical_traceback(delayed: Delayed, caplog: Any, message: str) -> None:
    found, state = delayed.panel, delayed.state
    before = cells(found)
    state["here_error"] = RuntimeError(message)
    result = delayed.here()
    assert not found._apply_here(result)
    assert tr(markets_view.HERE_FAILED) in found.status.text()
    assert tr(markets_view.PREVIOUS_DATA_TIP) in found.status.toolTip()
    assert cells(found) == before and found.data is not None
    exposed = found.status.text() + found.status.toolTip() + found.status.accessibleDescription()
    if message:
        assert message not in exposed
    assert found.status.textFormat() == Qt.TextFormat.PlainText
    records = [record for record in caplog.records if record.name == "emerit.app.markets_qt"]
    assert len(records) == 1 and records[0].exc_info is not None
    assert "markets" in records[0].getMessage()
    found._show_status()
    found._render()
    assert len([record for record in caplog.records if record.name == "emerit.app.markets_qt"]) == 1


def test_read_and_calculation_failures_resolve_only_their_own_operation(delayed: Delayed) -> None:
    found, state = delayed.panel, delayed.state
    state["around_error"] = RuntimeError("Synthetic elsewhere")
    found._apply_around(delayed.elsewhere())
    state["here_error"] = RuntimeError("Synthetic read")
    found._apply_here(delayed.here())
    assert all(tr(word) in found.status.text() for word in (markets_view.HERE_FAILED, markets_view.AROUND_FAILED))
    state.pop("around_error")
    found._apply_around(delayed.elsewhere())
    assert tr(markets_view.HERE_FAILED) in found.status.text()
    assert tr(markets_view.AROUND_FAILED) not in found.status.text()
    state["around_error"] = RuntimeError("Synthetic elsewhere again")
    found._apply_around(delayed.elsewhere())
    state.pop("here_error")
    result = delayed.here()
    assert tr(markets_view.HERE_WAIT) in found.status.text()
    assert tr(markets_view.AROUND_FAILED) in found.status.text()
    assert found._apply_here(result)
    assert tr(markets_view.HERE_FAILED) not in found.status.text()
    assert tr(markets_view.AROUND_FAILED) in found.status.text()


def test_cache_failure_keeps_here_and_displayed_offers_without_an_automatic_retry(delayed: Delayed) -> None:
    found = delayed.panel
    previous = replace(found.around, radius=25, at="2026-10-07T10:00:00Z")
    found.around = previous
    delayed.state["cache_error"] = RuntimeError("Synthetic cache unavailable")
    result = delayed.here()
    assert found._apply_here(result)
    assert found.data["address"] == 42 and found.around is previous
    assert len(delayed.requests) == 1 and delayed.calls == [("here", 42, None), ("cache", 42, 50)]
    assert tr(markets_view.AROUND_FAILED) in found.status.text()
    assert tr(markets_view.AROUND_FAILED_TIP).format(tr(markets_view.LY_WORDS).format(50)) in found.status.toolTip()
    assert (
        tr(markets_view.AROUND_DISPLAYED_TIP).format(
            tr(markets_view.LY_WORDS).format(25), markets_view.calculation_age(previous, NOW)
        )
        in found.status.toolTip()
    )
    row = next(row for row in range(found.table.rowCount()) if found.table.row_key(row) == "uranium")
    assert found._resolve_elsewhere(row, "sell")[0].around is previous
    delayed.state.pop("cache_error")
    found.recompute.click()
    assert len(delayed.requests) == 2 and delayed.requests[-1][0] == "markets_around"
    found._apply_around(delayed.requests[-1][1]())
    assert tr(markets_view.AROUND_FAILED) not in found.status.text() and found.around.radius == 50


def test_normal_missing_cache_preserves_the_historical_calculation_request(delayed: Delayed) -> None:
    found = delayed.panel
    delayed.state["cached"] = False
    result = delayed.here(43)
    assert found._apply_here(result)
    assert found.data["address"] == 43 and found.around is None
    assert len(delayed.requests) == 2 and delayed.requests[-1][0] == "markets_around"
    assert found._around_error is None and found._around_wanted == (43, 50)
    found._apply_around(delayed.requests[-1][1]())
    assert found.around.address == 43 and found._around_wanted is None


@pytest.mark.parametrize("addresses", [(42,), (43,), (43, 42)])
def test_old_here_success_and_failure_cannot_reenter_the_current_applier(
    delayed: Delayed, addresses: tuple[int, ...]
) -> None:
    found = delayed.panel
    delayed.state["here_error"] = RuntimeError("Synthetic old read")
    old_failure = delayed.here()
    delayed.state.pop("here_error")
    old_success = delayed.here()
    for address in addresses:
        current = delayed.here(address)
    assert found._apply_here(current)
    before = (found.data, found.around, cells(found), found.status.text(), found.status.toolTip())
    assert not found._apply_here(old_failure)
    assert not found._apply_here(old_success)
    assert (found.data, found.around, cells(found), found.status.text(), found.status.toolTip()) == before


@pytest.mark.parametrize("radii", [(50, 50), (25, 50)])
def test_same_radius_and_radius_aba_keep_the_latest_calculation_intention(
    delayed: Delayed, radii: tuple[int, ...]
) -> None:
    found = delayed.panel
    old_success = delayed.elsewhere()
    delayed.state["around_error"] = RuntimeError("Synthetic old calculation")
    old_failure = delayed.elsewhere()
    delayed.state.pop("around_error")
    for radius in radii:
        found.radius_box.setCurrentIndex(found.radius_box.findData(radius))
        found.request_around(force=True)
    current = delayed.requests[-1][1]()
    found._apply_around(old_failure)
    found._apply_around(old_success)
    assert found._around_wanted == (42, 50) and found._around_error is None
    found._apply_around(current)
    before = (found.around, found.status.text(), cells(found))
    found._apply_around(old_failure)
    found._apply_around(old_success)
    assert (found.around, found.status.text(), cells(found)) == before


def test_delayed_cache_cannot_cancel_a_new_pending_or_failed_calculation(delayed: Delayed) -> None:
    found = delayed.panel
    cached = delayed.here()
    newer = delayed.elsewhere()
    assert found._apply_here(cached)
    assert found._around_wanted == (42, 50)
    found._apply_around(newer)
    cached = delayed.here()
    delayed.state["around_error"] = RuntimeError("Synthetic current failure")
    found._apply_around(delayed.elsewhere())
    assert found._apply_here(cached)
    assert tr(markets_view.AROUND_FAILED) in found.status.text()


def test_read_started_during_calculation_keeps_its_result_and_new_cache_supersedes_old_receipts(
    delayed: Delayed,
) -> None:
    found = delayed.panel
    in_flight = delayed.elsewhere()
    cache = delayed.here()
    assert found._apply_here(cache)
    assert found._around_wanted == (42, 50)
    found._apply_around(in_flight)
    displayed = found.around
    assert found._apply_here(cache)
    assert found.around is displayed and found._around_wanted is None
    fresh_cache = delayed.here()
    assert found._apply_here(fresh_cache)
    displayed = found.around
    assert displayed is fresh_cache.around
    found._apply_around(in_flight)
    assert found.around is displayed and found._around_wanted is None


def test_direct_address_change_removes_old_data_but_keeps_preadmitted_stations(delayed: Delayed) -> None:
    found = delayed.panel
    details = present.StationDetails("absent", sheet.NO_STATION)
    assert found.receive_stations(43, "Synthetic B", 1, details)
    receipt = found._station_context
    result = delayed.here(43)
    assert found.address == 43 and found.data is None and found.around is None and not found.lines
    assert found.table.rowCount() == 0 and not found._chips
    assert found._station_context is receipt
    assert tr(markets_view.HERE_WAIT) == found.status.text() and not found.recompute.isEnabled()
    assert found._apply_here(result)
    assert found.data["address"] == 43 and found._station_context is receipt
    assert found._stations_summary is not None
    delayed.state["here_error"] = RuntimeError("Synthetic same context")
    before = cells(found)
    failed = delayed.here(43)
    assert cells(found) == before and found.data["address"] == 43
    found._apply_here(failed)
    assert cells(found) == before and found._station_context is receipt


def test_successful_selection_read_blocks_an_older_ordinary_failure_without_touching_elsewhere(
    delayed: Delayed,
) -> None:
    found = delayed.panel
    delayed.state["here_error"] = RuntimeError("Synthetic older ordinary read")
    failure = delayed.here()
    delayed.state.pop("here_error")
    previous = found.around
    found._request_selection_read()
    name, compute, apply = delayed.requests[-1]
    assert name == "markets_selection"
    apply(compute())
    assert found.around is previous and found._around_wanted is None
    assert not found._apply_here(failure)
    assert tr(markets_view.HERE_FAILED) not in found.status.text()
    assert not found._selection_ui.pending and not found._selection_ui.calculation_errors
    assert [name for name, _address, _radius in delayed.calls] == ["here", "here"]


def test_passive_changes_preserve_errors_and_unknown_position_is_an_independent_fact(delayed: Delayed) -> None:
    found = delayed.panel
    delayed.state["here_error"] = RuntimeError("Synthetic current read")
    found._apply_here(delayed.here())
    delayed.state["around_error"] = RuntimeError("Synthetic current calculation")
    found._apply_around(delayed.elsewhere())
    count = len(delayed.requests)
    before = cells(found)
    found.tools.filter_edit.setText("uranium")
    found.set_side("all")
    found.set_side("sell")
    found.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
    found._show_status()
    assert len(delayed.requests) == count and cells(found) == before
    assert all(tr(word) in found.status.text() for word in (markets_view.HERE_FAILED, markets_view.AROUND_FAILED))
    delayed.state.pop("here_error")
    delayed.state["no_position"] = True
    found._apply_here(delayed.here())
    assert not found.recompute.isEnabled() and tr(markets_view.AROUND_FAILED) in found.status.text()
    delayed.state["here_error"] = RuntimeError("Synthetic positionless read")
    found._apply_here(delayed.here())
    assert tr(markets_view.HERE_FAILED) in found.status.text() and not found.recompute.isEnabled()
    found.show_waiting("General sheet")
    assert found.status.text() == tr("calcul…")
    assert found.data is None and found._here_error is None and found._around_error is None


@pytest.mark.parametrize("language,compact", [("fr", "PV forteresse"), ("en", "SH Carrier")])
def test_compact_carrier_title_keeps_full_detail_values_keys_and_saved_sort(language: str, compact: str) -> None:
    i18n.install(language)
    try:
        index = present.COLUMN_INDEX["carrier"]
        assert index == 27 and len(present.COLUMN_KEYS) == len(set(present.COLUMN_KEYS)) == 31
        spec = present.parse_sort("carrier:desc,rank:asc")
        assert present.encode_sort(spec) == "carrier:desc,rank:asc"
        assert destinations_view.column_label("carrier") == compact
        assert present.header_labels(spec)[index] == compact + " ▼¹"
        assert present.sort_label(spec).startswith(compact + " ▼")
        saved = destinations_view.write_columns({"system", "carrier", "rank"})
        assert destinations_view.read_columns(saved) == {"system", "carrier", "rank"}
        rows = [
            Candidate(system_address=n + 1, system_name=str(n), carrier_status=status).as_row()
            for n, status in enumerate(("absent", "sans objet", "inconnu", "présent"))
        ]
        assert [row["carrier_status"] for row in present.sort_rows(rows, (("carrier", False),))] == [
            "absent",
            "sans objet",
            "inconnu",
            "présent",
        ]
        assert [row["carrier_status"] for row in present.sort_rows(rows, (("carrier", True),))] == [
            "présent",
            "inconnu",
            "sans objet",
            "absent",
        ]
        for row in rows:
            values = present.candidate_row(row, NOW)
            assert len(values) == len(present.COLUMN_KEYS) and values[index]
            assert "Stronghold Carrier" in present.candidate_column_help(load_rules())[index]
            detail = destinations_view.candidate_detail(row, load_rules(), NOW)
            line = next(line for group in detail.groups for line in group.lines if line.label == "Stronghold Carrier")
            assert line.value == values[index]
    finally:
        i18n.install("fr")


def test_new_market_prices_replace_displayed_offers_at_the_same_radius(delayed: Delayed) -> None:
    found = delayed.panel
    previous = found.around
    delayed.state["cached"] = False
    assert found._apply_here(delayed.here())
    assert found.around is previous and found._around_wanted == (42, 50)
    assert (
        tr(markets_view.AROUND_DISPLAYED_TIP).format(
            tr(markets_view.LY_WORDS).format(50), markets_view.calculation_age(previous, NOW)
        )
        in found.status.toolTip()
    )
    found._apply_around(delayed.requests[-1][1]())
    assert found.around is not previous and found._around_wanted is None


def test_return_to_a_retained_board_checks_prices_once_per_visit(delayed: Delayed, monkeypatch) -> None:
    from types import SimpleNamespace

    from emerit.app.sheet_cache import ProjectionKey, SheetCache

    found = delayed.panel
    cache = SheetCache()
    key = ProjectionKey(42, "synthetic")
    found.set_cache(cache, lambda: key)
    found._cache_key = key
    found._here_source_revision = cache.source_revision(42, "markets:here")
    found._around_source_revision = cache.source_revision(42, found._around_section(50))
    found._retain_here()
    found._retain_around()
    prior_cells = cells(found)
    for number in (11, 12):
        monkeypatch.setattr(delayed.main, "_navigation_visit", SimpleNamespace(number=number), raising=False)
        found.show_system(42, "Synthetic")
        assert cells(found) == prior_cells and found._around_wanted == (42, 50)
        assert tr(markets_view.AROUND_WAIT).format(50) not in found.status.text()
        request = delayed.requests[-1]
        found.show_system(42, "Synthetic")
        assert delayed.requests[-1] is request
        found._apply_around(request[1]())
        found.show_system(42, "Synthetic")
        assert delayed.requests[-1] is request and found._around_wanted is None
    assert delayed.calls == [("cache", 42, 50)] * 2
    delayed.state["cached"] = False
    monkeypatch.setattr(delayed.main, "_navigation_visit", SimpleNamespace(number=13), raising=False)
    found.show_system(42, "Synthetic")
    found._apply_around(delayed.requests[-1][1]())
    assert tr(markets_view.AROUND_WAIT).format(50) in found.status.text() and cells(found) == prior_cells
    found._apply_around(delayed.requests[-1][1]())
    assert delayed.calls[-2:] == [("cache", 42, 50), ("around", 42, 50)]
    found.request_around(force=True)
    pending = delayed.requests[-1][1]()
    dated = replace(pending.around, prices_changed=True, at="2026-10-06T19:40:00Z")
    found._apply_around(replace(pending, around=dated))
    found.show_system(42, "Synthetic")
    assert found.around == dated and tr(markets_view.AROUND_CHANGED) in found.status.text()
    assert found._around_wanted is None
