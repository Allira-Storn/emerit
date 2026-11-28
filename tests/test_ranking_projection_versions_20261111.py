# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Synthetic projection markers across capture, publication and old-run readers."""

import json
from io import BytesIO
from types import SimpleNamespace

import pytest

from emerit import candidates, rank_prose, ranking_filters
from emerit import ranking_admission as admission
from emerit.app import views
from emerit.storage import repo
from emerit.storage.ranking_origin import RankingOriginError, open_origin
from tests.test_candidates import RULES
from tests.test_d419_ranking_admission import LIMITS, STAMP, _capture, _context, _ready, _store, _values

KEY = repo.CANDIDATE_PROJECTION_PARAMETER
pytest_plugins = ("tests.test_ship_roles_engine",)


def _rows(count=1, *, projected=True):
    return tuple(
        repo.encode_candidate_values(index + 1, _values({KEY: 1} if projected else {"full": True}))
        for index in range(count)
    )


def _projected_capture(origin, settings, rows):
    with origin.open_reader() as reader:
        captured = admission.begin_capture(
            origin,
            reader,
            settings,
            RULES,
            context=_context(settings),
            snapshot_at=STAMP,
            limits=LIMITS,
            projection_version=1,
        )
        return admission.seal_capture(captured, rows)


def _projected_store(origin, settings, receipt, rows, *, parameters=None):
    with repo.candidate_write_transaction(origin.writer):
        received = admission.admit_store(origin.writer, receipt, current_context=_context(settings))
        run_id = repo.insert_candidate_run(
            origin.writer,
            generated_at=STAMP,
            power="synthetic",
            mode="synthetic",
            reference_system="Synthetic",
            parameters={KEY: 1} if parameters is None else parameters,
            candidate_count=receipt.count,
            creation=received.creation,
        )
        for row in rows:
            repo.insert_encoded_candidate(origin.writer, run_id, row, creation=received.creation)
        proof = admission.finish_payload(received)
    return run_id, proof, admission.complete_store(received)


@pytest.mark.parametrize("projected", [True, False])
def test_sealing_disk_rows_checks_their_bytes_once_and_matches_ordinary_rows(conn, settings, monkeypatch, projected):
    _ready(conn, settings)
    rows = tuple(
        repo.encode_candidate_values(
            rank,
            _values(
                {
                    **({KEY: 1} if projected else {}),
                    "best_activity": "mining",
                    "activity_scores": [{"key": "mining", "merits_per_hour": rank * 10}],
                }
            ),
        )
        for rank in (1, 2)
    )
    data = b"".join(repo.encoded_candidate_bytes(row) for row in rows)
    spool = candidates._RankingSpool(BytesIO(data), len(rows), len(data))
    capture = _projected_capture if projected else _capture
    with open_origin(conn) as origin:
        expected = capture(origin, settings, rows)
        check = repo.checked_candidate_frame
        checked = []

        def check_row(row):
            checked.append(row[0])
            return check(row)

        monkeypatch.setattr(repo, "checked_candidate_frame", check_row)
        monkeypatch.setattr(spool, "_checked_rows", lambda: pytest.fail("Instance supplied its own evidence"))
        sealed = capture(origin, settings, spool)
    assert checked == [1, 2]
    assert (sealed.payload_digest, sealed.count, sealed.filter_text) == (
        expected.payload_digest,
        expected.count,
        expected.filter_text,
    )
    if projected:
        assert json.loads(sealed.filter_text)["lead"]["mining"]["median"] == 15


def test_foreign_row_source_cannot_supply_prechecked_evidence(conn, settings):
    class OrdinaryRows(tuple):
        def _checked_rows(self):
            pytest.fail("An ordinary row source supplied its own evidence")

    _ready(conn, settings)
    with open_origin(conn) as origin, pytest.raises(admission.RankingAdmissionError, match="projection"):
        _projected_capture(origin, settings, OrdinaryRows(_rows(projected=False)))


@pytest.mark.parametrize("interrupt", ["checkpoint", "snapshot"])
def test_failed_disk_seal_releases_the_file_for_another_read(conn, settings, interrupt):
    _ready(conn, settings)
    rows = _rows(2)
    data = b"".join(repo.encoded_candidate_bytes(row) for row in rows)
    spool = candidates._RankingSpool(BytesIO(data), len(rows), len(data))
    with open_origin(conn) as origin, origin.open_reader() as reader:
        capture = admission.begin_capture(
            origin,
            reader,
            settings,
            RULES,
            context=_context(settings),
            snapshot_at=STAMP,
            limits=LIMITS,
            projection_version=1,
        )

        def checkpoint():
            if interrupt == "checkpoint":
                raise InterruptedError("Ranking paused")
            origin.invalidate()

        with pytest.raises(InterruptedError if interrupt == "checkpoint" else RankingOriginError):
            admission.seal_capture(capture, spool, checkpoint=checkpoint)
        assert tuple(spool) == rows


def test_filter_values_use_all_rows_and_the_retained_activity_medians(conn, settings, monkeypatch):
    _ready(conn, settings)
    scores = [
        [{"key": "mining", "merits_per_hour": 20}, {"key": "transport", "merits_per_hour": None}],
        {"mining": {"key": "mining", "merits_per_hour": 10.5}},
        [{"key": "mining", "merits_per_hour": 1000}],
    ]
    rows = tuple(
        repo.encode_candidate_values(
            index + 1,
            {
                **_values(
                    {
                        KEY: 1,
                        "activity_scores": entry,
                        "best_activity": "mining" if index != 1 else "transport",
                        "best_method": "laser",
                        "pp_activity": "undermining",
                        "faction_state": "Civil Liberty",
                        "station_state": "CivilLiberty",
                    }
                ),
                "status": "exclu" if index == 2 else "recommandable",
            },
        )
        for index, entry in enumerate(scores)
    )
    with open_origin(conn) as origin:
        receipt = _projected_capture(origin, settings, rows)
        run_id, proof, _ = _projected_store(origin, settings, receipt, rows)
    original = json.loads(repo.latest_candidate_run(conn)["parameters"])
    packet = original[ranking_filters.PARAMETER]
    with monkeypatch.context() as patch:
        patch.setattr(views, "_candidate_choice_rows", lambda *_: pytest.fail("Native filters reread the rows"))
        expected = views.candidate_choices(conn)
    assert expected["bgs"] == ["CivilLiberty"]
    assert expected["lead"] == {
        "mining": {"median": 15.25, "count": 2, "rows": 2, "lead": 1},
        "transport": {"median": None, "count": 0, "rows": 1, "lead": 1},
    }
    # Missing metadata, an unsupported version, mismatched contents or a summary from another
    # payload must all use the original rows. The recorded calculation stays readable.
    raw = json.loads(packet["values"])
    invalid = [
        {**raw, "power": [{}]},
        {**raw, "doing": [None]},
        {**raw, "lead": {"mining": 5}},
        {**raw, "lead": {"mining": {**raw["lead"]["mining"], "rows": 4}}},
        {**raw, "lead": {"mining": {**raw["lead"]["mining"], "median": "15.25"}}},
    ]
    for replacement in (
        None,
        {**packet, "version": 2},
        {**packet, "values": "{}"},
        ranking_filters.pack(packet["values"], "0" * len(proof.payload_digest)),
        *(ranking_filters.pack(json.dumps(value), proof.payload_digest) for value in invalid),
    ):
        parameters = dict(original)
        if replacement is None:
            parameters.pop(ranking_filters.PARAMETER)
        else:
            parameters[ranking_filters.PARAMETER] = replacement
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE candidate_runs SET parameters=? WHERE run_id=?", (json.dumps(parameters), run_id))
        conn.execute("COMMIT")
        assert views.candidate_choices(conn) == expected


def test_oversized_or_deep_legacy_headers_keep_the_original_menu(conn, settings):
    _ready(conn, settings)
    rows = (repo.encode_candidate_values(1, _values({"best_method": "laser", "best_activity": "mining"})),)
    with open_origin(conn) as origin:
        receipt = _capture(origin, settings, rows)
        run_id, _, _ = _store(origin, settings, receipt, rows)
    expected = views.candidate_choices(conn)
    assert expected["doing"] == ["mining"]
    nested = "[" * 5000 + "null" + "]" * 5000
    for value in (nested, json.dumps("x" * (candidates.RANKING_MAX_PARAMETERS_BYTES + 1)), "{"):
        parameters = '{"ranking_filter_values":' + value + "}"
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE candidate_runs SET parameters=? WHERE run_id=?", (parameters, run_id))
        conn.execute("COMMIT")
        assert views.candidate_choices(conn) == expected


def test_optional_filter_limits_leave_the_ranking_and_legacy_choices_available(conn, settings, monkeypatch):
    _ready(conn, settings)
    rows = (
        repo.encode_candidate_values(
            1,
            _values(
                {
                    KEY: 1,
                    "best_activity": "mining",
                    "activity_scores": [{"key": "mining", "merits_per_hour": 82}],
                }
            ),
        ),
    )
    with open_origin(conn) as origin:
        # Fixed-size padding leaves room for ordinary provenance, but not the optional menu.
        receipt = _projected_capture(origin, settings, rows)
        assert receipt.filter_text
        _projected_store(origin, settings, receipt, rows, parameters={KEY: 1, "padding": "x" * 3400})
        assert ranking_filters.PARAMETER not in json.loads(repo.latest_candidate_run(conn)["parameters"])
        assert views.candidate_choices(conn)["lead"]["mining"]["median"] == 82
        with monkeypatch.context() as patch:
            patch.setattr(ranking_filters, "_MAX_SAMPLES", 0)
            receipt = _projected_capture(origin, settings, rows)
        assert receipt.filter_text is None
        _projected_store(origin, settings, receipt, rows)
    assert views.candidate_choices(conn)["lead"]["mining"]["count"] == 1


@pytest.mark.parametrize("count", [0, 1])
def test_projection_marker_binds_empty_and_nonempty_publication(conn, settings, count):
    _ready(conn, settings)
    rows = _rows(count)
    with open_origin(conn) as origin:
        receipt = _projected_capture(origin, settings, rows)
        run_id, proof, publication = _projected_store(origin, settings, receipt, rows)
        parameters = json.loads(repo.latest_candidate_run(conn)["parameters"])
        assert parameters[KEY] == parameters[repo.CANDIDATE_PROOF_PARAMETER]["projection_version"] == 1
        assert proof.projection_version == 1 and publication.current
        assert admission.parse_proof(parameters) == proof
        assert repo.candidate_head_token(conn, max_parameters_bytes=4096).run_id == run_id
        assert len(views.candidates_view(conn)["rows"]) == count
        with origin.open_reader() as reader:
            current = admission.read_context(origin, reader, settings, RULES, context=_context(settings), limits=LIMITS)
            assert admission.qualify_use(proof, current, usage="automatic", publication=publication).state == "current"


def test_legacy_full_proof_and_rows_remain_readable(conn, settings):
    _ready(conn, settings)
    rows = _rows(projected=False)
    with open_origin(conn) as origin:
        receipt = _capture(origin, settings, rows)
        _, proof, _ = _store(origin, settings, receipt, rows)
    parameters = json.loads(repo.latest_candidate_run(conn)["parameters"])
    assert KEY not in parameters and "projection_version" not in parameters[repo.CANDIDATE_PROOF_PARAMETER]
    assert admission.parse_proof(parameters) == proof and proof.projection_version is None
    assert views.candidates_view(conn)["rows"][0]["evidence"] == {"full": True}


@pytest.mark.parametrize("value", [None, True, False, 0, 2, "1", 1.0, {}, []])
def test_closed_evidence_marker_refuses_unknown_or_wrong_type(value):
    with pytest.raises(repo.CandidateWriteError, match="projection"):
        repo.encode_candidate_values(1, _values({KEY: value}))
    with pytest.raises(repo.CandidateWriteError, match="projection"):
        views._decode_candidate({"evidence": json.dumps({KEY: value})})


@pytest.mark.parametrize("projected", [False, True])
def test_capture_refuses_row_format_mismatch(conn, settings, projected):
    _ready(conn, settings)
    with open_origin(conn) as origin, pytest.raises(admission.RankingAdmissionError, match="projection"):
        if projected:
            _capture(origin, settings, _rows(projected=True))
        else:
            _projected_capture(origin, settings, _rows(projected=False))
    assert repo.latest_candidate_run(conn) is None


def test_projected_creation_refuses_missing_run_marker_before_rows(conn, settings):
    _ready(conn, settings)
    with open_origin(conn) as origin:
        rows = _rows()
        receipt = _projected_capture(origin, settings, rows)
        with pytest.raises(repo.CandidateWriteError, match="projection"):
            _projected_store(origin, settings, receipt, rows, parameters={})
    assert repo.latest_candidate_run(conn) is None


def test_projected_creation_refuses_full_row_and_rolls_back(conn, settings):
    _ready(conn, settings)
    with open_origin(conn) as origin:
        receipt = _projected_capture(origin, settings, _rows())
        with pytest.raises(repo.CandidateWriteError, match="projection"):
            _projected_store(origin, settings, receipt, _rows(projected=False))
    assert repo.latest_candidate_run(conn) is None


@pytest.mark.parametrize("value", [None, True, 2, "1", "absent"])
def test_changed_head_marker_refuses_proof_and_head(conn, settings, value):
    _ready(conn, settings)
    with open_origin(conn) as origin:
        rows = _rows()
        receipt = _projected_capture(origin, settings, rows)
        run_id, _, _ = _projected_store(origin, settings, receipt, rows)
    parameters = json.loads(repo.latest_candidate_run(conn)["parameters"])
    if value == "absent":
        parameters.pop(KEY)
    else:
        parameters[KEY] = value
    assert isinstance(admission.parse_proof(parameters), admission.AdmissionRefusal)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE candidate_runs SET parameters=? WHERE run_id=?", (json.dumps(parameters), run_id))
    conn.execute("COMMIT")
    with pytest.raises(repo.CandidateWriteError, match="projection"):
        repo.candidate_head_token(conn, max_parameters_bytes=4096)


@pytest.mark.parametrize("projected", [False, True])
def test_reader_refuses_row_run_marker_mismatch(projected):
    evidence = {KEY: 1} if projected else {}
    with pytest.raises(repo.CandidateWriteError, match="projection"):
        views._decode_candidate({"evidence": json.dumps(evidence)}, projection_version=None if projected else 1)


@pytest.mark.parametrize(
    ("parameters", "evidence", "captured_version"),
    [
        ({KEY: 1}, {}, None),
        ({KEY: None}, {}, 1),
        ({KEY: True}, {}, 1),
        ({KEY: 2}, {}, 1),
        ({}, {}, 1),
        ({}, {KEY: None}, 1),
        ({}, {KEY: False}, 1),
        ({}, {KEY: 2}, 1),
    ],
)
def test_received_store_refuses_projection_as_invalid_data_before_transaction(
    settings, monkeypatch, parameters, evidence, captured_version
):
    def unexpected_transaction(*_args, **_kwargs):
        pytest.fail("Invalid projection opened a write transaction")

    monkeypatch.setattr(repo, "candidate_write_transaction", unexpected_transaction)
    # Deliberately malformed transport bypasses the encoder to exercise the
    # receiving boundary; the real encoder already refuses these markers.
    row = (*_rows(projected=False)[0][:-1], json.dumps(evidence))
    receipt = SimpleNamespace(capture=SimpleNamespace(projection_version=captured_version))
    with pytest.raises(candidates.RankingDataRejected, match="projection"):
        candidates.store_received(
            object(),
            settings,
            (row,),
            parameters,
            None,
            receipt=receipt,
            current_context={},
            expected_selection_stamp="synthetic",
            expected_role_fingerprint=None,
            prose=rank_prose.canonical("fr"),
        )


def test_received_projection_failure_waits_for_new_inputs_without_selection_retry(owner, monkeypatch):
    from emerit.app.jobs import Job
    from tests.test_ship_roles_engine import NOW

    engine, _settings, requests = owner
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())
    engine._job_candidates()
    previous = tuple(repo.latest_candidate_run(engine._job_conn))
    requests.clear()

    def rejected(*_args, **_kwargs):
        raise candidates.RankingDataRejected("Ranking projection differs from its capture")

    monkeypatch.setattr(candidates, "store_received", rejected)
    job = Job("candidates", "Synthetic", engine._job_candidates, requested="synthetic")
    engine.scheduler.add(job)
    assert engine.scheduler.run_job(job) == "erreur"
    assert job.last_outcome == "invalid_data"
    assert job.blocked_inputs_revision == job.inputs_revision
    assert job.requested is None and job.due_at is None
    assert requests == []
    assert tuple(repo.latest_candidate_run(engine._job_conn)) == previous
