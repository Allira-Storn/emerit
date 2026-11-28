# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native warm returns preserve reading and original admission without owner reads."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from typing import Any

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present
from emerit.rules import MINING_ACTIVITY
from tests import test_observed_activity_qt as observed_cases
from tests.test_mining_loops import SUPPORT, TARGET
from tests.test_observed_activity_qt import Held, _feed

source_native = observed_cases.native


@pytest.fixture
def native(source_native: Any) -> Any:
    app, engine, main = source_native
    current = main.consulted
    key = current._cache_projection_key()
    assert key is not None and key == current._cache_active_key
    received = main.sheet_cache.get(key, "guide")
    assert received is not None and not received.dirty
    assert received.admission == current._visible_data_admission()
    yield app, engine, main


def retained(main: Any) -> Any:
    current = main.consulted
    key = current._cache_active_key
    assert key is not None and key.address == current.guide_address
    received = main.sheet_cache.get(key, "guide", allow_dirty=True)
    assert received is not None, "The real admitted guide must be retainable, not a mock cache value"
    return received


def readers(engine: Any, patch: pytest.MonkeyPatch) -> Counter[str]:
    counts: Counter[str] = Counter()
    for name in (
        "guide",
        "markets_here",
        "markets_around",
        "ground_view",
        "combat",
        "strategy_detail",
        "bgs_goal_context",
        "activity_here",
        "here_gauge",
        "focus_days",
    ):
        real = getattr(engine, name)

        def read(*args: Any, _name: str = name, _real: Any = real, **kwargs: Any) -> Any:
            counts[_name] += 1
            return _real(*args, **kwargs)

        patch.setattr(engine, name, read)
    return counts


def test_warm_aba_keeps_original_data_admission_and_avoids_owner_reads(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, main = native
    panel = main.consulted
    original = retained(main).admission
    old_href, old_rule = next(iter(panel._activity_rule_links.actions.items()))
    counts = readers(engine, monkeypatch)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    app.processEvents()
    latest = (panel._guide_admitted_key, panel._guide_admitted_seq)
    before = counts.copy()
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    app.processEvents()
    assert counts == before
    assert panel.guide_address == TARGET and panel.here_name.text() == "Cible"
    assert panel._visible_data_admission() == original
    assert (panel._guide_admitted_key, panel._guide_admitted_seq) == latest
    assert original != latest
    assert panel._loading is None and not panel._guide_stale
    assert panel._observed_admission[:2] == original
    assert panel._observed_admission[2] == panel._document_navigation
    fresh = panel._activity_rule_links
    assert old_href not in fresh.actions and not panel.activity_rule_current(old_rule)
    assert any(rule == old_rule and panel.activity_rule_current(rule) for rule in fresh.actions.values())


def test_return_while_roles_are_pending_keeps_the_received_sheet_as_dated(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_sheet_loading import Held as Deferred

    app, engine, main = native
    panel = main.consulted
    original = retained(main)
    original_text = panel.facet_text("mining")
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    app.processEvents()
    engine._role_inputs_changed("synthetic role change")
    assert engine.role_snapshot() is None
    held = Deferred(main, lambda name: name in {"consulted:guide", "consulted:guide_origin"})
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="mining", allow_enrichment=False)
    app.processEvents()
    assert panel._history_facet_views["mining"].toPlainText() == original_text
    panel.show_facet("rules")
    historical = panel._history_activity_selector
    assert historical.pages == original.value["activity_readings"]
    historical.choose(MINING_ACTIVITY)
    assert i18n.tr("Ce qui annule une tonne") in panel._history_facet_views["rules"].toPlainText()
    other = next(key for key in historical.pages if key != historical.box.currentData())
    historical.box.setCurrentIndex(historical.box.findData(other))
    assert historical.box.currentData() == other
    assert "emerit-target-rule:" not in panel._history_facet_views["rules"].toHtml()
    assert panel._history_facet_views["rules"].toPlainText()
    assert panel._history_guide_preview.admission == original.admission
    assert panel._visible_data_admission() == (None, None)
    assert "actualité inconnue" in panel.here_line.text()
    assert not panel._cache_commands_current and not panel.acquisition_advice_copy.isEnabled()
    assert not panel.here_share.isEnabled()
    assert engine.role_snapshot() is None


@pytest.mark.parametrize("facet", ("todo", "rules"))
def test_dated_partial_guide_keeps_priority_until_the_player_leaves(
    native: Any, monkeypatch: pytest.MonkeyPatch, facet
):
    from tests.test_sheet_loading import Held as Deferred

    app, engine, main = native
    main.open_system(SUPPORT, "Appui", facet="mining", allow_enrichment=False)
    assert retained(main).value["activity_history_deferred"]
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    engine._role_inputs_changed("synthetic role change")
    held = Deferred(main, lambda name: name in {"consulted:guide", "consulted:guide_origin"})
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(SUPPORT, "Appui", facet=facet, allow_enrichment=False)
    app.processEvents()
    visit = main._navigation_visit
    assert visit.available[0] == "previous" and visit.waiting_for_content
    assert "todo_verdict" not in visit.surfaces
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    assert not visit.waiting_for_content


def test_dated_guide_survives_role_retry_and_keeps_powerplay_independent(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import Qt

    from emerit.app.jobs import RoleRetryPending
    from tests.test_sheet_loading import Held as Deferred

    app, engine, main = native
    panel = main.consulted
    original = retained(main)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    engine._role_inputs_changed("synthetic role change")
    held = Deferred(main, lambda name: name in {"consulted:guide", "consulted:guide_origin"})
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    assert panel._history_guide_preview.admission == original.admission
    assert panel._history_facet_stacks["todo"].currentIndex() == 1
    assert not panel._history_facet_views["todo"].textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByMouse
    assert 'href="' not in panel._history_facet_views["todo"].toHtml()
    writes = []
    monkeypatch.setattr(engine, "target_system", lambda *_a, **_k: writes.append("target"))
    monkeypatch.setattr(engine, "set_system_penalties", lambda *_a, **_k: writes.append("penalty"))
    monkeypatch.setattr(engine, "set_res_note", lambda *_a, **_k: writes.append("res"))
    monkeypatch.setattr(engine, "set_system_focus", lambda *_a, **_k: writes.append("focus"))
    panel.res_ring_box.addItem("Synthetic ring", "synthetic-ring")
    panel.res_ring_box.setCurrentIndex(panel.res_ring_box.count() - 1)
    panel.res_level_box.setCurrentIndex(1)
    panel.target_here("personal")
    panel.save_penalties()
    panel.save_res_note()
    assert not panel.decide_here_focus(object())
    assert not writes
    with monkeypatch.context() as pending:
        pending.setattr(engine, "_roles_for_worker", lambda: (_ for _ in ()).throw(RoleRetryPending("roles_pending")))
        held.run("consulted:guide")
    assert panel._history_facet_stacks["todo"].currentIndex() == 1
    assert "actualité inconnue" in panel._history_facet_notices["todo"].text()
    assert not panel._cache_commands_current and panel._visible_data_admission() == (None, None)
    recap_addresses = []
    real_recap = engine.activity_here

    def recap(period, address):
        recap_addresses.append(address)
        return real_recap(period, address)

    monkeypatch.setattr(engine, "activity_here", recap)
    panel.refresh_here(force=True, recap_only=True)
    assert recap_addresses == [TARGET] and panel._here_key[0] == TARGET
    panel.show_facet("mining")
    assert panel._history_facet_stacks["mining"].currentIndex() == 1
    panel.show_facet("todo")
    assert panel._history_facet_stacks["todo"].currentIndex() == 1
    panel.show_facet("powerplay")
    assert panel._physical_target()[0] == TARGET and panel._loading is None
    assert panel._powerplay_shown == TARGET or panel._powerplay_pending == TARGET
    assert panel._history_guide_preview is None and panel._physical_guide_failed
    engine._job_role_context()
    panel.refresh_guide()
    position = [index for index, item in enumerate(held.waiting) if item[0] == "consulted:guide"][-1]
    _name, compute, apply = held.waiting.pop(position)
    reply = compute()
    assert not reply.get("error")
    apply(reply)
    assert panel._history_guide_preview is None and panel.guide_address == TARGET
    assert panel._guide_admitted_seq == reply["seq"] and panel._documents and not panel._physical_guide_failed


def test_invalidating_the_source_retires_the_dated_guide(native: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_sheet_loading import Held as Deferred

    _app, engine, main = native
    panel = main.consulted
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    engine._role_inputs_changed("synthetic role change")
    held = Deferred(main, lambda name: name in {"consulted:guide", "consulted:guide_origin"})
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="mining", allow_enrichment=False)
    assert panel._history_guide_preview is not None
    main.sheet_cache.invalidate(TARGET, sections=("guide",))
    panel.refresh_guide()
    assert panel._history_guide_preview is None
    assert panel._history_facet_stacks["mining"].currentIndex() == 0
    assert not panel.here_share.isEnabled()


def test_a_late_other_system_reply_cannot_replace_the_dated_guide(native: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_sheet_loading import Held as Deferred

    _app, engine, main = native
    panel = main.consulted
    original = retained(main)
    held = Deferred(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    _name, compute, apply = held.waiting.pop(0)
    old_reply = compute()
    engine._role_inputs_changed("synthetic role change")
    main.open_system(TARGET, "Cible", facet="mining", allow_enrichment=False)
    assert panel._history_guide_preview.admission == original.admission
    text = panel._history_facet_views["mining"].toPlainText()
    apply(old_reply)
    assert panel._physical_target()[0] == TARGET
    assert panel._history_facet_stacks["mining"].currentIndex() == 1
    assert panel._history_facet_views["mining"].toPlainText() == text
    assert not panel.here_share.isEnabled() and panel._visible_data_admission() == (None, None)


def test_a_durable_error_replaces_the_dated_guide_with_the_actual_error(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_sheet_loading import Held as Deferred

    _app, engine, main = native
    panel = main.consulted
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    engine._role_inputs_changed("synthetic role change")
    held = Deferred(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="mining", allow_enrichment=False)
    assert panel._history_guide_preview is not None
    assert not panel.evaluation_age.isHidden() and panel.evaluation_age.text()
    monkeypatch.setattr(engine, "guide", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("synthetic failure")))
    held.run("consulted:guide")  # receive the changed fleet before calculating this guide
    assert not panel.here_share.isEnabled()
    held.run("consulted:guide", index=-1)  # the recaptured request reaches the failing reader
    assert panel._history_guide_preview is None
    assert all(stack.currentIndex() == 0 for stack in panel._history_facet_stacks.values())
    assert panel.evaluation_age.isHidden()
    assert "synthetic failure" in panel.facet_text("todo")
    assert "synthetic failure" in panel.facet_text("mining")


def test_a_changed_bgs_context_retires_the_dated_guide(native: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_sheet_loading import Held as Deferred

    _app, engine, main = native
    panel = main.consulted
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    engine._role_inputs_changed("synthetic role change")
    held = Deferred(main, lambda name: name in {"consulted:guide", "consulted:guide_origin"})
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="mining", allow_enrichment=False)
    assert panel._history_guide_preview is not None
    controller = main.bgs_goal_ui
    original = controller.generation_for
    monkeypatch.setattr(controller, "generation_for", lambda address: original(address) + 1)
    controller.advice_changed.emit(TARGET)
    assert panel._history_guide_preview is None and panel._history_facet_stacks["mining"].currentIndex() == 0


def test_a_changed_projection_wakes_a_pending_dated_guide(native: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_sheet_loading import Held as Deferred

    _app, engine, main = native
    panel = main.consulted
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    engine._role_inputs_changed("synthetic role change")
    held = Deferred(main, lambda name: name in {"consulted:guide", "consulted:guide_origin"})
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="mining", allow_enrichment=False)
    assert panel._history_guide_preview is not None
    panel._cache_guide_pending = None
    current = panel._cache_projection_key
    monkeypatch.setattr(panel, "_cache_projection_key", lambda: replace(current(), source=("synthetic new source",)))
    before = len(held.waiting)
    panel.projection_context_changed()
    assert panel._history_guide_preview is None and panel._history_facet_stacks["mining"].currentIndex() == 0
    assert len(held.waiting) > before


def test_dated_fallback_requires_a_unique_matching_role_source(native: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, engine, main = native
    panel = main.consulted
    original_key = panel._cache_active_key
    original = retained(main)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    engine._role_inputs_changed("synthetic role change")
    panel.followed = (TARGET, "Cible")
    panel._local_guide_address = TARGET
    assert panel._history_cache_candidate() is not None
    current_stamp = engine.role_context_stamp()
    with monkeypatch.context() as different:
        different.setattr(engine, "role_context_stamp", lambda: ("pending", current_stamp[1] + 1, current_stamp[2]))
        assert panel._history_cache_candidate() is None
    guide, physical = original_key.context
    other_role = (*guide[7][:-1], "different historical receipt")
    other_key = replace(original_key, context=(guide[:7] + (other_role,) + guide[8:], physical))
    assert main.sheet_cache.put(
        other_key, "guide", original.value, admission=original.admission, received_at=original.received_at
    )
    assert panel._history_cache_candidate() is None


def test_warm_return_restores_native_text_selection_scroll_and_fold(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, main = native
    panel = main.consulted
    panel.show_facet("mining")
    app.processEvents()
    retained(main)
    view = panel.facet_texts["mining"]
    assert view.document().characterCount() > 80
    cursor = view.textCursor()
    cursor.setPosition(12)
    cursor.setPosition(55, cursor.MoveMode.KeepAnchor)
    view.setTextCursor(cursor)
    view.setFocus()
    panel.readings_toggle.setChecked(True)
    panel.banner_details_toggle.setChecked(True)
    panel._guide_scroll.verticalScrollBar().setValue(panel._guide_scroll.verticalScrollBar().maximum())
    outer = panel._guide_scroll.verticalScrollBar().value()
    inner = view.verticalScrollBar().value()
    selected = cursor.selectedText()
    counts = readers(engine, monkeypatch)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    app.processEvents()
    before = counts.copy()
    main.open_system(TARGET, "Cible", facet="mining", allow_enrichment=False)
    app.processEvents()
    assert counts == before
    assert view.textCursor().selectedText() == selected
    assert view.verticalScrollBar().value() == inner
    assert panel._guide_scroll.verticalScrollBar().value() == outer
    assert panel.readings_toggle.isChecked() and panel.banner_details_toggle.isChecked()
    assert view.hasFocus()


def test_same_document_does_not_replace_native_text_document(native: Any) -> None:
    _app, _engine, main = native
    panel = main.consulted
    view = panel.facet_texts["todo"]
    changed: list[bool] = []
    view.document().contentsChanged.connect(lambda: changed.append(True))
    panel._show_facet("todo", panel._facet_html["todo"])
    assert changed == []


def test_dirty_return_keeps_dated_facts_and_original_pending_request(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _engine, main = native
    panel = main.consulted
    retained(main)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    main.sheet_cache.invalidate(TARGET)
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    app.processEvents()
    navigation = panel._document_navigation
    pending = panel._cache_guide_pending
    assert len(held.waiting) == 1
    assert panel.guide_address == TARGET and panel._documents
    assert "Données conservées" in panel.here_line.text()
    assert not panel.acquisition_advice_copy.isEnabled()
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    assert len(held.waiting) == 1
    assert panel._document_navigation == navigation and panel._cache_guide_pending == pending
    value, apply = held.take("consulted:guide")
    apply(value)
    assert panel._cache_guide_pending is None
    assert panel.guide_address == TARGET and not panel._guide_stale


def test_a_real_sale_requires_a_new_cargo_admission_but_the_banner_reads_ram(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, main = native
    retained(main)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    waiting: list[Any] = []
    real = main._request_view

    def defer(name: str, compute: Any, apply: Any) -> None:
        if name == "consulted:guide":
            waiting.append((compute, apply))
        else:
            real(name, compute, apply)

    _feed(engine, "MarketSell", 1, Type="platinum", Count=1, TotalSale=57000, MarketID=92022)
    counts = readers(engine, monkeypatch)
    monkeypatch.setattr(main, "_request_view", defer)
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    assert counts == Counter()
    assert len(waiting) == 1 and not main.consulted._acquisition_copy_current()
    compute, apply = waiting.pop()
    apply(compute())
    app.processEvents()
    assert counts["guide"] > 0
    assert engine.live.snapshot(engine.clock())["cargo_count"] == 0
    before = counts.copy()
    main.consulted.refresh_observed_banner()
    assert counts == before
    assert "57" in main.consulted.observed_phrase.text()
    assert main.consulted._observed_banner["word"] == "Vente"


def test_a_current_warm_failure_keeps_the_original_data_receipt_content_and_reading(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, engine, main = native
    panel = main.consulted
    original = retained(main)
    key = panel._cache_active_key
    view = panel.facet_texts["todo"]
    text = view.toPlainText()
    cursor = view.textCursor()
    cursor.setPosition(5)
    cursor.setPosition(30, cursor.MoveMode.KeepAnchor)
    view.setTextCursor(cursor)
    selected = cursor.selectedText()
    scroll = panel._guide_scroll.verticalScrollBar().value()
    advice = panel._acquisition_advice
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    panel.refresh_guide()
    old_success, apply_old = held.take("consulted:guide")

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Synthetic current guide read failure")

    monkeypatch.setattr(engine, "guide", fail)
    panel.refresh_guide()
    error, apply_error = held.take("consulted:guide")
    assert error["error"]
    apply_error(error)
    failure_order = (panel._guide_admitted_key, panel._guide_admitted_seq)
    assert failure_order[1] == error["seq"] and failure_order != original.admission
    assert panel._visible_data_admission() == original.admission
    assert view.toPlainText() == text and view.textCursor().selectedText() == selected
    assert panel._guide_scroll.verticalScrollBar().value() == scroll
    assert panel._acquisition_advice == advice and not panel.acquisition_advice_copy.isEnabled()
    assert "actualisation locale impossible" in panel.here_line.text()
    dated = main.sheet_cache.get(key, "guide", allow_dirty=True)
    assert dated is not None and dated.dirty
    assert dated.admission == original.admission and dated.received_at == original.received_at
    copied: list[str] = []
    monkeypatch.setattr(main, "_copy_name", copied.append)
    panel.copy_acquisition_name()
    apply_old(old_success)
    assert copied == [] and (panel._guide_admitted_key, panel._guide_admitted_seq) == failure_order
    assert panel._guide_stale and panel._visible_data_admission() == original.admission
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    assert panel._visible_data_admission() == (None, None)
    repeated_error, apply_repeated = held.take("consulted:guide", latest=True)
    assert repeated_error["error"] and repeated_error["key"][4][0] == TARGET
    apply_repeated(repeated_error)
    assert panel._guide_admitted_seq == repeated_error["seq"] > failure_order[1]
    assert panel._visible_data_admission() == original.admission
    assert view.toPlainText() == text and not panel.acquisition_advice_copy.isEnabled()
    assert retained(main).received_at == original.received_at
    _feed(engine, "MarketSell", 1, Type="platinum", Count=1, TotalSale=57000, MarketID=92022)
    counts = readers(engine, monkeypatch)
    panel.refresh_observed_banner()
    assert counts == Counter()
    assert panel._observed_banner["word"] == "Vente" and "57" in panel.observed_phrase.text()


def test_original_admission_eviction_never_reactivates_old_copy(native: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, _engine, main = native
    panel = main.consulted
    original = retained(main)
    original_key = panel._cache_active_key
    assert panel.acquisition_advice_copy.isEnabled()
    # The eviction exercises guide admissions and the old copy action, not
    # the unrelated ranking suggestion or the personal recap for every B.
    monkeypatch.setattr(panel, "_top_candidate", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(panel, "refresh_here", lambda: None)
    for index in range(34):
        # Real native navigation produces distinct receipts. Reading A's values
        # keeps its data hot independently of the worker's separate LRU32.
        assert main.sheet_cache.get(original_key, "guide", allow_dirty=True) is not None
        main.open_system(SUPPORT, f"Appui-{index}", facet="todo", allow_enrichment=False)
    assert original.admission[0] not in panel._guide_admissions
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    assert panel.guide_address == TARGET
    assert panel._visible_data_admission() == (None, None)
    assert not panel.acquisition_advice_copy.isEnabled()
    assert len(held.waiting) == 1


def test_new_effective_profile_rejects_an_old_real_worker_reply(native: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, engine, main = native
    panel = main.consulted
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    panel.refresh_guide()
    value, apply = held.take("consulted:guide")
    original = (panel._guide_admitted_key, panel._guide_admitted_seq)
    engine.mining_capacity = 32
    apply(value)
    assert (panel._guide_admitted_key, panel._guide_admitted_seq) == original
    assert panel._guide_stale
    assert not panel._acquisition_copy_current()


@pytest.mark.parametrize("facet", ["todo", "rules", "powerplay"])
def test_changed_bgs_advice_restores_only_the_visible_rule_guide(native, monkeypatch, facet):
    app, _engine, main = native
    panel = main.consulted
    old = next(iter(panel._activity_rule_links.actions.values()))
    assert panel.activity_rule_current(old)
    panel.show_facet(facet)
    app.processEvents()
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    main.bgs_goal_ui.advice_changed.emit(TARGET)
    main.bgs_goal_ui.advice_changed.emit(TARGET)
    assert not panel.activity_rule_current(old)
    app.processEvents()
    if facet == "powerplay":
        assert not held.waiting
        panel.show_facet("todo")
        app.processEvents()
    assert len(held.waiting) == 1
    value, apply = held.take("consulted:guide")
    apply(value)
    assert panel._activity_rules_current() and not panel.activity_rule_current(old)
    assert any(panel.activity_rule_current(rule) for rule in panel._activity_rule_links.actions.values())
    assert not held.waiting


def test_leaving_before_bgs_rule_recheck_keeps_the_request_with_its_system(native, monkeypatch):
    app, _engine, main = native
    panel = main.consulted
    panel.show_facet("todo")
    app.processEvents()
    old = next(iter(panel._activity_rule_links.actions.values()))
    main.bgs_goal_ui.advice_changed.emit(TARGET)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    app.processEvents()
    assert not held.waiting and panel.guide_address == SUPPORT
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    app.processEvents()
    assert len(held.waiting) == 1
    value, apply = held.take("consulted:guide")
    apply(value)
    assert panel._activity_rules_current() and not panel.activity_rule_current(old)


def test_inactive_guide_cache_is_invalidated_by_a_confirmed_goal_change(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, _engine, main = native
    panel = main.consulted
    key = panel._cache_active_key
    retained(main)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    panel._bgs_consignes_changed(TARGET)
    assert main.sheet_cache.get(key, "guide") is None
    assert main.sheet_cache.get(key, "guide", allow_dirty=True).dirty
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    assert len(held.waiting) == 1
    assert not panel.acquisition_advice_copy.isEnabled()


def test_worker_from_before_a_source_job_cannot_clear_cache_invalidation(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, _engine, main = native
    panel = main.consulted
    received = retained(main)
    key = panel._cache_active_key
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    panel.refresh_guide()
    value, apply = held.take("consulted:guide")
    original = (panel._guide_admitted_key, panel._guide_admitted_seq)
    main.on_engine_event("job", {"name": "rings", "running": False, "status": "ok", "summary": ""})
    apply(value)
    assert (panel._guide_admitted_key, panel._guide_admitted_seq) == original
    dated = main.sheet_cache.get(key, "guide", allow_dirty=True)
    assert dated is not None and dated.dirty and dated.admission == received.admission
    assert panel._guide_stale


@pytest.mark.parametrize("scope", ("other_address", "powerplay"))
def test_fresh_guide_reply_survives_an_unrelated_source_change(
    native: Any, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    _app, _engine, main = native
    panel = main.consulted
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    panel.refresh_guide()
    value, apply = held.take("consulted:guide")
    if scope == "other_address":
        main.sheet_cache.invalidate(SUPPORT)
    else:
        panel.powerplay_stale()
    apply(value)
    assert panel._guide_admitted_seq == value["seq"]
    assert panel._cache_guide_pending is None
    assert not panel._guide_stale
    assert panel._acquisition_copy_current()
    assert not retained(main).dirty


def test_forgetting_source_metadata_revokes_the_retained_acquisition_copy(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, _engine, main = native
    panel = main.consulted
    original = retained(main)
    key = panel._cache_active_key
    assert panel._acquisition_copy_current()
    copied: list[str] = []
    monkeypatch.setattr(main, "_copy_name", copied.append)
    for address in range(TARGET + 1000, TARGET + 1040):
        main.sheet_cache.source_revision(address, "guide")
    dated = main.sheet_cache.get(key, "guide", allow_dirty=True)
    assert dated is not None and dated.dirty
    assert dated.admission == original.admission and dated.received_at == original.received_at
    panel.copy_acquisition_name()
    assert copied == []
    assert not panel.acquisition_advice_copy.isEnabled()
    assert panel.acquisition_advice_age.isVisible()


def test_a_warm_guide_is_not_a_market_calculation_success(native: Any) -> None:
    _app, _engine, main = native
    panel = main.consulted
    guide = retained(main)
    stamp = guide.value["market_selection_stamp"]
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    panel.markets_panel.local_calculation_failed(stamp, address=TARGET)
    error = panel.markets_panel._selection_ui.calculation_errors[TARGET]
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    assert panel.markets_panel._selection_ui.calculation_errors[TARGET] == error


def test_combat_read_error_stays_visible_when_returning_to_its_dated_facts(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, main = native
    panel = main.consulted
    panel.show_facet("measures")
    app.processEvents()
    key = panel._cache_active_key
    assert main.sheet_cache.get(key, "combat") is not None

    def fail(_address: int) -> Any:
        raise RuntimeError("Synthetic local combat read failure")

    monkeypatch.setattr(engine, "combat", fail)
    panel.combat_stale()
    panel._show_combat()
    assert panel._combat_error
    before = main.sheet_cache.get(key, "combat", allow_dirty=True)
    assert before is not None and before.dirty and before.value["error"]
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    held = Held(main, lambda name: name == "consulted:combat")
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(TARGET, "Cible", facet="measures", allow_enrichment=False)
    assert panel._combat_error
    assert "Observations de combat non actualisées" in panel.facet_text("measures")
    assert len(held.waiting) == 1


@pytest.mark.parametrize(
    "reader,section", (("activity_here", "recap"), ("here_gauge", "here_gauge"), ("focus_days", "here_focus"))
)
def test_local_read_failure_does_not_return_as_a_cached_success(
    native: Any, monkeypatch: pytest.MonkeyPatch, reader: str, section: str
) -> None:
    _app, engine, main = native
    panel = main.consulted
    key = panel._cache_active_key
    assert main.sheet_cache.get(key, section) is not None

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Synthetic local facts read failure")

    monkeypatch.setattr(engine, reader, fail)
    panel.refresh_here(force=True)
    received = main.sheet_cache.get(key, section, allow_dirty=True)
    assert received is not None and received.dirty
    failed_total = panel.here_total.text()
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    assert panel._here_stale
    if section == "recap":
        assert panel.here_total.text() == failed_total
    elif section == "here_gauge":
        assert panel.here_gauge.isHidden()
    else:
        assert panel._here_focus is None


def local_card(marker: str) -> sheet.Document:
    """Distinctive synthetic prose travels through the native typed-card renderer."""
    return sheet.Document(
        "", "", [], [sheet.Section("Synthetic local guidance", [("p", marker)], key="card:synthetic")], kind="cards"
    )


@pytest.mark.parametrize("order", ("initial_sync", "later_async"))
def test_accepted_local_cards_survive_warm_return_without_redating_or_owner_reads(
    native: Any, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    app, engine, main = native
    panel = main.consulted
    old = "Synthetic older dashboard guidance"
    fresh = "Synthetic accepted dashboard guidance " * 12
    seen: list[tuple[Any, ...]] = []

    def compose(view: Any, _address: int, *_args: Any, **_kwargs: Any) -> sheet.Document:
        if view is not None:
            seen.append((panel._visible_data_admission(), panel._guide_requested_at))
        return local_card(fresh if view is not None else old)

    monkeypatch.setattr(present, "local_consignes_document", compose)
    # The sheet reads the Engine's ranking-independent projection, not the
    # Strategy page's presentation copy. Start without that projection.
    with engine._fresh_lock:
        engine._strategy_view = None
        engine._strategy_at = None
    assert engine.independent_strategy_view(main._market_selection_stamp) is None
    if order == "initial_sync":
        # The real strategy receipt arrives inside render, before the initial put
        # and before the old worker facets are painted. Neither shadow may win.
        panel._dashboard_asked = False
        panel.refresh_guide()
        assert seen
        original = retained(main)
        assert (original.admission, original.received_at) in seen
    else:
        panel._dashboard_asked = True
        panel.refresh_guide()
        original = retained(main)
        assert old in panel.facet_text("todo")
        engine.strategy()
        assert engine.independent_strategy_view(main._market_selection_stamp) is not None
        held = Held(main, lambda name: name == "consulted:bgs_consignes")
        monkeypatch.setattr(main, "_request_view", held)
        panel.dashboard_changed()
        value, apply = held.take("consulted:bgs_consignes")
        assert old in panel.facet_text("todo")
        apply(value)
    updated = retained(main)
    assert updated.admission == original.admission and updated.received_at == original.received_at
    assert updated.value["cache_source_revision"] == original.value["cache_source_revision"]
    assert updated.value["documents"]["cards"] == local_card(fresh)
    assert not updated.value["local_consignes_failed"]
    assert fresh in panel.facet_text("todo") and old not in panel.facet_text("todo")
    assert fresh in updated.value["facets_html"]["todo"]
    assert fresh in updated.value["fallback_facets_html"]["todo"]
    order_before = (panel._guide_admitted_key, panel._guide_admitted_seq)
    commands = panel._cache_commands_current
    panel.show_facet("todo")
    app.processEvents()
    view = panel.facet_texts["todo"]
    cursor = view.textCursor()
    cursor.setPosition(12)
    cursor.setPosition(55, cursor.MoveMode.KeepAnchor)
    view.setTextCursor(cursor)
    view.setFocus()
    panel.readings_toggle.setChecked(True)
    panel._guide_scroll.verticalScrollBar().setValue(panel._guide_scroll.verticalScrollBar().maximum())
    position = panel._guide_scroll.verticalScrollBar().value()
    selected, inner = cursor.selectedText(), view.verticalScrollBar().value()
    counts = readers(engine, monkeypatch)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    app.processEvents()
    latest_order = (panel._guide_admitted_key, panel._guide_admitted_seq)
    before = counts.copy()
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    app.processEvents()
    returned = retained(main)
    assert counts == before
    assert fresh in view.toPlainText() and old not in view.toPlainText()
    assert returned.admission == updated.admission and returned.received_at == updated.received_at
    assert returned.value["cache_source_revision"] == updated.value["cache_source_revision"]
    assert returned.value["documents"]["cards"] == local_card(fresh)
    assert panel._visible_data_admission() == original.admission
    assert (panel._guide_admitted_key, panel._guide_admitted_seq) == latest_order != order_before
    assert panel._cache_commands_current == commands
    assert view.textCursor().selectedText() == selected and view.verticalScrollBar().value() == inner
    assert panel._guide_scroll.verticalScrollBar().value() == position
    assert panel.readings_toggle.isChecked() and view.hasFocus()


@pytest.mark.parametrize(
    "change", ("dirty", "absent", "new_guide", "new_guide_error", "navigation", "language", "terms", "facts", "profile")
)
def test_local_reply_cannot_repair_an_incompatible_or_missing_guide_slot(
    native: Any, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    _app, engine, main = native
    panel = main.consulted
    original = retained(main)
    key = panel._cache_active_key
    original_languages = i18n.current(), terms.current()

    pending = []
    with monkeypatch.context() as local:
        local.setattr(main, "_request_view", lambda _name, compute, apply: pending.append((compute, apply)))
        panel.dashboard_changed()
    assert len(pending) == 1
    compute, apply = pending[0]
    values = []
    for outcome in ("success", "error"):

        def compose(*_args: Any, _outcome: str = outcome, **_kwargs: Any) -> sheet.Document:
            if _outcome == "error":
                raise RuntimeError("Synthetic local guidance failure")
            return local_card("Synthetic late guidance")

        with monkeypatch.context() as local:
            local.setattr(present, "local_consignes_document", compose)
            values.append(compute())
    try:
        if change == "dirty":
            panel.invalidate_cache(TARGET)
        elif change == "absent":
            main.sheet_cache.discard(key)
        elif change == "new_guide":
            panel.refresh_guide()
        elif change == "new_guide_error":

            def fail(*_args: Any, **_kwargs: Any) -> Any:
                raise RuntimeError("Synthetic newer guide failure")

            with monkeypatch.context() as failed:
                failed.setattr(engine, "guide", fail)
                panel.refresh_guide()
        elif change == "navigation":
            main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
        elif change == "language":
            i18n.install("en")
        elif change == "terms":
            terms.install("en")
        elif change == "profile":
            engine.mining_capacity = 32
        else:
            main.bgs_goal_ui.invalidate(TARGET)
        visible = panel.facet_text("todo")
        cards = panel._documents["cards"]
        commands = panel._cache_commands_current
        order = (panel._guide_admitted_key, panel._guide_admitted_seq)
        before = main.sheet_cache.get(key, "guide", allow_dirty=True)
        for value in values:
            apply(value)
            after = main.sheet_cache.get(key, "guide", allow_dirty=True)
            assert (panel._guide_admitted_key, panel._guide_admitted_seq) == order
            assert panel._cache_commands_current == commands
            if before is None:
                assert after is None, "A local reply cannot recreate a discarded guide"
            else:
                assert after is not None
                assert after.admission == before.admission and after.received_at == before.received_at
                assert after.dirty == before.dirty and after.value == before.value
            if change != "absent":
                assert panel.facet_text("todo") == visible
                assert panel._documents["cards"] == cards
            if change == "dirty":
                assert after.dirty and not panel.acquisition_advice_copy.isEnabled()
                assert after.admission == original.admission and after.received_at == original.received_at
    finally:
        i18n.install(original_languages[0])
        terms.install(original_languages[1])


def test_a_current_local_error_stays_qualified_on_warm_return(native: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, engine, main = native
    panel = main.consulted
    original = retained(main)

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Synthetic local guidance failure")

    with monkeypatch.context() as local:
        local.setattr(present, "local_consignes_document", fail)
        panel.dashboard_changed()
    failure = retained(main)
    failed_text = panel.facet_text("todo")
    assert "Les conseils BGS n’ont pas pu être recalculés." in panel.facet_text("todo")
    assert failure.value["local_consignes_failed"]
    assert failure.value["documents"]["cards"] == original.value["documents"]["cards"]
    assert failure.admission == original.admission and failure.received_at == original.received_at
    assert failure.value["cache_source_revision"] == original.value["cache_source_revision"]
    counts = readers(engine, monkeypatch)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    before = counts.copy()
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    returned = retained(main)
    assert counts == before and panel.facet_text("todo") == failed_text
    assert returned.value["facets_html"]["todo"] == failure.value["facets_html"]["todo"]
    assert returned.value["local_consignes_failed"]
    assert returned.admission == original.admission and returned.received_at == original.received_at


def test_local_dashboard_paint_keeps_an_open_bgs_draft_and_native_focus(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, _engine, main = native
    panel = main.consulted
    panel.show_facet("powerplay")
    app.processEvents()
    editor = panel.powerplay_panel.bgs_goal_panel
    assert editor is not None
    editor.edit_button.setFocus()
    QTest.keyClick(editor.edit_button, Qt.Key.Key_Space)
    app.processEvents()
    assert editor.editor.isVisible()
    editor.mode.setCurrentIndex(editor.mode.findData("maintain_influence"))
    editor.lower.setFocus()
    editor.lower.selectAll()
    QTest.keyClicks(editor.lower, "11")
    scroll = editor.editor_scroll.verticalScrollBar()
    scroll.setValue(scroll.maximum())
    focus, position = app.focusWidget(), scroll.value()
    draft = {pair: replace(value) for pair, value in editor._drafts.items()}
    original = retained(main)
    monkeypatch.setattr(present, "local_consignes_document", lambda *_args, **_kwargs: local_card("Fresh local draft"))
    panel.dashboard_changed()
    app.processEvents()
    updated = retained(main)
    assert panel._documents["cards"] == local_card("Fresh local draft")
    assert updated.admission == original.admission and updated.received_at == original.received_at
    assert updated.dirty == original.dirty
    if original.dirty:
        assert updated.value == original.value
    else:
        assert updated.value["documents"]["cards"] == local_card("Fresh local draft")
    assert editor.editor.isVisible() and editor.lower.text() == "11"
    assert editor._drafts == draft and app.focusWidget() is focus and scroll.value() == position
