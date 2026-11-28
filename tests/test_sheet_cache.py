# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic value-cache checks, without a window, engine or configuration load."""

from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType

import pytest

from emerit import markets, sheet
from emerit.app.sheet_cache import CacheBudget, ProjectionKey, ReadingState, SheetCache, register_types


def key(address=1, *, owner="consulted", context=(), source=(1,), language="fr"):
    return ProjectionKey(address, owner, context, source, language, "fr", "received-v1")


def test_documents_and_block_annotations_are_defensive_owner_copies():
    annotation = sheet.Gap("a missing observation", "missing")
    text = sheet.BlockText("\x0ecommodity\x1firidium\x1ffr\x1eIridium\x0f", "ore", (annotation,))
    table = sheet.Table(("Mineral",), [[text]], numeric=frozenset({0}), key="minerals", annotations=(annotation,))
    table.section_links[0, 0] = "rules-minerals"
    section = sheet.Section("Received", [("table", table), ("checks", [annotation])], "observations")
    doc = sheet.Document("A", "observed", [sheet.Fact("ore", "Ore", text)], [section], "sheet")
    cache = SheetCache()
    assert cache.put(key(), "guide", doc, admission=(("guide-A", 7), 29), received_at=40.0)
    table.rows[0][0] = "changed by the sender"
    table.section_links.clear()
    annotation.key = "changed-by-sender"
    doc.sections.clear()
    first = cache.get(key(), "guide")
    assert first.admission == (("guide-A", 7), 29)
    assert first.received_at == 40.0
    owned = first.value
    cell = owned.sections[0].blocks[0][1].rows[0][0]
    assert owned.sections[0].blocks[0][1].section_links == {(0, 0): "rules-minerals"}
    assert type(cell) is sheet.BlockText
    assert cell.key == "ore" and type(cell.annotations[0]) is sheet.Gap
    assert cell.annotations[0].key == "missing"
    assert cell == text and owned.facts[0].value == text
    assert owned.sections[0].blocks[0][1].annotations[0].key == "missing"
    owned.sections[0].blocks[0][1].rows[0][0] = "changed by the reader"
    cell.annotations[0].key = "changed-by-reader"
    second = cache.get(key(), "guide").value
    assert second.sections[0].blocks[0][1].rows[0][0].key == "ore"
    assert second.sections[0].blocks[0][1].rows[0][0].annotations[0].key == "missing"
    assert cache.get(key(), "guide").revision == first.revision


def test_market_records_mapping_and_zero_unknown_remain_distinct():
    market = markets.Market(12, "Port", body="A 1", dist_ls=0.0)
    offer = markets.Offer("iridium", 57_000, 0, market, 2, "B", 17.0, "2026-10-01T00:00:00Z")
    around = markets.Around(
        1, 30, "L", 24.0, "2026-10-01T00:00:00Z", 0.0, 1, 1, 1, MappingProxyType({"iridium": (offer,)}), {}
    )
    data = {"markets": [market], "listings": [markets.Listing(12, "iridium", supply=None)], "hold": 0, "unknown": None}
    cache = SheetCache()
    assert cache.put(key(), "markets-here", data)
    assert cache.put(key(), "markets-around:30", around)
    got = cache.get(key(), "markets-around:30").value
    assert type(got) is markets.Around and type(got.sells["iridium"][0]) is markets.Offer
    assert got.sells["iridium"][0].volume == 0 and got.sells["iridium"][0].market.body == "A 1"
    data["markets"].clear()
    here = cache.get(key(), "markets-here").value
    assert here["markets"] == [market] and here["hold"] == 0 and here["unknown"] is None


def test_invalidations_keep_original_dates_and_admission_without_promoting_stale_values():
    cache = SheetCache()
    a, b = key(), key(2)
    assert cache.put(a, "guide", {"observed_at": "original"}, admission=(7,), received_at=10.0)
    assert cache.put(a, "ground", {"body": "A 1"}, received_at=11.0)
    assert cache.put(b, "guide", "B")
    state = ReadingState(outer_scroll=127, focus_role="ground.table", body="A 1")
    assert cache.set_reading(a, "consulted", "ground", state, "A 1")
    before = cache.budget
    cache.invalidate(1, sections=("guide",))
    assert cache.get(a, "guide") is None
    old = cache.get(a, "guide", allow_dirty=True)
    assert old.dirty and old.admission == (7,) and old.received_at == 10.0
    assert old.value["observed_at"] == "original"
    assert cache.get(a, "ground") is not None and cache.get(b, "guide") is not None
    assert cache.get_reading(a, "consulted", "ground", "A 1") == state
    cache.invalidate()
    assert cache.get(a, "ground") is None and cache.get(b, "guide") is None
    assert cache.budget == before
    assert cache.put(a, "guide", {"observed_at": "original"}, admission=(8,), received_at=20.0)
    assert not cache.get(a, "guide").dirty and cache.get(a, "guide").admission == (8,)


def test_history_survives_an_oversized_mining_refresh_and_follows_its_own_system_out_of_cache():
    cache = SheetCache(max_entries=1, max_chars=512)
    system = key()
    full = {"activity_history_deferred": False, "history": ["old activities"]}
    mining = {"activity_history_deferred": True, "rate": 42}
    assert cache.put_guide(system, full, admission=(1,), received_at=10)
    assert cache.put_guide(system, mining, admission=(2,), received_at=20)
    assert cache.get(system, cache.latest_guide_section(system)).value == mining
    assert not cache.put_guide(system, {**mining, "extra": "x" * 513}, admission=(3,), received_at=30)
    retained = cache.get(system, cache.latest_guide_section(system))
    assert retained.value == full and retained.admission == (1,) and retained.received_at == 10
    assert retained.superseded_by_mining
    assert cache.put_guide(key(2), mining, admission=(4,), received_at=40)
    assert not cache.has_complete_guide(system) and not cache.has_complete_guide(key(2))


def test_lru_evicts_an_entire_ensemble_and_readings_without_touching_native_admission():
    cache = SheetCache()
    for address in range(1, 13):
        assert cache.put(key(address), "guide", str(address), admission=(address + 100,))
        assert cache.put(key(address), "ground", {"address": address})
        assert cache.set_reading(key(address), "consulted", "ground", ReadingState(outer_scroll=address))
    assert len(cache) == 12
    assert cache.get(key(1), "guide").admission == (101,)
    assert cache.put(key(13), "guide", "13", admission=(113,))
    assert len(cache) == 12 and cache.addresses() == frozenset({1, *range(3, 14)})
    assert cache.get(key(2), "ground") is None
    assert cache.get_reading(key(2), "consulted", "ground") is None
    assert cache.get(key(1), "guide").admission == (101,)


def test_global_budgets_evict_other_ensembles_and_count_reading_state():
    sample = SheetCache()
    assert sample.put(key(1), "guide", "a" * 35)
    one = sample.budget
    cache = SheetCache(max_nodes=one.nodes * 2, max_chars=one.chars * 2)
    assert cache.put(key(1), "guide", "a" * 35)
    assert cache.put(key(2), "guide", "b" * 35)
    assert cache.budget == CacheBudget(one.nodes * 2, one.chars * 2)
    assert cache.put(key(3), "guide", "c" * 35)
    assert len(cache) == 2 and cache.get(key(1), "guide") is None
    reading_cache = SheetCache()
    assert reading_cache.put(key(), "guide", "received")
    before = reading_cache.budget
    assert reading_cache.set_reading(key(), "consulted", "todo", ReadingState(extra=(("splitter", b"123"),)))
    assert reading_cache.budget.nodes > before.nodes and reading_cache.budget.chars > before.chars


def test_exact_logical_bounds_accept_and_one_less_refuses_without_evicting_other_data():
    sample = SheetCache()
    assert sample.put(key(), "guide", ["abc", 0, None])
    budget = sample.budget
    exact = SheetCache(max_nodes=budget.nodes, max_chars=budget.chars)
    assert exact.put(key(), "guide", ["abc", 0, None]) and exact.budget == budget
    assert not SheetCache(max_nodes=budget.nodes - 1, max_chars=budget.chars).put(key(), "guide", ["abc", 0, None])
    assert not SheetCache(max_nodes=budget.nodes, max_chars=budget.chars - 1).put(key(), "guide", ["abc", 0, None])
    old = exact.get(key(), "guide")
    assert not exact.put(key(2), "guide", "x" * (budget.chars + 1))
    assert exact.get(key(), "guide").revision == old.revision and exact.budget == budget


def test_oversized_or_unknown_new_value_removes_previous_section_but_keeps_other_sections():
    cache = SheetCache(max_chars=100)
    assert cache.put(key(), "guide", "old")
    assert cache.put(key(), "ground", "received")
    assert not cache.put(key(), "guide", "x" * 101)
    assert cache.get(key(), "guide", allow_dirty=True) is None
    assert cache.get(key(), "ground").value == "received"
    assert not cache.put(key(), "ground", object())
    assert len(cache) == 0 and cache.budget == CacheBudget()


@pytest.mark.parametrize("unsupported", [lambda: None, object(), float("nan"), float("inf")])
def test_unsupported_children_are_non_retained_without_running_them(unsupported):
    cache = SheetCache()
    assert not cache.put(key(), "guide", {"unsafe": unsupported})
    assert len(cache) == 0


def test_arbitrary_records_and_worker_contexts_are_never_admitted():
    @dataclass(frozen=True)
    class Unknown:
        text: str

    from emerit.bgs_goals import RequestContext

    with pytest.raises(TypeError):
        register_types(Unknown)
    with pytest.raises(TypeError):
        register_types(RequestContext)
    cache = SheetCache()
    assert not cache.put(key(), "guide", Unknown("arbitrary"))
    assert not cache.put(key(), "guide", RequestContext(1, "Faction"))


def test_native_registration_is_exact_and_nested_mutables_are_copied():
    from emerit.app.present import CandidateFilter
    from emerit.ground import Spot

    register_types(CandidateFilter, Spot)
    wanted = key(context=(CandidateFilter(commodity="iridium"),))
    spot = Spot(7, "A 1", 17, note="received")
    cache = SheetCache()
    assert cache.put(wanted, "ground", [spot])
    spot.note = "changed"
    assert cache.get(wanted, "ground").value[0].note == "received"
    assert cache.get(key(context=(CandidateFilter(commodity="lithium"),)), "ground") is None
    with pytest.raises(TypeError):
        key(context=(spot,))


def test_native_non_constructor_constants_are_preserved_without_mutable_assignment():
    from emerit.acquisition_advice import AcquisitionMiningAdvice

    register_types(AcquisitionMiningAdvice)
    advice = AcquisitionMiningAdvice(1, "A", 2, "B", 17.0, "exploited", "received")
    cache = SheetCache()
    assert cache.put(key(), "advice", advice)
    got = cache.get(key(), "advice").value
    assert got == advice and got.role == "advice" and got.distance_origin == "consulted_target"
    assert got.copy_name == "B"
    object.__setattr__(advice, "distance_origin", "wrong-origin")
    assert not cache.put(key(), "advice", advice)
    assert cache.get(key(), "advice", allow_dirty=True) is None


def test_scope_profile_source_and_language_keys_cannot_share_values():
    cache = SheetCache()
    original = key(context=("ship-id:4", "loadout:1", None))
    assert cache.put(original, "guide", "A", admission=(17,))
    for other in (
        key(owner="here", context=original.context),
        key(context=("ship-id:4", "loadout:2", None)),
        key(context=("ship-id:4", "loadout:1", 0)),
        key(context=original.context, source=(2,)),
        key(context=original.context, language="en"),
    ):
        assert cache.get(other, "guide") is None
    second_window = SheetCache()
    assert second_window.get(original, "guide") is None


@pytest.mark.parametrize("address", [None, 0, -1, True, "1"])
def test_unknown_and_invalid_addresses_have_no_shared_key(address):
    with pytest.raises(ValueError):
        key(address)


def test_keys_refuse_arbitrary_hash_callbacks_and_mutable_children():
    class Unsafe:
        def __hash__(self):
            pytest.fail("The cache must not hash an arbitrary object")

    with pytest.raises(TypeError):
        key(context=(Unsafe(),))
    with pytest.raises(TypeError):
        key(source=(["mutable"],))


def test_reading_state_is_owned_per_facet_body_and_budgeted_defensively():
    state = ReadingState(
        outer_scroll=217,
        inner_scroll=(("todo", 91), ("table-horizontal", 3)),
        text_selection=(("todo", 5, 17),),
        row_key=("deposit", 7),
        column_key="commodity",
        collapsed=("facts",),
        focus_role="todo",
        body="A 1",
        extra=(("table-widths", [30, 70]),),
    )
    cache = SheetCache()
    assert cache.set_reading(key(), "consulted", "ground", state, "A 1")
    state.extra[0][1].append(99)
    got = cache.get_reading(key(), "consulted", "ground", "A 1")
    assert got.outer_scroll == 217 and got.text_selection == (("todo", 5, 17),)
    assert got.extra == (("table-widths", [30, 70]),)
    got.extra[0][1].clear()
    assert cache.get_reading(key(), "consulted", "ground", "A 1").extra == (("table-widths", [30, 70]),)
    assert cache.get_reading(key(), "here", "ground", "A 1") is None
    assert cache.get_reading(key(), "consulted", "ground", "A 2") is None
    assert cache.get_reading(key(), "consulted", "todo", "A 1") is None


def test_same_content_has_stable_render_revision_but_a_new_admission_is_not_invented():
    cache = SheetCache()
    assert cache.put(key(), "guide", {"at": "original", "facts": [0, None]}, admission=(27,), received_at=40.0)
    first = cache.get(key(), "guide")
    cache.invalidate()
    assert cache.put(key(), "guide", {"at": "original", "facts": [0, None]}, admission=(29,), received_at=50.0)
    second = cache.get(key(), "guide")
    assert second.revision == first.revision and second.admission == (29,) and second.received_at == 50.0
    assert cache.put(key(), "guide", {"at": "original", "facts": [1, None]}, admission=(31,))
    assert cache.get(key(), "guide").revision > first.revision


def test_cycles_depth_and_large_bytes_are_non_retained_without_recursion_escape():
    cycle = []
    cycle.append(cycle)
    deep = []
    for _ in range(140):
        deep = [deep]
    cache = SheetCache(max_chars=100)
    assert not cache.put(key(), "guide", cycle)
    assert not cache.put(key(), "guide", deep)
    assert not cache.put(key(), "guide", b"x" * 101)
    assert cache.put(key(), "guide", {"at": datetime(2026, 10, 13, tzinfo=UTC)})
    assert cache.get(key(), "guide").value["at"] == datetime(2026, 10, 13, tzinfo=UTC)


def test_clear_and_discard_release_all_accounted_values():
    cache = SheetCache()
    assert cache.put(key(), "guide", "A")
    assert cache.put(key(2), "ground", {"body": "B 1"})
    assert cache.set_reading(key(), "consulted", "todo", ReadingState(outer_scroll=217))
    cache.discard(key())
    assert len(cache) == 1 and cache.sections(key()) == ()
    cache.clear()
    assert cache.keys() == () and cache.budget == CacheBudget()


def test_another_address_or_a_powerplay_repaint_does_not_supersede_a_current_guide_reply():
    cache = SheetCache()
    current_guide, changed = cache.capture_guide_source(2)
    pp_before = cache.source_revision(2, "powerplay")
    cache.invalidate(1)
    assert current_guide == cache.source_revision(2, "guide")
    cache.invalidate(sections=("powerplay",))
    assert current_guide == cache.source_revision(2, "guide")
    assert pp_before != cache.source_revision(2, "powerplay")
    assert cache.capture_guide_source(2) == (current_guide, changed) and not changed.is_set()
    cache.invalidate(2, sections=("guide:mining",))
    new_revision, new_changed = cache.capture_guide_source(2)
    assert new_revision != current_guide and changed.is_set() and not new_changed.is_set()


def test_a_scoped_market_write_closes_only_its_address_and_projection_domain():
    cache = SheetCache()
    a_here = cache.source_revision(1, "markets:here")
    b_here = cache.source_revision(2, "markets:here")
    a_guide = cache.source_revision(1, "guide")
    a_around = cache.source_revision(1, "markets:around:40")
    cache.invalidate(1, sections=("markets:here",))
    assert a_here != cache.source_revision(1, "markets:here")
    assert b_here == cache.source_revision(2, "markets:here")
    assert a_guide == cache.source_revision(1, "guide")
    assert a_around == cache.source_revision(1, "markets:around:40")
    cache.invalidate(1)
    assert a_guide != cache.source_revision(1, "guide")
    assert a_around != cache.source_revision(1, "markets:around:40")
    assert b_here == cache.source_revision(2, "markets:here")


def test_a_real_global_source_change_closes_all_pending_projection_domains():
    cache = SheetCache()
    domains = (
        "guide",
        "powerplay",
        "combat",
        "recap",
        "here_gauge",
        "here_focus",
        "markets:here",
        "markets:around:30",
        "ground:survey",
    )
    captured = {
        (address, section): cache.source_revision(address, section) for address in (1, 2) for section in domains
    }
    assert cache.put(key(), "guide", {"at": "original"}, admission=(47,), received_at=17.0)
    cache.invalidate()
    assert all(before != cache.source_revision(*scope) for scope, before in captured.items())
    assert cache.get(key(), "guide") is None
    old = cache.get(key(), "guide", allow_dirty=True)
    assert old.value == {"at": "original"} and old.admission == (47,) and old.received_at == 17.0


def test_forgetting_a_bounded_source_scope_keeps_dated_data_but_never_reopens_its_old_reply():
    cache = SheetCache(max_source_addresses=2)
    original, changed = cache.capture_guide_source(1)
    assert cache.put(key(), "guide", "received A", admission=(101,), received_at=10.0)
    assert cache.set_reading(key(), "consulted", "todo", ReadingState(outer_scroll=217))
    budget = cache.budget
    cache.source_revision(2, "guide")
    cache.source_revision(3, "guide")
    assert changed.is_set()
    assert cache.source_scope_count == 2
    assert len(cache) == 1 and cache.get(key(), "guide") is None
    dated = cache.get(key(), "guide", allow_dirty=True)
    assert dated.dirty and dated.value == "received A" and dated.admission == (101,) and dated.received_at == 10.0
    assert cache.get_reading(key(), "consulted", "todo").outer_scroll == 217
    assert cache.budget == budget
    returned = cache.source_revision(1, "guide")
    assert returned != original and cache.source_scope_count == 2
    assert cache.get(key(), "guide") is None
    assert cache.put(key(), "guide", "newly admitted A", admission=(103,), received_at=20.0)
    assert not cache.get(key(), "guide").dirty
    for address in range(4, 100):
        cache.source_revision(address, "guide")
        assert cache.source_scope_count <= 2
    assert original != cache.source_revision(1, "guide")


def test_clear_and_separate_windows_cannot_reuse_a_captured_source_fence():
    cache = SheetCache()
    first = cache.source_revision(1, "guide")
    cache.invalidate(1, sections=("guide",))
    before_clear, changed = cache.capture_guide_source(1)
    cache.clear()
    assert changed.is_set()
    assert cache.source_scope_count == 0 and cache.budget == CacheBudget()
    after_clear = cache.source_revision(1, "guide")
    assert first != before_clear and after_clear not in (first, before_clear)
    assert SheetCache().source_revision(1, "guide") != after_clear
    assert cache.source_revision(None, "guide") is None


def test_radius_and_ground_error_families_are_conservative_without_contaminating_other_domains():
    cache = SheetCache()
    for section in ("markets:around:20", "markets:around:40", "markets:here", "guide", "ground:survey", "ground:error"):
        assert cache.put(key(), section, section)
    a20 = cache.source_revision(1, "markets:around:20")
    a40 = cache.source_revision(1, "markets:around:40")
    guide = cache.source_revision(1, "guide")
    here = cache.source_revision(1, "markets:here")
    cache.invalidate(1, sections=("markets:around:20",))
    assert a20 != cache.source_revision(1, "markets:around:20")
    assert a40 != cache.source_revision(1, "markets:around:40")
    assert cache.get(key(), "markets:around:20") is None and cache.get(key(), "markets:around:40") is None
    assert cache.get(key(), "markets:here") is not None and here == cache.source_revision(1, "markets:here")
    assert cache.get(key(), "guide") is not None and guide == cache.source_revision(1, "guide")
    survey = cache.source_revision(1, "ground:survey")
    cache.invalidate(1, sections=("ground:error",))
    assert survey != cache.source_revision(1, "ground:survey")
    assert cache.get(key(), "ground:survey") is None and cache.get(key(), "ground:error") is None
    assert guide == cache.source_revision(1, "guide")


def test_unknown_section_names_do_not_expand_the_source_domain_book():
    cache = SheetCache(max_source_addresses=2)
    guide = cache.source_revision(1, "guide")
    other = cache.source_revision(1, "custom:0")
    for index in range(100):
        cache.invalidate(1, sections=(f"custom:{index}",))
        assert cache.source_revision(1, f"custom:{index}") != other
        assert cache.source_revision(1, "guide") == guide
    assert cache.source_scope_count == 1
    assert len(cache._source_global_domains) == 10
    assert len(cache._source_addresses[1].domains) == 1
    for address in (True, 0, -1, "1"):
        with pytest.raises(ValueError):
            cache.source_revision(address, "guide")
    with pytest.raises(ValueError):
        cache.source_revision(1, "")
