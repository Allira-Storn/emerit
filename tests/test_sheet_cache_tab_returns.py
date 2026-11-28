# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise real tab paths with fixed synthetic sources and withheld workers."""

from __future__ import annotations

from collections import Counter
from time import monotonic
from typing import Any

import pytest
from PySide6.QtTest import QTest

from emerit.journal.events import JournalContext
from emerit.storage import repo
from emerit.storage.writer import Writer
from tests.test_observed_activity import rows
from tests.test_observed_activity_qt import STAMP, _feed
from tests.test_observed_activity_qt import native as native  # noqa: F401


def _ready(app: Any, main: Any) -> Any:
    main.tabs.setCurrentWidget(main.here)
    main.here.show_facet("todo")
    main.here.refresh_guide()
    app.processEvents()
    main.coalesce.stop()
    main.pending.clear()
    key = main.here._cache_active_key
    assert key is not None
    received = main.sheet_cache.get(key, "guide", allow_dirty=True)
    assert received is not None and not received.dirty
    return main.here


def _withhold(main: Any, monkeypatch: Any) -> tuple[list[Any], Counter[str]]:
    waiting: list[Any] = []
    names: Counter[str] = Counter()

    def request(name: str, compute: Any, apply: Any) -> None:
        names[name] += 1
        waiting.append((name, compute, apply))

    monkeypatch.setattr(main, "_request_view", request)
    return waiting, names


def _verify_retained_board(facet, panel, waiting, read_prefix, monkeypatch):
    requests = [(name, compute, apply) for name, compute, apply in waiting if name.startswith(read_prefix)]
    if facet == "markets":
        from emerit import markets

        assert [name for name, _, _ in requests] == ["markets_around"]
        assert panel.around is not None
        with monkeypatch.context() as guard:

            def no_scan(*args, **kwargs):
                pytest.fail("Reopening an unchanged board scanned nearby markets")

            guard.setattr(markets, "around", no_scan)
            _, compute, apply = requests[0]
            apply(compute())
        assert panel._around_wanted is None
    else:
        assert not requests


def _feed_scan(app: Any, engine: Any, main: Any) -> None:
    before = engine.live.events_seen
    _feed(engine, "ShipTargeted", 0, TargetLocked=True, ScanStage=3, Ship="sidewinder", PilotRank="Harmless")
    assert engine.live.events_seen == before + 1
    assert engine.flush_writes(10)
    app.processEvents()
    main.coalesce.stop()
    main.pending.clear()


def test_actual_top_tab_return_uses_fresh_values_even_when_owner_was_marked_stale(native, monkeypatch):
    app, _engine, main = native
    here = _ready(app, main)
    address = here._cache_active_key.address
    deadline = monotonic() + 5
    while monotonic() < deadline:
        app.processEvents()
        received = main.sheet_cache.get(here._cache_active_key, "powerplay", allow_dirty=True)
        if (
            here._powerplay_preload_attempted is not None
            and here._powerplay_preload_attempted[0] == here._visible_data_admission()
            and here._powerplay_preload_attempted[-1] == address
            and here._powerplay_pending is None
            and address in here._powerplay_details
            and address not in here._powerplay_errors
            and received is not None
            and not received.dirty
        ):
            break
        QTest.qWait(10)
    else:
        pytest.fail("Opening preload did not paint and receive a clean public detail")
    original = main.sheet_cache.get(here._cache_active_key, "guide")
    text = here.facet_texts["todo"].toPlainText()
    main.tabs.setCurrentWidget(main.candidates_page)
    here._guide_stale = True
    waiting, names = _withhold(main, monkeypatch)
    main.tabs.setCurrentWidget(here)
    app.processEvents()
    assert names["guide"] == 0 and not waiting
    assert here.facet_texts["todo"].toPlainText() == text
    assert here._visible_data_admission() == original.admission
    assert not here._guide_stale and here._loading is None


@pytest.mark.parametrize("obsolete", [False, True])
def test_fast_tab_return_admits_only_current_opening_preload(native, monkeypatch, obsolete):
    app, _engine, main = native
    here = main.here
    callbacks = []
    original_callback = here._preload_powerplay_after_paint

    def hold_callback(capture, surface):
        callbacks.append((capture, surface))

    monkeypatch.setattr(here, "_preload_powerplay_after_paint", hold_callback)
    here = _ready(app, main)
    deadline = monotonic() + 5
    while not callbacks and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(10)
    assert len(callbacks) == 1
    capture, surface = callbacks.pop()
    assert capture == here._powerplay_preload_attempted
    assert capture[0] == here._visible_data_admission()
    main.tabs.setCurrentWidget(main.candidates_page)
    here._guide_stale = True
    waiting, names = _withhold(main, monkeypatch)
    main.tabs.setCurrentWidget(here)
    if obsolete:
        here._cache_context_generation += 1
    original_callback(capture, surface)
    app.processEvents()
    assert names["guide"] == 0
    assert names["here_powerplay"] == (0 if obsolete else 1)
    assert len(waiting) == (0 if obsolete else 1)
    assert not callbacks


@pytest.mark.parametrize(
    "facet,section,read_prefix", [("markets", "markets:here", "markets"), ("ground", "ground:survey", "ground:read:")]
)
def test_real_scan_keeps_unchanged_market_and_ground_facets_readable_without_owner_reads(
    native, monkeypatch, facet, section, read_prefix
):
    app, engine, main = native
    here = _ready(app, main)
    here.show_facet(facet)
    app.processEvents()
    panel = here.markets_panel if facet == "markets" else here.ground_panel
    key = panel._cache_key
    before = main.sheet_cache.get(key, section)
    assert before is not None
    here.show_facet("todo")
    waiting, _names = _withhold(main, monkeypatch)
    _feed_scan(app, engine, main)
    assert here._panel_cache_projection_key() == key
    after = main.sheet_cache.get(key, section)
    assert after is not None and after.received_at == before.received_at and not after.dirty
    here.show_facet(facet)
    app.processEvents()
    _verify_retained_board(facet, panel, waiting, read_prefix, monkeypatch)
    assert panel.data is not None and panel._cache_commands_current


def test_merits_invalidate_guide_but_keep_old_facts_instantly_visible_before_the_withheld_worker(native, monkeypatch):
    app, engine, main = native
    here = _ready(app, main)
    key = here._cache_active_key
    original = main.sheet_cache.get(key, "guide")
    text = here.facet_texts["todo"].toPlainText()
    view = here.facet_texts["todo"]
    cursor = view.textCursor()
    cursor.setPosition(5)
    cursor.setPosition(25, cursor.MoveMode.KeepAnchor)
    view.setTextCursor(cursor)
    selected = cursor.selectedText()
    main.tabs.setCurrentWidget(main.candidates_page)
    waiting, names = _withhold(main, monkeypatch)
    _feed(engine, "PowerplayMerits", 0, Merits=100)
    assert engine.flush_writes(10)
    app.processEvents()
    main.coalesce.stop()
    main.flush_pending()
    main.tabs.setCurrentWidget(here)
    app.processEvents()
    assert names["guide"] == 1 and any(name == "guide" for name, _compute, _apply in waiting)
    assert text == view.toPlainText() and view.textCursor().selectedText() == selected
    assert here._loading is None and "Données conservées" in here.here_line.text()
    assert not here.acquisition_advice_copy.isEnabled()
    retained = main.sheet_cache.get(key, "guide", allow_dirty=True)
    assert retained.admission == original.admission and retained.received_at == original.received_at


@pytest.mark.parametrize("hint", [None, [(True, ("guide",))], [(42, ("unrecognised",))]])
def test_missing_or_invalid_source_hint_cannot_make_old_commands_current(native, monkeypatch, hint):
    app, _engine, main = native
    here = _ready(app, main)
    here.show_facet("markets")
    app.processEvents()
    _waiting, _names = _withhold(main, monkeypatch)
    main.on_engine_event("journal", {"rows": 1, "cache_changes": hint})
    assert main.sheet_cache.get(here._cache_active_key, "guide", allow_dirty=True).dirty
    assert not here.acquisition_advice_copy.isEnabled() and not here.markets_panel._cache_commands_current


def test_journal_hint_contains_only_source_domains_and_system_identities(native, monkeypatch):
    _app, engine, _main = native
    notifications = []
    real = engine._emit

    def emit(kind, value):
        if kind == "journal":
            notifications.append(value)
        real(kind, value)

    monkeypatch.setattr(engine, "_emit", emit)
    _feed(engine, "Market", 0, MarketID=987654, Secret="synthetic sensitive sentinel")
    assert notifications
    hint = notifications[-1]["cache_changes"]
    assert all(address is None or type(address) is int for address, _sections in hint)
    assert all(type(section) is str for _address, sections in hint for section in sections)
    assert "synthetic sensitive sentinel" not in repr(notifications[-1]) and "987654" not in repr(hint)
    assert any("markets:here" in sections for _address, sections in hint)


def _commit(engine: Any, address: int, name: str, *, notify: bool = True) -> None:
    """Use a real receipt and after-COMMIT callback, not a successful queue barrier."""
    packet = rows(
        [{"timestamp": STAMP, "event": name, "ScanStage": 3, "TargetLocked": True, "Type": "iridium"}],
        context=JournalContext(address, "Synthetic cache source"),
    )
    assert len(packet) == 1
    writer = Writer(engine.settings.db_path, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10)
    try:
        ticket = writer.submit_receipt(
            repo.ingest_journal_batch,
            f"Journal.cache-{name}.synthetic.log",
            packet,
            512,
            512,
            1,
            on_committed=(lambda: engine._on_fleet_committed(packet)) if notify else None,
        )
        assert ticket.accepted and ticket.wait(10)
        assert writer.barrier(10)
    finally:
        writer.stop()


@pytest.mark.parametrize(
    "facet,section,read_prefix", [("markets", "markets:here", "markets"), ("ground", "ground:survey", "ground:read:")]
)
def test_committed_scan_and_actual_derivation_then_candidates_keep_unaffected_facets(
    native, monkeypatch, facet, section, read_prefix
):
    app, engine, main = native
    here = _ready(app, main)
    here.show_facet(facet)
    app.processEvents()
    panel = here.markets_panel if facet == "markets" else here.ground_panel
    key = panel._cache_key
    original = main.sheet_cache.get(key, section)
    assert original is not None
    here.show_facet("todo")
    waiting, _names = _withhold(main, monkeypatch)
    _commit(engine, here.guide_address, "ShipTargeted")
    engine._job_derive()
    app.processEvents()
    main.on_engine_event("candidates", {"run_id": 777, "generated_at": STAMP})
    main.on_engine_event("job", {"name": "candidates", "running": False, "status": "ok"})
    main.coalesce.stop()
    main.pending.clear()
    retained = main.sheet_cache.get(key, section)
    assert retained is not None and retained.admission == original.admission
    here.show_facet(facet)
    app.processEvents()
    _verify_retained_board(facet, panel, waiting, read_prefix, monkeypatch)
    assert panel.data is not None and panel._cache_commands_current


def test_committed_ground_event_invalidates_survey_after_actual_derived_tables(native, monkeypatch):
    app, engine, main = native
    here = _ready(app, main)
    here.show_facet("ground")
    app.processEvents()
    key = here.ground_panel._cache_key
    assert main.sheet_cache.get(key, "ground:survey") is not None
    here.show_facet("todo")
    _waiting, names = _withhold(main, monkeypatch)
    _commit(engine, here.guide_address, "MiningRefined")
    engine._job_derive()
    app.processEvents()
    main.coalesce.stop()
    main.pending.clear()
    assert main.sheet_cache.get(key, "ground:survey", allow_dirty=True).dirty
    here.show_facet("ground")
    app.processEvents()
    assert sum(count for name, count in names.items() if name.startswith("ground:read:")) == 1
    assert here.ground_panel.data is not None and not here.ground_panel._cache_commands_current


def test_failed_derivation_restores_committed_sources_without_success_notification(native, monkeypatch):
    _app, engine, main = native
    _commit(engine, main.here._guide_target()[0], "MiningRefined")
    original = engine._ensure_derived
    emitted = []
    monkeypatch.setattr(engine, "_emit", lambda kind, data: emitted.append((kind, data)))

    def fail(_conn):
        raise RuntimeError("Synthetic derivation failure")

    monkeypatch.setattr(engine, "_ensure_derived", fail)
    with pytest.raises(RuntimeError, match="Synthetic"):
        engine._job_derive()
    assert not any(kind == "derived" for kind, _data in emitted)
    monkeypatch.setattr(engine, "_ensure_derived", original)
    engine._job_derive()
    hint = next(data["cache_changes"] for kind, data in emitted if kind == "derived")
    assert any("ground:survey" in sections for _address, sections in hint)


def test_advice_choice_preserves_panel_key_but_physical_cargo_change_refuses_old_market_command(native, monkeypatch):
    app, engine, main = native
    here = _ready(app, main)
    here.show_facet("markets")
    app.processEvents()
    key = here.markets_panel._cache_key
    _waiting, names = _withhold(main, monkeypatch)
    engine.select_estimate_ship(("synthetic-dataset", "synthetic-scope", 900, "first-acquisition"))
    app.processEvents()
    assert here._panel_cache_projection_key() == key
    assert main.sheet_cache.get(key, "markets:here") is not None
    here.show_facet("todo")
    here.show_facet("markets")
    assert names["markets"] == 0
    old_context = here.markets_panel._market_context()
    _feed(engine, "Cargo", 0, Vessel="Ship", Count=2, Inventory=[{"Name": "iridium", "Count": 2}])
    app.processEvents()
    assert here._panel_cache_projection_key() != key
    assert not here.markets_panel._current_market_context(old_context)
    assert not here.markets_panel._cache_commands_current


def test_committed_unreported_input_and_queue_barrier_cannot_certify_precise_source_scope(native, monkeypatch):
    app, engine, main = native
    here = _ready(app, main)
    here.show_facet("markets")
    app.processEvents()
    key = here.markets_panel._cache_key
    assert main.sheet_cache.get(key, "markets:here") is not None
    _withhold(main, monkeypatch)
    _commit(engine, here.guide_address, "MiningRefined", notify=False)
    engine._job_derive()
    app.processEvents()
    assert main.sheet_cache.get(key, "markets:here", allow_dirty=True).dirty
    assert here.markets_panel.data is not None and not here.markets_panel._cache_commands_current
