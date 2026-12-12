# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Incremental and full rankings must produce identical ordered native rows."""

import json
import sys
from datetime import timedelta

import pytest

from emerit import candidates
from emerit.app import ranking_checkpoint
from emerit.storage import db
from tests.test_acquisition_mining import SUPPORT, TARGET, _acquisition_world
from tests.test_candidates import _market, _res, _station, _system

pytest_plugins = ("tests.test_ship_roles_engine",)


def _seed(engine):
    writer = engine._connection()
    with db.write_transaction(writer):
        for address, price in ((901, 200000), (902, 180000), (903, 170000)):
            _system(writer, address, f"Test {address}", "Edmund Mahon", "Fortified", address - 900)
            _res(writer, address, "res_hazardous", "eddn", 3)
            _station(writer, address, address, f"Port {address}", "L")
            _market(writer, address, "platinum", price, 2000, 3)
    engine._job_role_context()
    engine._job_candidates()
    assert len(engine._ranking_baseline.rows) == 3
    return writer


def _rows(conn):
    return [
        tuple(row)[2:]
        for row in conn.execute(
            "SELECT * FROM candidates WHERE run_id=(SELECT MAX(run_id) FROM candidate_runs) ORDER BY rank"
        )
    ]


def _count(monkeypatch):
    seen = []
    evaluate = candidates.evaluate_system

    def counted(conn, address, *args, **kwargs):
        seen.append(address)
        return evaluate(conn, address, *args, **kwargs)

    monkeypatch.setattr(candidates, "evaluate_system", counted)
    return seen


def test_price_change_only_scores_its_destination_and_matches_fresh_run(owner, monkeypatch):
    engine, _, _ = owner
    conn = _seed(engine)
    with db.write_transaction(conn):
        # A previously losing quote takes the lead.
        _station(conn, 994, 903, "Other buyer", "L")
        _market(conn, 994, "platinum", 340000, 9000, 1)
    seen = _count(monkeypatch)
    engine._job_candidates()
    assert seen == [903]
    incremental = _rows(conn)
    engine._ranking_baseline = None
    engine._job_candidates()
    assert set(seen[1:]) == {901, 902, 903}
    assert _rows(conn) == incremental


def test_edited_or_deleted_previous_row_is_recalculated(owner, monkeypatch):
    engine, _, _ = owner
    conn = _seed(engine)
    with db.write_transaction(conn):
        conn.execute("DELETE FROM candidates WHERE system_address=901")
        conn.execute("UPDATE candidates SET score=score+1500 WHERE system_address=902")
    seen = _count(monkeypatch)
    engine._job_candidates()
    assert set(seen) == {901, 902}
    assert len(_rows(conn)) == 3


def test_global_inputs_and_backwards_time_discard_previous_scores(owner, monkeypatch):
    engine, _, _ = owner
    conn = _seed(engine)
    seen = _count(monkeypatch)
    with db.write_transaction(conn):
        conn.execute("INSERT INTO meta(key,value) VALUES ('powerplay:refresh-test','changed')")
    engine._job_candidates()
    assert set(seen) == {901, 902, 903}
    seen.clear()
    earlier = engine.clock() - timedelta(hours=1)
    monkeypatch.setattr(engine, "clock", lambda: earlier)
    engine._job_candidates()
    assert set(seen) == {901, 902, 903}


def test_cancelled_refresh_keeps_the_committed_baseline(owner, monkeypatch):
    engine, _, _ = owner
    conn = _seed(engine)
    baseline = engine._ranking_baseline
    with db.write_transaction(conn):
        conn.execute("UPDATE market_observations SET sell_price=250000 WHERE market_id=901")
    seen = _count(monkeypatch)
    original = candidates._IncrementalRanking.finish

    def interrupted(*args, **kwargs):
        raise RuntimeError("interrupted test capture")

    monkeypatch.setattr(candidates._IncrementalRanking, "finish", interrupted)
    with pytest.raises(RuntimeError, match="interrupted test capture"):
        engine._job_candidates()
    assert engine._ranking_baseline is baseline
    monkeypatch.setattr(candidates._IncrementalRanking, "finish", original)
    engine._job_candidates()
    assert seen == [901, 901]
    assert json.loads(_rows(conn)[0][-1])


def test_market_committed_during_capture_is_seen_on_the_next_refresh(owner, monkeypatch):
    engine, settings, _ = owner
    conn = _seed(engine)
    with db.write_transaction(conn):
        conn.execute("UPDATE market_observations SET sell_price=250000 WHERE market_id=901")
    evaluated = []
    native = candidates.evaluate_system

    def while_reading(source, address, *args, **kwargs):
        if not evaluated:
            external = db.connect(settings.db_path)
            try:
                with db.write_transaction(external):
                    external.execute("UPDATE market_observations SET sell_price=320000 WHERE market_id=902")
            finally:
                external.close()
        evaluated.append(address)
        return native(source, address, *args, **kwargs)

    monkeypatch.setattr(candidates, "evaluate_system", while_reading)
    engine._job_candidates()
    assert evaluated == [901]
    engine._job_candidates()
    assert evaluated == [901, 902]
    incremental = _rows(conn)
    engine._ranking_baseline = None
    engine._job_candidates()
    assert _rows(conn) == incremental


def test_changed_support_recalculates_its_distant_buyer(owner, monkeypatch):
    engine, _, _ = owner
    conn = engine._connection()
    with db.write_transaction(conn):
        _acquisition_world(conn)
        _res(conn, TARGET, "res_hazardous", "eddn", 3)
        _system(conn, 99901, "Unrelated destination", None, None, 1000)
        _res(conn, 99901, "res_hazardous", "eddn", 3)
    engine._job_role_context()
    engine._job_candidates()
    assert TARGET in engine._ranking_baseline.rows
    with db.write_transaction(conn):
        conn.execute("DELETE FROM ring_signals WHERE system_address=?", (SUPPORT,))
    seen = _count(monkeypatch)
    engine._job_candidates()
    assert TARGET in seen and 99901 not in seen
    incremental = _rows(conn)
    engine._ranking_baseline = None
    engine._job_candidates()
    assert _rows(conn) == incremental


def test_new_and_disappearing_destinations_follow_the_current_universe(owner, monkeypatch):
    engine, _, _ = owner
    conn = _seed(engine)
    with db.write_transaction(conn):
        conn.execute("DELETE FROM signal_sightings WHERE system_address=901")
        conn.execute("DELETE FROM stations WHERE system_address=901")
        _system(conn, 904, "New destination", None, None, 150)
        _res(conn, 904, "res_hazardous", "eddn", 3)
    seen = _count(monkeypatch)
    engine._job_candidates()
    assert seen == [904]
    assert set(engine._ranking_baseline.rows) == {902, 903, 904}
    incremental = _rows(conn)
    engine._ranking_baseline = None
    engine._job_candidates()
    assert _rows(conn) == incremental


def test_combat_ranking_reuses_unaffected_targets_and_tracks_population(owner, monkeypatch):
    engine, _, _ = owner
    conn = engine._connection()
    with db.write_transaction(conn):
        for address in (901, 902, 903):
            _system(conn, address, f"Combat {address}", "Edmund Mahon", "Fortified", address - 900)
        conn.execute("UPDATE systems SET population=1000 WHERE system_address IN (901,902)")
    engine._job_role_context()
    engine.set_activities({"power_kills", "commit_crimes"})
    assert engine.flush_writes()
    engine._job_candidates()
    assert set(engine._ranking_baseline.rows) == {901, 902}
    with db.write_transaction(conn):
        conn.execute("UPDATE systems SET population=0 WHERE system_address=901")
        conn.execute("UPDATE systems SET population=3000 WHERE system_address=903")
    seen = _count(monkeypatch)
    engine._job_candidates()
    assert seen == [903]
    assert set(engine._ranking_baseline.rows) == {902, 903}
    incremental = _rows(conn)
    engine._ranking_baseline = None
    engine._job_candidates()
    assert _rows(conn) == incremental


def test_refresh_notices_when_a_hunting_destination_also_qualifies_for_mining(owner, monkeypatch):
    engine, settings, _ = owner
    conn = engine._connection()
    with db.write_transaction(conn):
        _system(conn, 901, "Nearby", settings.power, "Fortified", 8.0)
        conn.execute("UPDATE systems SET population=1000 WHERE system_address=901")
    engine._job_role_context()
    engine._job_candidates()
    assert set(engine._ranking_baseline.rows) == {901}
    seen = _count(monkeypatch)
    # A distant support can change admission without any local revision.
    monkeypatch.setattr(candidates, "_universe", lambda *args, **kwargs: {901: "Nearby"})
    engine._job_candidates()
    assert seen == [901]
    with_mining = _rows(conn)
    assert any(item["key"] == candidates.MINING_ACTIVITY for item in json.loads(with_mining[0][-1])["activity_scores"])
    engine._job_candidates()
    assert seen == [901] and _rows(conn) == with_mining


def test_navigation_and_unread_galactic_mean_preserve_scores(owner, monkeypatch):
    engine, _, _ = owner
    conn = _seed(engine)
    with db.write_transaction(conn):
        conn.execute("INSERT INTO meta VALUES ('ui:pinned_systems','[]')")
        conn.execute("INSERT INTO commodity_means VALUES ('synthetic_ore',120000,'2026-09-10')")
    seen = _count(monkeypatch)
    engine._job_candidates()
    assert not seen


def test_legacy_binary_preference_is_a_stable_input(owner, monkeypatch):
    engine, _, _ = owner
    with db.write_transaction(conn := engine._connection()):
        conn.execute("INSERT INTO meta VALUES ('squadron:opaque_legacy', ?)", (b"\x00legacy",))
    _seed(engine)
    seen = _count(monkeypatch)
    engine._job_candidates()
    assert not seen


@pytest.mark.skipif(sys.platform != "win32", reason="Windows profile receipt")
@pytest.mark.parametrize("damaged", (False, True))
def test_restart_checks_profile_receipt_then_recalculates_changed_rows(owner, monkeypatch, damaged):
    former, settings, _ = owner
    conn = _seed(former)
    path = settings.db_path.with_name(ranking_checkpoint._NAME)
    assert path.is_file()
    if damaged:
        body = path.read_bytes()
        path.write_bytes(bytes([body[0] ^ 1]) + body[1:])
    with db.write_transaction(conn):
        conn.execute("UPDATE market_observations SET sell_price=350000 WHERE market_id=901")
    former._close_job_writer()
    restored = type(former)(
        settings, enable_journal=False, enable_eddn=False, clock=former.clock, background_writes=False
    )
    try:
        restored._job_role_context()
        seen = _count(monkeypatch)
        restored._job_candidates()
        assert set(seen) == ({901, 902, 903} if damaged else {901})
        actual = _rows(restored._connection())
        restored._ranking_baseline = None
        restored._job_candidates()
        assert _rows(restored._connection()) == actual
    finally:
        restored._close_job_writer()
