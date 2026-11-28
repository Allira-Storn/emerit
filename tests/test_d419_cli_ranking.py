# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""CLI capture/store and bounded enrichment using synthetic native databases."""

import json
from dataclasses import replace
from datetime import datetime

import pytest

from emerit import candidates, cli, ranking_admission, trials
from emerit.sources import spansh
from emerit.storage import db, repo
from tests.test_candidates import NOW, RULES, _populate
from tests.test_d418_derived_consistency import STAMP, _event


@pytest.fixture
def command(conn, settings, monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz is not None else NOW.replace(tzinfo=None)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("No network client or request is allowed in this test")

    monkeypatch.setattr(cli, "datetime", FixedDateTime)
    monkeypatch.setattr(cli, "_rules", lambda _settings: RULES)
    monkeypatch.setattr(cli, "_open_database", lambda configured: db.connect(configured.db_path))
    monkeypatch.setattr(cli, "_client", forbidden)
    monkeypatch.setattr(spansh, "enrich_system", forbidden)
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat().replace("+00:00", "Z"))

    def run(*, configured=settings, json_output=True, store=True, enrich=0):
        return cli.cmd_candidates(configured, 20, json_output, store, enrich_top=enrich)

    return run


def _populate_owned(conn):
    conn.execute("BEGIN IMMEDIATE")
    _populate(conn)
    conn.execute("COMMIT")


def _proof(conn):
    run = repo.latest_candidate_run(conn)
    proof = ranking_admission.parse_proof(json.loads(run["parameters"]))
    assert type(proof) is ranking_admission.StoredProof
    return run, proof


def _fake_generate(monkeypatch, *, before=2, after=1):
    calls = []

    def generate(connection, settings, rules, **kwargs):
        assert connection.in_transaction
        updated = repo.get_meta(connection, "synthetic:enriched") is not None
        calls.append(updated)
        selection = kwargs["selection"]
        roles = kwargs["role_snapshot"]
        return [
            candidates.Candidate(
                index + 1,
                ("After" if updated else "Before") + str(index + 1),
                evidence={
                    "market_selection": {"stamp": selection.stamp},
                    "role_fingerprint": candidates.ranking_role_fingerprint(roles),
                },
            )
            for index in range(after if updated else before)
        ]

    monkeypatch.setattr(candidates, "generate", generate)
    return calls


@pytest.mark.parametrize("populated", [False, True])
def test_cli_stores_last_received_empty_or_real_calculation(command, conn, capsys, populated, monkeypatch):
    if populated:
        _populate_owned(conn)
        monkeypatch.setattr(candidates, "RANKING_MAX_PAYLOAD_BYTES", 1024)
        monkeypatch.setattr(candidates, "RANKING_MAX_SPOOL_BYTES", 1024 * 1024)
    assert command() == 0
    rows = json.loads(capsys.readouterr().out)
    assert bool(rows) is populated
    run, proof = _proof(conn)
    assert run["candidate_count"] == proof.count == len(rows)
    assert proof.freshness == "current_at_commit"
    if populated:
        assert conn.execute("SELECT SUM(length(CAST(evidence AS BLOB))) FROM candidates").fetchone()[0] > 1024
    assert conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == len(rows)
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0


def test_cli_no_store_still_captures_real_reader_source(command, conn, capsys, monkeypatch):
    _populate_owned(conn)
    original = candidates.generate
    observed = []

    def generate(connection, *args, **kwargs):
        observed.append((connection.in_transaction, connection.execute("PRAGMA query_only").fetchone()[0]))
        return original(connection, *args, **kwargs)

    monkeypatch.setattr(candidates, "generate", generate)
    assert command(store=False) == 0
    assert json.loads(capsys.readouterr().out)
    assert observed and observed[0][0]
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 0


@pytest.mark.parametrize("json_output", [False, True])
def test_cli_dated_snapshot_is_labelled_for_people_and_refused_as_bare_json(
    command, conn, capsys, monkeypatch, json_output
):
    original = candidates.generate

    def generate(connection, *args, **kwargs):
        result = original(connection, *args, **kwargs)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "synthetic:unrelated", "changed")
        conn.execute("COMMIT")
        return result

    monkeypatch.setattr(candidates, "generate", generate)
    assert command(json_output=json_output) == int(json_output)
    output = capsys.readouterr()
    _, proof = _proof(conn)
    assert proof.freshness == "dated"
    if json_output:
        assert output.out == "" and "actualité non établie" in output.err
    else:
        assert "actualité inconnue" in output.out and proof.snapshot_at in output.out


def test_cli_changed_legacy_capacity_refuses_store(command, conn, capsys, monkeypatch):
    original = candidates.generate

    def generate(connection, *args, **kwargs):
        result = original(connection, *args, **kwargs)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, "80")
        conn.execute("COMMIT")
        return result

    monkeypatch.setattr(candidates, "generate", generate)
    assert command() == 1
    assert capsys.readouterr().out == ""
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 0


def test_cli_unready_source_does_not_evaluate_or_print_zero(command, conn, capsys, monkeypatch):
    monkeypatch.setattr(trials, "ensure_derived", lambda *_args: False)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("An unready source must not generate a ranking")

    monkeypatch.setattr(candidates, "generate", forbidden)
    assert command() == 1
    output = capsys.readouterr()
    assert output.out == "" and "indisponible" in output.err
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 0


def test_cli_enrich_rechecks_before_each_request_and_stores_new_snapshot(command, conn, capsys, monkeypatch):
    calls = _fake_generate(monkeypatch, before=25, after=1)
    requests = []
    monkeypatch.setattr(cli, "_client", lambda *_args, before_request, **_kwargs: before_request)
    monkeypatch.setattr(repo, "enriched_recently", lambda *_args: False)

    def enrich(connection, dispatch, _settings, address, *, before_send):
        before_send()
        dispatch()
        requests.append(address)
        connection.execute("BEGIN IMMEDIATE")
        repo.set_meta(connection, "synthetic:enriched", "yes")
        connection.execute(
            "INSERT INTO journal_files (file_id,file_name,first_seen_at) VALUES (1,'synthetic',?)", (STAMP,)
        )
        _event(connection, 1, "FSDJump", {"StarSystem": "Synthetic", "SystemAddress": 1})
        connection.execute("COMMIT")
        return {"synthetic": 1}

    monkeypatch.setattr(spansh, "enrich_system", enrich)
    assert command(enrich=25) == 0
    output = capsys.readouterr()
    assert requests == [1] and calls == [False, True]
    assert json.loads(output.out)[0]["system_name"] == "After1"
    assert "fin du lot" in output.err
    run, proof = _proof(conn)
    assert proof.count == run["candidate_count"] == 1 and proof.freshness == "current_at_commit"
    assert repo.get_meta(conn, "job:enrich:finished_at") == NOW.isoformat().replace("+00:00", "Z")
    assert conn.execute("SELECT system_name FROM candidates").fetchone()[0] == "After1"
    assert conn.execute("SELECT COUNT(*) FROM system_visits").fetchone()[0] == 1


def test_cli_enrich_keeps_floor_without_opening_client(command, conn, capsys, monkeypatch):
    calls = _fake_generate(monkeypatch)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, "job:enrich:finished_at", NOW.isoformat())
    conn.execute("COMMIT")
    assert command(enrich=2) == 0
    output = capsys.readouterr()
    assert len(json.loads(output.out)) == 2 and "plancher" in output.err
    assert calls == [False]


def test_cli_enrich_respects_dump_validity_and_batch_maximum(command, conn, capsys, monkeypatch):
    _fake_generate(monkeypatch, before=25)
    seen_days = []

    def recent(_conn, address, _now, days):
        seen_days.append(days)
        return address == 1

    monkeypatch.setattr(repo, "enriched_recently", recent)
    monkeypatch.setattr(cli, "_client", lambda *_args, before_request, **_kwargs: before_request)
    requested = []

    def send(_conn, dispatch, _settings, address, *, before_send):
        before_send()
        dispatch()
        requested.append(address)
        return {}

    monkeypatch.setattr(spansh, "enrich_system", send)
    assert command(enrich=100) == 0
    assert requested == list(range(2, 22))
    assert seen_days and set(seen_days) == {spansh.ENRICH_VALID_DAYS}
    assert len(json.loads(capsys.readouterr().out)) == 25


def test_cli_enrich_refuses_dated_input_before_selecting_targets(command, conn, capsys, monkeypatch):
    _fake_generate(monkeypatch)
    original = candidates.generate

    def generate(*args, **kwargs):
        result = original(*args, **kwargs)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "synthetic:later", "yes")
        conn.execute("COMMIT")
        return result

    monkeypatch.setattr(candidates, "generate", generate)
    assert command(enrich=2) == 1
    output = capsys.readouterr()
    assert output.out == "" and "enrichissement ignoré" in output.err
    assert repo.get_meta(conn, "job:enrich:finished_at") is None


def test_cli_failed_enrichment_counts_for_floor_and_never_stores_old_calculation(command, conn, capsys, monkeypatch):
    _fake_generate(monkeypatch)
    monkeypatch.setattr(cli, "_client", lambda *_args, before_request, **_kwargs: before_request)
    monkeypatch.setattr(repo, "enriched_recently", lambda *_args: False)

    def fail(_conn, dispatch, _settings, _address, *, before_send):
        before_send()
        dispatch()
        raise RuntimeError("synthetic request failure")

    monkeypatch.setattr(spansh, "enrich_system", fail)
    with pytest.raises(RuntimeError, match="synthetic request failure"):
        command(enrich=2)
    assert capsys.readouterr().out == ""
    assert repo.get_meta(conn, "job:enrich:finished_at") == NOW.isoformat().replace("+00:00", "Z")
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 0


def test_cli_offline_keeps_local_capture_without_network(command, conn, settings, capsys):
    assert command(configured=replace(settings, offline_mode=True), enrich=2) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0


def test_cli_rechecks_current_source_between_target_selection_and_request(command, conn, capsys, monkeypatch):
    _fake_generate(monkeypatch)

    def client(*_args, **_kwargs):
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "synthetic:before-request", "changed")
        conn.execute("COMMIT")
        return object()

    monkeypatch.setattr(cli, "_client", client)
    # enrich_system remains the fixture's forbidden function: it must not run.
    assert command(enrich=2) == 1
    assert capsys.readouterr().out == ""
    assert repo.get_meta(conn, "job:enrich:finished_at") is None


def test_cli_commit_during_final_head_read_prevents_request(command, conn, capsys, monkeypatch):
    _fake_generate(monkeypatch)
    client_opened = False
    injected = False
    original_head = repo.candidate_head_token

    def client(*_args, **_kwargs):
        nonlocal client_opened
        client_opened = True
        return object()

    def head(connection, **kwargs):
        nonlocal injected
        token = original_head(connection, **kwargs)
        if client_opened and not injected and not connection.in_transaction:
            # A separate native connection commits after reading the head,
            # without changing that head or the command's frozen context.
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, "synthetic:during-final-head-read", "changed")
            conn.execute("COMMIT")
            injected = True
        return token

    monkeypatch.setattr(cli, "_client", client)
    monkeypatch.setattr(repo, "candidate_head_token", head)
    assert command(enrich=1) == 1
    assert client_opened and injected
    assert capsys.readouterr().out == ""
    assert repo.get_meta(conn, "job:enrich:finished_at") is None
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
