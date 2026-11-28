# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Personal facts are requested only on visible views and correlated before display."""

import json
from copy import deepcopy
from datetime import timedelta
from types import MethodType, SimpleNamespace

import pytest

from emerit.app.system_sheet import SystemSheet


def test_engine_reads_only_the_requested_local_combat_and_does_not_write_observations(settings):
    from emerit.app.engine import AppEngine
    from emerit.journal.events import RETENTION_SIGNATURE
    from emerit.storage import db, repo, schema
    from tests.test_combat import START, common, row, sequence

    settings.data_dir.mkdir(parents=True)
    connection = db.connect(settings.db_path)
    schema.initialize(connection)
    events = sequence(
        *common(),
        row(0, "GameModeChange", GameMode="Operation"),
        row(10, "GameModeChange", GameMode="MainGame"),
        row(20, "SupercruiseDestinationDrop", Type="$Warzone_Powerplay_Med:#index=7;"),
        row(50, "SupercruiseEntry"),
    )
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        file_id = repo.ensure_journal_file(connection, "Journal.synthetic.log")
        for event in events:
            connection.execute(
                "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    file_id,
                    event["event_id"],
                    0,
                    event["timestamp"],
                    event["event"],
                    json.dumps(event["payload"]),
                    START.isoformat(),
                ),
            )
        repo.set_meta(connection, "retention_signature", RETENTION_SIGNATURE)
    connection.close()
    now = START + timedelta(seconds=120)
    engine = AppEngine(settings, enable_eddn=False, enable_journal=False, clock=lambda: now)
    try:
        before = engine._read()
        count = before.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0]
        changes = before.total_changes
        before.close()
        local = engine.combat(100)
        global_data = engine.combat()
        assert {item["kind"] for item in local["passages"]} == {"powerplay_cz"}
        assert {item["kind"] for item in global_data["passages"]} == {"powerplay_cz", "operation"}
        assert local["computed_at"] == now.isoformat().replace("+00:00", "Z")
        after = engine._read()
        assert after.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == count
        assert after.total_changes == changes == 0
        after.close()
    finally:
        engine.stop()


def test_hidden_measurements_and_in_flight_requests_do_not_read_combat():
    requests = []
    visible = object()
    main = SimpleNamespace(tabs=SimpleNamespace(currentWidget=lambda: visible))
    view = SimpleNamespace(
        _loading=None,
        _history_guide_preview=None,
        _physical_guide_failed=False,
        main=main,
        facet=lambda: "measures",
        guide_address=7,
        _combat_pending=False,
    )
    SystemSheet._show_combat(view)
    main.tabs.currentWidget = lambda: view
    view.facet = lambda: "mining"
    SystemSheet._show_combat(view)
    view.facet = lambda: "measures"
    view._combat_pending = True
    SystemSheet._show_combat(view)
    assert not requests  # neither engine nor request callback exists on these hidden/in-flight cases


def test_result_for_a_previous_system_or_power_cannot_replace_personal_facts():
    original = {"marker": "previous"}
    view = SimpleNamespace(
        main=SimpleNamespace(sheet_cache=None),
        _combat_seq=4,
        _combat_pending=True,
        _combat_data=original,
        guide_address=8,
        engine=SimpleNamespace(power="new"),
        _combat_stale=False,
    )
    view._cache_reply_current = MethodType(SystemSheet._cache_reply_current, view)
    SystemSheet._apply_combat(view, {"seq": 3, "address": 8, "power": "new", "data": {}})
    assert view._combat_pending and view._combat_data is original
    SystemSheet._apply_combat(view, {"seq": 4, "address": 7, "power": "old", "data": {}})
    assert not view._combat_pending and view._combat_stale and view._combat_data is original


def _measure_view(data, *, address=7, power="current"):
    return SimpleNamespace(
        _measures_base_html="",
        _combat_address=address,
        guide_address=7,
        _combat_data=data,
        _combat_power=power,
        engine=SimpleNamespace(power="current"),
        _combat_pending=False,
        _combat_error=False,
        facet_texts={"measures": object()},
        _facet_html={"measures": "previous"},
        _show_html=lambda view, old, new: new,
    )


def test_measurements_hide_only_equipment_history_at_the_real_presenter_call(monkeypatch):
    """The received test identity now covers the intentionally compact UI scope."""
    from emerit import combat_present
    from emerit.app import theme
    from tests.test_combat_present import observations

    data = observations()
    before = deepcopy(data)
    original = combat_present.render_summary_html
    calls = []

    def observed(packet, **kwargs):
        calls.append((packet, kwargs))
        return original(packet, **kwargs)

    monkeypatch.setattr(combat_present, "render_summary_html", observed)
    view = _measure_view(data)
    base = "<p>existing-measurements</p>"
    SystemSheet._show_facet(view, "measures", base)
    actual = view._facet_html["measures"]
    assert len(calls) == 1 and calls[0][0] is data
    assert calls[0][1] == {"colors": theme.html_colors()}
    assert actual == original(data, colors=theme.html_colors()) + base
    assert "combat-equipment" not in actual and "combat-passages" not in actual
    assert "combat-summary" in actual and "combat-conditions" in actual
    assert view._measures_base_html == base and data == before


@pytest.mark.parametrize("address,power,missing", [(8, "current", False), (7, "previous", False), (7, "current", True)])
def test_measurements_still_reject_a_foreign_or_missing_combat_packet(monkeypatch, address, power, missing):
    from emerit import combat_present
    from tests.test_combat_present import observations

    def forbidden(*args, **kwargs):
        pytest.fail("A foreign or missing combat packet reached the presenter")

    monkeypatch.setattr(combat_present, "render_summary_html", forbidden)
    data = None if missing else observations()
    view = _measure_view(data, address=address, power=power)
    base = "<p>existing-measurements</p>"
    SystemSheet._show_facet(view, "measures", base)
    assert view._facet_html["measures"] == base and view._measures_base_html == base


def test_measurements_keep_pending_and_error_states_without_admitting_a_foreign_packet(monkeypatch):
    from emerit import combat_present
    from tests.test_combat_present import observations

    def forbidden(*args, **kwargs):
        pytest.fail("A foreign combat packet bypassed the pending/error guard")

    monkeypatch.setattr(combat_present, "render_summary_html", forbidden)
    view = _measure_view(observations(), address=8)
    view._combat_pending = view._combat_error = True
    base = "<p>existing-measurements</p>"
    SystemSheet._show_facet(view, "measures", base)
    assert view._facet_html["measures"].endswith(base)
    assert view._facet_html["measures"] != base and "combat-equipment" not in view._facet_html["measures"]
    assert view._measures_base_html == base
