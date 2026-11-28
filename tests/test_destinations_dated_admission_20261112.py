"""Receive dated compatibility at a real SQL instant under its captured RAM owners."""

import copy
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import replace

import pytest

from emerit import market_selection, ranking_admission, ship_role_reader, ship_roles
from emerit.app import engine as engine_module
from emerit.records import EventRow
from emerit.storage import db, repo
from tests.test_d419_engine_ranking_producer import _change_owner_aba
from tests.test_destinations_reader_receipt_20261111 import _foreign_commit, _page
from tests.test_destinations_reader_receipt_20261111 import published as published
from tests.test_fleet import add, base, outfit
from tests.test_ship_role_candidates import custom
from tests.test_ship_roles_engine import NOW, _store

pytest_plugins = ("tests.test_ship_roles_engine",)


def _result(engine, consumer):
    return _page(engine) if consumer == "page" else engine.candidate_choices()


def _state(result, consumer):
    return result["ranking_state" if consumer == "page" else "_ranking_state"]


def _received(engine, result, proof, consumer="page"):
    assert _state(result, consumer) == "dated"
    assert result["ranking_snapshot_at" if consumer == "page" else "_ranking_snapshot_at"] == proof.snapshot_at
    assert engine.ranking_dated_owner_matches(result["ranking_dated_owner"])
    if consumer == "page":
        assert result["rows"] and result["run"]["run_id"] == proof.run_id
    else:
        assert result["power"] and result["state"]
    assert not engine._ranking_origin._readers


@pytest.mark.parametrize("consumer", ("page", "choices"))
@pytest.mark.parametrize("phase", ("roles", "context", "receipt"))
def test_unrelated_commit_during_each_r2_stage_is_received(published, monkeypatch, consumer, phase):
    engine, settings, proof = published
    _foreign_commit(settings)
    original_read = engine._ranking_origin.open_reader
    readers, commits = [], []

    @contextmanager
    def open_reader():
        with original_read() as reader:
            readers.append(reader)
            yield reader

    def commit_in_r2():
        if len(readers) == 2 and not commits:
            _foreign_commit(settings, "synthetic:r2-" + phase)
            commits.append(True)

    monkeypatch.setattr(engine._ranking_origin, "open_reader", open_reader)
    if phase == "roles":
        original = ship_role_reader.load

        def load(*args, **kwargs):
            value = original(*args, **kwargs)
            commit_in_r2()
            return value

        monkeypatch.setattr(ship_role_reader, "load", load)
    elif phase == "context":
        original = engine._ranking_context

        def context(*args, **kwargs):
            value = original(*args, **kwargs)
            commit_in_r2()
            return value

        monkeypatch.setattr(engine, "_ranking_context", context)
    else:
        original = ranking_admission.read_context

        def receipt(*args, **kwargs):
            value = original(*args, **kwargs)
            commit_in_r2()
            return value

        monkeypatch.setattr(ranking_admission, "read_context", receipt)
    result = _result(engine, consumer)
    _received(engine, result, proof, consumer)
    assert commits == [True] and len(readers) == 2
    assert readers[0] is not readers[1] and all(not reader.active for reader in readers)


def _sql_change(engine, settings, change):
    writer = db.connect(settings.db_path)
    try:
        if change == "head":
            with repo.candidate_write_transaction(writer):
                repo.advance_candidate_head_revision(writer)
        else:
            writer.execute("BEGIN IMMEDIATE")
            if change == "market":
                repo.set_meta(writer, market_selection.META_KEY, market_selection.dump_excluded({100: {1001}}))
            else:
                document = engine.role_snapshot().document
                altered = replace(
                    document,
                    roles=tuple(
                        custom("laser_mining", 44, "M", methods=("laser",)) if role.role == "laser_mining" else role
                        for role in document.roles
                    ),
                )
                repo.set_meta(writer, ship_role_reader.META_KEY, ship_roles.dump_roles(altered))
            writer.execute("COMMIT")
    finally:
        writer.close()


@pytest.mark.parametrize("change", ("market", "roles", "head"))
@pytest.mark.parametrize("phase", ("before_snapshot", "after_snapshot"))
def test_sql_compatibility_is_at_r2_not_at_a_later_unnotified_commit(published, monkeypatch, change, phase):
    engine, settings, proof = published
    _foreign_commit(settings)
    original = engine._ranking_origin.open_reader
    entries, commits = [], []

    @contextmanager
    def open_reader():
        entries.append(True)
        second = len(entries) == 2
        if second and phase == "before_snapshot":
            _sql_change(engine, settings, change)
            commits.append(True)
        with original() as reader:
            if second and phase == "after_snapshot":
                _sql_change(engine, settings, change)
                commits.append(True)
            yield reader

    monkeypatch.setattr(engine._ranking_origin, "open_reader", open_reader)
    result = _page(engine)
    assert commits == [True]
    if phase == "after_snapshot":
        _received(engine, result, proof)
        # The next acquisition observes the new SQL input; the old response never
        # claimed that SQL would remain unchanged after its admitted instant.
        later = _page(engine)
        assert later["ranking_state"] == "unavailable" and not later["rows"]
    else:
        assert result["ranking_state"] == "unavailable" and not result["rows"]
        assert "ranking_dated_owner" not in result
    assert not engine._ranking_origin._readers


@pytest.mark.parametrize("change", ("profile", "terms", "live"))
@pytest.mark.parametrize("phase", ("before_r2", "after_r2"))
def test_relevant_ram_aba_rejects_an_inflight_response(published, monkeypatch, change, phase):
    engine, settings, _proof = published
    _foreign_commit(settings)
    changed = []
    if phase == "before_r2":
        original = engine_module.views.candidates_page

        def page(*args, **kwargs):
            value = original(*args, **kwargs)
            _change_owner_aba(engine, change)
            changed.append(True)
            return value

        monkeypatch.setattr(engine_module.views, "candidates_page", page)
    else:
        original = ranking_admission.qualify_dated_snapshot

        def receive(*args, **kwargs):
            value = original(*args, **kwargs)
            assert value.state == "dated"
            _change_owner_aba(engine, change)
            changed.append(True)
            return value

        monkeypatch.setattr(ranking_admission, "qualify_dated_snapshot", receive)
    result = _page(engine)
    assert changed == [True]
    assert result["ranking_state"] == "unavailable" and not result["rows"]
    assert "ranking_dated_owner" not in result and not engine._ranking_origin._readers


def test_identical_role_receipt_revokes_old_owner_but_allows_a_new_acquisition(published):
    engine, settings, _proof = published
    document = engine.role_snapshot().document
    _store(engine, replace(document, roles=tuple(replace(role, mode="custom") for role in document.roles)))
    writer = db.connect(settings.db_path)
    try:
        rows = add(writer, base())
    finally:
        writer.close()
    engine._on_fleet_committed(rows)
    engine._job_role_context()
    engine._job_candidates()
    proof = engine._ranking_publication.proof
    _foreign_commit(settings)
    before = _page(engine)
    _received(engine, before, proof)
    owner = before["ranking_dated_owner"]
    stamp, generation = engine.role_context_stamp(), engine.role_editor_generation()
    writer = db.connect(settings.db_path)
    try:
        rows = add(writer, [("Loadout", outfit())], start=10, line_start=3)
    finally:
        writer.close()
    engine._on_fleet_committed(rows)
    assert engine.role_snapshot() is None and not engine.ranking_dated_owner_matches(owner)
    pending = _page(engine)
    assert pending["ranking_state"] == "unavailable" and not pending["rows"]
    engine._job_role_context()
    assert engine.role_context_stamp() == stamp and engine.role_editor_generation() != generation
    assert not engine.ranking_dated_owner_matches(owner)
    after = _page(engine)
    _received(engine, after, proof)
    assert after["ranking_dated_owner"] is not owner


@pytest.mark.parametrize("receive_middle", (False, True))
def test_role_aba_keeps_old_reply_revoked_and_new_received_context_usable(published, receive_middle):
    engine, settings, proof = published
    _foreign_commit(settings)
    before = _page(engine)
    _received(engine, before, proof)
    original = engine.role_snapshot().document
    altered = replace(
        original,
        roles=tuple(
            custom("laser_mining", 44, "M", methods=("laser",)) if role.role == "laser_mining" else role
            for role in original.roles
        ),
    )
    for document in (altered, original):
        engine._write(
            "synthetic role ABA",
            lambda conn, document=document: repo.set_meta(
                conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document)
            ),
            lambda: engine._role_inputs_changed("synthetic role ABA"),
        ).result(5)
        assert not engine.ranking_dated_owner_matches(before["ranking_dated_owner"])
        if receive_middle:
            engine._job_role_context()
    if not receive_middle:
        assert engine.role_snapshot() is None
        engine._job_role_context()
    assert not engine.ranking_dated_owner_matches(before["ranking_dated_owner"])
    _received(engine, _page(engine), proof)


def test_only_real_received_owners_match_without_sql_or_writer_lock(published, monkeypatch):
    engine, settings, proof = published
    _foreign_commit(settings)
    first, second = _page(engine), _page(engine)
    _received(engine, first, proof)
    _received(engine, second, proof)
    owner = first["ranking_dated_owner"]
    assert owner is not second["ranking_dated_owner"]
    assert not engine.ranking_dated_owner_matches(copy.copy(owner))
    assert not engine.ranking_dated_owner_matches(replace(owner))
    assert not engine.ranking_dated_owner_matches(object())
    assert not engine.ranking_dated_owner_matches(None)

    def no_io(*_args, **_kwargs):
        pytest.fail("A RAM owner predicate attempted SQLite access")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_read", no_io)
        patch.setattr(db._Connection, "execute", no_io)
        patch.setattr(db, "connect", no_io)
        patch.setattr(db, "connect_readonly", no_io)
        with engine._job_lock:
            assert engine.ranking_dated_owner_matches(owner)
            assert engine.ranking_dated_owner_matches(second["ranking_dated_owner"])
    choices1, choices2 = engine.candidate_choices(), engine.candidate_choices()
    _received(engine, choices1, proof, "choices")
    _received(engine, choices2, proof, "choices")
    assert choices1["ranking_dated_owner"] is not choices2["ranking_dated_owner"]


def test_dated_qualification_requires_two_distinct_live_owned_readers(published):
    engine, settings, _proof = published
    _foreign_commit(settings)
    first = engine._ranking_acquire("destinations")
    second = engine._ranking_acquire("destinations")
    assert first is not None and second is not None
    current, received = first[1], second[1]
    try:
        assert current.reader is not received.reader
        assert ranking_admission.qualify_dated_snapshot(current, received).state == "dated"
        assert ranking_admission.qualify_dated_snapshot(current, current).state == "unavailable"
        assert ranking_admission.qualify_dated_snapshot(current, replace(received)).state == "unavailable"
        second[0].close()
        assert ranking_admission.qualify_dated_snapshot(current, received).state == "unavailable"
    finally:
        second[0].close()
        first[0].close()
    assert not engine._ranking_origin._readers


@pytest.mark.parametrize("outcome", ("success", "rollback", "ambiguous", "post_commit"))
def test_local_publication_revokes_before_store_and_never_restores_the_barrier(published, monkeypatch, outcome):
    engine, settings, proof = published
    _foreign_commit(settings)
    before = _page(engine)
    _received(engine, before, proof)
    owner, barrier = before["ranking_dated_owner"], engine._ranking_dated_barrier
    original_store = engine_module.candidate_engine.store_received
    original_execute = db._Connection.execute
    attempts, commits = [], []

    def execute(self, sql, *args, **kwargs):
        if self is engine._job_conn and sql == "COMMIT" and attempts and outcome in ("rollback", "ambiguous"):
            commits.append(True)
            if outcome == "ambiguous":
                original_execute(self, sql, *args, **kwargs)
            raise sqlite3.OperationalError("synthetic commit failure")
        return original_execute(self, sql, *args, **kwargs)

    def store(*args, **kwargs):
        assert engine._ranking_dated_barrier is not barrier
        assert not engine.ranking_dated_owner_matches(owner)
        attempts.append(engine._ranking_dated_barrier)
        value = original_store(*args, **kwargs)
        if outcome == "post_commit":
            raise RuntimeError("synthetic notification failure after durable store")
        return value

    with monkeypatch.context() as patch:
        patch.setattr(db._Connection, "execute", execute)
        patch.setattr(engine_module.candidate_engine, "store_received", store)
        if outcome == "success":
            engine._job_candidates()
        else:
            expected = {
                "rollback": sqlite3.OperationalError,
                "ambiguous": repo.CandidateCommitAmbiguous,
                "post_commit": RuntimeError,
            }[outcome]
            with pytest.raises(expected):
                engine._job_candidates()
    assert len(attempts) == 1 and engine._ranking_dated_barrier is attempts[0]
    assert not engine.ranking_dated_owner_matches(owner)
    assert commits == ([True] if outcome in ("rollback", "ambiguous") else [])
    assert not engine._job_conn.in_transaction and not engine._ranking_origin._readers
    head = repo.latest_candidate_run(engine._job_conn)
    assert (head["run_id"] == proof.run_id) is (outcome == "rollback")
    after = _page(engine)
    if outcome == "rollback":
        _received(engine, after, proof)
        assert after["ranking_dated_owner"] is not owner
    else:
        assert after["ranking_state"] in ("current", "dated") and after["rows"]
        assert after["run"]["run_id"] == head["run_id"]


def test_benign_live_event_does_not_replace_departure_aba_protection(published, monkeypatch):
    engine, settings, proof = published
    _foreign_commit(settings)
    original = ranking_admission.qualify_dated_snapshot
    events, departure = engine.live.events_seen, engine.live.departure_revision()
    observed = []

    def receive(*args, **kwargs):
        value = original(*args, **kwargs)
        row = EventRow(
            1, 10, engine_module.iso_utc(NOW), "Music", None, None, None, None, json.dumps({"MusicTrack": "NoTrack"})
        )
        engine.live.feed_rows([row])
        observed.append(True)
        return value

    monkeypatch.setattr(ranking_admission, "qualify_dated_snapshot", receive)
    _received(engine, _page(engine), proof)
    assert observed == [True] and engine.live.events_seen == events + 1
    assert engine.live.departure_revision() == departure


def test_current_and_strict_consumers_keep_their_existing_policy(published):
    engine, settings, proof = published
    current, choices = _page(engine), engine.candidate_choices()
    assert current["ranking_state"] == choices["_ranking_state"] == "current"
    assert "ranking_dated_owner" not in current and "ranking_dated_owner" not in choices
    _foreign_commit(settings)
    _received(engine, _page(engine), proof)
    for usage in ("automatic", "current_comparison", "activity_ranges"):
        acquired = engine._ranking_acquire(usage)
        assert acquired is not None
        try:
            assert acquired[2].state == "unavailable" and acquired[2].reason == "ranking_is_dated"
        finally:
            acquired[0].close()
