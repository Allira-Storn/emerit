# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Small synthetic checks of ranking ownership, head races and exact payloads."""

import json
import sqlite3
from dataclasses import replace

import pytest

from emerit import ranking_admission as admission
from emerit import trials
from emerit.storage import db, repo, schema, usage
from emerit.storage.ranking_origin import RankingOriginError, open_origin
from tests.test_candidates import RULES
from tests.test_d418_derived_consistency import ADDRESS, STAMP, _event

LIMITS = admission.RankingLimits(10, 4096, 32768, 4096)


def _context(settings):
    return {
        "settings": {"power": settings.power},
        "rules": "synthetic-rules",
        "roles": "synthetic-roles",
        "market_selection": "synthetic-selection",
        "terms": "fr",
        "prose": ["fr", 1],
        "reference_system": "Synthetic",
        "activities": ["mining"],
        "methods": ["laser"],
    }


def _ready(conn, settings):
    trials.ensure_derived(conn, settings, RULES)
    repo.initialize_candidate_head_revision(conn, max_runs=32, max_parameters_bytes=4096, max_history_bytes=32768)


def _values(evidence=None):
    return {
        "system_address": ADDRESS,
        "system_name": "Synthetic α",
        "status": "recommandable",
        "evidence": evidence or {"nested": [{"value": 1}]},
    }


def _legacy(conn, parameters=None):
    return repo.insert_candidate_run(
        conn,
        generated_at=STAMP,
        power="synthetic",
        mode="synthetic",
        reference_system="Synthetic",
        parameters=parameters or {},
        candidate_count=1,
    )


def _capture(origin, settings, rows, *, limits=LIMITS):
    with origin.open_reader() as reader:
        capture = admission.begin_capture(
            origin, reader, settings, RULES, context=_context(settings), snapshot_at=STAMP, limits=limits
        )
        return admission.seal_capture(capture, rows)


def _store(origin, settings, receipt, rows):
    conn = origin.writer
    with repo.candidate_write_transaction(conn):
        received = admission.admit_store(conn, receipt, current_context=_context(settings))
        run_id = repo.insert_candidate_run(
            conn,
            generated_at=STAMP,
            power="synthetic",
            mode="synthetic",
            reference_system="Synthetic",
            parameters={},
            candidate_count=receipt.count,
            creation=received.creation,
        )
        for row in rows:
            repo.insert_encoded_candidate(conn, run_id, row, creation=received.creation)
        proof = admission.finish_payload(received)
    return run_id, proof, admission.complete_store(received)


def _rerank_row(candidate_id):
    return (1, "mining", "synthetic", 2.0, "C", "[]", "null", "null", "[]", "recommandable", "[]", candidate_id)


@pytest.mark.parametrize("count", [0, 1])
def test_native_capture_commit_and_current_use(conn, settings, count):
    _ready(conn, settings)
    rows = tuple(repo.encode_candidate_values(i + 1, _values()) for i in range(count))
    with open_origin(conn) as origin:
        receipt = _capture(origin, settings, rows)
        run_id, proof, publication = _store(origin, settings, receipt, rows)
        assert proof.count == count and proof.run_id == run_id and proof.head_revision == 1
        assert publication.current
        stored = json.loads(repo.latest_candidate_run(conn)["parameters"])
        assert admission.parse_proof(stored) == proof
        assert repo.candidate_head_run(conn, max_parameters_bytes=4096)["parameters"] == stored
        assert trials.fingerprint(conn, settings, RULES) not in json.dumps(stored)
        with origin.open_reader() as reader:
            current = admission.read_context(origin, reader, settings, RULES, context=_context(settings), limits=LIMITS)
            assert admission.qualify_use(proof, current, usage="automatic", publication=publication).state == "current"
            assert (
                admission.qualify_use(proof, current, usage="ledger_prediction", publication=publication).state
                == "unavailable"
            )
        assert conn.execute("SELECT COUNT(*) FROM candidates WHERE run_id=?", (run_id,)).fetchone()[0] == count


def test_foreign_commit_during_real_reader_allows_one_dated_store(conn, settings):
    _ready(conn, settings)
    rows = (repo.encode_candidate_values(1, _values()),)
    with open_origin(conn) as origin:
        with origin.open_reader() as reader:
            capture = admission.begin_capture(
                origin, reader, settings, RULES, context=_context(settings), snapshot_at=STAMP, limits=LIMITS
            )
            other = db.connect(settings.db_path)
            try:
                other.execute("BEGIN IMMEDIATE")
                repo.set_meta(other, "synthetic:unrelated", "changed")
                other.execute("COMMIT")
                assert repo.get_meta(reader.connection, "synthetic:unrelated") is None
            finally:
                other.close()
            receipt = admission.seal_capture(capture, rows)
        _, proof, publication = _store(origin, settings, receipt, rows)
        assert proof.freshness == "dated" and not publication.current
        with origin.open_reader() as reader:
            current = admission.read_context(origin, reader, settings, RULES, context=_context(settings), limits=LIMITS)
            assert admission.qualify_use(proof, current, usage="destinations").state == "dated"
            assert admission.qualify_use(proof, current, usage="automatic").state == "unavailable"


def test_source_unready_at_capture_is_not_downgraded_to_dated(conn, settings):
    _ready(conn, settings)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO journal_files (file_id,file_name,first_seen_at) VALUES (1,'synthetic',?)", (STAMP,))
    _event(conn, 1, "FSDJump", {"StarSystem": "Synthetic", "SystemAddress": ADDRESS})
    conn.execute("COMMIT")
    with open_origin(conn) as origin, origin.open_reader() as reader:
        with pytest.raises(admission.RankingAdmissionError, match="not derived"):
            admission.begin_capture(
                origin, reader, settings, RULES, context=_context(settings), snapshot_at=STAMP, limits=LIMITS
            )
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 0


def test_reader_phase_never_issues_sql_on_shared_writer(conn, settings):
    _ready(conn, settings)
    with open_origin(conn) as origin, origin.open_reader() as reader:
        conn.set_authorizer(lambda *_args: sqlite3.SQLITE_DENY)
        try:
            capture = admission.begin_capture(
                origin, reader, settings, RULES, context=_context(settings), snapshot_at=STAMP, limits=LIMITS
            )
            assert admission.seal_capture(capture, ()).count == 0
        finally:
            conn.set_authorizer(None)


def test_origin_invalidation_is_ram_only_and_reader_closes_in_its_owner(conn, settings):
    _ready(conn, settings)
    with open_origin(conn) as origin:
        with origin.open_reader() as reader:
            conn.set_authorizer(lambda *_args: sqlite3.SQLITE_DENY)
            try:
                origin.invalidate()
                assert not origin.active
                with pytest.raises(RankingOriginError):
                    reader.check()
                assert reader.connection.execute("SELECT 1").fetchone()[0] == 1
            finally:
                conn.set_authorizer(None)
        with pytest.raises(sqlite3.ProgrammingError):
            reader.connection.execute("SELECT 1")
    assert conn.execute("SELECT 1").fetchone()[0] == 1


def test_context_change_and_late_A_after_B_refuse_before_insert(conn, settings):
    _ready(conn, settings)
    rows = (repo.encode_candidate_values(1, _values()),)
    with open_origin(conn) as origin:
        a = _capture(origin, settings, rows)
        with repo.candidate_write_transaction(conn):
            with pytest.raises(admission.RankingAdmissionError, match="context changed"):
                admission.admit_store(conn, a, current_context={**_context(settings), "terms": "en"})
        b = _capture(origin, settings, rows)
        run_b, _, _ = _store(origin, settings, b, rows)
        with pytest.raises(admission.RankingAdmissionError, match="physical candidate head"):
            _store(origin, settings, a, rows)
        assert repo.latest_candidate_run(conn)["run_id"] == run_b
        assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 1


def test_nested_mutation_rolls_back_rows_run_and_revision(conn, settings):
    _ready(conn, settings)
    values = _values()
    with open_origin(conn) as origin:
        receipt = _capture(origin, settings, (repo.encode_candidate_values(1, values),))
        values["evidence"]["nested"][0]["value"] = 9
        with pytest.raises(repo.CandidateWriteError, match="differs from its capture"):
            _store(origin, settings, receipt, (repo.encode_candidate_values(1, values),))
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 0
    assert repo.read_candidate_head_revision(conn) == 0


def test_all_three_content_mutators_refuse_sealed_runs(conn, settings):
    _ready(conn, settings)
    rows = (repo.encode_candidate_values(1, _values()),)
    with open_origin(conn) as origin:
        run, proof, _ = _store(origin, settings, _capture(origin, settings, rows), rows)
        candidate_id = conn.execute("SELECT candidate_id FROM candidates").fetchone()[0]
        for mutate in (
            lambda: repo.insert_candidate(conn, run, 2, _values()),
            lambda: repo.update_candidate_ranking(conn, [_rerank_row(candidate_id)]),
            lambda: repo.update_candidate_run_parameters(conn, run, {}),
        ):
            with pytest.raises(repo.CandidateWriteError, match="immutable"):
                mutate()
        assert repo.read_candidate_head_revision(conn) == proof.head_revision
        assert conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 1
        with pytest.raises(repo.CandidateWriteError, match="reserved"):
            _legacy(conn, {repo.CANDIDATE_PROOF_PARAMETER: {}})


def test_head_revision_tracks_legacy_mutations_but_not_nonhead_prune(conn, settings):
    _ready(conn, settings)
    first = _legacy(conn)
    repo.insert_candidate(conn, first, 1, _values())
    assert repo.read_candidate_head_revision(conn) == 2
    repo.update_candidate_run_parameters(conn, first, {"legacy": True})
    candidate_id = conn.execute("SELECT candidate_id FROM candidates").fetchone()[0]
    repo.update_candidate_ranking(conn, [_rerank_row(candidate_id)])
    assert repo.read_candidate_head_revision(conn) == 4
    second = _legacy(conn)
    before = repo.candidate_head_token(conn, max_parameters_bytes=4096)
    repo.update_candidate_run_parameters(conn, first, {})
    repo.prune_candidate_runs(conn, 1)
    assert repo.candidate_head_token(conn, max_parameters_bytes=4096) == before
    repo.prune_candidate_runs(conn, 0)
    assert repo.read_candidate_head_revision(conn) == 6
    replacement = _legacy(conn)
    assert replacement <= second  # INTEGER PRIMARY KEY may reuse IDs after pruning.
    assert repo.candidate_head_token(conn, max_parameters_bytes=4096) != before


def test_legacy_plain_memory_and_foreign_transaction_boundary():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    schema.initialize(conn)
    try:
        run = _legacy(conn)
        repo.insert_candidate(conn, run, 1, _values())
        assert conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 1
        assert repo.read_candidate_head_revision(conn) is None
        with pytest.raises(RankingOriginError):
            open_origin(conn)
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(repo.CandidateWriteError, match="no candidate write authority"):
            _legacy(conn)
        assert conn.in_transaction
        conn.execute("ROLLBACK")
        with repo.candidate_write_transaction(conn):
            _legacy(conn)
        assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 2
    finally:
        conn.close()


@pytest.mark.parametrize("bad", ['{"x":1,"x":2}', '{"ranking_provenance":{}}', '{"x":NaN}', "[1]", "x" * 4097])
def test_initialization_refuses_uncertain_legacy_history_without_reset(conn, bad):
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO candidate_runs (generated_at,power,mode,parameters,candidate_count) VALUES (?,?,?,?,0)",
        (STAMP, "synthetic", "synthetic", bad),
    )
    conn.execute("COMMIT")
    with pytest.raises(repo.CandidateWriteError):
        repo.initialize_candidate_head_revision(conn, max_runs=4, max_parameters_bytes=4096, max_history_bytes=8192)
    assert repo.read_candidate_head_revision(conn) is None
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 1


def test_lease_excludes_supported_replacement_without_blocking_writer(conn, settings):
    _ready(conn, settings)
    with open_origin(conn) as origin, origin.open_reader():
        with pytest.raises(usage.UsageError):
            usage.Lease(settings.db_path, exclusive=True, timeout=0)
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, "synthetic:collecting", "yes")
            other.execute("COMMIT")
        finally:
            other.close()
    origin = open_origin(conn)
    conn.close()
    with pytest.raises(RankingOriginError):
        origin.check_writer(conn)
    reopened = db.connect(settings.db_path)
    try:
        with pytest.raises(RankingOriginError):
            origin.check_writer(reopened)
    finally:
        reopened.close()
        origin.close()


def test_payload_limits_nonfinite_and_copied_receipt_are_refused(conn, settings):
    _ready(conn, settings)
    with pytest.raises(repo.CandidateWriteError):
        repo.encode_candidate_values(1, _values({"bad": float("nan")}))
    rows = (repo.encode_candidate_values(1, _values()),)
    with open_origin(conn) as origin:
        with pytest.raises(admission.RankingAdmissionError, match="limits"):
            _capture(origin, settings, rows, limits=replace(LIMITS, max_row_bytes=10))
        receipt = _capture(origin, settings, rows)
        with repo.candidate_write_transaction(conn):
            with pytest.raises(admission.RankingAdmissionError, match="not owned"):
                admission.admit_store(conn, replace(receipt), current_context=_context(settings))


@pytest.mark.parametrize("after_commit", [False, True])
def test_commit_failure_is_not_success_or_an_automatic_retry(after_commit):
    class FailingConnection(sqlite3.Connection):
        fail = False

        def execute(self, sql, *args, **kwargs):
            if sql == "COMMIT" and self.fail:
                if after_commit:
                    super().execute(sql, *args, **kwargs)
                raise sqlite3.OperationalError("synthetic commit failure")
            return super().execute(sql, *args, **kwargs)

    conn = sqlite3.connect(":memory:", factory=FailingConnection, isolation_level=None)
    schema.initialize(conn)
    conn.fail = True
    try:
        expected = repo.CandidateCommitAmbiguous if after_commit else sqlite3.OperationalError
        with pytest.raises(expected):
            _legacy(conn)
        assert not conn.in_transaction
        assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == int(after_commit)
    finally:
        conn.close()


def test_context_canonicalizer_covers_full_settings_rules_and_extra_cli_options(settings):
    class NoAccessPath(type(settings.data_dir)):
        def stat(self, *_args, **_kwargs):
            raise AssertionError("Canonicalization must not access paths")

    settings = replace(
        settings, data_dir=NoAccessPath(settings.data_dir), journal_dir=NoAccessPath(settings.journal_dir)
    )
    kwargs = dict(
        roles=None,
        market_selection="synthetic",
        terms="fr",
        prose=("fr", 1),
        reference_system="Synthetic",
        activities=[],
        methods=["laser"],
        evaluation={"commodities": None},
    )
    context = admission.make_context(settings, RULES, **kwargs)
    assert set(context) == admission.CONTEXT_FIELDS
    assert str(settings.data_dir) not in json.dumps(context)
    assert context == admission.make_context(settings, RULES, **kwargs)
    assert context != admission.make_context(replace(settings, required_pad="L"), RULES, **kwargs)
    assert context != admission.make_context(settings, replace(RULES, reference_date="synthetic-other"), **kwargs)
    kwargs["evaluation"] = {"commodities": frozenset({"platinum"})}
    assert context != admission.make_context(settings, RULES, **kwargs)
    assert admission.input_digest({"b": {2, 1}, "a": 1}) == admission.input_digest({"a": 1, "b": {1, 2}})
    assert admission.input_digest(-0.0) != admission.input_digest(0.0)


def test_only_preexisting_rankings_affected_by_mining_target_restrictions_need_recalculation(settings):
    key = "sell_mined_resources"
    mining = RULES.activities[key]
    arguments = dict(
        roles=None,
        market_selection=None,
        terms="fr",
        prose=None,
        reference_system=None,
        activities=[key],
        methods=["laser"],
        evaluation={},
    )
    previous = admission.input_digest(
        {
            "settings": settings,
            "evaluation": {},
            admission.MINING_POLICY_PARAMETER: admission.MINING_POLICY_VERSION,
            admission.CARGO_POLICY_PARAMETER: admission.CARGO_POLICY_VERSION,
            admission.BGS_PRICE_POLICY_PARAMETER: admission.BGS_PRICE_POLICY_VERSION,
        }
    )
    for rule, affected in (
        (mining, False),
        (None, False),
        (replace(mining, targets=()), False),
        (replace(mining, targets=("reinforcement",)), True),
        (replace(mining, targets=(), undermining_against=("Archon Delaine",)), True),
        (replace(mining, undermining_against=("Archon Delaine",)), False),
    ):
        activities = {key: rule} if rule else {}
        current = admission.make_context(settings, replace(RULES, activities=activities), **arguments)
        assert (current["settings"] != previous) == affected


def test_later_write_or_new_origin_never_reuses_volatile_current_status(conn, settings):
    _ready(conn, settings)
    rows = (repo.encode_candidate_values(1, _values()),)
    with open_origin(conn) as origin:
        _, proof, publication = _store(origin, settings, _capture(origin, settings, rows), rows)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "synthetic:later", "yes")
        conn.execute("COMMIT")
        with origin.open_reader() as reader:
            current = admission.read_context(origin, reader, settings, RULES, context=_context(settings), limits=LIMITS)
            assert (
                admission.qualify_use(proof, current, usage="automatic", publication=publication).state == "unavailable"
            )
    with open_origin(conn) as different, different.open_reader() as reader:
        current = admission.read_context(different, reader, settings, RULES, context=_context(settings), limits=LIMITS)
        assert admission.qualify_use(proof, current, usage="destinations", publication=publication).state == "dated"


def test_sealed_head_revision_regression_and_generic_reset_are_refused(conn, settings):
    _ready(conn, settings)
    with open_origin(conn) as origin:
        _store(origin, settings, _capture(origin, settings, ()), ())
    with pytest.raises(repo.CandidateWriteError, match="reserved"):
        repo.set_meta(conn, repo.CANDIDATE_HEAD_REVISION_KEY, "0")
    with pytest.raises(repo.CandidateWriteError, match="cannot be reset"):
        repo.delete_meta(conn, repo.CANDIDATE_HEAD_REVISION_KEY)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE meta SET value='0' WHERE key=?", (repo.CANDIDATE_HEAD_REVISION_KEY,))
    conn.execute("COMMIT")
    with pytest.raises(repo.CandidateWriteError, match="conflicts"):
        _legacy(conn)
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 1


def test_native_retention_can_share_confirmed_transaction_without_touching_new_head(conn, settings):
    _ready(conn, settings)
    _legacy(conn)
    with open_origin(conn) as origin:
        receipt = _capture(origin, settings, ())
        with repo.candidate_write_transaction(conn):
            received = admission.admit_store(conn, receipt, current_context=_context(settings))
            repo.insert_candidate_run(
                conn,
                generated_at=STAMP,
                power="synthetic",
                mode="synthetic",
                reference_system=None,
                parameters={},
                candidate_count=0,
                creation=received.creation,
            )
            proof = admission.finish_payload(received)
            assert repo.prune_candidate_runs(conn, 1) == 1
        assert admission.complete_store(received).current
        assert repo.read_candidate_head_revision(conn) == proof.head_revision == 2


@pytest.mark.parametrize("target_native", [False, True])
def test_proof_must_belong_to_exact_head_read_in_target_database(conn, settings, target_native):
    _ready(conn, settings)
    with open_origin(conn) as source:
        source_rows = (repo.encode_candidate_values(1, _values({"native": "source"})),)
        _, source_proof, source_publication = _store(
            source, settings, _capture(source, settings, source_rows), source_rows
        )

        target_settings = replace(settings, data_dir=settings.data_dir / "other-synthetic-base")
        target = db.connect(target_settings.db_path)
        schema.initialize(target)
        try:
            _ready(target, target_settings)
            with open_origin(target) as target_origin:
                target_proof = None
                target_publication = None
                if target_native:
                    target_rows = (repo.encode_candidate_values(1, _values({"native": "target"})),)
                    _, target_proof, target_publication = _store(
                        target_origin,
                        target_settings,
                        _capture(target_origin, target_settings, target_rows),
                        target_rows,
                    )
                else:
                    _legacy(target)
                assert source_proof.run_id == repo.latest_candidate_run(target)["run_id"] == 1
                assert source_proof.head_revision == repo.read_candidate_head_revision(target) == 1
                with target_origin.open_reader() as reader:
                    current = admission.read_context(
                        target_origin, reader, target_settings, RULES, context=_context(target_settings), limits=LIMITS
                    )
                    for usage in ("destinations", "automatic"):
                        refused = admission.qualify_use(
                            source_proof, current, usage=usage, publication=source_publication
                        )
                        assert refused.state == "unavailable" and refused.reason == "head_proof_changed"
                    if target_native:
                        assert (
                            admission.qualify_use(
                                target_proof, current, usage="automatic", publication=target_publication
                            ).state
                            == "current"
                        )
                        for changed in (
                            replace(target_proof, payload_digest="0" * 64),
                            replace(target_proof, source_digest="1" * 64),
                            replace(target_proof, snapshot_at="2026-09-15T00:00:00Z"),
                        ):
                            assert admission.qualify_use(changed, current, usage="destinations").state == "unavailable"
            if target_native:
                with open_origin(target) as restarted, restarted.open_reader() as reader:
                    current = admission.read_context(
                        restarted, reader, target_settings, RULES, context=_context(target_settings), limits=LIMITS
                    )
                    assert admission.qualify_use(target_proof, current, usage="destinations").state == "dated"
        finally:
            target.close()


def test_old_reader_proof_cannot_admit_head_replaced_after_its_snapshot(conn, settings):
    _ready(conn, settings)
    with open_origin(conn) as origin:
        _, proof, _ = _store(origin, settings, _capture(origin, settings, ()), ())
        with origin.open_reader() as reader:
            current = admission.read_context(origin, reader, settings, RULES, context=_context(settings), limits=LIMITS)
            _legacy(conn)
            assert admission.qualify_use(proof, current, usage="destinations").reason == "head_changed"


@pytest.mark.parametrize("value", ["x" * 127, "🚀" * 32, "\x01" * 22, ["x" * 20] * 8])
def test_context_encoding_byte_limit_precedes_complete_json(value, monkeypatch):
    monkeypatch.setattr(admission, "_CONTEXT_ENCODING_MAX_BYTES", 128)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Oversized context must refuse before complete JSON encoding")

    monkeypatch.setattr(admission.json, "dumps", forbidden)
    with pytest.raises(admission.RankingAdmissionError, match="byte limit"):
        admission._json(value)
    with pytest.raises(admission.RankingAdmissionError, match="byte limit"):
        admission.input_digest(value)


def test_context_digest_checks_total_bytes_before_json_and_counts_exact_boundaries(settings, monkeypatch):
    monkeypatch.setattr(admission, "_CONTEXT_ENCODING_MAX_BYTES", 128)
    assert admission._json("x" * 126) == b'"' + b"x" * 126 + b'"'
    assert len(admission._json("🚀" * 31)) == 126
    assert len(admission._json("\x01" * 21)) == 128

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Oversized context must refuse before complete JSON encoding")

    monkeypatch.setattr(admission.json, "dumps", forbidden)
    with pytest.raises(admission.RankingAdmissionError, match="byte limit"):
        admission._context_digest(_context(settings))
