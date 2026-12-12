# SPDX-License-Identifier: GPL-3.0-or-later
"""Historical display reads a native proved head without current role admission."""

import json
from dataclasses import replace

import pytest

from emerit import candidates, loops, market_selection, ranking_admission, ranking_filters, ship_role_reader, trials
from emerit.app import present, views
from emerit.app.engine import AppEngine
from emerit.storage import db, repo
from emerit.storage.ranking_origin import open_origin
from tests.test_candidates import NOW, RULES, _system
from tests.test_d419_candidate_store_received import _received
from tests.test_d419_ranking_admission import LIMITS, STAMP, _context, _legacy, _ready, _values
from tests.test_ranking_projection_versions_20261111 import KEY, _projected_capture, _projected_store


@pytest.fixture(autouse=True)
def frozen_business_clock(monkeypatch):
    monkeypatch.setattr(candidates, "now_iso", lambda: STAMP)
    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)


def _stored(conn, settings, *, methods=None, ship=None):
    _ready(conn, settings)
    stamp = market_selection.load(conn).stamp
    evidence = {
        "market_selection": {"stamp": stamp},
        "best_activity": "sell_mined_resources",
        "system_factor": 2.0,
        "merits_per_hour_est": 100.0,
    }
    if ship is not None:
        evidence["activity_ships"] = {"sell_mined_resources": ship}
    values = {**_values(evidence), "distance_ly": 12.5}
    rows = (repo.encode_candidate_values(1, values),)
    parameters = {"required_pad": "L", "mining_methods": [] if methods is None else methods}
    return _received(conn, settings, rows, parameters=parameters)[0]


@pytest.fixture
def engine(settings):
    app = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW, background_writes=False)
    yield app
    app.stop()


def test_persisted_proved_head_survives_restart_without_role_receipt(conn, settings, engine, monkeypatch):
    run_id = _stored(conn, settings)
    monkeypatch.setattr(ship_role_reader, "load", lambda *_a, **_k: pytest.fail("historical read consulted roles"))
    monkeypatch.setattr(engine, "_ranking_acquire", lambda *_a, **_k: pytest.fail("strict admission was called"))
    assert engine._ranking_publication is None and engine._role_snapshot is None
    page = engine.historical_candidates_page(present.CandidateFilter(), (("rate", True),), 30)
    assert page["ranking_state"] == "historical" and page["ranking_snapshot_at"] == STAMP
    assert page["run"]["run_id"] == run_id and len(page["rows"]) == page["total"] == 1
    assert page["rows"][0]["distance_ly"] == 12.5
    context = page["historical_context"]
    assert context["reference_system"] == "Kamadhenu" and context["required_pad"] == "L"
    assert context["mining_methods"] is None and context["ship_configuration_recorded"] is False
    assert page["ranking_epoch"] == engine.ranking_epoch()


def test_saved_distance_filter_and_unknown_values_are_not_recomputed(conn, settings, engine):
    _stored(conn, settings, methods=["laser"])
    spec = present.CandidateFilter(max_distance=10)
    page = engine.historical_candidates_page(spec, (("score", True),), 30)
    assert page["ranking_state"] == "historical" and page["filtered"] == 0
    assert page["historical_context"]["mining_methods"] == ["laser"]
    spec = replace(spec, max_distance=15)
    page = engine.historical_candidates_page(spec, (("rate", True), ("score", True)), 30)
    assert page["filtered"] == 1 and page["rows"][0]["distance_ly"] == 12.5


def test_recorded_ship_is_identified_in_the_historical_profile_and_row(conn, settings, engine):
    _stored(conn, settings, ship={"name": "Copper", "model": "lakonminer", "pad": "M", "capacity": 240})
    page = engine.historical_candidates_page(present.CandidateFilter(), (), 30)
    context = page["historical_context"]
    assert context["ship_configuration_recorded"]
    assert "colonne Vaisseau" in present.historical_ranking_context(context)
    assert "Copper" in present.historical_candidate_row(page["rows"][0])[present.COLUMN_INDEX["ship"]]


def test_unknown_saved_departure_does_not_become_current_reference(conn, settings, engine):
    _stored(conn, replace(settings, reference_system=None))
    page = engine.historical_candidates_page(present.CandidateFilter(), (), 30)
    assert page["ranking_state"] == "historical" and page["rows"][0]["distance_ly"] is None
    assert page["historical_context"]["reference_system"] is None
    page = engine.historical_candidates_page(present.CandidateFilter(max_distance=20), (), 30)
    assert page["ranking_state"] == "unavailable" and page["ranking_reason"] == "historical_reference_unknown"


def test_unproved_legacy_head_is_not_historical(conn, settings, engine):
    _ready(conn, settings)
    _legacy(conn)
    page = engine.historical_candidates_page(present.CandidateFilter(), (), 30)
    assert page["ranking_state"] == "unavailable" and page["ranking_reason"] == "invalid_provenance"
    assert page["historical_context"] is None and page["rows"] == []


def test_missing_head_is_not_invented(conn, engine):
    page = engine.historical_candidates_page(present.CandidateFilter(), (), 30)
    assert page["ranking_state"] == "unavailable" and page["historical_context"] is None


@pytest.mark.parametrize("previous_version", [41, 42])
def test_previous_derivation_survives_upgrade_as_history_until_the_next_publication(
    conn, settings, engine, monkeypatch, previous_version
):
    projection = repo.CANDIDATE_PROJECTION_PARAMETER
    parameters = {projection: 1, ranking_admission.MINING_POLICY_PARAMETER: ranking_admission.MINING_POLICY_VERSION}
    with monkeypatch.context() as previous:
        previous.setattr(trials, "DERIVE_VERSION", previous_version)
        previous.setattr(ranking_admission, "DERIVE_VERSION", previous_version)
        _ready(conn, settings)
        evidence = {projection: 1, "merits_per_hour_est": 1234}
        rows = (repo.encode_candidate_values(1, _values(evidence)),)
        with open_origin(conn) as origin:
            receipt = _projected_capture(origin, settings, rows)
            old_id, old_proof, _ = _projected_store(origin, settings, receipt, rows, parameters=parameters)

    _ready(conn, settings)
    page = engine.historical_candidates_page(present.CandidateFilter(), (), 30)
    assert page["ranking_state"] == "historical" and page["ranking_snapshot_at"] == STAMP
    assert page["run"]["run_id"] == old_id and page["total"] == 1
    cells = present.historical_candidate_row(page["rows"][0])
    assert cells[present.COLUMN_INDEX["score"]] == present.amount_text(1234)
    with open_origin(conn) as origin:
        with origin.open_reader() as reader:
            current = ranking_admission.read_context(
                origin, reader, settings, RULES, context=_context(settings), limits=LIMITS
            )
            assert current.head_proof == ranking_admission.AdmissionRefusal("unsupported_semantics")
            for usage in ("destinations", "automatic", "current_comparison", "activity_ranges", "ledger_prediction"):
                assert ranking_admission.qualify_use(old_proof, current, usage=usage).state == "unavailable"
        new_rows = (repo.encode_candidate_values(1, _values({projection: 1, "merits_per_hour_est": 9876})),)
        receipt = _projected_capture(origin, settings, new_rows)
        new_id, proof, publication = _projected_store(origin, settings, receipt, new_rows, parameters=parameters)
        with origin.open_reader() as reader:
            current = ranking_admission.read_context(
                origin, reader, settings, RULES, context=_context(settings), limits=LIMITS
            )
            assert (
                ranking_admission.qualify_use(proof, current, usage="destinations", publication=publication).state
                == "current"
            )
    page = engine.historical_candidates_page(present.CandidateFilter(), (), 30)
    assert page["run"]["run_id"] == new_id != old_id and page["rows"][0]["merits_per_hour_est"] == 9876


@pytest.mark.parametrize(
    "field,value",
    [
        ("semantics", -1),
        ("snapshot_at", "invalid"),
        ("count", 999),
        ("derive_version", 40),
        ("derive_version", 41),
        ("derive_version", ranking_admission.DERIVE_VERSION + 1),
    ],
)
def test_invalid_persisted_proof_is_refused(conn, settings, engine, field, value):
    import json

    run_id = _stored(conn, settings)
    run = repo.latest_candidate_run(conn)
    parameters = json.loads(run["parameters"])
    parameters[repo.CANDIDATE_PROOF_PARAMETER][field] = value
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE candidate_runs SET parameters = ? WHERE run_id = ?", (json.dumps(parameters), run_id))
    conn.execute("COMMIT")
    page = engine.historical_candidates_page(present.CandidateFilter(), (), 30)
    assert page["ranking_state"] == "unavailable" and page["rows"] == []


def test_source_epoch_change_rejects_a_late_snapshot(conn, settings, engine, monkeypatch):
    _stored(conn, settings)
    original = views.candidates_page

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        engine._ranking_epoch = "synthetic-new-request"
        return result

    monkeypatch.setattr(views, "candidates_page", changed)
    page = engine.historical_candidates_page(present.CandidateFilter(), (), 30)
    assert page["ranking_state"] == "unavailable" and page["ranking_reason"] == "source_changed"


def test_snapshot_keeps_one_head_across_unrelated_commit(conn, settings, engine, monkeypatch):
    run_id = _stored(conn, settings)
    original = views.candidates_page
    calls = []

    def other_commit(reader, *args, **kwargs):
        assert reader.in_transaction
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, "synthetic:unrelated", "changed")
            other.execute("COMMIT")
        finally:
            other.close()
        calls.append(True)
        return original(reader, *args, **kwargs)

    monkeypatch.setattr(views, "candidates_page", other_commit)
    page = engine.historical_candidates_page(present.CandidateFilter(), (), 30)
    assert calls == [True] and page["ranking_state"] == "historical"
    assert page["run"]["run_id"] == page["historical_context"]["run_id"] == run_id


def test_closed_reason_does_not_export_unexpected_text():
    from emerit.app.engine import _closed_ranking_reason

    assert _closed_ranking_reason("owner_generation_changed") == "owner_generation_changed"
    assert _closed_ranking_reason("private exception text") == "unclassified"


MINING = candidates.MINING_ACTIVITY
BOUNTY = "bounty_hunting"
SCORE = (("score", True),)


def _activity_archive(conn, settings):
    _ready(conn, settings)
    _system(conn, 100, "Chosen", None, None, 100)
    rows = []
    for rank, (key, distance) in enumerate(
        [(MINING, 1), (MINING, 2), (BOUNTY, 20), (loops.COMBINED, 1), (BOUNTY, 3), (BOUNTY, None)], 1
    ):
        address = 100 + rank
        if distance is not None:
            _system(conn, address, f"Test {rank}", None, None, 100 + distance)
        evidence = {KEY: 1, "best_activity": key, "merits_per_hour_est": 1000 - rank}
        values = {**_values(evidence), "system_address": address, "distance_ly": 1000}
        rows.append(repo.encode_candidate_values(rank, values))
    with open_origin(conn) as origin:
        receipt = _projected_capture(origin, settings, rows)
        _, proof, _ = _projected_store(
            origin,
            settings,
            receipt,
            rows,
            parameters={
                KEY: 1,
                "activities": [MINING, BOUNTY, loops.TRANSPORT, loops.FLOOD],
                ranking_admission.MINING_POLICY_PARAMETER: ranking_admission.MINING_POLICY_VERSION,
            },
        )
    return proof


@pytest.mark.parametrize("lookup", ["new", "old", "corrupt"])
def test_preview_filters_before_page_and_uses_chosen_distance(conn, settings, lookup):
    proof = _activity_archive(conn, settings)
    head = repo.latest_candidate_run(conn)
    parameters = json.loads(head["parameters"])
    packet = parameters[ranking_filters.PARAMETER]
    chosen = frozenset({BOUNTY, loops.TRANSPORT})
    assert ranking_filters.leading_activity_mask(packet, proof.payload_digest, 6, chosen) == bytes([0, 0, 1, 0, 1, 1])
    if lookup != "new":
        values = json.loads(packet["values"])
        if lookup == "old":
            del values["leaders"]
        else:
            values["leaders"] = "AAAAAA"
        packet = ranking_filters.pack(json.dumps(values), proof.payload_digest)
        parameters[ranking_filters.PARAMETER] = packet
        conn.execute(
            "UPDATE candidate_runs SET parameters = ? WHERE run_id = ?", (json.dumps(parameters), proof.run_id)
        )
        assert ranking_filters.leading_activity_mask(packet, proof.payload_digest, 6, chosen) is None
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, background_writes=False)
    try:
        engine.set_profile(activities=chosen, reference="Chosen")
        previous = conn.total_changes
        spec = present.CandidateFilter(max_distance=5)
        page = engine.historical_candidates_page(spec, SCORE, 1)
        assert page["ranking_state"] == "historical"
        assert page["historical_context"]["reference_system"] == "Synthetic"
        assert page["historical_context"]["distance_origin"] == "Chosen"
        assert page["historical_context"]["activity_preview"]
        assert page["filtered_lower_bound"] and page["filtered"] == 2
        assert [(row["rank"], row["distance_ly"]) for row in page["rows"]] == [(5, 3)]
        last = engine.historical_candidates_page(spec, SCORE, 1, offset=1)
        assert not last.get("filtered_lower_bound") and last["filtered"] == 2
        assert [(row["rank"], row["distance_ly"]) for row in last["rows"]] == [(6, None)]
        assert not engine.historical_candidates_page(present.CandidateFilter(doing=MINING), SCORE, 5)["rows"]
        assert conn.total_changes == previous
        engine.set_profile(activities=chosen | {loops.FLOOD})
        combined = engine.historical_candidates_page(spec, SCORE, 5)
        assert [row["best_activity"] for row in combined["rows"]] == [loops.COMBINED, BOUNTY, BOUNTY]
        assert repo.latest_candidate_run(conn)["run_id"] == proof.run_id
    finally:
        engine.stop()
