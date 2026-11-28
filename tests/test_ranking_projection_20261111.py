"""Persisted summaries retain decisions and every existing list presentation."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from emerit import candidates, i18n, market_selection, rank_prose, ship_role_reader, ship_roles, terms
from emerit.app import destinations_view, present, views
from emerit.records import PPObservation
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _ago, _market, _populate, _res, _ring, _station
from tests.test_ship_role_candidates import custom, stored


@pytest.fixture
def corpus(conn, settings):
    """Native observations span supports, uncertain states, exclusions and methods."""
    conn.execute("BEGIN IMMEDIATE")
    _populate(conn)
    _ring(conn, 200, "Beta", 1, "Beta 1", [("Beta 1 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 200, "Beta", 1, "Beta 1 A Ring", {"platinum": 2}, _ago(1), "synthetic")
    _station(conn, 2001, 200, "Beta Port", "L")
    _market(conn, 2001, "platinum", 100_000, 3000, 1)
    for address in (801, 802):
        name = f"Synthetic acquisition {address}"
        repo.upsert_system(conn, address, name, 4.0 + address % 2, 0.0, 0.0, _ago(1))
        repo.record_pp_observation(
            conn,
            PPObservation(
                address,
                name,
                _ago(1),
                None,
                "synthetic",
                "FSDJump",
                None,
                "Unoccupied",
                [settings.power],
                0.5,
                10,
                20,
                None,
                1,
            ),
            60,
        )
        _res(conn, address, "res_high", "synthetic", 1)
        _station(conn, address * 10, address, name + " Port", "L")
        _market(conn, address * 10, "platinum", 220_000, 3000, 1)
    kind = RULES.planetary["iridium"][0]
    repo.upsert_body(conn, 100, "Alpha", 10, "Alpha 3", kind, kind, True, 100, 0.2, _ago(1), "synthetic")
    repo.upsert_body_mining_locations(conn, 100, "Alpha", 10, "Alpha 3", 1, _ago(1), "synthetic")
    _market(conn, 1001, "iridium", 210_000, 400, 1)
    _ring(conn, 400, "Delta", 8, "Delta 8", [("Delta 8 A Ring", "eRingClass_MetalRich")])
    repo.upsert_ring_signals(conn, 400, "Delta", 8, "Delta 8 A Ring", {"monazite": 1}, _ago(1), "synthetic")
    _market(conn, 4001, "monazite", 400_000, 200, 1)
    conn.execute("COMMIT")
    return conn, settings


def generated(corpus, role, language, client):
    conn, settings = corpus
    if role == "split":
        stored(
            conn,
            laser_mining=custom("laser_mining", 40, "M", methods=("laser",)),
            planetary_mining=custom(
                "planetary_mining", 100, "L", methods=("planetary",), vehicle=next(iter(RULES.rhino.vehicles))
            ),
        )
    elif role == "core":
        stored(conn, laser_mining=custom("laser_mining", 70, "M", methods=("core",)))
    else:
        document = ship_roles.convert_legacy(methods=("laser", "planetary"), pad="L")
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document))
        conn.execute("COMMIT")
    projection = rank_prose.RankProseContext(i18n.lang(language), client)
    with terms.using(client):
        result = candidates.generate_messages(conn, settings, RULES, now=NOW, terms_lang=client)
        full = [candidates.materialize_candidate(item, projection, display_facts=True).as_row() for item in result]
        compact = [candidates.ranking_candidate_row(item, projection) for item in result]
    assert len(result) >= 7
    assert any(item.status == "exclu" for item in result)
    assert {item.pp_activity for item in result} >= {"acquisition", "undermining", "reinforcement"}
    return result, full, compact, projection


def store_rows(conn, rows, settings, *, projected):
    parameters = {market_selection.PARAMETER: market_selection.load(conn).stamp}
    if projected:
        parameters["ranking_projection"] = 1
    with repo.candidate_write_transaction(conn):
        run = repo.insert_candidate_run(
            conn,
            generated_at=NOW.isoformat(),
            power=settings.power,
            mode=candidates.MODE,
            reference_system=settings.reference_system,
            parameters=parameters,
            candidate_count=len(rows),
        )
        for rank, row in enumerate(rows, 1):
            repo.insert_candidate(conn, run, rank, row)
    return run


def copy_database(source):
    target = sqlite3.connect(":memory:", isolation_level=None)
    target.row_factory = sqlite3.Row
    source.backup(target)
    return target


FILTERS = (
    {},
    {"hide_excluded": True},
    {"status": "exclu"},
    {"commodity": "platinum"},
    {"max_distance": 30},
    {"power": "Li Yong-Rui"},
    {"power_not": "Li Yong-Rui"},
    {"state": "Stronghold"},
    {"res": "res_high"},
    {"site": "metallic"},
    {"hotspot": "platinum"},
    {"overlap": True},
    {"vulnerable": True},
    {"price_min": 60_000},
    {"price_max": 60_000},
    {"demand_min": 2500},
    {"pad_min": "L"},
    {"carrier": "présent"},
    {"method": "laser"},
    {"method": "core"},
    {"method": "planetary"},
    {"verif": "M"},
    {"max_age_hours": 48},
    {"activity": "acquisition"},
    {"max_front": 20},
    {"max_population": 1_000_000},
    {"ssp_max": "standard"},
    {"bfp_max": "standard"},
    {"bgs_state": "boom"},
    {"search": "Alpha Port"},
    {"search": "Synthetic acquisition"},
    {"doing": "sell_mined_resources"},
)


@pytest.mark.parametrize("role", ("split", "core", "unknown"))
@pytest.mark.parametrize("language,client", (("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")))
def test_native_list_cells_tooltips_details_and_sql_are_unchanged(corpus, role, language, client):
    source, settings = corpus
    result, full, compact, projection = generated(corpus, role, language, client)
    with closing(copy_database(source)) as old, closing(copy_database(source)) as new:
        store_rows(old, full, settings, projected=False)
        store_rows(new, compact, settings, projected=True)
        spec = present.CandidateFilter(hide_excluded=False)
        left = views.candidates_page(old, spec, now=NOW)["rows"]
        right = views.candidates_page(new, spec, now=NOW)["rows"]
        assert len(left) == len(right) == len(result)
        for native, old_row, new_row in zip(result, left, right, strict=True):
            assert old_row["system_address"] == new_row["system_address"]
            # Exact original scalar columns; only the explicit evidence format differs.
            assert {k: v for k, v in old_row.items() if k != "evidence"} == {
                k: v for k, v in new_row.items() if k != "evidence"
            }
            for renderer, args in ((present.candidate_row, (NOW,)), (present.candidate_tooltips, (RULES, NOW))):
                assert renderer(old_row, *args, lang=projection.lang, terms_code=client) == renderer(
                    new_row, *args, lang=projection.lang, terms_code=client
                )
            for mining in (False, True):
                kwargs = {"mining": mining, "lang": projection.lang, "terms_code": client}
                old_detail = destinations_view.candidate_detail(old_row, RULES, NOW, **kwargs)
                new_detail = destinations_view.candidate_detail(new_row, RULES, NOW, **kwargs)
                assert destinations_view.detail_html(old_detail) == destinations_view.detail_html(new_detail)
            # Projection does not mutate the full object requested by sheets and CLI JSON.
            assert (
                candidates.materialize_candidate(native, projection, display_facts=True).as_row()
                == full[result.index(native)]
            )
        for changes in FILTERS:
            selected = replace(spec, **changes)
            old_page = views.candidates_page(old, selected, limit=3, now=NOW)
            new_page = views.candidates_page(new, selected, limit=3, now=NOW)
            assert (old_page["total"], old_page["filtered"]) == (new_page["total"], new_page["filtered"])
            assert [r["system_address"] for r in old_page["rows"]] == [r["system_address"] for r in new_page["rows"]]
        for key in present.SORTABLE_KEYS:
            for descending in (False, True):
                sort = ((key, descending), ("rank", False))
                for origin in (None, (10.0, 0.0, 0.0)):
                    before = views.candidates_page(old, spec, sort, 5, now=NOW, reference=origin)
                    after = views.candidates_page(new, spec, sort, 5, now=NOW, reference=origin)
                    assert [(r["system_address"], r["distance_ly"]) for r in before["rows"]] == [
                        (r["system_address"], r["distance_ly"]) for r in after["rows"]
                    ]
        assert views.candidate_choices(old) == views.candidate_choices(new)
        assert views.activity_ranges(old) == views.activity_ranges(new)
        for reader in (repo.candidates_to_rerank, repo.station_free_rows, repo.activity_estimates):
            assert [tuple(row) for row in reader(old, 1)] == [tuple(row) for row in reader(new, 1)]


def test_native_projection_reduces_whole_frames_without_removing_any_candidates(corpus, monkeypatch, record_property):
    result, full, compact, projection = generated(corpus, "split", "fr", "fr")
    full_frames = [repo.encoded_candidate_bytes(repo.encode_candidate_values(n, row)) for n, row in enumerate(full, 1)]
    compact_frames = [
        repo.encoded_candidate_bytes(repo.encode_candidate_values(n, row)) for n, row in enumerate(compact, 1)
    ]
    old_bytes, new_bytes = sum(map(len, full_frames)), sum(map(len, compact_frames))
    record_property("native_full_bytes", old_bytes)
    record_property("projected_bytes", new_bytes)
    record_property("native_candidates", len(result))
    assert new_bytes < old_bytes
    # The same real producer rows cross the same budget only in the full representation.
    budget = (old_bytes + new_bytes) // 2
    monkeypatch.setattr(candidates, "RANKING_MAX_PAYLOAD_BYTES", budget)
    with pytest.raises(candidates.RankingCapacityExceeded) as refused:
        candidates.encode_ranking(result, projection)
    assert refused.value.dimension == "total bytes"
    projected = candidates.encode_ranking(result, projection, summary=True)
    assert len(projected) == len(result)
    assert [row[1] for row in projected] == [item.system_address for item in result]
    assert sum(len(repo.encoded_candidate_bytes(row)) for row in projected) == new_bytes
    assert all(json.loads(row[-1])["ranking_projection"] == 1 for row in projected)


def test_full_fresh_evaluation_keeps_sheet_evidence(corpus):
    source, settings = corpus
    result, full, compact, projection = generated(corpus, "split", "en", "fr")
    native = next(item for item in result if item.system_address == 100)
    with terms.using("fr"):
        fresh = candidates.evaluate_one_messages(source, 100, "Alpha", settings, RULES, now=NOW)
    rich = candidates.materialize_candidate(fresh, projection, display_facts=True).as_row()
    assert rich["evidence"]["stations"]
    assert rich["evidence"]["bodies"]
    assert "ring_options" in rich["evidence"]
    assert "ranking_projection" not in rich["evidence"]
    row = candidates.ranking_candidate_row(native, projection)
    assert not {"stations", "bodies", "ring_options", "role_contexts"} & row["evidence"].keys()
    assert set(views.CANDIDATE_EVIDENCE_FIELDS) <= candidates.RANKING_PROJECTION_ROOTS
