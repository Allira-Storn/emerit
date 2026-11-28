# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic exactness and failure boundaries for the ranking spool."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest

from emerit import candidates, market_selection, rank_prose, ranking_admission
from emerit.app import present, views
from emerit.storage import db, repo
from emerit.storage.ranking_origin import RankingOriginError, open_origin
from tests.test_d419_candidate_store_received import _received
from tests.test_d419_ranking_admission import _capture, _context, _legacy, _ready


def _fixture(stamp: str):
    return [
        candidates.Candidate(100, "Système A", score=2.5, evidence={"market_selection": {"stamp": stamp}}),
        candidates.Candidate(101, "System B", score=1.5, evidence={"market_selection": {"stamp": stamp}}),
    ]


@pytest.mark.parametrize(
    ("large", "initial", "inside", "fail"),
    [
        (True, -2000, -32768, False),
        (True, -2000, -32768, True),
        (False, -2000, -2000, False),
        (True, 1024, 1024, False),
        (True, -65536, -65536, False),
    ],
)
def test_native_publication_scopes_its_cache_and_dates_the_transaction(
    conn, settings, monkeypatch, large, initial, inside, fail
):
    _ready(conn, settings)
    previous = _legacy(conn)
    conn.execute(f"PRAGMA main.cache_size={initial}")
    if fail:
        conn.execute(
            "CREATE TRIGGER retain_old BEFORE DELETE ON candidate_runs BEGIN SELECT RAISE(ABORT, 'retain'); END"
        )
    if large:
        monkeypatch.setattr(candidates, "_RANKING_CACHE_MIN_BYTES", 1)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    original_insert = repo.insert_candidate_run

    def check_cache(target, **kwargs):
        assert target.in_transaction and target.execute("PRAGMA main.cache_size").fetchone()[0] == inside
        return original_insert(target, **kwargs)

    monkeypatch.setattr(repo, "insert_candidate_run", check_cache)
    with (
        candidates.spool_ranking(_fixture(stamp), projection, settings=settings) as rows,
        open_origin(conn) as origin,
        candidates.capture_store_report() as reports,
    ):
        receipt = _capture(origin, settings, rows)

        def publish():
            return candidates.store_received(
                conn,
                settings,
                rows,
                {},
                None,
                receipt=receipt,
                current_context=_context(settings),
                expected_selection_stamp=stamp,
                expected_role_fingerprint=None,
                prose=projection,
                prune_keep=1,
            )

        if fail:
            with pytest.raises(sqlite3.IntegrityError, match="retain"):
                publish()
            assert repo.latest_candidate_run(conn)["run_id"] == previous
        else:
            run_id, publication = publish()
            assert publication.current and publication.proof.run_id == run_id
    (report,) = reports
    offsets = dict(report.offsets)
    if fail:
        assert report.outcome == "rolled_back" and "sealed" in offsets and "committed" not in offsets
    else:
        assert report.outcome == "published" and report.pruned_runs == 1
        assert list(offsets) == [
            "requested",
            "acquired",
            "header",
            "inserted",
            "sealed",
            "pruned",
            "committed",
            "writer_finished",
            "receipt",
            "returned",
        ]
    assert list(offsets.values()) == sorted(offsets.values())
    assert report.cache == ("32mib" if initial != inside else "unchanged")
    assert not conn.in_transaction and conn.execute("PRAGMA main.cache_size").fetchone()[0] == initial


@pytest.mark.parametrize("mode", ["foreign", "unknown_size", "ignored_tuning"])
def test_cache_hint_requires_its_own_writer_and_an_observed_setting(conn, settings, monkeypatch, mode):
    _ready(conn, settings)
    previous = _legacy(conn)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    monkeypatch.setattr(candidates, "_RANKING_CACHE_MIN_BYTES", 1)
    statements = []

    def authorize(action, name, value, _db_name, _trigger):
        if action == sqlite3.SQLITE_PRAGMA and name == "cache_size":
            statements.append(value)
            if (mode == "unknown_size" and value is None) or (mode == "ignored_tuning" and value == "-32768"):
                return sqlite3.SQLITE_IGNORE
        return sqlite3.SQLITE_OK

    with (
        candidates.spool_ranking(_fixture(stamp), projection, settings=settings) as rows,
        open_origin(conn) as origin,
        closing(db.connect(settings.db_path)) as other,
        candidates.capture_store_report() as reports,
    ):
        receipt = _capture(origin, settings, rows)
        target = other if mode == "foreign" else conn
        target.set_authorizer(authorize)
        try:

            def publish():
                return candidates.store_received(
                    target,
                    settings,
                    rows,
                    {},
                    None,
                    receipt=receipt,
                    current_context=_context(settings),
                    expected_selection_stamp=stamp,
                    expected_role_fingerprint=None,
                    prose=projection,
                )

            if mode == "foreign":
                with pytest.raises(RankingOriginError, match="writer was replaced"):
                    publish()
                assert not statements and repo.latest_candidate_run(target)["run_id"] == previous
            else:
                run, publication = publish()
                assert publication.proof.run_id == run and publication.current
                assert reports[0].cache == "unavailable"
                if mode == "unknown_size":
                    assert all(value is None for value in statements)
        finally:
            target.set_authorizer(None)
        assert target.execute("PRAGMA main.cache_size").fetchone()[0] == -2000


def test_missing_storage_clock_preserves_the_native_receipt(conn, settings, monkeypatch):
    _ready(conn, settings)

    def unavailable():
        raise OSError("synthetic unavailable clock")

    monkeypatch.setattr(candidates, "time", SimpleNamespace(time_ns=unavailable, monotonic_ns=unavailable))
    with candidates.capture_store_report() as reports:
        run_id, publication = _received(conn, settings, ())
    assert publication.current and publication.proof.run_id == run_id
    assert reports[0].outcome == "published" and reports[0].started_unix_ns == 0 and not reports[0].offsets


def test_canonical_candidate_frame_preserves_unicode_numbers_and_rank():
    values = {
        "system_name": "Étoile",
        "status": "recommandable",
        "reasons": ["été"],
        "evidence": {"a": [1, 2.5], "é": "île"},
    }
    row, frame = repo.encode_candidate_frame(10, values)
    payload = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    assert row == repo.encode_candidate_values(10, values)
    assert frame == repo.encoded_candidate_bytes(row) == len(payload).to_bytes(8, "big") + payload


@pytest.mark.parametrize(
    ("index", "invalid"),
    [
        (17, '[ "a"]'),
        (18, '["\\u00e9"]'),
        (19, '{"b":1,"a":2}'),
        (19, '{"a":1,"a":2}'),
        (19, '{"a":{"x":1,"x":2}}'),
        (19, '{"a":NaN}'),
        (19, '{"a":1e400}'),
        (19, '{"a":"\\ud800"}'),
        (19, "[]"),
    ],
)
def test_candidate_frame_refuses_invalid_or_noncanonical_json(index, invalid):
    row = list(repo.encode_candidate_values(1, {"system_name": "Synthetic", "status": "recommandable"}))
    row[index] = invalid
    with pytest.raises(repo.CandidateWriteError):
        repo.encoded_candidate_bytes(tuple(row))


def test_spool_exactly_matches_old_rows_and_is_repeatable(conn, settings):
    ranking = _fixture(market_selection.load(conn).stamp)
    projection = rank_prose.canonical("fr")
    expected = candidates.encode_ranking(ranking, projection)
    with candidates.spool_ranking(ranking, projection, settings=settings) as spool:
        assert len(spool) == 2
        assert tuple(spool) == tuple(spool) == expected
        stream = spool._stream
    assert stream.closed


def test_received_disk_frames_keep_their_own_boundary_and_memory_stays_bounded(conn, settings, monkeypatch):
    rows = _fixture(market_selection.load(conn).stamp)
    projection = rank_prose.canonical("fr")
    expected = candidates.encode_ranking(rows, projection)
    size = sum(len(repo.encoded_candidate_bytes(row)) for row in expected)
    monkeypatch.setattr(candidates, "RANKING_MAX_PAYLOAD_BYTES", size - 1)
    monkeypatch.setattr(candidates, "RANKING_MAX_SPOOL_BYTES", size)
    with pytest.raises(candidates.RankingCapacityExceeded, match="total bytes"):
        candidates.encode_ranking(rows, projection)
    with candidates.spool_ranking(rows, projection, settings=settings) as spool:
        assert tuple(spool) == expected
    monkeypatch.setattr(candidates, "RANKING_MAX_SPOOL_BYTES", size - 1)
    with pytest.raises(candidates.RankingCapacityExceeded, match="total bytes"):
        with candidates.spool_ranking(rows, projection, settings=settings):
            pytest.fail("Oversized disk frames reached publication")


def test_sql_pages_filters_sort_and_facets_match_tuple_storage(conn, settings):
    _ready(conn, settings)
    ranking = _fixture(market_selection.load(conn).stamp)
    projection = rank_prose.canonical("fr")

    def observe():
        result = []
        for spec in (present.CandidateFilter(), present.CandidateFilter(search="System")):
            for sort in (present.DEFAULT_SORT, (("score", True),)):
                page = views.candidates_page(conn, spec, sort, 100)
                result.append(([row["system_name"] for row in page["rows"]], page["filtered"], page["total"]))
        return result, views.candidate_choices(conn)

    _received(conn, settings, candidates.encode_ranking(ranking, projection))
    baseline = observe()
    with candidates.spool_ranking(ranking, projection, settings=settings) as spool:
        _received(conn, settings, spool)
    assert observe() == baseline


@pytest.mark.parametrize("mutation", ["truncate", "trailing", "bad_length", "noncanonical", "rank"])
def test_corrupt_spool_is_refused(conn, settings, mutation):
    _ready(conn, settings)
    ranking = _fixture(market_selection.load(conn).stamp)
    with candidates.spool_ranking(ranking, rank_prose.canonical("fr"), settings=settings) as spool:
        stream = spool._stream
        if mutation == "truncate":
            stream.truncate(9)
        elif mutation == "trailing":
            stream.seek(0, 2)
            stream.write(b"x")
        elif mutation == "bad_length":
            stream.seek(0)
            stream.write((candidates.RANKING_MAX_ROW_BYTES + 1).to_bytes(8, "big"))
        elif mutation == "rank":
            stream.seek(9)
            stream.write(b"2")
        else:
            stream.seek(0)
            frame = stream.read()
            assert b"Syst" in frame
            stream.seek(0)
            stream.write(frame.replace(b"Syst", b"Syst", 1).replace(b"2.5", b"2.50", 1))
        stream.flush()
        with pytest.raises(candidates.RankingSpoolError):
            tuple(spool)
        with open_origin(conn) as origin, pytest.raises(candidates.RankingSpoolError):
            _capture(origin, settings, spool)
        assert not spool._reading


@pytest.mark.parametrize("mutation", ["canonical", "malformed"])
def test_changed_spool_before_preparation_preserves_the_old_head(conn, settings, monkeypatch, mutation):
    monkeypatch.setattr(candidates, "_RANKING_PREFETCH_MIN_BYTES", 0)
    _ready(conn, settings)
    old = _legacy(conn)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    with candidates.spool_ranking(_fixture(stamp), projection, settings=settings) as spool, open_origin(conn) as origin:
        receipt = _capture(origin, settings, spool)
        stream = spool._stream
        stream.seek(0)
        raw = stream.read()
        assert b"System B" in raw
        stream.seek(0)
        if mutation == "canonical":
            stream.write(raw.replace(b"System B", b"System C", 1))
            refused = repo.CandidateWriteError
        else:
            stream.write(raw.replace(b'"System B"', b' "SystemB"', 1))
            refused = candidates.RankingSpoolError
        stream.flush()
        changes = conn.total_changes
        with pytest.raises(refused):
            candidates.store_received(
                conn,
                settings,
                spool,
                {},
                None,
                receipt=receipt,
                current_context=_context(settings),
                expected_selection_stamp=stamp,
                expected_role_fingerprint=None,
                prose=projection,
            )
        assert not spool._reading and conn.total_changes == changes
    assert repo.latest_candidate_run(conn)["run_id"] == old


@pytest.mark.parametrize("source", ["large", "small", "tuple"])
def test_only_large_native_captures_reuse_their_frame_checks(conn, settings, monkeypatch, source):
    if source != "small":
        monkeypatch.setattr(candidates, "_RANKING_PREFETCH_MIN_BYTES", 0)
    _ready(conn, settings)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    with candidates.spool_ranking(_fixture(stamp), projection, settings=settings) as spool, open_origin(conn) as origin:
        rows = tuple(spool)
        equivalent = _capture(origin, settings, rows)
        assert ranking_admission.captured_frame_hashes(equivalent) is None
        receipt = equivalent if source == "tuple" else _capture(origin, settings, spool)
        assert (receipt.count, receipt.payload_digest, receipt.filter_text) == (
            equivalent.count,
            equivalent.payload_digest,
            equivalent.filter_text,
        )
        assert ranking_admission.captured_frame_hashes(replace(receipt)) is None
        original = repo.checked_candidate_frame
        canonical_reads = 0

        def counted(row):
            nonlocal canonical_reads
            canonical_reads += 1
            return original(row)

        monkeypatch.setattr(repo, "checked_candidate_frame", counted)
        candidates.prepare_ranking_store(
            spool, receipt=receipt, expected_selection_stamp=stamp, expected_role_fingerprint=None
        )
        assert canonical_reads == (0 if source == "large" else len(spool))
        run, publication = candidates.store_received(
            conn,
            settings,
            spool,
            {},
            None,
            receipt=receipt,
            current_context=_context(settings),
            expected_selection_stamp=stamp,
            expected_role_fingerprint=None,
            prose=projection,
        )
        assert publication.current and len(repo.latest_candidates(conn, run)) == receipt.count
        assert ranking_admission.captured_frame_hashes(receipt) is None


def test_same_sealed_frames_still_require_the_current_context_and_an_uninterrupted_read(conn, settings, monkeypatch):
    monkeypatch.setattr(candidates, "_RANKING_PREFETCH_MIN_BYTES", 0)
    _ready(conn, settings)
    stamp = market_selection.load(conn).stamp
    with candidates.spool_ranking(_fixture(stamp), rank_prose.canonical("fr"), settings=settings) as spool:
        with open_origin(conn) as origin:
            receipt = _capture(origin, settings, spool)
            assert len(ranking_admission.captured_frame_hashes(receipt)) == 32 * len(spool)
            for selection, role in ((stamp, "different"), ("different", None)):
                with pytest.raises(candidates.RankingDataRejected):
                    candidates.prepare_ranking_store(
                        spool, receipt=receipt, expected_selection_stamp=selection, expected_role_fingerprint=role
                    )

            def interrupted():
                raise InterruptedError

            with pytest.raises(InterruptedError):
                candidates.prepare_ranking_store(
                    spool,
                    receipt=receipt,
                    expected_selection_stamp=stamp,
                    expected_role_fingerprint=None,
                    checkpoint=interrupted,
                )
            assert not spool._reading and spool._prepared_for is None
            candidates.prepare_ranking_store(
                spool, receipt=receipt, expected_selection_stamp=stamp, expected_role_fingerprint=None
            )
            assert len(tuple(spool)) == receipt.count


@pytest.mark.parametrize("mutation", ["value", "json", "binding", "padding"])
def test_transport_changed_after_preparation_cannot_publish(conn, settings, mutation, monkeypatch):
    monkeypatch.setattr(candidates, "_RANKING_PREFETCH_MIN_BYTES", 0)
    monkeypatch.setattr(candidates, "_RANKING_BATCH_ROWS", 1)
    _ready(conn, settings)
    old = _legacy(conn)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    with candidates.spool_ranking(_fixture(stamp), projection, settings=settings) as spool, open_origin(conn) as origin:
        receipt = _capture(origin, settings, spool)
        candidates.prepare_ranking_store(
            spool, receipt=receipt, expected_selection_stamp=stamp, expected_role_fingerprint=None
        )
        stream = spool._stream
        stream.seek(0)
        before = stream.read()
        if mutation == "binding":
            after = before.replace(b'"System B"', b'["123456"]')
        elif mutation == "padding":
            after = before.replace(b'"System B"', b' "SystemB"')
        elif mutation == "json":
            after = before[:8] + b"!" + before[9:]
        else:
            after = before.replace(b"System B", b"System C")
        assert after != before and len(after) == len(before)
        stream.seek(0)
        stream.write(after)
        with pytest.raises(repo.CandidateWriteError if mutation == "value" else candidates.RankingSpoolError):
            candidates.store_received(
                conn,
                settings,
                spool,
                {},
                None,
                receipt=receipt,
                current_context=_context(settings),
                expected_selection_stamp=stamp,
                expected_role_fingerprint=None,
                prose=projection,
            )
        assert not spool._reading
    assert not conn.in_transaction and repo.latest_candidate_run(conn)["run_id"] == old


@pytest.mark.parametrize("use_spool", [True, False])
@pytest.mark.parametrize(
    "trigger",
    [
        "BEFORE INSERT ON candidates WHEN NEW.rank=2 BEGIN SELECT RAISE(IGNORE); END",
        "AFTER INSERT ON candidates BEGIN UPDATE candidates SET score=0 WHERE run_id=NEW.run_id AND rank=NEW.rank; END",
        "AFTER INSERT ON candidate_runs BEGIN UPDATE candidate_runs SET parameters='{}' WHERE run_id=NEW.run_id; END",
        "AFTER DELETE ON candidate_runs BEGIN UPDATE candidates SET score=0 WHERE run_id=(SELECT MAX(run_id) FROM candidate_runs); END",
    ],
)
def test_sqlite_trigger_cannot_change_a_received_publication(conn, settings, trigger, use_spool, monkeypatch):
    monkeypatch.setattr(candidates, "_RANKING_PREFETCH_MIN_BYTES", 0)
    _ready(conn, settings)
    old = _legacy(conn)
    stamp = market_selection.load(conn).stamp
    conn.execute("CREATE TEMP TRIGGER synthetic_candidate_change " + trigger)
    with candidates.spool_ranking(_fixture(stamp), rank_prose.canonical("fr"), settings=settings) as spool:
        with pytest.raises(repo.CandidateWriteError):
            _received(conn, settings, spool if use_spool else tuple(spool), prune_keep=1)
    assert not conn.in_transaction and repo.latest_candidate_run(conn)["run_id"] == old


def test_compatibility_container_is_consumed_once_before_writer(conn, settings):
    _ready(conn, settings)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    rows = candidates.encode_ranking(_fixture(stamp), projection)
    reads = []

    class LegacyRows:
        def __iter__(self):
            reads.append(conn.in_transaction)
            return iter(rows)

    with open_origin(conn) as origin:
        receipt = _capture(origin, settings, rows)
        run_id, _ = candidates.store_received(
            conn,
            settings,
            LegacyRows(),
            {},
            None,
            receipt=receipt,
            current_context=_context(settings),
            expected_selection_stamp=stamp,
            expected_role_fingerprint=None,
            prose=projection,
        )
    assert reads == [False] and len(repo.latest_candidates(conn, run_id)) == len(rows)


def test_batch_size_does_not_multiply_head_queries_or_publish_a_partial_page(conn, settings, monkeypatch):
    _ready(conn, settings)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    old = _legacy(conn)
    monkeypatch.setattr(candidates, "_RANKING_BATCH_ROWS", 2)
    ranking = _fixture(stamp) * 4
    insert_batch = repo.insert_candidate_frames
    seen, samples = [], []

    def observing_batch(connection, run_id, frames, *, creation):
        with closing(db.connect_readonly(settings.db_path)) as reader:
            assert repo.latest_candidate_run(reader)["run_id"] == old
        insert_batch(connection, run_id, frames, creation=creation)
        seen.append(len(frames))

    def trace(sql):
        if sql.lstrip().upper().startswith("SELECT"):
            samples.append(sql)

    monkeypatch.setattr(repo, "insert_candidate_frames", observing_batch)
    with candidates.spool_ranking(ranking, projection, settings=settings) as spool, open_origin(conn) as origin:
        receipt = _capture(origin, settings, spool)
        conn.set_trace_callback(trace)
        try:
            run, _ = candidates.store_received(
                conn,
                settings,
                spool,
                {},
                None,
                receipt=receipt,
                current_context=_context(settings),
                expected_selection_stamp=stamp,
                expected_role_fingerprint=None,
                prose=projection,
            )
        finally:
            conn.set_trace_callback(None)
    assert seen == [2, 2, 2, 2]
    assert len([sql for sql in samples if "FROM candidate_runs" in sql]) <= 4
    assert len(repo.latest_candidates(conn, run)) == len(ranking)


def test_spool_rejects_journal_directory_and_insufficient_disk(conn, settings, monkeypatch):
    ranking = _fixture(market_selection.load(conn).stamp)
    projection = rank_prose.canonical("fr")
    with pytest.raises(candidates.RankingSpoolError, match="journal directory"):
        with candidates.spool_ranking(ranking, projection, settings=replace(settings, data_dir=settings.journal_dir)):
            pass
    disk = candidates.shutil.disk_usage(settings.data_dir)
    monkeypatch.setattr(candidates.shutil, "disk_usage", lambda _path: disk._replace(free=1))
    with pytest.raises(candidates.RankingSpoolError, match="free space"):
        with candidates.spool_ranking(ranking, projection, settings=settings):
            pass


def test_space_exhaustion_during_spooling_closes_the_temporary_file(conn, settings, monkeypatch):
    ranking = _fixture(market_selection.load(conn).stamp)
    original_disk = candidates.shutil.disk_usage(settings.data_dir)
    samples = iter([original_disk._replace(free=10 * 1024**3), original_disk._replace(free=1)])
    monkeypatch.setattr(candidates.shutil, "disk_usage", lambda _path: next(samples))
    monkeypatch.setattr(candidates, "_RANKING_SPACE_CHECK_BYTES", 1)
    original_file = candidates.tempfile.TemporaryFile
    opened = []

    def capture_file(**kwargs):
        stream = original_file(**kwargs)
        opened.append(stream)
        return stream

    monkeypatch.setattr(candidates.tempfile, "TemporaryFile", capture_file)
    with pytest.raises(candidates.RankingSpoolError, match="free space"):
        with candidates.spool_ranking(ranking, rank_prose.canonical("fr"), settings=settings):
            pass
    assert len(opened) == 1 and opened[0].closed


def test_spool_write_disk_error_closes_temporary_file(conn, settings, monkeypatch):
    original_file = candidates.tempfile.TemporaryFile
    opened = []

    class FailingWrite:
        def __init__(self, stream):
            self.stream = stream

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def write(self, _frame):
            raise OSError("synthetic spool disk full")

    def capture_file(**kwargs):
        stream = original_file(**kwargs)
        opened.append(stream)
        return FailingWrite(stream)

    monkeypatch.setattr(candidates.tempfile, "TemporaryFile", capture_file)
    with pytest.raises(candidates.RankingSpoolError, match="unavailable"):
        with candidates.spool_ranking(
            _fixture(market_selection.load(conn).stamp), rank_prose.canonical("fr"), settings=settings
        ):
            pass
    assert len(opened) == 1 and opened[0].closed


@pytest.mark.parametrize("dimension", ["rows", "row bytes", "total bytes"])
def test_each_spool_capacity_guard_refuses_without_truncating(conn, settings, monkeypatch, dimension):
    ranking = _fixture(market_selection.load(conn).stamp)
    if dimension == "rows":
        monkeypatch.setattr(candidates, "RANKING_MAX_ROWS", 1)
    elif dimension == "row bytes":
        monkeypatch.setattr(candidates, "RANKING_MAX_ROW_BYTES", 100)
    else:
        monkeypatch.setattr(candidates, "RANKING_MAX_SPOOL_BYTES", 100)
    with pytest.raises(candidates.RankingCapacityExceeded) as captured:
        with candidates.spool_ranking(ranking, rank_prose.canonical("fr"), settings=settings):
            pytest.fail("A partial spool must not be yielded")
    assert captured.value.dimension == dimension


def test_closed_spool_is_reported_as_transport_failure(conn, settings):
    ranking = _fixture(market_selection.load(conn).stamp)
    with candidates.spool_ranking(ranking, rank_prose.canonical("fr"), settings=settings) as spool:
        spool._stream.close()
        with pytest.raises(candidates.RankingSpoolError):
            tuple(spool)


def test_spool_space_failure_does_not_claim_capacity_in_banner():
    from emerit.app import frame_view

    banner = frame_view.banners(
        {"jobs": [{"name": "candidates", "last_status": "erreur", "last_summary": "RankingSpoolError: unavailable"}]}
    )
    assert len(banner) == 1
    assert "trop de détails" not in banner[0]["text"]
    assert "RankingSpoolError" not in banner[0]["text"]


def test_frame_values_are_canonical_json(conn, settings):
    with candidates.spool_ranking(
        _fixture(market_selection.load(conn).stamp), rank_prose.canonical("fr"), settings=settings
    ) as spool:
        for row in spool:
            assert isinstance(json.loads(row[-1]), dict)
            assert repo.encoded_candidate_bytes(row)


class _CloseFailure:
    def __init__(self, stream):
        self._stream = stream

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def close(self):
        self._stream.close()
        raise OSError("synthetic cleanup failure")


def _fail_close(monkeypatch):
    original = candidates.tempfile.TemporaryFile
    monkeypatch.setattr(candidates.tempfile, "TemporaryFile", lambda **kwargs: _CloseFailure(original(**kwargs)))


def test_cleanup_failure_after_confirmed_commit_does_not_retry(conn, settings, monkeypatch, caplog):
    _ready(conn, settings)
    old = _legacy(conn)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    _fail_close(monkeypatch)
    with candidates.spool_ranking(_fixture(stamp), projection, settings=settings) as spool, open_origin(conn) as origin:
        receipt = _capture(origin, settings, spool)
        run_id, publication = candidates.store_received(
            conn,
            settings,
            spool,
            {},
            None,
            receipt=receipt,
            current_context=_context(settings),
            expected_selection_stamp=stamp,
            expected_role_fingerprint=None,
            prose=projection,
        )
    assert publication.current and run_id != old
    assert repo.latest_candidate_run(conn)["run_id"] == run_id
    assert conn.execute("SELECT count(*) FROM candidate_runs").fetchone()[0] == 2
    assert "cleanup could not be confirmed" in caplog.text
    assert "synthetic cleanup failure" not in caplog.text


@pytest.mark.parametrize("error", [RuntimeError("synthetic primary"), repo.CandidateCommitAmbiguous("ambiguous")])
def test_cleanup_failure_preserves_primary_exception(conn, settings, monkeypatch, error):
    _fail_close(monkeypatch)
    with pytest.raises(type(error)) as captured:
        with candidates.spool_ranking(
            _fixture(market_selection.load(conn).stamp), rank_prose.canonical("fr"), settings=settings
        ):
            raise error
    assert captured.value is error
    assert "cleanup could not be confirmed" in captured.value.__notes__[0]


@pytest.mark.parametrize("after_commit", [False, True])
def test_real_store_commit_failure_with_cleanup_failure_is_never_retried(conn, settings, monkeypatch, after_commit):
    monkeypatch.setattr(candidates, "_RANKING_PREFETCH_MIN_BYTES", 0)
    _ready(conn, settings)
    old = _legacy(conn)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    _fail_close(monkeypatch)
    original_execute = db._Connection.execute
    commits = []

    def fail_commit(self, sql, *args, **kwargs):
        if self is conn and sql == "COMMIT":
            commits.append(sql)
            if after_commit:
                original_execute(self, sql, *args, **kwargs)
            raise sqlite3.OperationalError("synthetic disk error at commit")
        return original_execute(self, sql, *args, **kwargs)

    expected = repo.CandidateCommitAmbiguous if after_commit else sqlite3.OperationalError
    with pytest.raises(expected) as captured:
        with (
            candidates.spool_ranking(_fixture(stamp), projection, settings=settings) as spool,
            open_origin(conn) as origin,
        ):
            receipt = _capture(origin, settings, spool)
            monkeypatch.setattr(db._Connection, "execute", fail_commit)
            candidates.store_received(
                conn,
                settings,
                spool,
                {},
                None,
                receipt=receipt,
                current_context=_context(settings),
                expected_selection_stamp=stamp,
                expected_role_fingerprint=None,
                prose=projection,
            )
    assert commits == ["COMMIT"]
    assert "cleanup could not be confirmed" in captured.value.__notes__[0]
    assert not conn.in_transaction
    assert (repo.latest_candidate_run(conn)["run_id"] != old) is after_commit


def test_disk_error_during_real_candidate_insert_rolls_back_previous_head(conn, settings, monkeypatch):
    monkeypatch.setattr(candidates, "_RANKING_PREFETCH_MIN_BYTES", 0)
    _ready(conn, settings)
    old = _legacy(conn)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    original_execute = db._Connection.executemany
    inserted = []
    monkeypatch.setattr(candidates, "_RANKING_BATCH_ROWS", 1)

    def fail_second_insert(self, sql, *args, **kwargs):
        if self is conn and sql.startswith("INSERT INTO candidates "):
            inserted.append(sql)
            if len(inserted) == 2:
                raise sqlite3.OperationalError("synthetic database disk full")
        return original_execute(self, sql, *args, **kwargs)

    with candidates.spool_ranking(_fixture(stamp), projection, settings=settings) as spool, open_origin(conn) as origin:
        receipt = _capture(origin, settings, spool)
        monkeypatch.setattr(db._Connection, "executemany", fail_second_insert)
        with pytest.raises(sqlite3.OperationalError, match="synthetic database disk full"):
            candidates.store_received(
                conn,
                settings,
                spool,
                {},
                None,
                receipt=receipt,
                current_context=_context(settings),
                expected_selection_stamp=stamp,
                expected_role_fingerprint=None,
                prose=projection,
            )
        assert not spool._reading and len(tuple(spool)) == 2
    assert len(inserted) == 2 and not conn.in_transaction
    assert repo.latest_candidate_run(conn)["run_id"] == old


def test_interruption_during_candidate_insert_rolls_back_previous_head(conn, settings, monkeypatch):
    class Interrupted(BaseException):
        pass

    _ready(conn, settings)
    old = _legacy(conn)
    stamp = market_selection.load(conn).stamp
    projection = rank_prose.canonical("fr")
    original_insert = repo.insert_candidate_frames
    monkeypatch.setattr(candidates, "_RANKING_BATCH_ROWS", 1)
    interruption = Interrupted("synthetic interruption")
    calls = []

    def interrupt_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise interruption
        return original_insert(*args, **kwargs)

    with candidates.spool_ranking(_fixture(stamp), projection, settings=settings) as spool, open_origin(conn) as origin:
        receipt = _capture(origin, settings, spool)
        monkeypatch.setattr(repo, "insert_candidate_frames", interrupt_second)
        with pytest.raises(Interrupted) as caught:
            candidates.store_received(
                conn,
                settings,
                spool,
                {},
                None,
                receipt=receipt,
                current_context=_context(settings),
                expected_selection_stamp=stamp,
                expected_role_fingerprint=None,
                prose=projection,
            )
    assert caught.value is interruption and calls == [1, 1] and not conn.in_transaction
    assert repo.latest_candidate_run(conn)["run_id"] == old


def test_next_batch_decodes_while_the_writer_inserts_the_first(conn, settings, monkeypatch):
    _ready(conn, settings)
    old = _legacy(conn)
    stamp = market_selection.load(conn).stamp
    monkeypatch.setattr(candidates, "_RANKING_PREFETCH_MIN_BYTES", 0)
    monkeypatch.setattr(candidates, "_RANKING_BATCH_ROWS", 1)
    first_insert, second_decode = threading.Event(), threading.Event()
    writer = threading.get_ident()
    decode = repo._candidate_frame_values
    execute = db._Connection.executemany

    def decode_row(frame, rank, hashes):
        assert threading.get_ident() != writer
        if rank == 2:
            second_decode.set()
            assert first_insert.wait(30)
        return decode(frame, rank, hashes)

    def write_batch(self, sql, rows, *args, **kwargs):
        if self is conn and sql.startswith("INSERT INTO candidates "):
            assert threading.get_ident() == writer
            if rows[0][1] == 1:
                first_insert.set()
                assert second_decode.wait(30)
            with closing(db.connect_readonly(settings.db_path)) as reader:
                assert repo.latest_candidate_run(reader)["run_id"] == old
        return execute(self, sql, rows, *args, **kwargs)

    with candidates.spool_ranking(_fixture(stamp), rank_prose.canonical("fr"), settings=settings) as spool:
        expected = tuple(spool)
        monkeypatch.setattr(repo, "_candidate_frame_values", decode_row)
        monkeypatch.setattr(db._Connection, "executemany", write_batch)
        run, publication = _received(conn, settings, spool, prune_keep=1)
        assert not spool._reading
    assert publication.current and repo.latest_candidate_run(conn)["run_id"] == run
    assert [r["system_name"] for r in repo.latest_candidates(conn, run)] == [row[2] for row in expected]
