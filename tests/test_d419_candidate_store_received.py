# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Synthetic tests of the native ranking's producer-to-store boundary."""

import json

import pytest

from emerit import candidates, market_selection, rank_prose
from emerit.storage import repo
from emerit.storage.ranking_origin import open_origin
from tests.test_d419_ranking_admission import _capture, _context, _legacy, _ready, _values


def _received(conn, settings, rows, *, prune_keep=None, expected_role=None, parameters=None):
    with open_origin(conn) as origin:
        receipt = _capture(origin, settings, rows)
        return candidates.store_received(
            conn,
            settings,
            rows,
            parameters or {},
            None,
            receipt=receipt,
            current_context=_context(settings),
            expected_selection_stamp=market_selection.load(conn).stamp,
            expected_role_fingerprint=expected_role,
            prose=rank_prose.canonical("fr"),
            prune_keep=prune_keep,
        )


@pytest.mark.parametrize(
    "evidences, expected_role",
    [
        (({"role_fingerprint": "one"}, {"role_fingerprint": "two"}), "one"),
        (({"role_fingerprint": "one"}, {}), "one"),
        (({"market_selection": {"stamp": "one"}}, {"market_selection": {"stamp": "two"}}), None),
        (({"market_selection": {"stamp": "not-current"}}, {}), None),
    ],
)
def test_conflicting_row_context_is_refused_before_storage(conn, settings, evidences, expected_role):
    _ready(conn, settings)
    if expected_role is not None:
        stamp = market_selection.load(conn).stamp
        evidences = tuple({**value, "market_selection": {"stamp": stamp}} for value in evidences)
    rows = tuple(repo.encode_candidate_values(i + 1, _values(value)) for i, value in enumerate(evidences))
    message = "Ship roles" if expected_role is not None else "market selection"
    with pytest.raises(candidates.RankingDataRejected, match=message):
        _received(conn, settings, rows, expected_role=expected_role)
    assert repo.latest_candidate_run(conn) is None


def test_empty_ranking_is_sealed_and_retention_is_in_the_commit(conn, settings):
    _ready(conn, settings)
    old = _legacy(conn)
    run_id, publication = _received(conn, settings, (), prune_keep=1)
    assert run_id != old
    assert publication.current
    assert repo.latest_candidate_run(conn)["candidate_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 1


def test_missing_market_selection_is_not_inferred_from_another_row(conn, settings):
    _ready(conn, settings)
    stamp = market_selection.load(conn).stamp
    rows = (
        repo.encode_candidate_values(1, _values({"market_selection": {"stamp": stamp}})),
        repo.encode_candidate_values(2, _values({"other": "synthetic"})),
    )
    with pytest.raises(candidates.RankingDataRejected, match="market selection"):
        _received(conn, settings, rows)
    assert repo.latest_candidate_run(conn) is None


@pytest.mark.parametrize("role", [None, "synthetic-role"])
def test_received_rows_keep_their_exact_selection_and_role(conn, settings, role):
    _ready(conn, settings)
    evidence = {"market_selection": {"stamp": market_selection.load(conn).stamp}}
    if role is not None:
        evidence["role_fingerprint"] = role
    rows = (repo.encode_candidate_values(1, _values(evidence)),)
    run_id, publication = _received(conn, settings, rows, expected_role=role)
    assert publication.current
    assert repo.latest_candidates(conn, run_id)[0]["evidence"] == rows[0][-1]


def test_ranking_materialization_refuses_the_first_oversized_row(monkeypatch):
    monkeypatch.setattr(candidates, "RANKING_MAX_ROW_BYTES", 100)
    ranking = [candidates.Candidate(1, "synthetic", evidence={"message": "x" * 1_000})]
    with pytest.raises(candidates.RankingCapacityExceeded, match="row bytes"):
        candidates.encode_ranking(ranking, rank_prose.canonical("fr"))


@pytest.mark.parametrize("role", [None, "synthetic-role"])
def test_empty_ranking_uses_expected_role_instead_of_caller_parameter(conn, settings, role):
    _ready(conn, settings)
    run_id, _ = _received(conn, settings, (), expected_role=role, parameters={"ship_role_fingerprint": "old"})
    stored = json.loads(repo.latest_candidate_run(conn)["parameters"])
    assert repo.latest_candidate_run(conn)["run_id"] == run_id
    assert stored.get("ship_role_fingerprint") == role
