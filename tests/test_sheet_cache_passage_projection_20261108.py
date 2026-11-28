"""A private guide projection never turns omitted combat rows into facts."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from emerit import combat, combat_present, i18n, local_activity_present, sheet
from emerit.app import local_activities, sheet_cache
from emerit.app.system_sheet import SystemSheet
from tests.test_combat_local_estimate import ADDRESS, POWER
from tests.test_sheet_cache import key
from tests.test_todo_combat_compact import received_facts


def model():
    facts = received_facts()
    facts[1]["selected_reward_reference"] = {"status": "received", "merits": 15}
    facts[1]["selected_effort_reference"] = {"status": "received", "elapsed_seconds": 30}
    return {
        "local_activities": facts,
        "local_activity_evaluations": [{"activity_key": "powerplay_cz", "automatic": {"effort_reference": 13}}],
        "fleet": {"selected": {"selection_key": ("synthetic", 7)}},
        "documents": {"cards": None},
        "facets_html": {"todo": "old"},
        "fallback_facets_html": {"todo": "old"},
    }


def test_projection_is_defensive_idempotent_and_cache_values_are_separate():
    original = model()
    snapshot = deepcopy(original)
    projected = sheet_cache.compact_guide_passages(original)
    detail = projected["local_activities"][1]["detail_data"]
    assert original == snapshot and projected is not original
    assert "passages" not in detail and detail[combat.CACHE_OMITTED_PASSAGES] is True
    assert original["local_activities"][1]["detail_data"]["passages"]
    assert projected["local_activities"][0] == original["local_activities"][0]
    assert projected["local_activity_evaluations"] == original["local_activity_evaluations"]
    assert projected["fleet"] == original["fleet"]
    assert projected["local_activities"][1]["selected_reward_reference"] == {"status": "received", "merits": 15}
    assert projected["local_activities"][1]["selected_effort_reference"] == {
        "status": "received",
        "elapsed_seconds": 30,
    }
    assert sheet_cache.compact_guide_passages(projected) is projected
    cache = sheet_cache.SheetCache()
    assert cache.put(key(), "guide", projected, admission=(7,), received_at=20.0)
    original["local_activities"][1]["detail_data"]["groups"].clear()
    first = cache.get(key(), "guide").value
    assert first["local_activities"][1]["detail_data"]["groups"]
    first["local_activities"][1]["detail_data"]["groups"].clear()
    assert cache.get(key(), "guide").value["local_activities"][1]["detail_data"]["groups"]


@pytest.mark.parametrize("language", ["fr", "en"])
def test_large_equipment_histories_keep_two_guides_and_the_same_summary(language):
    """Returning to a previous sheet must not reload it just to retain unused equipment history."""
    cache = sheet_cache.SheetCache(max_nodes=10_000)
    for address in (1, 2):
        original = model()
        detail = original["local_activities"][1]["detail_data"]
        detail["profiles"]["history"] = [
            {"at": f"synthetic-{index}", "weapons": [{"kind": "synthetic", "damage": n} for n in range(10)]}
            for index in range(100)
        ]
        expected = combat_present.document(detail, summary_only=True)
        projected = sheet_cache.compact_guide_passages(original)
        assert cache.put(key(address), "guide", projected, admission=(address,), received_at=20.0)
        retained = cache.get(key(address), "guide").value["local_activities"][1]["detail_data"]
        assert combat_present.document(retained, summary_only=True) == expected
        lang = i18n.lang(language)
        before = local_activity_present.details(original["local_activities"], lang=lang, terms_code=language)
        after = local_activity_present.details(
            cache.get(key(address), "guide").value["local_activities"], lang=lang, terms_code=language
        )
        assert sheet.render_text(sheet.Document("Synthetic", "", [], before)) == sheet.render_text(
            sheet.Document("Synthetic", "", [], after)
        )
        assert len(detail["profiles"]["history"]) == 100
    assert cache.get(key(1), "guide") is not None
    assert cache.get(key(2), "guide") is not None


def test_real_store_path_compacts_only_cache_and_preserves_the_live_payload():
    value = model()
    before = deepcopy(value)
    cache, admission = sheet_cache.SheetCache(), ("synthetic", 7)
    projection_key = key()
    owner = SimpleNamespace(
        main=SimpleNamespace(sheet_cache=cache),
        _cache_active_key=projection_key,
        _visible_data_admission=lambda: admission,
        _local_consignes_projection=None,
        _guide_requested_at=12.0,
        _cache_guide_source_revision=cache.source_revision(projection_key.address, "guide"),
    )
    SystemSheet._cache_store_guide(owner, value, admission)
    assert value == before and value["local_activities"][1]["detail_data"]["passages"]
    stored = cache.get(projection_key, "guide")
    assert stored.admission == admission and stored.received_at == 12.0 and not stored.dirty
    assert stored.value["local_activities"][1]["detail_data"][combat.CACHE_OMITTED_PASSAGES] is True


@pytest.mark.parametrize("shape", ["unknown_passage", "unknown_detail", "cycle", "cross_alias"])
def test_unknown_shapes_cycles_and_cross_references_keep_original(shape):
    original = model()
    detail = original["local_activities"][1]["detail_data"]
    if shape == "unknown_passage":
        detail["passages"] = [object()]
    elif shape == "unknown_detail":
        original["local_activities"][1]["detail_data"] = object()
    elif shape == "cycle":
        detail["passages"][0]["cycle"] = detail["passages"]
    else:
        original["local_activities"][0]["cross_reference"] = detail["passages"][0]
    assert sheet_cache.compact_guide_passages(original) is original


def test_hostile_key_is_not_compared_and_excess_list_is_not_walked(monkeypatch):
    class HostileKey:
        def __hash__(self):
            return 13

        def __eq__(self, _other):
            raise AssertionError("An untrusted key must not be compared")

    original = model()
    original["local_activities"][1]["detail_data"][HostileKey()] = "synthetic"
    assert sheet_cache.compact_guide_passages(original) is original
    excessive = model()
    excessive["local_activities"][1]["detail_data"]["passages"] = [{}] * 50_001
    monkeypatch.setattr(sheet_cache, "_projection_graph", lambda *_args, **_kwargs: pytest.fail("unbounded walk"))
    assert sheet_cache.compact_guide_passages(excessive) is excessive


def test_failed_omitted_graph_stops_before_reading_retained_graph(monkeypatch):
    value = model()
    calls = []

    def refuse(*args, **kwargs):
        calls.append((args, kwargs))
        return None

    monkeypatch.setattr(sheet_cache, "_projection_graph", refuse)
    assert sheet_cache.compact_guide_passages(value) is value and len(calls) == 1


def test_hostile_activity_value_is_not_compared():
    class HostileValue:
        def __eq__(self, _other):
            raise AssertionError("An untrusted value must not be compared")

    value = model()
    value["local_activities"][1]["activity_key"] = HostileValue()
    assert sheet_cache.compact_guide_passages(value) is value


@pytest.mark.parametrize(
    "function", [combat.local_estimate, combat.selected_effort_reference, combat.selected_reward_reference]
)
def test_partial_snapshot_is_explicitly_refused_by_combat_calculators(function):
    partial = sheet_cache.compact_guide_passages(model())["local_activities"][1]["detail_data"]
    with pytest.raises(ValueError, match="complete combat snapshot"):
        if function is combat.local_estimate:
            function(partial, system_address=ADDRESS, power=POWER)
        else:
            function(partial, {}, system_address=ADDRESS, power=POWER)


def test_partial_snapshot_cannot_be_rendered_as_empty_full_report():
    original = model()
    full = original["local_activities"][1]["detail_data"]
    partial = sheet_cache.compact_guide_passages(original)["local_activities"][1]["detail_data"]
    assert combat_present.document(partial, summary_only=True) == combat_present.document(full, summary_only=True)
    assert combat_present.render_summary_html(partial) == combat_present.render_summary_html(full)
    with pytest.raises(ValueError, match="complete combat snapshot"):
        combat_present.document(partial)
    with pytest.raises(ValueError, match="complete combat snapshot"):
        combat_present.render_html(partial)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_fresh_and_stale_references_render_identically(language):
    original = model()
    projected = sheet_cache.compact_guide_passages(original)
    lang = i18n.lang(language)

    def render(data):
        sections = local_activity_present.details(data, lang=lang, terms_code=language)
        return sheet.render_text(sheet.Document("Synthetic", "", [], sections))

    before = original["local_activities"]
    after = projected["local_activities"]
    assert render(after) == render(before)
    assert render(local_activities.historical_references(after, reason="scenario_context_changed")) == render(
        local_activities.historical_references(before, reason="scenario_context_changed")
    )


def test_failed_reader_and_consignes_rewrite_keep_marker_and_separate_combat():
    original = model()
    projected = sheet_cache.compact_guide_passages(original)
    old = projected["local_activities"]
    failed = [
        dict(old[0]),
        {"activity_key": "powerplay_cz", "system_address": 100, "power": POWER, "reason_codes": ["reader_failed"]},
    ]
    retained = local_activities.retain_references(failed, old)
    assert retained[1]["detail_data"][combat.CACHE_OMITTED_PASSAGES] is True
    assert retained[1]["current_estimate"]["value"] is None
    refreshed = SystemSheet._with_local_consignes(projected, SimpleNamespace(failed=True, document=None, html="new"))
    assert refreshed["local_activities"][1]["detail_data"][combat.CACHE_OMITTED_PASSAGES] is True
    cache = sheet_cache.SheetCache()
    full = original["local_activities"][1]["detail_data"]
    expected = combat_present.document(full)
    assert cache.put(key(), "guide", refreshed)
    assert cache.put(key(), "combat", {"data": full, "power": POWER})
    cache.invalidate(1, sections=("guide",))
    stale = cache.get(key(), "guide", allow_dirty=True)
    assert stale.dirty and stale.value["local_activities"][1]["detail_data"][combat.CACHE_OMITTED_PASSAGES]
    assert combat_present.document(cache.get(key(), "combat").value["data"]) == expected
