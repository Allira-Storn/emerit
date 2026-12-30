# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Body evidence keeps its own chronology and never stands in for a survey."""

import json
import sqlite3
import threading
import zlib
from types import SimpleNamespace

import pytest

from emerit import candidates, ground, observations
from emerit.app.engine import AppEngine
from emerit.eddn.listener import EddnListener
from emerit.eddn.normalize import SCHEMA_BODY_SIGNALS, SCHEMA_JOURNAL, Deduper, normalize_eddn
from emerit.sources import spansh
from emerit.storage import db, repo, schema
from tests.test_eddn_normalize import RECEIVED, _msg

ADDRESS, SYSTEM, BODY = 445566, "Test Shore", "Test Shore 1"
OLD, SCAN, SIGNAL = ("2026-09-14T19:34:3" + str(second) + "Z" for second in (1, 4, 9))
IDENTITY = dict(SystemAddress=ADDRESS, StarSystem=SYSTEM, StarPos=[10, 4, -5], BodyID=1, BodyName=BODY)
SCAN_MESSAGE = dict(
    IDENTITY,
    timestamp=SCAN,
    event="Scan",
    PlanetClass="Rocky body",
    Landable=True,
    Volcanism="major metallic magma volcanism",
)
MINING = observations.PLANETARY_MINING_SIGNAL
FSS = dict(IDENTITY, timestamp=SIGNAL, event="FSSBodySignals", Signals=[dict(Type=MINING, Count=4)])


def apply(conn, settings, *events):
    with db.write_transaction(conn):
        for event in events:
            repo.apply_many(
                conn,
                observations.ops_from_journal_event(
                    event, source="journal", gateway_at=None, settings=settings, enforce_scope=False
                ),
            )


def dump(conn, settings, **fields):
    body = dict(bodyId=1, name=BODY, type="Planet", subType="Rocky body", isLandable=True, **fields)
    with db.write_transaction(conn):
        repo.apply_many(
            conn, spansh.dump_ops(dict(id64=ADDRESS, name=SYSTEM, bodies=[body]), settings, snapshot_at=SIGNAL)
        )


def view(settings):
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    try:
        return engine.ground_view(ADDRESS)
    finally:
        engine.stop()


@pytest.mark.parametrize(
    ("raw", "scan", "expected"),
    [
        (None, True, None),
        ("", False, None),
        ("  ", True, None),
        ("", True, ("none", None, SCAN)),
        ("No volcanism", False, ("none", None, SCAN)),
        ("Minor Metallic Magma", False, ("metallic_magma", "minor", SCAN)),
        ("Major Metallic Magma Volcanism", True, ("metallic_magma", "major", SCAN)),
        ("unknown magma", True, None),
        (False, False, None),
    ],
)
def test_explicit_none_is_distinct_from_unknown(raw, scan, expected):
    assert ground.volcanism_reading(raw, SCAN, scan=scan) == expected


def test_survey_requires_a_compatible_explicit_geology_and_signals(settings, conn):
    apply(
        conn,
        settings,
        FSS,
        SCAN_MESSAGE,
        dict(SCAN_MESSAGE, timestamp=OLD, Landable=False, PlanetClass="Icy body", Volcanism=""),
        dict(FSS, timestamp=OLD, Signals=[dict(Type=MINING, Count=1)]),
    )
    dump(conn, settings, volcanismType="No volcanism", signals={"signals": {MINING: 2}})
    (body,) = view(settings)["bodies"]
    assert body["locations"] == 4 and body["class"] == "rocky"
    assert body["signals"] == {"observed_at": SIGNAL, "source": "journal"}
    assert body["volcanism"] == dict(kind="metallic_magma", intensity="major", observed_at=SCAN, source="journal")
    assert body["survey"]["commodity"] == "monazite"
    assert body["seen"] == [] and not candidates.ground_seen_by_body(conn, ADDRESS)
    assert not repo.ground_spots(conn, ADDRESS)
    apply(conn, settings, dict(SCAN_MESSAGE, timestamp=SIGNAL, Volcanism=""))
    (body,) = view(settings)["bodies"]
    assert body["volcanism"]["kind"] == "none" and "survey" not in body


def test_spansh_field_time_and_zero_are_independent(settings, conn):
    dump(
        conn,
        settings,
        volcanismType="Metallic Magma",
        updateTime=SIGNAL,
        timestamps={"volcanismType": OLD},
        signals={"signals": {MINING: 0}, "updateTime": SCAN},
    )
    dump(conn, settings, updateTime=SIGNAL, volcanismType=None, signals={"signals": {MINING: 2}, "updateTime": OLD})
    (body,) = view(settings)["others"]
    assert body["volcanism"]["observed_at"] == OLD
    assert body["signals"] == {"observed_at": SCAN, "source": "spansh"}
    assert body["locations"] == 0 and "survey" not in body
    apply(conn, settings, FSS)
    (body,) = view(settings)["bodies"]
    assert body["volcanism"]["observed_at"] == OLD and "survey" in body
    apply(conn, settings, dict(FSS, timestamp="2026-09-14T19:34:41Z", Signals=[dict(Type=MINING, Count=0)]))
    (body,) = view(settings)["others"]
    assert body["locations"] == 0 and "survey" not in body


def test_undated_spansh_reading_never_borrows_a_download_date(settings, conn):
    dump(conn, settings, volcanismType="Metallic Magma", signals={"signals": {MINING: 8}})
    (body,) = view(settings)["bodies"]
    assert body["volcanism"]["observed_at"] is None and body["signals"]["observed_at"] is None
    apply(conn, settings, dict(SCAN_MESSAGE, Landable=False), FSS)
    (body,) = view(settings)["bodies"]
    assert body["locations"] == 4 and "survey" not in body


@pytest.mark.parametrize(("ref", "event"), [(SCHEMA_BODY_SIGNALS, FSS), (SCHEMA_JOURNAL, SCAN_MESSAGE)])
def test_eddn_same_second_different_bodies(settings, conn, ref, event):
    deduper = Deduper()
    for number in (1, 2):
        payload = _msg(ref, dict(event, BodyID=number, BodyName=f"{SYSTEM} {number}"))
        result = normalize_eddn(payload, RECEIVED, settings, deduper)
        assert result.kept and result.ops
        with db.write_transaction(conn):
            repo.apply_many(conn, result.ops)
        assert normalize_eddn(payload, RECEIVED, settings, deduper).dropped == "duplicate"
    assert conn.execute("SELECT COUNT(*) FROM bodies").fetchone()[0] == 2


def test_unnamed_signal_joins_later_scan_and_respects_scope(settings, conn):
    def receive(payload):
        return normalize_eddn(_msg(SCHEMA_BODY_SIGNALS, payload), RECEIVED, settings, Deduper())

    for bad in (
        dict(BodyID=True),
        dict(StarPos=[0, 1]),
        dict(Signals=[dict(Type=MINING, Count=-2)]),
        dict(event="MarketBuy"),
        dict(SystemAddress=2**65),
        dict(Signals=[None]),
    ):
        assert receive(dict(FSS, **bad)).dropped == "malformed"
    assert receive(dict(FSS, StarPos=[1000000, 0, 0])).dropped == "scope"
    assert not receive(dict(FSS, Signals=[dict(Type="geology", Count=4)])).ops
    unnamed = dict(FSS)
    del unnamed["BodyName"]
    with db.write_transaction(conn):
        repo.apply_many(conn, receive(unnamed).ops)
    apply(conn, settings, SCAN_MESSAGE)
    (body,) = view(settings)["bodies"]
    assert body["signals"]["source"] == "eddn" and body["name"] == BODY


def test_release_only_committed_eddn_surveys_to_the_periodic_refresh(settings, conn):
    callbacks = []

    def submit(ops, *, timeout, on_committed):
        assert timeout == 0
        callbacks.append(on_committed)
        return SimpleNamespace(accepted=True)

    engine = AppEngine(settings, enable_eddn=False, enable_journal=False)
    try:
        listener = EddnListener(
            settings,
            SimpleNamespace(submit_many_receipt=submit),
            threading.Event(),
            rare_data_begin=lambda *a, **kw: pytest.fail("unrelated rare input"),
            body_committed=engine._eddn_body_committed,
        )
        for ref, event in ((SCHEMA_BODY_SIGNALS, FSS), (SCHEMA_JOURNAL, SCAN_MESSAGE)):
            listener.process_message(zlib.compress(json.dumps(_msg(ref, event)).encode()))
        assert len(callbacks) == 2 and not engine.take_body_changes()
        for callback in callbacks:
            callback()
        assert engine.take_body_changes() == {ADDRESS} and not engine.take_body_changes()
    finally:
        engine.stop()


def test_v80_migration_preserves_counts_without_inventing_dates(monkeypatch):
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(schema, "SCHEMA_VERSION", 80)
            schema.initialize(conn)
        with db.write_transaction(conn):
            conn.execute(
                "INSERT INTO bodies(system_address,body_id,body_name,mining_locations,observed_at,source)"
                " VALUES(?,1,?,4,?,'journal')",
                (ADDRESS, BODY, SCAN),
            )
        with monkeypatch.context() as patch:
            patch.setattr(schema, "SCHEMA_VERSION", 81)
            schema.initialize(conn)
        schema.migrate_v81(conn)
        schema.initialize(conn)
        assert conn.execute(
            "SELECT mining_locations,mining_locations_at,mining_locations_source,body_description_at FROM bodies"
        ).fetchone() == (4, None, None, None)
        assert not conn.execute("SELECT * FROM body_volcanism").fetchall()
    finally:
        conn.close()
