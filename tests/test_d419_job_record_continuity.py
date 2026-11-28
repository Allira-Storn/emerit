# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Synthetic continuity across only the successful candidates job record."""

import sqlite3
from copy import deepcopy
from dataclasses import replace

import pytest

from emerit import market_selection, trials
from emerit import ranking_admission as admission
from emerit.app import ranking_diagnostics
from emerit.storage import db, repo
from emerit.storage.ranking_display import DisplayWriter
from emerit.storage.ranking_origin import open_origin
from tests.test_candidates import NOW, RULES

STAMP = NOW.isoformat().replace("+00:00", "Z")
LIMITS = admission.RankingLimits(10, 4096, 32768, 4096)


@pytest.fixture
def display_writer(conn, settings):
    display = conn._ranking_display_writer = DisplayWriter(settings.db_path)
    try:
        yield display
    finally:
        display.close()
        del conn._ranking_display_writer


class Owner:
    """A synthetic owner with a real non-recycled context generation."""

    def __init__(self, settings):
        self.settings, self.rules = settings, deepcopy(RULES)
        self.generation = 0

    def versions(self):
        return (self.generation,)

    def inputs(self, reader):
        return admission.CandidatesJobInputs(
            self.settings,
            self.rules,
            {
                "roles": {"fleet": repo.fleet(reader), "capacity": repo.mining_capacity(reader)},
                "market_selection": market_selection.load(reader),
                "terms": "fr",
                "prose": {"language": "fr", "version": 1},
                "reference_system": "Synthetic",
                "activities": repo.chosen_activities(reader, frozenset({"sell_mined_resources"})),
                "methods": frozenset({"laser"}),
                "evaluation": {"commodities": None},
            },
        )

    def change_settings(self, **kwargs):
        self.settings = replace(self.settings, **kwargs)
        self.generation += 1


def _setup(conn, settings, count=0):
    owner = Owner(settings)
    trials.ensure_derived(conn, settings, owner.rules)
    repo.initialize_candidate_head_revision(conn, max_runs=16, max_parameters_bytes=4096, max_history_bytes=32768)
    origin = open_origin(conn)
    with origin.open_reader() as reader:
        inputs = owner.inputs(reader.connection)
        context = admission.make_context(inputs.settings, inputs.rules, **inputs.context_arguments)
        capture = admission.begin_capture(
            origin, reader, inputs.settings, inputs.rules, context=context, snapshot_at=STAMP, limits=LIMITS
        )
        rows = tuple(
            repo.encode_candidate_values(
                i + 1, {"system_address": i + 1, "system_name": "Synthetic", "status": "à vérifier"}
            )
            for i in range(count)
        )
        receipt = admission.seal_capture(capture, rows)
    with repo.candidate_write_transaction(conn):
        received = admission.admit_store(conn, receipt, current_context=context)
        run_id = repo.insert_candidate_run(
            conn,
            generated_at=STAMP,
            power=settings.power,
            mode="synthetic",
            reference_system="Synthetic",
            parameters={},
            candidate_count=count,
            creation=received.creation,
        )
        for row in rows:
            repo.insert_encoded_candidate(conn, run_id, row, creation=received.creation)
        admission.finish_payload(received)
    return owner, origin, admission.complete_store(received)


def _record(owner, publication, **kwargs):
    return admission.record_candidates_job(
        publication,
        inputs_reader=kwargs.pop("inputs_reader", owner.inputs),
        version_reader=kwargs.pop("version_reader", owner.versions),
        trigger=kwargs.pop("trigger", "synthetic"),
        started_at=kwargs.pop("started_at", STAMP),
        finished_at=kwargs.pop("finished_at", STAMP),
        summary=kwargs.pop("summary", "synthetic completed calculation"),
        **kwargs,
    )


def _jobs(conn):
    return conn.execute("SELECT COUNT(*) FROM job_runs").fetchone()[0]


def test_capture_write_diagnostics_distinguish_owned_and_other_connections(conn, settings, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger=ranking_diagnostics.log.name), open_origin(conn) as origin:
        with origin.open_reader() as reader:
            baseline = reader.baseline
            ranking_diagnostics.capture_writes("synthetic", origin, conn, baseline)
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, "synthetic_owned_write", "private value")
            conn.commit()
            ranking_diagnostics.capture_writes("synthetic", origin, conn, baseline)
            other = db.connect(settings.db_path)
            try:
                other.execute("BEGIN IMMEDIATE")
                repo.set_meta(other, "synthetic_other_write", "private value")
                other.commit()
            finally:
                other.close()
            ranking_diagnostics.capture_writes("synthetic", origin, conn, baseline)
    lines = [record.getMessage() for record in caplog.records if record.name == ranking_diagnostics.log.name]
    assert [line.split(" trace=")[0] for line in lines] == ["capture_writes"] * 3
    assert "phase=pre_store other_commit_seen=False owner_mutations_seen=False" in lines[0]
    assert "phase=pre_store other_commit_seen=False owner_mutations_seen=True" in lines[1]
    assert "phase=pre_store other_commit_seen=True owner_mutations_seen=True" in lines[2]
    assert all("private value" not in line for line in lines)


def test_capture_write_diagnostics_never_propagate_origin_failure(monkeypatch):
    messages = []
    monkeypatch.setattr(ranking_diagnostics, "info", lambda message, *args: messages.append(message % args))

    class BrokenOrigin:
        def check_writer(self, _writer):
            raise RuntimeError("private failure")

    ranking_diagnostics.capture_writes("synthetic", BrokenOrigin(), object(), object())
    assert messages == ["capture_writes trace=synthetic phase=pre_store status=unavailable"]


def test_capture_write_diagnostics_distinguish_foreign_commit_and_owned_rollback(conn, settings, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger=ranking_diagnostics.log.name), open_origin(conn) as origin:
        with origin.open_reader() as reader:
            other = db.connect(settings.db_path)
            try:
                other.execute("BEGIN IMMEDIATE")
                repo.set_meta(other, "synthetic_other", "value")
                other.commit()
            finally:
                other.close()
            ranking_diagnostics.capture_writes("synthetic", origin, conn, reader.baseline)
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, "synthetic_rolled_back", "value")
            conn.rollback()
            ranking_diagnostics.capture_writes("synthetic", origin, conn, reader.baseline)
    lines = [record.getMessage() for record in caplog.records if record.name == ranking_diagnostics.log.name]
    assert "other_commit_seen=True owner_mutations_seen=False" in lines[0]
    assert "other_commit_seen=True owner_mutations_seen=True" in lines[1]


def test_capture_write_diagnostics_do_not_compare_different_origins(monkeypatch):
    from types import SimpleNamespace

    messages = []
    monkeypatch.setattr(ranking_diagnostics, "info", lambda message, *args: messages.append(message % args))
    origin = SimpleNamespace(check_writer=lambda _writer: SimpleNamespace(origin=object()))
    ranking_diagnostics.capture_writes("synthetic", origin, object(), SimpleNamespace(origin=object()))
    assert messages == ["capture_writes trace=synthetic phase=pre_store status=origin_changed"]


@pytest.mark.parametrize("count", [0, 1])
def test_only_two_technical_writes_renew_current_and_exact_reprise_is_readonly(conn, settings, count, display_writer):
    owner, origin, publication = _setup(conn, settings, count)
    try:
        outcome = _record(owner, publication)
        assert outcome.state == "recorded" and outcome.publication.current
        assert outcome.publication.proof == publication.proof
        assert outcome.publication.timeline.total_changes == publication.timeline.total_changes + 2
        assert _jobs(conn) == 1 and repo.get_meta(conn, "job:candidates:finished_at") == STAMP
        assert not display_writer.save("candidates_sort", "score")
        timeline = origin.check_writer(conn)
        for previous in (publication, outcome.publication):
            reprise = _record(owner, previous)
            assert reprise.state == "already_recorded" and reprise.publication is outcome.publication
            assert origin.check_writer(conn) == timeline and _jobs(conn) == 1
        with origin.open_reader() as reader:
            inputs = owner.inputs(reader.connection)
            current = admission.read_context(
                origin,
                reader,
                inputs.settings,
                inputs.rules,
                context=admission.make_context(inputs.settings, inputs.rules, **inputs.context_arguments),
                limits=LIMITS,
            )
            assert (
                admission.qualify_use(
                    outcome.publication.proof, current, usage="automatic", publication=outcome.publication
                ).state
                == "current"
            )
            assert (
                admission.qualify_use(publication.proof, current, usage="automatic", publication=publication).state
                == "unavailable"
            )
        with db.write_transaction(conn):
            repo.set_meta(conn, "unrelated", "changed")
        assert not display_writer.save("candidates_columns", "system,distance")
        reprise = _record(owner, outcome.publication)
        assert reprise.state == "already_recorded" and reprise.publication is None and _jobs(conn) == 1
    finally:
        origin.close()


def test_missing_forged_stale_or_foreign_transaction_never_records(conn, settings):
    owner, origin, publication = _setup(conn, settings)
    try:
        for value in (None, replace(publication)):
            assert _record(owner, value).state == "refused_before_write"
        assert _record(owner, publication, version_reader=lambda: ()).state == "refused_before_write"
        conn.execute("BEGIN IMMEDIATE")
        assert _record(owner, publication).state == "refused_before_write"
        assert conn.in_transaction
        conn.execute("ROLLBACK")
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "synthetic:outside", "changed")
        conn.execute("COMMIT")
        assert _record(owner, publication).state == "refused_before_write"
        assert _jobs(conn) == 0
    finally:
        origin.close()


@pytest.mark.parametrize(
    "sql",
    [
        "PRAGMA user_version=1",
        "PRAGMA query_only=0",
        "PRAGMA journal_mode",
        "PRAGMA table_info(system_focus)",
        "ATTACH DATABASE ':memory:' AS other",
        "BEGIN IMMEDIATE",
        "SAVEPOINT foreign_scope",
        "DELETE FROM meta",
        "SELECT load_extension('forbidden')",
    ],
)
def test_read_facade_denies_sql_side_effects_even_when_callback_catches(conn, settings, sql):
    owner, origin, publication = _setup(conn, settings)
    attempted = []
    try:

        def read(view):
            try:
                view.execute(sql)
            except sqlite3.Error:
                attempted.append(True)
            return owner.inputs(view)

        assert _record(owner, publication, inputs_reader=read).state == "refused_before_write"
        assert attempted == [True] and _jobs(conn) == 0
        assert repo.get_meta(conn, "job:candidates:finished_at") is None
    finally:
        origin.close()


@pytest.mark.parametrize("method", ["set_authorizer", "set_progress_handler", "executescript", "connection"])
def test_read_facade_exposes_no_guard_setters_or_raw_connection(conn, settings, method):
    owner, origin, publication = _setup(conn, settings)
    attempted = []
    try:

        def read(view):
            target = view.execute("SELECT 1") if method == "connection" else view
            with pytest.raises(AttributeError):
                getattr(target, method)
            attempted.append(True)
            return owner.inputs(view)

        assert _record(owner, publication, inputs_reader=read).state == "refused_before_write"
        assert attempted == [True] and _jobs(conn) == 0
    finally:
        origin.close()


def test_input_instruction_budget_is_enforced(conn, settings, monkeypatch):
    owner, origin, publication = _setup(conn, settings)
    monkeypatch.setattr(admission, "_JOB_INPUT_INSTRUCTION_BUDGET", 100)
    try:

        def read(view):
            view.execute(
                "WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x<10000) SELECT sum(x) FROM n"
            ).fetchone()
            return owner.inputs(view)

        assert _record(owner, publication, inputs_reader=read).state == "refused_before_write"
        assert _jobs(conn) == 0
    finally:
        origin.close()


@pytest.mark.parametrize("stage", ["before_begin", "after_commit", "final_read"])
def test_external_commit_never_gains_continuity_and_confirmed_log_is_not_duplicated(
    conn, settings, monkeypatch, stage, display_writer
):
    owner, origin, publication = _setup(conn, settings)
    assert not display_writer.save("candidates_sort", "score")
    other = db.connect(settings.db_path)
    original = conn.execute
    injected = False
    calls = 0

    def external():
        nonlocal injected
        other.execute("BEGIN IMMEDIATE")
        repo.set_meta(other, "synthetic:external", "changed")
        other.execute("COMMIT")
        injected = True

    def execute(sql, *args, **kwargs):
        if sql == "BEGIN IMMEDIATE" and stage == "before_begin" and not injected:
            external()
        result = original(sql, *args, **kwargs)
        if sql == "COMMIT" and stage == "after_commit" and not injected:
            external()
        return result

    def read(view):
        nonlocal calls
        calls += 1
        result = owner.inputs(view)
        if stage == "final_read" and calls == 4:
            external()
        return result

    monkeypatch.setattr(conn, "execute", execute)
    try:
        outcome = _record(owner, publication, inputs_reader=read)
        assert injected and outcome.publication is None
        assert outcome.state == ("refused_before_write" if stage == "before_begin" else "recorded_without_continuity")
        assert _jobs(conn) == (0 if stage == "before_begin" else 1)
        if stage != "before_begin":
            assert _record(owner, publication).state == "already_recorded"
            assert _jobs(conn) == 1
    finally:
        other.close()
        origin.close()


@pytest.mark.parametrize("after_commit", [False, True])
def test_rollback_and_ambiguous_commit_never_restore_old_receipt_or_retry(conn, settings, monkeypatch, after_commit):
    owner, origin, publication = _setup(conn, settings)
    original = conn.execute

    def execute(sql, *args, **kwargs):
        if sql == "COMMIT":
            if after_commit:
                original(sql, *args, **kwargs)
            raise sqlite3.OperationalError("synthetic commit failure")
        return original(sql, *args, **kwargs)

    monkeypatch.setattr(conn, "execute", execute)
    try:
        outcome = _record(owner, publication)
        assert outcome.state == ("ambiguous" if after_commit else "refused_before_write")
        assert outcome.publication is None and not conn.in_transaction
        assert _jobs(conn) == int(after_commit)
        assert conn.total_changes > publication.timeline.total_changes
        assert _record(owner, publication).state == outcome.state
        assert _jobs(conn) == int(after_commit)
    finally:
        origin.close()


def test_extra_trigger_write_rolls_back_the_entire_technical_record(conn, settings):
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "CREATE TRIGGER synthetic_extra AFTER INSERT ON job_runs BEGIN INSERT INTO meta(key,value) VALUES('synthetic:trigger','changed'); END"
    )
    conn.execute("COMMIT")
    owner, origin, publication = _setup(conn, settings)
    try:
        assert _record(owner, publication).state == "refused_before_write"
        assert _jobs(conn) == 0 and repo.get_meta(conn, "synthetic:trigger") is None
    finally:
        origin.close()


def test_generation_aba_between_context_and_fingerprint_refuses_without_mixed_inputs(conn, settings, monkeypatch):
    owner, origin, publication = _setup(conn, settings)
    original_context = admission.make_context
    fingerprints = []

    def context(*args, **kwargs):
        result = original_context(*args, **kwargs)
        previous = owner.settings
        owner.change_settings(min_demand=previous.min_demand + 1)
        owner.settings = previous
        owner.generation += 1
        return result

    monkeypatch.setattr(admission, "make_context", context)
    monkeypatch.setattr(trials, "fingerprint", lambda *_args: fingerprints.append(True))
    try:
        assert _record(owner, publication).state == "refused_before_write"
        assert owner.generation == 2 and fingerprints == [] and _jobs(conn) == 0
    finally:
        origin.close()


def test_context_and_fingerprint_use_the_identical_private_copy_per_phase(conn, settings, monkeypatch):
    owner, origin, publication = _setup(conn, settings)
    original_context, original_fingerprint = admission.make_context, trials.fingerprint
    copies = []

    def context(actual_settings, actual_rules, **kwargs):
        copies.append((actual_settings, actual_rules))
        assert actual_settings is not owner.settings and actual_rules is not owner.rules
        return original_context(actual_settings, actual_rules, **kwargs)

    def fingerprint(connection, actual_settings, actual_rules):
        assert copies[-1][0] is actual_settings and copies[-1][1] is actual_rules
        return original_fingerprint(connection, actual_settings, actual_rules)

    monkeypatch.setattr(admission, "make_context", context)
    monkeypatch.setattr(trials, "fingerprint", fingerprint)
    try:
        assert _record(owner, publication).state == "recorded"
        assert len(copies) == 4 and len({id(values[1]) for values in copies}) == 4
    finally:
        origin.close()


@pytest.mark.parametrize("change", ["head", "source", "settings", "rules"])
def test_postcommit_head_source_or_context_change_preserves_record_without_renewal(conn, settings, monkeypatch, change):
    owner, origin, publication = _setup(conn, settings)
    other = db.connect(settings.db_path)
    original = conn.execute
    changed = False

    def execute(sql, *args, **kwargs):
        nonlocal changed
        result = original(sql, *args, **kwargs)
        if sql == "COMMIT" and not changed:
            changed = True
            if change == "head":
                repo.insert_candidate_run(
                    other,
                    generated_at=STAMP,
                    power=settings.power,
                    mode="legacy",
                    reference_system=None,
                    parameters={},
                    candidate_count=0,
                )
            elif change == "source":
                other.execute("BEGIN IMMEDIATE")
                repo.set_meta(other, trials.META_KEY, "synthetic-unready")
                other.execute("COMMIT")
            elif change == "settings":
                owner.change_settings(min_demand=settings.min_demand + 1)
            else:
                owner.rules = replace(owner.rules, reference_date="synthetic-other")
                owner.generation += 1
        return result

    monkeypatch.setattr(conn, "execute", execute)
    try:
        outcome = _record(owner, publication)
        assert changed and outcome.state == "recorded_without_continuity" and outcome.publication is None
        assert _jobs(conn) == 1
        assert _record(owner, publication).state == "already_recorded" and _jobs(conn) == 1
    finally:
        other.close()
        origin.close()


def test_unexpected_writer_effect_in_input_reader_is_ambiguous_and_never_retried(conn, settings):
    owner, origin, publication = _setup(conn, settings)
    calls = []

    def unsafe_reader(_view):
        calls.append(True)
        # This is deliberately outside the capability contract, using a writer
        # captured by the hostile test closure. It must never renew a receipt.
        conn.execute("BEGIN IMMEDIATE")
        repo.record_job_run(conn, "candidates", "synthetic", STAMP, STAMP, "ok", "synthetic completed calculation")
        conn.execute("COMMIT")
        raise ValueError("synthetic callback violation")

    try:
        outcome = _record(owner, publication, inputs_reader=unsafe_reader)
        assert outcome.state == "ambiguous" and outcome.publication is None
        assert _jobs(conn) == 1
        assert _record(owner, publication, inputs_reader=unsafe_reader).state == "ambiguous"
        assert calls == [True] and _jobs(conn) == 1
    finally:
        origin.close()


def test_failed_exact_reprise_revokes_the_retained_renewed_receipt_after_aba(conn, settings):
    owner, origin, publication = _setup(conn, settings)
    try:
        recorded = _record(owner, publication)
        assert recorded.state == "recorded"
        owner.generation += 2  # Values returned to A; the true owner epoch did not.
        reprise = _record(owner, recorded.publication)
        assert reprise.state == "already_recorded" and reprise.publication is None and _jobs(conn) == 1
        with origin.open_reader() as reader:
            inputs = owner.inputs(reader.connection)
            current = admission.read_context(
                origin,
                reader,
                inputs.settings,
                inputs.rules,
                context=admission.make_context(inputs.settings, inputs.rules, **inputs.context_arguments),
                limits=LIMITS,
            )
            assert (
                admission.qualify_use(
                    recorded.publication.proof, current, usage="automatic", publication=recorded.publication
                ).state
                == "unavailable"
            )
    finally:
        origin.close()


_CHANGED_JOB_ARGUMENTS = (
    {"trigger": "different"},
    {"started_at": "2026-10-30T12:00:00Z"},
    {"finished_at": "2026-10-30T13:00:00Z"},
    {"summary": "different"},
    {"trigger": None},
    {"started_at": "invalid"},
    {"finished_at": None},
    {"summary": "x" * 8193},
)


@pytest.mark.parametrize("arguments", _CHANGED_JOB_ARGUMENTS)
def test_recorded_attempt_never_authorizes_fallback_for_changed_or_invalid_arguments(conn, settings, arguments):
    owner, origin, publication = _setup(conn, settings)
    try:
        recorded = _record(owner, publication)
        assert recorded.state == "recorded" and recorded.publication is not None
        baseline = origin.check_writer(conn)

        def unused_reader(*_args):
            pytest.fail("A different record must not enter readmission")

        for previous in (publication, recorded.publication):
            outcome = _record(owner, previous, inputs_reader=unused_reader, version_reader=unused_reader, **arguments)
            assert outcome.state == "already_recorded" and outcome.publication is None
            assert origin.check_writer(conn) == baseline and _jobs(conn) == 1
        # Rejecting different arguments does not manufacture another record or
        # destroy the still-valid authority of an exact renewed receipt.
        assert _record(owner, recorded.publication).publication is recorded.publication
    finally:
        origin.close()


@pytest.mark.parametrize("attempt", ["recorded_without_continuity", "ambiguous_commit", "ambiguous_reader"])
def test_nonrenewed_attempt_state_precedes_all_changed_or_invalid_arguments(conn, settings, monkeypatch, attempt):
    owner, origin, publication = _setup(conn, settings)
    original = conn.execute
    changed = False

    def execute(sql, *args, **kwargs):
        nonlocal changed
        result = original(sql, *args, **kwargs)
        if sql == "COMMIT" and not changed:
            changed = True
            if attempt == "ambiguous_commit":
                raise sqlite3.OperationalError("synthetic failure after committed record")
            owner.generation += 1
        return result

    def unsafe_reader(_view):
        conn.execute("BEGIN IMMEDIATE")
        repo.record_job_run(conn, "candidates", "synthetic", STAMP, STAMP, "ok", "synthetic completed calculation")
        conn.execute("COMMIT")
        raise ValueError("synthetic unexpected writer effect")

    if attempt != "ambiguous_reader":
        monkeypatch.setattr(conn, "execute", execute)
    try:
        outcome = _record(
            owner, publication, inputs_reader=unsafe_reader if attempt == "ambiguous_reader" else owner.inputs
        )
        expected = "already_recorded" if attempt == "recorded_without_continuity" else "ambiguous"
        assert outcome.state == ("recorded_without_continuity" if expected == "already_recorded" else "ambiguous")
        assert outcome.publication is None and _jobs(conn) == 1
        baseline = origin.check_writer(conn)

        def unused_reader(*_args):
            pytest.fail("A committed or ambiguous attempt must not repeat callbacks")

        # Neither a failed post-commit admission nor ambiguity yields a renewed
        # receipt. Exercise every actual receipt, including an exact reprise.
        for arguments in ({}, *_CHANGED_JOB_ARGUMENTS):
            reprise = _record(
                owner, publication, inputs_reader=unused_reader, version_reader=unused_reader, **arguments
            )
            assert reprise.state == expected and reprise.publication is None
            assert origin.check_writer(conn) == baseline and _jobs(conn) == 1
    finally:
        origin.close()


def test_only_an_isolated_committed_display_row_can_keep_a_ranking_current(conn, settings, display_writer):
    with open_origin(conn) as origin, open_origin(conn) as other_origin:
        before = origin.check_writer(conn)
        second = other_origin.check_writer(conn)
        assert not before.same_sources(second)
        assert not display_writer.save("candidates_sort", "score")
        assert not display_writer.save("candidates_sort", "score")
        after = origin.check_writer(conn)
        assert after.total_changes == before.total_changes and after.data_version != before.data_version
        assert after.display.display_changes == before.display.display_changes + 1 and after.same_sources(before)
        assert other_origin.check_writer(conn).same_sources(second)

        class OtherKey(str):
            def __format__(self, _format):
                return "unrelated"

        for key, value in (("power", "synthetic"), (OtherKey("candidates_sort"), "score"), ("candidates_sort", 1)):
            with pytest.raises(ValueError):
                display_writer.save(key, value)
        display_conn = display_writer._open()
        with db.write_transaction(display_conn):
            display_conn.execute(
                "CREATE TEMP TRIGGER side_effect AFTER UPDATE ON main.meta BEGIN "
                "INSERT OR IGNORE INTO meta VALUES ('unrelated','seen'); END"
            )
        assert display_writer.save("candidates_sort", "system")
        assert repo.get_meta(conn, "unrelated") == "seen"
        assert not origin.check_writer(conn).same_sources(after)
        with db.write_transaction(display_conn):
            display_conn.execute("DROP TRIGGER temp.side_effect")
        with db.write_transaction(conn):
            conn.execute("CREATE TRIGGER deny_preference AFTER UPDATE ON meta BEGIN SELECT RAISE(ABORT,'denied'); END")
        before_failure = origin.check_writer(conn)
        with pytest.raises(sqlite3.IntegrityError):
            display_writer.save("candidates_sort", "distance")
        assert not conn.in_transaction and repo.get_meta(conn, "ui:candidates_sort") == "system"
        assert origin.check_writer(conn).display.display_changes == before_failure.display.display_changes
        with db.write_transaction(conn):
            conn.execute("DROP TRIGGER deny_preference")
        before_rollback = origin.check_writer(conn)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "unrelated", "later")
        conn.rollback()
        assert not display_writer.save("candidates_sort", "distance")
        assert not origin.check_writer(conn).same_sources(before_rollback)


def test_display_witness_cannot_cover_a_price_from_another_database_or_a_frozen_observer(conn, settings, tmp_path):
    from emerit.storage import schema
    from tests.test_candidates import _market

    path = tmp_path / "second.sqlite3"
    foreign = db.connect(path)
    schema.initialize(foreign)
    foreign.close()
    display = conn._ranking_display_writer = DisplayWriter(path)
    try:
        with open_origin(conn) as origin:
            before = origin.check_writer(conn)
            assert before.display is None
            assert not display.save("candidates_sort", "score")
            other = db.connect(settings.db_path)
            try:
                _market(other, 101, "platinum", 350000, 10, 0)
            finally:
                other.close()
            assert not origin.check_writer(conn).same_sources(before)
        display.close()
        display = conn._ranking_display_writer = DisplayWriter(settings.db_path)
        with open_origin(conn) as origin:
            before = origin.check_writer(conn)
            assert before.display is not None
            observer = display._open()
            observer.execute("SAVEPOINT frozen_observer")
            try:
                observer.execute("SELECT rootpage FROM main.sqlite_schema LIMIT 1").fetchone()
                assert origin.check_writer(conn).display is None
                assert not origin.check_writer(conn).same_sources(before)
            finally:
                observer.execute("RELEASE frozen_observer")
            assert not display.save("candidates_sort", "distance")
            cursor = observer.execute("SELECT name FROM main.sqlite_schema ORDER BY name")
            try:
                assert cursor.fetchone() is not None and not observer.in_transaction
                other = db.connect(settings.db_path)
                try:
                    _market(other, 101, "platinum", 360000, 20, -1)
                finally:
                    other.close()
                crossed = origin.check_writer(conn)
                assert crossed.display is None and not crossed.same_sources(before)
            finally:
                cursor.close()
            display.close()
            assert not origin.check_writer(conn).same_sources(before)
    finally:
        display.close()
        del conn._ranking_display_writer


def test_foreign_commit_between_display_and_final_writer_sample_cannot_renew_a_ranking(
    conn, settings, display_writer, monkeypatch
):
    from tests.test_candidates import _market

    with open_origin(conn) as origin:
        baseline = origin.check_writer(conn)
        assert not display_writer.save("candidates_sort", "score")
        observer = display_writer._open()
        execute = observer.execute
        foreign = db.connect(settings.db_path)
        try:
            injected = False

            def commit_after_observation(sql, *args, **kwargs):
                nonlocal injected
                result = execute(sql, *args, **kwargs)
                if sql == "PRAGMA main.data_version" and not injected:
                    injected = True
                    _market(foreign, 101, "platinum", 350000, 10, 0)
                return result

            monkeypatch.setattr(observer, "execute", commit_after_observation)
            crossed = origin.check_writer(conn)
            assert injected and crossed.display is None and not crossed.same_sources(baseline)
            assert not origin.check_writer(conn).same_sources(baseline)
        finally:
            foreign.close()


def test_display_save_waiting_for_sqlite_leaves_the_observer_available(conn, display_writer, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    with open_origin(conn) as origin, ThreadPoolExecutor(max_workers=1) as pool:
        before = origin.check_writer(conn)
        blocked = Event()
        save = display_writer._save_once

        def attempt(key, value):
            try:
                return save(key, value)
            except sqlite3.OperationalError:
                blocked.set()
                raise

        monkeypatch.setattr(display_writer, "_save_once", attempt)
        with db.write_transaction(conn):
            pending = pool.submit(display_writer.save, "candidates_columns", "system,score")
            assert blocked.wait(3)
            assert origin.check_writer(conn).same_sources(before) and not pending.done()
        assert not pending.result(5)
        assert origin.check_writer(conn).same_sources(before)
