# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Power contact hand-ins must not silently reinforce the delivery system."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime

import pytest

from emerit import contribution
from emerit.collector import run_backfill
from emerit.storage import db
from tests.conftest import write_journal
from tests.test_contribution import ALD, NOW, RULES, _ev, _jump, _merits

START = datetime(2026, 9, 25, 9, 5, tzinfo=UTC)


def _trip():
    surface = dict(SystemAddress=101, OnPlanet=True, OnStation=True, StationType="OnFootSettlement", BodyID=7)
    return [
        _ev(25, "09:00:00", "LoadGame", FID="test-owner", Power=ALD),
        _jump(25, "09:01:00", "Survey", 101, None, "Unoccupied", "Location") | {"Powers": [ALD]},
        _ev(25, "09:01:10", "ApproachSettlement", SystemAddress=101, BodyID=7),
        _ev(25, "09:02:00", "Disembark", **surface),
        _merits(25, "09:03:00", 1592, 1592),
        _merits(25, "09:03:01", 1528, 3120),
        _ev(25, "09:04:00", "Embark", **surface),
        _jump(25, "09:06:00", "Depot", 202, ALD, "Fortified"),
        _ev(25, "09:07:00", "Docked", StarSystem="Depot", SystemAddress=202, MarketID=22),
        _merits(25, "09:08:00", 8400, 11520),
    ]


def _load(settings, events):
    write_journal(settings.journal_dir, "Journal.2026-09-25T090000.01.log", events)
    assert run_backfill(settings) == 0


def _recap(conn):
    return contribution.load_recap(
        conn, RULES, power=ALD, faction=None, squad=(101,), period="tick", now=NOW, local=UTC
    )


def _trail(conn, address):
    return contribution.timeline(conn, RULES, power=ALD, faction=None, address=address, start=START, end=NOW)["merits"]


def test_a_depot_is_not_proof_of_reinforcement(settings):
    _load(settings, _trip())
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        totals = result["activity"]["totals"]
        assert totals["total_merits"] == 11520
        assert totals["merits"] == {"acquisition": 3120, "other": 8400}
        assert totals["cp"] == {"acquisition": 780}
        assert not _trail(conn, 202)
        assert not _trail(conn, 101)
        (choice,) = result["origins"]
        assert choice.options == ((101, "Survey"), (202, "Depot"))
        assert choice.selected is None


def test_confirm_reopen_reverse_and_keep_the_actual_dock(settings):
    from emerit import merit_origins

    _load(
        settings,
        [*_trip(), _ev(25, "09:09:00", "PowerplayDeliver", Power=ALD, Count=12), _merits(25, "09:09:01", 71, 11591)],
    )
    with closing(db.connect(settings.db_path)) as conn:
        original = list(conn.execute("SELECT event_id, payload FROM journal_events ORDER BY event_id"))
        (choice,) = _recap(conn)["origins"]
        with db.write_transaction(conn):
            assert not merit_origins.confirm(conn, choice, 999)
            assert merit_origins.confirm(conn, choice, 101)
            assert not merit_origins.confirm(conn, choice, 202)
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        totals = result["activity"]["totals"]
        assert totals["merits"] == {"acquisition": 11520, "reinforcement": 71}
        assert totals["cp"]["acquisition"] == pytest.approx(2880)
        assert result["activity"]["targets"]["total_merits"] == 11520
        assert [(line["kind"], line["merits"]) for line in _trail(conn, 101)] == [("acquisition", 8400)]
        assert [(line["kind"], line["merits"]) for line in _trail(conn, 202)] == [("reinforcement", 71)]
        (confirmed,) = result["origins"]
        assert confirmed.selected == 101
        with db.write_transaction(conn):
            assert merit_origins.confirm(conn, confirmed, 202)
        restored = _recap(conn)
        assert restored["activity"]["totals"]["merits"] == {"acquisition": 3120, "reinforcement": 8471}
        with db.write_transaction(conn):
            assert merit_origins.confirm(conn, restored["origins"][0], None)
        assert _recap(conn)["activity"]["totals"]["merits"]["other"] == 8400
        assert list(conn.execute("SELECT event_id, payload FROM journal_events ORDER BY event_id")) == original


def test_several_sites_and_payments_never_select_the_last_visit(settings):
    from emerit import merit_origins

    events = _trip()
    site = dict(SystemAddress=303, StationType="OnFootSettlement", OnPlanet=True, BodyID=3)
    events[-3:-3] = [
        _jump(25, "09:04:20", "Rival", 303, "Aisling Duval", "Fortified"),
        _ev(25, "09:04:24", "Docked", **site),
        _ev(25, "09:04:25", "Disembark", **site),
        _ev(25, "09:04:50", "Embark", **site),
        _ev(25, "09:04:51", "Undocked", **site),
    ]
    events.extend([_merits(25, "09:08:01", 8400, 11520), _merits(25, "09:08:02", 91, 11611)])
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        before = _recap(conn)
        assert before["activity"]["totals"]["merits"]["other"] == 8491
        a, b = before["origins"]
        assert a.options == b.options == ((101, "Survey"), (303, "Rival"), (202, "Depot"))
        assert a.selected is b.selected is None
        with db.write_transaction(conn):
            assert merit_origins.confirm(conn, a, 101)
            assert merit_origins.confirm(conn, b, 303)
        assert _recap(conn)["activity"]["totals"]["merits"] == {"acquisition": 11520, "undermining": 91}
        assert [x[0] for x in contribution.undermining_gains(conn, RULES, power=ALD, start=START, end=NOW)] == [91]
        assert [x["merits"] for x in _trail(conn, 303)] == [91]


@pytest.mark.parametrize(
    "event",
    [
        "PowerplayDeliver",
        "MarketSell",
        "SellOrganicData",
        "MultiSellExplorationData",
        "MissionCompleted",
        "RedeemVoucher",
    ],
)
@pytest.mark.parametrize("after", [False, True])
def test_local_source_in_either_order_wins(settings, event, after):
    events = _trip()
    local = _ev(25, "09:08:01" if after else "09:07:59", event, Count=1200)
    if event == "MarketSell":
        local["TotalSale"] = 3000000
    events.insert(len(events) if after else -1, local)
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert not result.get("origins")
        assert result["activity"]["totals"]["merits"]["reinforcement"] == 8400


@pytest.mark.parametrize("missing", ["Disembark", "Embark", "Docked"])
def test_a_jump_alone_does_not_change_local_payments(settings, missing):
    _load(settings, [event for event in _trip() if event["event"] != missing])
    with closing(db.connect(settings.db_path)) as conn:
        assert _recap(conn)["activity"]["totals"]["merits"]["reinforcement"] == 8400


@pytest.mark.parametrize("event", ["Died", "Shutdown", "Undocked", "PowerplayLeave", "GameModeChange"])
def test_an_interruption_clears_the_suggestion(settings, event):
    events = _trip()
    events.insert(-1, _ev(25, "09:07:58", event))
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        assert not _recap(conn).get("origins")


def test_a_weekly_quest_stays_apart(settings):
    _load(settings, [*_trip()[:-1], _merits(25, "09:08:00", 3300, 6420)])
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 3120, "assignment": 3300}
        assert not result.get("origins")


def test_another_owner_cannot_confirm_the_previous_award(settings):
    from emerit import merit_origins

    _load(settings, _trip())
    with closing(db.connect(settings.db_path)) as conn:
        (choice,) = _recap(conn)["origins"]
        with db.write_transaction(conn):
            conn.execute("UPDATE journal_events SET commander_scope='another' WHERE event='LoadGame'")
            assert not merit_origins.confirm(conn, choice, 101)
        assert not _recap(conn).get("origins")


@pytest.mark.parametrize(("language", "label"), [("fr", "1 mérite"), ("en", "1 merit")])
def test_one_uncertain_merit_uses_the_singular_in_both_views(settings, language, label):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app import present
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    _load(settings, [*_several_pickups()[:-1], _merits(25, "09:08:00", 1, 3121)])
    app = QApplication.instance() or QApplication([])
    previous = i18n.current()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        i18n.install(language)
        main = MainWindow(engine, settings)
        main.timer.stop()
        try:
            page = main.squad_page
            page.set_period("tick")
            receipt = engine.recap_for_ui("tick")
            page.apply(receipt)
            page.review_origins.setChecked(True)
            (row,) = [row for row in present.activity_rows(receipt["activity"]) if row["address"] is None]
            assert row["name"].startswith(f"{label} · ")
            page.table.resize(944, 150)
            page._fit_columns()
            assert page.table.columnWidth(0) >= page.table.fontMetrics().horizontalAdvance(row["name"])
            page.table.setColumnWidth(0, 100)
            page._fit_columns()
            assert page.table.columnWidth(0) == 100
            assert f" · {label} · " in page.origin_button.menu().actions()[0].text()
        finally:
            engine.unsubscribe(main.listener)
            main.close()
    finally:
        engine.stop()
        app.processEvents()
        i18n.install(previous)


def test_the_recap_menu_corrects_the_private_preview_and_expires(settings):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    _load(settings, _trip())
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    main = MainWindow(engine, settings)
    main.timer.stop()
    try:
        page = main.squad_page
        page.set_period("tick")
        first = engine.recap_for_ui("tick")
        page.apply(first)
        (choice,) = first["activity"]["private_origins"]
        assert not page.review_origins.isChecked()
        assert page.origin_button.isHidden() and page.origin_button.menu() is None
        page.review_origins.setChecked(True)
        assert not page.origin_button.isHidden()
        assert engine.flush_writes()
        assert engine.ui_state("recap_review_origins") == "1"
        page.review_origins.setChecked(False)
        assert page.origin_button.isHidden() and page.origin_button.menu() is None
        page.review_origins.setChecked(True)
        assert "Depot" not in str(first["personal_reports"]["powerplay"]["payload"])
        menu = page.origin_button.menu().actions()[0].menu()
        collect, local, unknown = menu.actions()
        assert "Survey" in collect.text() and "Depot" in local.text()
        assert unknown.isChecked() and unknown.isEnabled()
        collect.trigger()
        assert engine.flush_writes()
        assert engine.recap_generation() > first["identity"]["generation"]
        assert page.check_generation()
        assert page.origin_button.isHidden() and page.origin_button.menu() is None
        second = engine.recap_for_ui("tick")
        page.apply(second)
        assert second["activity"]["totals"]["merits"] == {"acquisition": 11520}
        payload = second["personal_reports"]["powerplay"]["payload"]
        assert "Survey" in str(payload) and "Depot" not in str(payload)
        assert choice.key not in str(payload) and "private_origins" not in str(payload)
        assert second["activity"]["private_origins"][0].selected == 101
        assert "private_origins" not in engine.activity("tick")
        with pytest.raises(i18n.Refusal):
            engine.confirm_merit_origin(choice, 202, first["identity"]["generation"]).result(10)
    finally:
        engine.unsubscribe(main.listener)
        main.close()
        engine.stop()
        app.processEvents()


def test_a_whole_burst_before_an_exploration_sale_belongs_to_the_sale(settings):
    _load(
        settings,
        [
            *_trip(),
            _merits(25, "09:08:11", 811, 12331),
            _ev(25, "09:08:20", "MultiSellExplorationData", BaseValue=750000),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert not result.get("origins")
        assert result["activity"]["totals"]["merits"]["reinforcement"] == 9211


@pytest.mark.parametrize("valid", [True, False])
def test_an_outdoor_walk_requires_a_settlement_on_the_same_body(settings, valid):
    events = _trip()
    for event in events:
        if event["event"] in {"Disembark", "Embark"}:
            del event["StationType"]
            event.update(OnStation=False, BodyID=7 if valid else 8)
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        assert bool(_recap(conn).get("origins")) == valid


def test_a_visit_to_a_system_where_the_power_is_absent_does_not_create_acquisition_points(settings):
    from emerit import merit_origins

    events = _trip()
    events[1]["Powers"] = ["Aisling Duval"]
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        choice = _recap(conn)["origins"][0]
        with db.write_transaction(conn):
            assert merit_origins.confirm(conn, choice, 101)
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"other": 11520}
        assert not result["activity"]["totals"]["cp"]


def test_two_friendly_systems_do_not_make_a_remote_reinforcement(settings):
    events = _trip()
    events[1].update(ControllingPower=ALD, PowerplayState="Fortified")
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert not result.get("origins")
        assert result["activity"]["totals"]["merits"] == {"reinforcement": 11520}


def test_only_the_reviewed_payment_moves_in_a_mixed_daily_recap(settings):
    from emerit import merit_origins

    _load(
        settings,
        [
            *_trip(),
            _ev(25, "09:09:00", "Undocked"),
            _jump(25, "09:10:00", "Neighbour", 404, ALD, "Fortified"),
            _merits(25, "09:11:00", 15, 11535),
            _jump(25, "09:12:00", "Elsewhere", 505, None, "Unoccupied") | {"Powers": []},
            _merits(25, "09:13:00", 8600, 20135),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        before = _recap(conn)
        assert before["activity"]["totals"]["total_merits"] == 20135
        (choice,) = before["origins"]
        with db.write_transaction(conn):
            assert merit_origins.confirm(conn, choice, 101)
        after = _recap(conn)["activity"]
        assert after["totals"]["merits"] == {"reinforcement": 15, "other": 8600, "acquisition": 11520}
        assert after["totals"]["total_merits"] == 20135
        assert {s["name"] for g in after["groups"] for s in g["systems"]} == {"Survey", "Neighbour", "Elsewhere"}


def _loot(name="powerclassifieddata", count=2):
    return {"Name": name, "Count": count, "OwnerID": 12345, "Name_Localised": "Private text"}


def _locker(stamp, data=(), items=()):
    return _ev(25, stamp, "ShipLocker", Items=list(items), Data=list(data), Components=[], Consumables=[])


def _collected(*items):
    events = _trip()
    events.insert(2, _locker("09:01:05"))
    events.insert(-6, _ev(25, "09:02:30", "BackpackChange", Added=list(items)))
    return events


@pytest.mark.parametrize(
    "name", ["powerclassifieddata", "$PowerEmployeeData_Name;", "powercomputer", "powerplaymilitary"]
)
def test_a_single_observed_origin_is_used_without_a_confirmation(settings, name):
    events = _collected(_loot(name))
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 11520}
        assert result["activity"]["targets"]["total_merits"] == 11520
        assert [x["merits"] for x in _trail(conn, 101)] == [8400]
        assert not _trail(conn, 202)
        (choice,) = result["origins"]
        assert choice.automatic and choice.selected == 101
        assert not conn.execute("SELECT 1 FROM meta WHERE key LIKE 'merit_origin:%'").fetchone()


def test_the_filter_keeps_only_the_power_symbols_and_counts(settings):
    import json

    from emerit.journal import events

    irrelevant = [_loot("powerpreparationspyware"), _loot("largecapacitypowerregulator"), _loot("unknown")]
    assert not events.should_retain(_ev(25, "09:01:00", "BackpackChange", Added=irrelevant))
    assert not events.should_retain(_ev(25, "09:01:00", "ShipLocker"))
    assert not events.should_retain(_ev(25, "09:01:00", "TransferMicroResources", Transfers=irrelevant))
    _load(settings, _collected(*irrelevant, _loot(), _loot(count=1)))
    with closing(db.connect(settings.db_path)) as conn:
        receipt = json.loads(
            conn.execute("SELECT payload FROM journal_events WHERE event='BackpackChange'").fetchone()[0]
        )
        assert receipt == {
            "event": "BackpackChange",
            "timestamp": "2026-09-25T09:02:30Z",
            "Added": [{"Name": "powerclassifieddata", "Count": 3}],
            "Removed": [],
        }


@pytest.mark.parametrize(
    "event",
    [
        "TransferMicroResources",
        "BuyMicroResources",
        "SellMicroResources",
        "TradeMicroResources",
        "DropItems",
        "BackpackChange",
    ],
)
def test_a_transfer_or_loss_is_not_a_new_pickup(settings, event):
    events = _collected(_loot())
    events.insert(-3, _ev(25, "09:04:10", event, Name="powerclassifieddata", Removed=[_loot()]))
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        assert _recap(conn)["activity"]["totals"]["merits"]["other"] == 8400


@pytest.mark.parametrize("wrong", [True, -1, 0, "4", 2**31])
def test_an_invalid_pickup_is_not_evidence(settings, wrong):
    _load(settings, _collected(_loot(count=wrong)))
    with closing(db.connect(settings.db_path)) as conn:
        assert _recap(conn)["origins"][0].selected is None


def test_a_power_item_already_in_the_locker_makes_the_source_ambiguous(settings):
    events = _collected(_loot())
    events[2] = _locker("09:01:05", data=[_loot()])
    events.append(_locker("09:08:01", data=[_loot()]))
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        assert _recap(conn)["origins"][0].selected is None


@pytest.mark.parametrize("when", ["09:03:59", "09:04:01"])
def test_two_complete_locker_readings_can_identify_a_pickup_without_a_backpack_line(settings, when):
    events = _trip()
    events.insert(2, _locker("09:01:05"))
    events.insert(-4 if when < "09:04:00" else -3, _locker(when, items=[_loot("powersecurity")]))
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        assert _recap(conn)["activity"]["totals"]["merits"] == {"acquisition": 11520}


def _several_pickups():
    events = _collected(_loot())
    site = dict(SystemAddress=303, StationType="OnFootSettlement", OnPlanet=True, BodyID=3)
    events[-3:-3] = [
        _locker("09:04:01", data=[_loot()]),
        _jump(25, "09:04:20", "Rival", 303, "Aisling Duval", "Fortified"),
        _ev(25, "09:04:25", "Disembark", **site),
        _ev(25, "09:04:35", "BackpackChange", Added=[_loot("powersecurity")]),
        _ev(25, "09:04:50", "Embark", **site),
        _locker("09:04:51", data=[_loot()], items=[_loot("powersecurity")]),
    ]
    return events


def test_two_distinct_goods_are_traced_through_two_partial_deposits(settings):
    events = _several_pickups()
    events.insert(-1, _locker("09:07:59", items=[_loot("powersecurity")]))
    events += [_merits(25, "09:08:20", 91, 11611), _locker("09:08:21")]
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert [x.selected for x in result["origins"]] == [101, 303]
        assert all(x.automatic for x in result["origins"])
        assert result["activity"]["totals"]["merits"] == {"acquisition": 11520, "undermining": 91}
        assert [x[0] for x in contribution.undermining_gains(conn, RULES, power=ALD, start=START, end=NOW)] == [91]


@pytest.mark.parametrize("statement", [[], [_locker("09:08:01")]])
def test_a_single_mixed_deposit_is_not_split_by_guesswork(settings, statement):
    _load(settings, [*_several_pickups(), *statement])
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"]["other"] == 8400
        assert result["origins"][0].selected is None


def test_a_later_unrelated_award_does_not_reuse_the_first_payment_evidence(settings):
    _load(settings, [*_collected(_loot()), _merits(25, "09:10:00", 91, 11611)])
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 11520, "other": 91}
        assert [x.selected for x in result["origins"]] == [101, None]


def test_an_unrelated_local_sale_beats_a_single_pickup(settings):
    events = _collected(_loot())
    events.insert(-1, _ev(25, "09:07:59", "PowerplayDeliver", Power=ALD, Count=1500))
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"]["reinforcement"] == 8400
        assert not result.get("origins")


def test_a_manual_mixed_deposit_stays_unassigned_after_reopening(settings):
    from emerit import merit_origins

    _load(settings, _several_pickups())
    with closing(db.connect(settings.db_path)) as conn:
        (choice,) = _recap(conn)["origins"]
        assert not choice.automatic
        with db.write_transaction(conn):
            assert merit_origins.confirm(conn, choice, None)
            assert not merit_origins.confirm(conn, choice, 202)
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert not result["origins"][0].automatic
        assert result["activity"]["totals"]["merits"]["other"] == 8400


def test_replay_adds_the_missing_collection_without_duplicating_merits(settings, monkeypatch):
    import threading

    from emerit.journal import events, power_goods
    from emerit.journal.tailer import JournalTailer
    from tests.test_tailer import _writer

    with monkeypatch.context() as patch:
        patch.setattr(events, "RETAINED_EVENTS", events.RETAINED_EVENTS - power_goods.EVENTS)
        _load(settings, _collected(_loot()))
    with closing(db.connect(settings.db_path)) as conn:
        assert _recap(conn)["origins"][0].selected is None
    writer = _writer(settings)
    try:
        reader = JournalTailer(settings, writer, None, threading.Event())
        reader.load_state()
        reader.rescan()
        assert writer.barrier(10)
    finally:
        writer.stop()
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 11520}
        assert result["origins"][0].automatic


@pytest.mark.parametrize("language", ["fr", "en"])
def test_automatic_origins_never_request_confirmation(settings, language):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    _load(settings, _collected(_loot("powerexperiment")))
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    main = MainWindow(engine, settings)
    main.timer.stop()
    previous = i18n.current()
    try:
        i18n.install(language)
        page = main.squad_page
        page.set_period("tick")
        receipt = engine.recap_for_ui("tick")
        page.apply(receipt)
        assert receipt["activity"]["private_origins"][0].automatic
        assert page.origin_button.isHidden() and page.origin_button.menu() is None
        page.review_origins.setChecked(True)
        assert page.origin_button.isHidden() and page.origin_button.menu() is None
        payload = str(receipt["personal_reports"]["powerplay"]["payload"])
        assert "Survey" in payload and "Depot" not in payload and "powerexperiment" not in payload
        assert receipt["activity"]["totals"]["merits"] == {"acquisition": 11520}
    finally:
        i18n.install(previous)
        engine.unsubscribe(main.listener)
        main.close()
        engine.stop()
        app.processEvents()


def _sessions(settings, first, second, *, day=10):
    earlier = [ev | {"timestamp": ev["timestamp"].replace("2026-09-25", f"2026-09-{day:02}")} for ev in first]
    earlier.append(_ev(day, "09:15:00", "Shutdown"))
    write_journal(settings.journal_dir, f"Journal.2026-09-{day:02}T090000.01.log", earlier)
    _load(settings, second)


def _login():
    return [_trip()[0], _jump(25, "09:06:00", "Depot", 202, ALD, "Fortified", "Location") | {"Docked": True}]


@pytest.mark.parametrize("day", [10, 24])
def test_recorded_stock_survives_more_than_a_day_and_even_a_tick(settings, day):
    from emerit import merit_origins

    _sessions(
        settings, _collected(_loot())[:-3], [*_login(), _locker("09:06:10", data=[_loot()]), _trip()[-1]], day=day
    )
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 11520 if day == 24 else 8400}
        assert [x["merits"] for x in _trail(conn, 101)] == [8400]
        assert not _trail(conn, 202)
        (choice,) = result["origins"]
        assert choice.automatic and choice.selected == 101
        with db.write_transaction(conn):
            assert not merit_origins.confirm(conn, choice, 202)


@pytest.mark.parametrize("boundary", ["empty", "defect", "death", "commander"])
def test_consumed_or_unrelated_stock_cannot_explain_a_later_payment(settings, boundary):
    login = _login()
    if boundary == "commander":
        login[0]["FID"] = "another-owner"
    elif boundary == "empty":
        login.insert(1, _locker("09:00:01"))
    else:
        login.insert(1, _ev(25, "09:00:01", "PowerplayDefect" if boundary == "defect" else "Died"))
    _sessions(settings, _collected(_loot())[:-3], [*login, _trip()[-1]])
    with closing(db.connect(settings.db_path)) as conn:
        assert not _recap(conn).get("origins")


@pytest.mark.parametrize(("day", "possible"), [(23, False), (24, True)])
def test_a_bare_visit_is_only_a_clue_in_the_payment_cycle(settings, day, possible):
    earlier = [ev | {"timestamp": ev["timestamp"].replace("2026-09-25", f"2026-09-{day:02}")} for ev in _trip()[:-3]]
    _load(settings, [*earlier, *_trip()[-3:]])
    with closing(db.connect(settings.db_path)) as conn:
        assert bool(_recap(conn).get("origins")) == possible


@pytest.mark.parametrize("language", ["fr", "en"])
def test_all_possible_origins_appear_together_once_in_the_recap_and_personal_report(settings, language):
    import json

    from emerit import i18n, share
    from emerit.app import present

    _load(settings, _several_pickups())
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
    data = result["activity"]
    assert data["totals"]["total_merits"] == 11520
    assert data["totals"]["cp"] == {"acquisition": 780}
    assert data["targets"]["total_merits"] == 3120
    previous = i18n.current()
    try:
        i18n.install(language)
        lang = i18n.interface()
        name = "Rival ou Survey" if language == "fr" else "Rival or Survey"
        (unlocated,) = [row for row in present.activity_rows(data) if row["address"] is None]
        assert name in unlocated["name"] and lang.num(8400) in unlocated["name"]
        assert unlocated["cells"][0][2] == unlocated["name"]
        payload = json.dumps(
            share.personal_report(data, part="powerplay", lang=lang, signature="Test", now=NOW), ensure_ascii=False
        )
        assert name in payload and lang.num(8400) in payload
        assert result["origins"][0].key not in payload and "powerclassifieddata" not in payload
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("mixed", [False, True])
def test_salvage_is_traced_by_commodity_across_sessions_without_adding_points(settings, mixed):
    first = [*_trip()[:2], _ev(25, "09:02:00", "CollectCargo", Type="usscargoblackbox")]
    if mixed:
        first.extend(
            [
                _jump(25, "09:03:00", "Rival", 303, "Aisling Duval", "Fortified"),
                _ev(25, "09:04:00", "CollectCargo", Type="usscargoblackbox"),
            ]
        )
    count = 2 if mixed else 1
    _sessions(
        settings,
        first,
        [
            *_login(),
            _ev(
                25,
                "09:06:10",
                "Cargo",
                Vessel="Ship",
                Count=count,
                Inventory=[{"Name": "usscargoblackbox", "Count": count}],
            ),
            _ev(25, "09:08:00", "SearchAndRescue", Name="USSCargoBlackBox", Count=count, Reward=5000),
            _merits(25, "09:08:01", 260 * count, 260 * count),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        (choice,) = result["origins"]
        assert choice.selected == (None if mixed else 101)
        assert choice.automatic is not mixed
        assert result["activity"]["totals"]["merits"] == {"salvage": 260 * count}
        assert not result["activity"]["totals"]["cp"]
        assert not _trail(conn, 202)
        assert bool(_trail(conn, 101)) is not mixed


@pytest.mark.parametrize("variant", ["reboot", "redirect", "donation", "ordinary", "different_id", "unvisited"])
def test_a_reactivation_follows_its_id_and_visited_destination_only(settings, variant):
    remote = variant in ("reboot", "redirect")
    name = "Mission_OnFoot_Reboot" if variant != "ordinary" else "Mission_Delivery"
    first = [
        _trip()[0],
        _ev(
            25,
            "09:00:01",
            "MissionAccepted",
            Name=name,
            MissionID=123,
            DestinationSystem="Elsewhere" if variant in ("redirect", "unvisited") else "Survey",
        ),
    ]
    if variant == "redirect":
        first.append(_ev(25, "09:00:10", "MissionRedirected", MissionID=123, NewDestinationSystem="Survey"))
    first.append(_trip()[1])
    receipt = _ev(
        25, "09:08:00", "MissionCompleted", Name=name + "_name", MissionID=456 if variant == "different_id" else 123
    )
    if variant == "donation":
        receipt["Donated"] = 1_000_000
    _sessions(settings, first, [*_login(), receipt, _merits(25, "09:08:01", 811, 811)])
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition" if remote else "reinforcement": 811}
        assert bool(_trail(conn, 101)) == remote
        assert bool(_trail(conn, 202)) != remote


@pytest.mark.parametrize(
    "event",
    [
        "Bounty",
        "DataScanned",
        "MarketSell",
        "PowerplayDeliver",
        "SellOrganicData",
        "MultiSellExplorationData",
        "FactionKillBond",
        "RedeemVoucher",
        "HoloscreenHacked",
    ],
)
def test_payment_after_a_jump_stays_with_the_recorded_action(settings, event):
    _load(
        settings,
        [
            *_trip()[:2],
            _ev(25, "09:05:59", event, TotalReward=50000, Count=12, TotalSale=420000),
            _trip()[-3],
            _merits(25, "09:06:01", 11, 11),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        assert _recap(conn)["activity"]["totals"]["merits"] == {"acquisition": 11}
        assert not _trail(conn, 202)


@pytest.mark.parametrize(("day", "expected"), [(24, True), (23, False)])
def test_a_completed_visit_remains_a_clue_after_logout_only_until_the_tick(settings, day, expected):
    _sessions(settings, _trip()[:-3], [*_login(), _trip()[-1]], day=day)
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert bool(result.get("origins")) == expected
        if expected:
            assert result["origins"][0].selected is None


def test_a_spent_lot_cannot_explain_earnings_after_the_next_login(settings):
    first = [*_collected(_loot()), _locker("09:08:01")]
    _sessions(settings, first, [*_login(), _merits(25, "09:08:00", 15, 11535)], day=24)
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert len(result["origins"]) == 1
        assert result["activity"]["totals"]["merits"] == {"acquisition": 11520, "reinforcement": 15}


def test_a_hand_in_crossing_the_recap_boundary_spends_its_ceiling_once(settings):
    cargo = "usscargoblackbox"
    _load(
        settings,
        [
            *_trip()[:2],
            _ev(25, "09:01:05", "Cargo", Count=0, Vessel="Ship"),
            _ev(25, "09:02:00", "CollectCargo", Type=cargo),
            _jump(25, "09:04:00", "Depot", 202, ALD, "Fortified"),
            _ev(25, "09:04:58", "SearchAndRescue", Name=cargo, Count=1, Reward=20000),
            _merits(25, "09:04:59", 120, 120),
            _merits(25, "09:05:00", 260, 380),
            _merits(25, "09:05:01", 125, 505),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        assert [(line["kind"], line["merits"]) for line in _trail(conn, 101)] == [("salvage", 260)]
        assert [(line["kind"], line["merits"]) for line in _trail(conn, 202)] == [("reinforcement", 125)]


def test_an_action_too_small_to_pay_the_award_cannot_move_it(settings):
    _load(
        settings,
        [
            *_trip()[:2],
            _ev(25, "09:05:59", "ShipTargeted", ScanStage=3),
            _trip()[-3],
            _merits(25, "09:06:01", 811, 811),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        assert not _recap(conn).get("origins")
        assert _recap(conn)["activity"]["totals"]["merits"] == {"reinforcement": 811}


def test_competing_actions_in_two_systems_do_not_credit_both(settings):
    _load(
        settings,
        [
            *_trip()[:2],
            _ev(25, "09:05:59", "DataScanned"),
            _trip()[-3],
            _ev(25, "09:06:01", "HoloscreenHacked"),
            _merits(25, "09:06:02", 41, 41),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"other": 41}
        assert not result["activity"]["totals"]["cp"]
        (choice,) = result["origins"]
        assert choice.options == ((101, "Survey"), (202, "Depot")) and choice.selected is None


@pytest.mark.parametrize("when", ["before_descent", "on_foot", "after_boarding"])
def test_a_tick_during_a_stay_does_not_forget_the_station_or_empty_locker(settings, when):
    surface = dict(SystemAddress=101, OnPlanet=True, StationType="OnFootSettlement", BodyID=5)
    early = when != "before_descent"
    _load(
        settings,
        [
            _ev(24, "06:50:00", "LoadGame", FID="test-owner", Power=ALD),
            _jump(24, "06:55:00", "Survey", 101, None, "Unoccupied", "Location") | {"Powers": [ALD]},
            _ev(24, "06:56:00", "ShipLocker", Items=[], Data=[]),
            _ev(24, "06:59:00" if early else "07:01:00", "Disembark", **surface),
            _ev(24, "06:59:59" if when == "after_boarding" else "07:02:00", "Embark", **surface),
            _ev(24, "07:00:00" if when == "after_boarding" else "07:02:01", "ShipLocker", Items=[], Data=[_loot()]),
            _jump(24, "07:05:00", "Depot", 202, ALD, "Fortified"),
            _ev(24, "07:06:00", "Docked", SystemAddress=202, MarketID=22),
            _merits(24, "07:07:00", 811, 811),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 811}
        assert result["origins"][0].automatic


def _micro(stamp, *resources):
    return _ev(
        25,
        stamp,
        "DeliverPowerMicroResources",
        MarketID=22,
        MicroResources=list(resources),
        TotalCount=sum(x["Count"] for x in resources),
    )


def _unit(name, count=1, category="Data"):
    return {"Name": name, "Count": count, "Category": category, "Name_Localised": "Private text"}


def _generic(stamp, resource):
    return _ev(25, stamp, "PowerplayDeliver", Power=ALD, Type=resource["Name"], Count=resource["Count"])


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize(("total", "local"), [(1000, False), (3000000, True)])
def test_a_nearby_sale_must_be_large_enough_to_explain_a_contact_payment(settings, after, total, local):
    events = _collected(_loot())
    events.insert(-1, _micro("09:07:59", _unit("powerclassifieddata", 2)))
    sale = _ev(25, "09:08:05" if after else "09:07:55", "MarketSell", Count=1, TotalSale=total)
    events.insert(len(events) if after else -2, sale)
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        merits = _recap(conn)["activity"]["totals"]["merits"]
        assert merits == ({"acquisition": 3120, "reinforcement": 8400} if local else {"acquisition": 11520})


@pytest.mark.parametrize("paired", [False, True])
def test_a_contact_receipt_alone_keeps_a_round_payment_out_of_weekly_assignments(settings, paired):
    item = _unit("powerclassifieddata", 2)
    events = [*_collected(_loot())[:-1], _micro("09:07:59", item)]
    if paired:
        events.append(_generic("09:07:59", item))
    _load(settings, [*events, _merits(25, "09:08:00", 3300, 6420)])
    with closing(db.connect(settings.db_path)) as conn:
        assert _recap(conn)["activity"]["totals"]["merits"] == {"acquisition": 6420}


@pytest.mark.parametrize("event", ["LoadGame", "NewCommander", "ClearSavedGame"])
def test_a_commander_boundary_retires_personal_previews_and_cached_signatures(settings, monkeypatch, event):
    from dataclasses import replace

    from emerit.app.engine import AppEngine, RecapSuperseded
    from emerit.journal import identity
    from emerit.records import EventRow

    _load(settings, _trip())
    settings = replace(settings, offline_mode=False, jobs_enabled=False)
    engine = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False)
    names = iter(["First", "Second"])
    monkeypatch.setattr(identity, "commander_name", lambda _folder: next(names))
    monkeypatch.setattr(engine, "_post_manual_message", lambda *args: pytest.fail("stale send"))
    try:
        assert engine.commander_name() == "First"
        generation = engine.recap_generation()
        engine._on_fleet_committed([EventRow(123, 123, "2026-09-25T10:00:00Z", event, None, None, None, None, "{}")])
        assert engine.recap_generation() > generation
        assert engine.commander_name() == "Second"
        with pytest.raises(RecapSuperseded):
            engine.share_send(
                "activity_powerplay", {}, expected_generation=generation, expected_route_revision="a" * 64
            )
    finally:
        engine.stop()


def test_paired_contact_records_and_overlapping_payouts_are_not_transport(settings):
    import json

    classified = _unit("powerclassifieddata", 2)
    item = _unit("powercomputer", 1, "Item")
    last = _unit("powerresearchdata")
    events = _collected(classified, item, last)
    for event in events:
        if event["event"] in ("Disembark", "Embark"):
            event.pop("StationType")
            event["OnStation"] = False
    events.insert(-6, _ev(25, "09:02:29", "CollectItems", Name="powercomputer", Count=1, Type="Item", Stolen=True))
    # The locker can report its pre-boarding contents during the walk, and the
    # actual transfer several seconds after boarding.
    events.insert(-4, _locker("09:03:00"))
    events.insert(-3, _locker("09:04:08", items=[item], data=[classified, last]))
    _load(
        settings,
        [
            *events[:-1],
            _ev(
                25,
                "09:07:41",
                "Disembark",
                SystemAddress=202,
                OnPlanet=False,
                OnStation=True,
                BodyID=1,
                StationType="Orbis",
            ),
            _micro("09:08:00", classified),
            _generic("09:08:00", classified),
            _merits(25, "09:08:01", 765, 3885),
            _micro("09:08:09", item),
            _generic("09:08:09", item),
            _micro("09:08:10", last),
            _generic("09:08:10", last),
            _merits(25, "09:08:10", 120, 4005),
            _merits(25, "09:08:11", 400, 4405),
            _locker("09:08:25"),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 4405}
        assert [x.selected for x in result["origins"]] == [101, 101, 101]
        assert all(x.automatic for x in result["origins"])
        assert [x["merits"] for x in _trail(conn, 101)] == [765, 120, 400]
        assert not _trail(conn, 202)
        received = [
            json.loads(r[0])
            for r in conn.execute(
                "SELECT payload FROM journal_events WHERE event='DeliverPowerMicroResources' ORDER BY line_no"
            )
        ]
        assert len(received) == 3
        assert all("MarketID" not in row and "Private text" not in str(row) for row in received)


@pytest.mark.parametrize("record", ["both", "specific", "generic", "reverse"])
def test_typed_receipt_picks_only_the_matching_resource(settings, record):
    events = _several_pickups()
    resource = _unit("powersecurity", 2, "Item")
    receipt = _micro("09:07:59", resource)
    other = _generic("09:07:59", resource)
    pair = {"both": [receipt, other], "specific": [receipt], "generic": [other], "reverse": [other, receipt]}[record]
    _load(settings, [*events[:-1], *pair, events[-1]])
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 3120, "undermining": 8400}
        assert result["origins"][0].automatic


@pytest.mark.parametrize("problem", ["excess", "contradiction", "invalid_total", "same_symbol"])
def test_unprovable_receipts_stay_unassigned(settings, problem):
    events = _several_pickups()
    if problem == "same_symbol":
        for ev in events:
            if ev["event"] == "BackpackChange" and ev["Added"][0]["Name"] == "powersecurity":
                ev["Added"] = [_loot()]
            if ev["event"] == "ShipLocker" and ev["Items"]:
                ev["Items"] = []
                ev["Data"] = [_loot(count=4)]
    item = _unit("powerclassifieddata", 4 if problem == "excess" else 1)
    receipt = _micro("09:07:59", item)
    other = _generic("09:07:59", item)
    if problem == "invalid_total":
        receipt["TotalCount"] = 2
    if problem == "contradiction":
        other["Type"] = "powersecurity"
    _load(settings, [*events[:-1], receipt, other, events[-1]])
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 3120, "other": 8400}
        assert result["origins"][0].selected is None


def test_main_game_login_keeps_the_provenance_of_unspent_items(settings):
    login = _login()
    resource = _unit("powerclassifieddata", 2)
    _sessions(
        settings,
        _collected(_loot())[:-3],
        [
            login[0],
            _ev(25, "09:00:01", "GameModeChange", GameMode="MainGame"),
            login[1],
            _locker("09:06:01", data=[resource]),
            _micro("09:08:00", resource),
            _generic("09:08:00", resource),
            _trip()[-1],
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        assert _recap(conn)["activity"]["totals"]["merits"] == {"acquisition": 8400}


def test_a_settlement_delivery_neither_selects_the_transport_ship_nor_records_freight(settings):
    from emerit import trials
    from emerit.storage import repo

    _load(
        settings,
        [
            *_trip()[:2],
            _ev(25, "09:02:00", "Loadout", Ship="type9", ShipID=11, CargoCapacity=550, Modules=[]),
            _ev(25, "09:02:20", "PowerplayDeliver", Power=ALD, Type="power_supplies", Count=8),
            _merits(25, "09:02:21", 40, 40),
            *_trip()[-3:-1],
            _ev(25, "09:07:45", "Loadout", Ship="anaconda", ShipID=12, CargoCapacity=64, Modules=[]),
            _generic("09:08:00", _unit("powerresearchdata", 3)),
            _merits(25, "09:08:01", 1500, 1540),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        trials.rebuild(conn, settings, RULES)
        assert repo.fleet(conn).transport.capacity == 550
        drops = [r["count"] for r in repo.loop_events(conn) if r["event"] == "PowerplayDeliver"]
        assert drops == [8]
        assert [x[0] for x in conn.execute("SELECT items FROM handins WHERE kind='power_delivery'")] == [8]
        assert not conn.execute("SELECT 1 FROM handins WHERE kind=?", (trials.ASSIGNMENT_KIND,)).fetchone()


def test_a_contact_receipt_does_not_consume_tonnes_or_break_a_rare_purchase():
    from tests.test_rare_local_notifications import _cargo_event, _derive, _route

    data = _route(gains=(80,))
    _cargo_event(data, 155, "PowerplayDeliver", Type="powerresearchdata", Count=3)
    result = _derive(data)
    assert result["lots"][0]["source_market_id"] == 31
    assert result["lots"][0]["purchase_event_id"] == next(
        row["event_id"] for row in data[0] if row["event"] == "MarketBuy"
    )


@pytest.mark.parametrize(
    "case", ["normal", "other_power", "left", "future", "invalid", "later_snapshot", "other_commander"]
)
def test_cycle_rank_follows_promotions_for_the_same_commander_and_power(settings, case):
    from emerit.app import views

    events = [
        _trip()[0],
        _ev(25, "09:01:00", "Powerplay", Power=ALD, Rank=8, Merits=430),
        _merits(25, "09:01:03", 200, 630),
    ]
    if case == "left":
        events.append(_ev(25, "09:02:00", "PowerplayLeave", Power=ALD))
    if case == "other_commander":
        events.append(_ev(25, "09:02:00", "LoadGame", FID="other"))
    update = _ev(25, "09:03:00", "PowerplayRank", Rank=9, Power=ALD)
    if case == "future":
        update["timestamp"] = "2026-09-25T18:00:00Z"
    if case == "invalid":
        update["Rank"] = True
    if case == "other_power":
        update["Power"] = "Aisling Duval"
    events.append(update)
    if case == "normal":
        events.append(_ev(25, "09:04:00", "PowerplayRank", Rank=10, Power=ALD))
    if case == "later_snapshot":
        events.append(_ev(25, "09:05:00", "Powerplay", Rank=11, Power=ALD, Merits=630))
    _load(settings, events)
    with closing(db.connect(settings.db_path)) as conn:
        result = views.cycle_view(conn, NOW, power=ALD)
        if case == "other_commander":
            assert result["rank"] is result["total_merits"] is None
        elif case == "left":
            assert result["rank"] != 9
        else:
            assert result["rank"] == {"normal": 10, "later_snapshot": 11}.get(case, 8)
            assert result["total_merits"] == 630


@pytest.mark.parametrize("with_collect", [False, True])
def test_a_known_contact_payment_without_a_pickup_cannot_be_charged_to_the_port(settings, with_collect):
    item = _unit("powerclassifieddata", 2)
    if with_collect:
        start = _collected(_loot())[:-3]
        start[1] = _jump(25, "09:01:00", "Survey", 101, ALD, "Fortified", "Location")
        start.append(_ev(25, "09:06:00", "Docked", SystemAddress=101, MarketID=22))
    else:
        start = _login()
    _load(
        settings,
        [
            *start,
            _micro("09:08:00", item),
            _generic("09:08:00", item),
            _merits(25, "09:08:01", 870, 3990 if with_collect else 870),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert not result.get("origins")
        if with_collect:
            assert result["activity"]["totals"]["merits"] == {"reinforcement": 3990}
        else:
            assert result["activity"]["totals"]["merits"] == {"other": 870}
            assert not result["activity"]["totals"]["cp"]
            assert not _trail(conn, 202)


def test_later_local_earnings_do_not_reopen_a_spent_typed_hand_in(settings):
    resource = _unit("powerclassifieddata", 2)
    events = _collected(_loot())
    _load(
        settings,
        [
            *events[:-1],
            _micro("09:07:59", resource),
            _generic("09:07:59", resource),
            events[-1],
            _locker("09:08:10"),
            _merits(25, "09:10:00", 17, 11537),
        ],
    )
    with closing(db.connect(settings.db_path)) as conn:
        result = _recap(conn)
        assert result["activity"]["totals"]["merits"] == {"acquisition": 11520, "reinforcement": 17}
        assert len(result["origins"]) == 1
