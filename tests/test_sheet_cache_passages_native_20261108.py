# SPDX-License-Identifier: GPL-3.0-or-later
"""Native retained-guide transitions keep combat computations on full inputs."""

from datetime import timedelta
from time import monotonic

import pytest
from PySide6.QtTest import QTest

from emerit import combat, combat_present, fleet
from emerit import sheet as sheet_model
from emerit.journal.events import JournalContext, build_row
from emerit.storage import repo
from tests import test_acquisition_mining_source as acquisition_fixture
from tests.test_fleet import COLLECTION, outfit
from tests.test_mining_loops import SUPPORT, TARGET
from tests.test_observed_activity_qt import NOW
from tests.test_sheet_cache_qt import native as native
from tests.test_sheet_cache_qt import retained
from tests.test_sheet_cache_qt import source_native as source_native


@pytest.fixture
def synthetic_combat_and_fleet(monkeypatch):
    original = acquisition_fixture.setup_world

    def setup(settings):
        conn = original(settings)
        assert conn.in_transaction
        scope = fleet.scope_for(COLLECTION, "F_SYNTHETIC_COMBAT")
        repo.set_meta(conn, fleet.DATASET_KEY, COLLECTION)
        events = [
            ("LoadGame", {"Ship": "anaconda", "ShipID": 7, "GameMode": "Solo"}),
            ("Loadout", outfit(7, capacity=72, damage=24)),
            ("StoredShips", {"ShipsHere": [{"ShipID": 7, "ShipType": "anaconda"}], "ShipsRemote": []}),
            ("Location", {"PowerplayState": "Unoccupied", "Powers": ["Arissa Lavigny-Duval"]}),
            ("Powerplay", {"Power": "Arissa Lavigny-Duval", "Merits": 100}),
            ("SupercruiseDestinationDrop", {"Type": "$Warzone_Powerplay_Med:#index=7;"}),
            ("FactionKillBond", {"Reward": 250}),
            ("PowerplayMerits", {"Power": "Arissa Lavigny-Duval", "MeritsGained": 15, "TotalMerits": 115}),
            ("SupercruiseEntry", {}),
        ]
        rows = []
        for index, (name, values) in enumerate(events, 1):
            event = {
                "timestamp": (NOW - timedelta(seconds=600 - index * 5)).isoformat(),
                "event": name,
                "SystemAddress": TARGET,
                "StarSystem": "Cible",
                **values,
            }
            row = build_row(event, index, index * 100, JournalContext())
            row.commander_scope = scope
            row.fleet_ship_id = values.get("ShipID") if name == "Loadout" else None
            rows.append(row)
        repo.insert_journal_rows(conn, "Journal.synthetic-combat.log", rows)
        return conn

    monkeypatch.setattr(acquisition_fixture, "setup_world", setup)


@pytest.fixture
def scene(synthetic_combat_and_fleet, native):
    return native


def _combat_item(data):
    return next(item for item in data if item.get("activity_key") == "powerplay_cz")


def _hit(app, main):
    sheet = main.consulted
    first = retained(main)
    original = first.admission
    detail = _combat_item(first.value["local_activities"])["detail_data"]
    assert detail[combat.CACHE_OMITTED_PASSAGES] is True and "passages" not in detail
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    app.processEvents()
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    app.processEvents()
    assert retained(main).admission == original
    assert sheet._observed_admission[:2] == original
    assert _combat_item(sheet._local_activity_data)["detail_data"][combat.CACHE_OMITTED_PASSAGES]
    return sheet


def _wait(app, predicate):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        QTest.qWait(20)
    assert predicate(), "Synthetic guide work did not settle"


def _guard_calculators(monkeypatch):
    calls = []
    for name in ("local_estimate", "selected_effort_reference", "selected_reward_reference"):
        real = getattr(combat, name)

        def checked(data, *args, _name=name, _real=real, **kwargs):
            assert combat.CACHE_OMITTED_PASSAGES not in data
            assert data.get("passages"), f"{_name} requires a full nonempty synthetic snapshot"
            selected = args[0].get("selection_key") if args and isinstance(args[0], dict) else None
            calls.append((_name, selected))
            return _real(data, *args, **kwargs)

        monkeypatch.setattr(combat, name, checked)
    return calls


def test_large_equipment_history_keeps_guide_across_system_return(scene, monkeypatch):
    app, engine, main = scene
    owner = main.consulted
    original = engine.guide
    calls = []

    def with_history(*args, **kwargs):
        calls.append(True)
        guide = original(*args, **kwargs)
        if guide is not None:
            combat_item = _combat_item(guide["local_activities"])
            combat_item["detail_data"]["profiles"]["history"] = [
                {"at": f"synthetic-{index}", "weapons": [{"kind": "synthetic", "damage": n} for n in range(10)]}
                for index in range(1_000)
            ]
        return guide

    monkeypatch.setattr(engine, "guide", with_history)
    main.sheet_cache.clear()
    main.sheet_cache.max_nodes = 100_000
    owner.refresh_guide()
    app.processEvents()
    admission = retained(main).admission
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    app.processEvents()
    before = len(calls)
    main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
    app.processEvents()
    assert len(calls) == before
    assert owner._loading is None and owner._observed_admission[:2] == admission
    assert retained(main).admission == admission
    visit = main._navigation_visit
    verdict, state, request = visit.surfaces["todo_verdict"]
    assert verdict[0] == admission[1] and state == "cache" and request == 0
    owner.verdict_word.repaint()
    assert visit.surface_paints["todo_verdict"] == verdict


def test_ship_selection_after_compacted_hit_reloads_complete_combat(scene, monkeypatch):
    app, engine, main = scene
    sheet = _hit(app, main)
    calls = _guard_calculators(monkeypatch)
    sheet.sync_advice_fleet()
    app.processEvents()
    combo = sheet.fleet_selector.combo
    index = next(index for index, key in enumerate(sheet.fleet_selector._keys) if key is not None)
    key = sheet.fleet_selector._keys[index]
    combo.setCurrentIndex(index)
    assert engine.estimate_ship_stamp[0] == key
    _wait(app, lambda: {"selected_reward_reference", "selected_effort_reference"} <= {name for name, _ in calls})
    assert any(name == "local_estimate" for name, _ in calls)
    assert ("selected_reward_reference", key) in calls
    assert ("selected_effort_reference", key) in calls
    assert sheet._loading is None
    refreshed = _combat_item(sheet._local_activity_data)
    assert refreshed["detail_data"].get("passages")
    assert combat.CACHE_OMITTED_PASSAGES not in refreshed["detail_data"]


def test_failed_combat_reader_after_hit_keeps_only_dated_reference(scene, monkeypatch):
    app, _engine, main = scene
    sheet = _hit(app, main)
    before = _combat_item(sheet._local_activity_data)
    assert before["historical_reference"]["value"] is not None
    calls = _guard_calculators(monkeypatch)

    def failed(*_args, **_kwargs):
        raise ValueError("synthetic reader failure")

    monkeypatch.setattr(combat, "load", failed)
    sheet.refresh_guide()
    _wait(app, lambda: "reader_failed" in _combat_item(sheet._local_activity_data).get("reason_codes", []))
    item = _combat_item(sheet._local_activity_data)
    assert item["historical_reference"] == before["historical_reference"]
    assert item["current_estimate"]["value"] is None
    assert item["detail_data"][combat.CACHE_OMITTED_PASSAGES] is True
    assert not {"selected_reward_reference", "selected_effort_reference"}.intersection(item)
    evaluation = _combat_item(sheet._local_activity_evaluations)
    automatic = evaluation.get("automatic") or {}
    assert automatic.get("reward_reference") is None and automatic.get("effort_reference") is None
    assert automatic.get("merits_per_hour") is None
    assert not calls


def test_measures_uses_separate_complete_combat_owner_after_hit(scene, monkeypatch):
    app, engine, main = scene
    sheet = _hit(app, main)
    calls = []
    original = engine.combat

    def observed(address):
        result = original(address)
        calls.append(result)
        return result

    monkeypatch.setattr(engine, "combat", observed)
    sheet.show_facet("measures")
    _wait(app, lambda: bool(calls) and not sheet._combat_pending)
    assert calls[-1]["passages"] and combat.CACHE_OMITTED_PASSAGES not in calls[-1]
    assert sheet._combat_data == calls[-1]
    combat_cache = main.sheet_cache.get(sheet._cache_active_key, "combat")
    assert combat_cache is not None and combat_cache.value["data"]["passages"] == calls[-1]["passages"]
    assert combat.CACHE_OMITTED_PASSAGES not in combat_cache.value["data"]


def test_return_to_measures_reuses_the_dated_summary_of_an_oversize_history(scene, monkeypatch):
    app, engine, main = scene
    panel = _hit(app, main)
    original = engine.combat
    calls = []
    template = original(TARGET)["passages"][0]

    def large(address):
        result = original(address)
        if address == TARGET:
            result["passages"] = [template] * 12_000
        else:
            # The second receipt exceeds the text limit even with a short passage list.
            result["ledger"] = [{"event": "Synthetic", "text": "x" * 4096}] * 4200
        calls.append(address)
        return result

    monkeypatch.setattr(engine, "combat", large)
    panel.show_facet("measures")
    _wait(app, lambda: TARGET in calls and not panel._combat_pending)
    first_key = panel._cache_active_key
    first = main.sheet_cache.get(first_key, "combat")
    assert first is not None
    assert first.value["data"] == combat_present.document(panel._combat_data, summary_only=True)
    assert len(panel._combat_data["passages"]) == 12_000
    original_html = sheet_model.render_html_doc(first.value["data"], header=False)
    for address, name in ((SUPPORT, "Appui"), (TARGET, "Cible")):
        main.open_system(address, name, facet="measures", allow_enrichment=False)
        _wait(app, lambda address=address: panel._combat_address == address and not panel._combat_pending)
    assert calls == [TARGET, SUPPORT]
    assert sheet_model.render_html_doc(panel._combat_data, header=False) == original_html
    assert panel._combat_requested_at == first.received_at
    assert first.value["data"].sections[0].title in panel.facet_text("measures")
    main.open_system(SUPPORT, "Appui", facet="measures", allow_enrichment=False)
    app.processEvents()
    main.sheet_cache.invalidate(TARGET, sections=("combat",))
    main.open_system(TARGET, "Cible", facet="measures", allow_enrichment=False)
    _wait(app, lambda: calls.count(TARGET) == 2 and not panel._combat_pending)
    assert len(panel._combat_data["passages"]) == 12_000
