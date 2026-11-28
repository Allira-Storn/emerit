# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic adversarial evidence, actual indexed reads and calibration limits."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
import zlib
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit import market_facts as facts
from emerit.config import Settings
from emerit.journal.market_snapshot import rarity_items, snapshot_ops
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.records import MarketSnapshot
from emerit.storage import db, repo

STAMP = "2026-02-17T09:00:07Z"


@pytest.fixture(autouse=True)
def frozen_p0(monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 2, 17, 12, tzinfo=UTC).astimezone(tz) if tz else cls(2026, 2, 17, 12)

    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit") and module is not None:
            if getattr(module, "datetime", None) is datetime:
                monkeypatch.setattr(module, "datetime", Frozen)
            if callable(getattr(module, "now_iso", None)):
                monkeypatch.setattr(module, "now_iso", lambda: "2026-02-17T12:00:00Z")


@pytest.fixture
def settings(tmp_path, frozen_p0):
    return Settings(
        journal_dir=tmp_path / "synthetic_journals",
        data_dir=tmp_path / "synthetic_data",
        power="Arissa Lavigny-Duval",
        eddn_enabled=False,
        offline_mode=True,
        update_check=False,
        jobs_enabled=False,
        journal_backfill=False,
    )


def sale(event_id=1, *, market_id=31000001, sold_at=STAMP, commodity="tea", merits=13):
    return facts.MarketSaleFact(
        event_id,
        sold_at,
        market_id,
        11000001,
        commodity,
        "Invented Port System",
        "reinforcement",
        7,
        7280,
        1000,
        0.04,
        merits,
        100 + event_id if merits is not None else None,
        None,
    )


def capture(conn, rare=True, *, stamp="2026-02-17T09:00:02Z", market_id=31000001, items=None, noise=""):
    data = {
        "MarketID": market_id,
        "timestamp": stamp,
        "Items": items if items is not None else [{"Name": "$tea_name;", "Rare": rare}],
        "noise": noise,
    }
    raw = json.dumps(data, separators=(",", ":")).encode()
    conn.execute("BEGIN IMMEDIATE")
    for operation, arguments in snapshot_ops(raw, data, "synthetic:P0-test", None):
        operation(conn, *arguments)
    conn.execute("COMMIT")
    return conn.execute(
        "SELECT snapshot_id FROM market_snapshots WHERE sha256 = ?", (hashlib.sha256(raw).hexdigest(),)
    ).fetchone()[0]


def read(conn, sales=None, **limits):
    reader = facts.MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
    resolved = reader.resolve_many(sales or [sale()], budget=replace(facts.RarityBudget(), **limits))
    return reader, resolved


def test_rules_can_read_the_dated_sale_after_a_rates_only_preview(conn, settings, monkeypatch):
    from contextlib import closing

    from emerit import score
    from emerit.app.guide_readers import GuideReaders
    from emerit.rules import load_rules

    ref = capture(conn)
    monkeypatch.setattr(score, "_native_market_sales", lambda rows: [sale()])
    rules = load_rules()

    def ordinary():
        return db.connect_readonly(settings.db_path)

    with closing(GuideReaders()) as readers:
        with readers.open(settings.db_path, ordinary, preview=True) as reader, repo.fleet_read_snapshot(reader):
            rates = score.calibrate(reader, rules, include_market_facts=False)
            assert not rates.market_sale_facts
        with readers.open(settings.db_path, ordinary, preview=False) as reader, repo.fleet_read_snapshot(reader):
            complete = score.calibrate(reader, rules)

    (fact,) = complete.market_sale_facts
    assert fact.rarity.value is True and fact.rarity.snapshot_ids == (ref,)
    assert rates == replace(complete, market_sale_facts=())


def test_sheet_detail_retries_an_unreadable_capture_even_with_an_explicit_neighbor(conn, settings, monkeypatch):
    from contextlib import closing

    from emerit import score
    from emerit.app.guide_readers import GuideReaders
    from emerit.rules import load_rules

    first = capture(conn)
    capture(conn, stamp="2026-02-17T09:00:12Z")
    monkeypatch.setattr(score, "_native_market_sales", lambda rows: [sale()])
    open_payload = repo.MarketSnapshotSource.open_payload
    fail = True

    def intermittent(source, snapshot_id):
        if snapshot_id == first and fail:
            raise ValueError("temporarily unavailable")
        return open_payload(source, snapshot_id)

    monkeypatch.setattr(repo.MarketSnapshotSource, "open_payload", intermittent)
    rules = load_rules()
    with closing(GuideReaders()) as readers:

        def observed(preview):
            with (
                readers.open(
                    settings.db_path, lambda: db.connect_readonly(settings.db_path), preview=preview
                ) as reader,
                repo.fleet_read_snapshot(reader),
            ):
                return score.calibrate(reader, rules).market_sale_facts[0].rarity

        partial = observed(True)
        assert partial.status == "explicit" and any(obs.reason == "unreadable_payload" for obs in partial.observations)
        fail = False
        assert [obs.status for obs in observed(False).observations] == ["explicit", "explicit"]


@pytest.mark.parametrize(
    "value,status",
    [
        (True, "explicit"),
        (False, "explicit"),
        (None, "invalid"),
        (0, "invalid"),
        (1, "invalid"),
        ("true", "invalid"),
        ([], "invalid"),
    ],
)
def test_strict_flags_ignore_localized_and_price_fields(value, status):
    projected = rarity_items(
        {
            "Items": [
                {"Name": "$tea_name;", "Name_Localised": "Rare Gold", "Rare": value, "Stock": 0, "SellPrice": 999999}
            ]
        }
    )
    assert projected["tea"] == facts.RarityItemResult(value if type(value) is bool else None, status)
    with pytest.raises(TypeError):
        projected["tea"] = facts.RarityItemResult(True, "explicit")
    assert rarity_items({"Items": [{"Name": "tea"}]})["tea"].status == "missing"
    assert rarity_items({"Items": [{"Name_Localised": "tea", "Rare": True}, {"Name": "", "Rare": True}]}) == {}


def test_canonical_duplicates_conflict_and_invalid_shapes():
    for values in [(True, False), (False, True), (True, False, True)]:
        result = rarity_items(
            {
                "Items": [
                    {"Name": name, "Rare": value}
                    for name, value in zip(["tea", "$tea_name;", "TEA"], values, strict=False)
                ]
            }
        )["tea"]
        assert result.status == "conflict" and result.conflicting_values == (False, True)
    for shape in [None, [], {}, {"Items": {}}, {"Items": None}]:
        with pytest.raises(ValueError):
            rarity_items(shape)


@pytest.mark.parametrize(
    "before,after,status,value,relation",
    [
        (True, None, "explicit", True, "at_or_before"),
        (None, True, "explicit", True, "after"),
        (False, False, "explicit", False, "at_or_before"),
        (True, False, "conflict", None, "unavailable"),
    ],
)
def test_two_neighbors_keep_dates_values_and_after_uncertainty(conn, before, after, status, value, relation):
    if before is not None:
        capture(conn, before)
    if after is not None:
        capture(conn, after, stamp="2026-02-17T09:00:09Z")
    reader, resolved = read(conn)
    evidence = resolved[0].rarity
    assert (evidence.status, evidence.value, evidence.relation) == (status, value, relation)
    assert len(evidence.observations) == int(before is not None) + int(after is not None)
    assert reader.usage.payloads == reader.usage.parses == len(evidence.observations)
    assert resolved[0].merits == 13


def test_equal_instant_and_missing_nearest_do_not_search_farther(conn):
    capture(conn, True, stamp=STAMP)
    assert read(conn)[1][0].rarity.relation == "at_or_before"
    capture(conn, True, stamp="2026-02-17T08:00:00Z")
    capture(conn, items=[], stamp="2026-02-17T09:00:08Z")
    evidence = read(conn, [sale(sold_at="2026-02-17T09:00:08Z")])[1][0].rarity
    assert evidence.value is None and evidence.status == "missing"
    assert len(evidence.snapshot_ids) == 1


def test_subsecond_reversal_is_invalid_and_day_only_has_no_anchor(conn):
    capture(conn, True, stamp="2026-02-17T09:00:07.900Z")
    reader, resolved = read(conn, [sale(sold_at="2026-02-17T09:00:07.100Z"), sale(2, sold_at="2026-02-17")])
    assert resolved[0].rarity.status == "invalid" and resolved[0].rarity.reason == "temporal_mismatch"
    assert resolved[0].rarity.observations[0].observed_at.endswith("07.900Z")
    assert resolved[1].rarity.status == "unavailable" and reader.usage.anchors == 1
    assert sum(s.merits for s in resolved) == 26


def test_simultaneous_group_conflict_and_fifth_capture_sentinel(conn):
    capture(conn, True, noise="a")
    capture(conn, False, noise="b")
    assert read(conn)[1][0].rarity.status == "conflict"
    for noise in "cde":
        capture(conn, True, noise=noise)
    reader, resolved = read(conn)
    assert resolved[0].rarity.status == "budget_exhausted"
    assert len(resolved[0].rarity.observations) == 5 and reader.usage.blob_opens == 0


def insert_payload(conn, payload, *, digest=None, market=31000001, captured="2026-02-17T09:00:02Z"):
    record = MarketSnapshot(
        market_id=market,
        station_name=None,
        star_system=None,
        station_type=None,
        captured_at=captured,
        file_mtime=None,
        sha256=digest or hashlib.sha256(payload).hexdigest(),
        item_count=1,
        payload_zlib=payload,
        trigger="synthetic:corrupt",
    )
    conn.execute("BEGIN IMMEDIATE")
    repo.insert_market_snapshot(conn, record)
    conn.execute("COMMIT")


@pytest.mark.parametrize(
    "kind", ["truncated", "trailing", "hash", "utf8", "duplicate", "market", "date", "items", "nonfinite", "deep"]
)
def test_integrity_failures_preserve_sale_and_gain(conn, kind):
    raw = b'{"MarketID":31000001,"timestamp":"2026-02-17T09:00:02Z","Items":[{"Name":"tea","Rare":true}]}'
    if kind == "utf8":
        raw = b"\xff"
    if kind == "duplicate":
        raw = raw.replace(b'"Rare":true', b'"Rare":true,"Rare":false')
    if kind == "market":
        raw = raw.replace(b"31000001", b"31000002")
    if kind == "date":
        raw = raw.replace(b"09:00:02", b"09:00:03")
    if kind == "items":
        raw = raw.replace(b'[{"Name":"tea","Rare":true}]', b"{}")
    if kind == "nonfinite":
        raw = raw.replace(b'"Rare":true', b'"Rare":true,"irrelevant":NaN')
    if kind == "deep":
        raw = b"[" * 2000 + b"0" + b"]" * 2000
    compressed = zlib.compress(raw)
    if kind == "truncated":
        compressed = compressed[:-2]
    if kind == "trailing":
        compressed += zlib.compress(b"extra")
    insert_payload(conn, compressed, digest="0" * 64 if kind == "hash" else hashlib.sha256(raw).hexdigest())
    reader, resolved = read(conn)
    assert resolved[0].rarity.status == "invalid" and resolved[0].rarity.value is None
    assert replace(resolved[0], rarity=facts.MarketRarityEvidence()) == sale()
    assert reader.usage.blob_opens == 1


def test_bom_and_offset_timestamp_are_admitted(conn):
    raw = b'\xef\xbb\xbf{"MarketID":31000001,"timestamp":"2026-02-17T10:00:02+01:00","Items":[{"Name":"tea","Rare":true}]}'
    insert_payload(conn, zlib.compress(raw), digest=hashlib.sha256(raw).hexdigest())
    assert read(conn)[1][0].rarity.value is True


def test_indexed_metadata_only_queries_and_no_io_after_assembly(conn):
    capture(conn, True)
    capture(conn, True, stamp="2026-02-17T09:00:08Z")
    for sql in [repo.MARKET_SNAPSHOT_BEFORE, repo.MARKET_SNAPSHOT_AFTER, repo.MARKET_SNAPSHOT_GROUP]:
        plan = conn.execute("EXPLAIN QUERY PLAN " + sql, (31000001, STAMP)).fetchall()
        assert any(
            "SEARCH market_snapshots USING INDEX ix_market_snapshots_market" in row[3]
            or "SEARCH market_snapshots USING COVERING INDEX ix_market_snapshots_market" in row[3]
            for row in plan
        )
    statements = []
    conn.set_trace_callback(statements.append)
    reader, resolved = read(conn)
    assert len(statements) == 4
    assert all("payload_zlib" not in sql or "length(payload_zlib)" in sql for sql in statements)
    assert reader.usage.blob_opens == reader.usage.decompressions == reader.usage.parses == 2
    before = list(statements), replace(reader.usage)
    facts.group_market_sales(resolved)
    assert before == (statements, reader.usage)
    conn.set_trace_callback(None)


class SizedBytes(io.BytesIO):
    def __len__(self):
        return len(self.getbuffer())


class SyntheticSource:
    def __init__(self):
        self.groups = {}
        self.payloads = {}
        self.opened = []
        self.neighbor_calls = []

    def add(self, identity, market, stamp, raw):
        payload = zlib.compress(raw)
        ref = facts.SnapshotReference(
            identity, market, iso_utc(parse_timestamp(stamp)), hashlib.sha256(raw).hexdigest(), len(payload)
        )
        self.payloads[identity] = payload
        self.groups[market] = ((ref,), ())
        return ref

    def neighbors(self, market_id, sold_at):
        self.neighbor_calls.append((market_id, sold_at))
        return self.groups.get(market_id, ((), ()))

    def open_payload(self, identity):
        self.opened.append(identity)
        return SizedBytes(self.payloads[identity])


def synthetic_raw(market, padding=0):
    return json.dumps(
        {
            "MarketID": market,
            "timestamp": "2026-02-17T09:00:02Z",
            "Items": [{"Name": "tea", "Rare": True}],
            "padding": "x" * padding,
        }
    ).encode()


def test_actual_257_anchors_are_deterministic_and_do_not_truncate_sales():
    source = SyntheticSource()
    sales = [sale(i, market_id=i) for i in range(1, 258)]
    reader = facts.MarketRarityReader(source, rarity_items)
    resolved = reader.resolve_many(sales)
    assert reader.usage.anchors == len(source.neighbor_calls) == 256
    assert len(resolved) == 257 and resolved[0].rarity.reason == "anchor_limit"
    assert sum(s.merits for s in resolved) == 257 * 13


def test_actual_129_payload_limit_lru64_and_compact_reused_keys():
    source = SyntheticSource()
    sales = []
    for i in range(1, 130):
        source.add(i, i, "2026-02-17T09:00:02Z", synthetic_raw(i))
        sales.extend([sale(i, market_id=i), sale(i + 1000, market_id=i)])
    reader = facts.MarketRarityReader(source, rarity_items)
    resolved = reader.resolve_many(sales)
    assert reader.usage.payloads == reader.usage.parses == len(source.opened) == 128
    assert reader.usage.peak_cached_maps == 64
    assert len(resolved) == 258 and sum(s.rarity.status == "explicit" for s in resolved) == 256
    assert resolved[0].rarity.status == "budget_exhausted" and resolved[2].rarity.value is True
    assert resolved[2].rarity == resolved[3].rarity


def test_compressed_reservation_before_blob_open_at_real_8mib_bound():
    source = SyntheticSource()
    ref = source.add(1, 31000001, "2026-02-17T09:00:02Z", synthetic_raw(31000001))
    source.payloads[1] = b"x" * (8 * 1024 * 1024 + 1)
    source.groups[31000001] = ((replace(ref, compressed_bytes=len(source.payloads[1])),), ())
    reader = facts.MarketRarityReader(source, rarity_items)
    resolved = reader.resolve_many([sale()])
    assert resolved[0].rarity.status == "budget_exhausted"
    assert source.opened == [] and reader.usage.compressed_read == 0


def test_actual_2mib_output_limit_counts_failed_output_and_preserves_merits():
    source = SyntheticSource()
    source.add(1, 31000001, "2026-02-17T09:00:02Z", synthetic_raw(31000001, 2 * 1024 * 1024))
    reader = facts.MarketRarityReader(source, rarity_items)
    resolved = reader.resolve_many([sale()])
    assert resolved[0].rarity.status == "budget_exhausted" and resolved[0].merits == 13
    assert reader.usage.decompressed_bytes == 2 * 1024 * 1024 + 1
    assert reader.usage.compressed_read <= 64 * 1024


def test_actual_16mib_total_limit_has_no_free_reset_after_failures():
    source = SyntheticSource()
    sales = []
    for i in range(1, 11):
        source.add(i, i, "2026-02-17T09:00:02Z", synthetic_raw(i, 2 * 1024 * 1024 - 200))
        sales.append(sale(i, market_id=i))
    reader = facts.MarketRarityReader(source, rarity_items)
    resolved = reader.resolve_many(sales)
    assert reader.usage.decompressed_bytes == 16 * 1024 * 1024 + 1
    assert reader.usage.blob_opens == 9 and resolved[0].rarity.status == "budget_exhausted"
    assert sum(s.merits for s in resolved) == 130


def test_late_capture_prune_and_other_connection_have_no_global_cache(conn, settings):
    capture(conn, False)
    assert read(conn)[1][0].rarity.value is False
    other = db.connect(settings.db_path)
    try:
        capture(other, True, stamp="2026-02-17T09:00:06Z")
        assert read(conn)[1][0].rarity.value is True
        other.execute("BEGIN IMMEDIATE")
        other.execute("DELETE FROM market_snapshots WHERE captured_at = '2026-02-17T09:00:06Z'")
        other.execute("COMMIT")
        assert read(conn)[1][0].rarity.value is False
        source = repo.MarketSnapshotSource(conn)
        original = source.open_payload

        def deleted(identity):
            other.execute("BEGIN IMMEDIATE")
            other.execute("DELETE FROM market_snapshots WHERE snapshot_id = ?", (identity,))
            other.execute("COMMIT")
            return original(identity)

        source.open_payload = deleted
        resolved = facts.MarketRarityReader(source, rarity_items).resolve_many([sale()])
        assert resolved[0].rarity.value is None and resolved[0].merits == 13
    finally:
        other.close()


@pytest.mark.parametrize("failure", ["length", "read", "close"])
def test_blob_lifetime_sqlite_errors_are_uncertainty_not_calibration_failure(failure):
    source = SyntheticSource()
    source.add(1, 31000001, "2026-02-17T09:00:02Z", synthetic_raw(31000001))

    class Fault:
        def __len__(self):
            if failure == "length":
                raise sqlite3.OperationalError("synthetic aborted blob")
            return len(source.payloads[1])

        def read(self, length):
            if failure == "read":
                raise sqlite3.OperationalError("synthetic aborted blob")
            return source.payloads[1][:length]

        def close(self):
            if failure == "close":
                raise sqlite3.OperationalError("synthetic aborted blob")

    source.open_payload = lambda identity: repo._ReadonlyMarketPayload(Fault())
    resolved = facts.MarketRarityReader(source, rarity_items).resolve_many([sale()])
    assert resolved[0].rarity.status == "invalid" and resolved[0].merits == 13


def test_real_open_blob_aborted_after_metadata_is_safe(conn):
    identity = capture(conn, True)
    source = repo.MarketSnapshotSource(conn)
    original = source.open_payload

    def changed(snapshot_id):
        handle = original(snapshot_id)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE market_snapshots SET payload_zlib = ? WHERE snapshot_id = ?", (b"synthetic changed", snapshot_id)
        )
        conn.execute("COMMIT")
        return handle

    source.open_payload = changed
    resolved = facts.MarketRarityReader(source, rarity_items).resolve_many([sale()])
    assert identity == 1 and resolved[0].rarity.status == "invalid" and resolved[0].merits == 13


def test_read_budget_cannot_raise_contract_caps_or_spin_with_zero_chunks():
    for limit in [
        {"anchors": 257},
        {"payloads": 129},
        {"cached_maps": 65},
        {"chunk_bytes": 0},
        {"compressed_bytes": 8 * 1024 * 1024 + 1},
    ]:
        with pytest.raises(ValueError):
            replace(facts.RarityBudget(), **limit)
