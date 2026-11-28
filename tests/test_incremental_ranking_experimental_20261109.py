"""Synthetic tests of experimental incremental ranking; not a delivery receipt."""

import pytest

from emerit import candidates, i18n, rank_prose, terms
from emerit.records import MarketItem, PPObservation
from emerit.rules import load_rules
from emerit.storage import repo
from tests.test_candidates import NOW, _ago, _res, _ring, _station, _system


@pytest.fixture(autouse=True)
def _data_dir(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)


def test_incremental_frames_match_historical_order_and_digest(settings):
    shared = [{"ring": "Synthetic support", "class": "icy"}]
    rows = [
        candidates.Candidate(1, "Même", score=2, evidence={"rings": shared}),
        candidates.Candidate(2, "Même", score=2, evidence={"rings": shared}),
        candidates.Candidate(3, "Autre", score=1),
        *(candidates.Candidate(i, f"Synthetic {i}") for i in range(4, 11)),
    ]
    projection = rank_prose.canonical("fr")
    expected = candidates.encode_ranking(sorted(rows, key=candidates._candidate_rank_key), projection)
    with candidates.incremental_ranking(projection, settings=settings) as collector:
        for item in rows:
            collector.add(item)
        spool = collector.finish()
        actual = tuple(spool)
        assert actual == tuple(spool) == expected
        old_hash, new_hash = repo.candidate_payload_hasher(), repo.candidate_payload_hasher()
        for old, new in zip(expected, actual, strict=True):
            old_hash.update(repo.encoded_candidate_bytes(old))
            new_hash.update(repo.encoded_candidate_bytes(new))
        assert old_hash.digest() == new_hash.digest()
        assert [r[1] for r in actual if r[2] == "Même"] == [1, 2]


@pytest.mark.parametrize("summary", [False, True])
def test_final_rank_preserves_every_byte_of_the_received_ship_and_price(settings, monkeypatch, summary):
    projection = rank_prose.canonical("fr")
    name = 'Étoile "[1,2]"'
    ship = {"fingerprint": "outfit", "name": name, "method": "laser", "sell_price": 211_807}
    rows = [
        candidates.Candidate(
            address,
            name,
            score=address % 3,
            evidence={"mining_ship_options": [ship], "mining_quote": {"station": name, "prices": [1, 55_439]}},
        )
        for address in range(101, 0, -1)
    ]
    ordered = sorted(rows, key=candidates._candidate_rank_key)
    with candidates.spool_ranking(ordered, projection, settings=settings, summary=summary) as expected:
        frames = tuple(expected.frames())
        catalogue = expected.ship_catalogue
    with candidates.incremental_ranking(projection, settings=settings, summary=summary) as collector:
        for row in rows:
            collector.add(row)
        monkeypatch.setattr(candidates, "RANKING_MAX_SPOOL_BYTES", sum(map(len, frames)))
        monkeypatch.setattr(repo, "checked_candidate_frame", lambda _: pytest.fail("numbering revalidated the payload"))
        result = collector.finish()
        assert tuple(result.frames()) == frames
        assert result.ship_catalogue == catalogue
        if summary:
            assert candidates.received_ship_catalogue(catalogue) is not None


@pytest.mark.parametrize("changed", ["length", "rank"])
def test_numbering_refuses_an_unexpected_provisional_frame_format(settings, monkeypatch, changed):
    encode = repo.encode_candidate_frame

    def other_format(rank, values):
        row, frame = encode(2 if changed == "rank" else rank, values)
        if changed == "length":
            frame = len(frame).to_bytes(8, "big") + frame[8:]
        return row, frame

    monkeypatch.setattr(repo, "encode_candidate_frame", other_format)
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
        collector.add(candidates.Candidate(1, "Synthetic"))
        with pytest.raises(candidates.RankingSpoolError):
            collector.finish()


@pytest.mark.parametrize("count", [0, 1, 33])
def test_batch_pauses_make_progress_and_empty_passes_still_check_stop(settings, count):
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
        for i in range(count):
            collector.add(candidates.Candidate(i + 1, f"Synthetic {i}"))
        collector.prepare_order()
        positions, checks = [], []
        spool = collector.finish(
            pace=lambda: positions.append(collector._final.tell()), check_cancel=lambda: checks.append(True)
        )
        assert len(spool) == count and checks
        assert bool(positions) == bool(count)
        assert positions == sorted(set(positions))
        assert all(position < collector._final.tell() for position in positions)
        if count > 16:
            assert len(positions) > 1


def test_rank_growth_checks_final_frame_limit(settings, monkeypatch):
    projection = rank_prose.canonical("fr")
    rows = [candidates.Candidate(1, "Même") for _ in range(10)]
    size_one = len(repo.encoded_candidate_bytes(repo.encode_candidate_values(1, rows[0].as_row()))) - 8
    monkeypatch.setattr(candidates, "RANKING_MAX_ROW_BYTES", size_one)
    with candidates.incremental_ranking(projection, settings=settings) as collector:
        for item in rows:
            collector.add(item)
        with pytest.raises(candidates.RankingCapacityExceeded, match="row bytes"):
            collector.finish()


@pytest.mark.parametrize(("shortfall", "refuses_during_add"), [(0, False), (1, True)])
def test_incremental_spool_checks_total_before_and_after_numbering(
    settings, monkeypatch, shortfall, refuses_during_add
):
    projection = rank_prose.canonical("fr")
    rows = [candidates.Candidate(i, f"Star {i}") for i in range(10)]
    raw = candidates.encode_ranking(sorted(rows, key=candidates._candidate_rank_key), projection)
    final = sum(len(repo.encoded_candidate_bytes(row)) for row in raw)
    # The provisional ranks each occupy one digit; the last ranked frame needs a second.
    monkeypatch.setattr(candidates, "RANKING_MAX_SPOOL_BYTES", final - 1 - shortfall)
    with candidates.incremental_ranking(projection, settings=settings) as collector:
        if refuses_during_add:
            for row in rows[:-1]:
                collector.add(row)
            with pytest.raises(candidates.RankingCapacityExceeded, match="total bytes"):
                collector.add(rows[-1])
        else:
            for row in rows:
                collector.add(row)
            with pytest.raises(candidates.RankingCapacityExceeded, match="total bytes"):
                collector.finish()


def test_provisional_corruption_rejected_and_files_closed(settings):
    with pytest.raises(candidates.RankingSpoolError):
        with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
            collector.add(candidates.Candidate(1, "Synthetic"))
            provisional, final = collector._provisional, collector._final
            provisional.flush()
            provisional.truncate(9)
            collector.finish()
    assert provisional.closed and final.closed


def test_valid_but_altered_provisional_frame_is_rejected(settings):
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
        collector.add(candidates.Candidate(1, "Synthetic"))
        provisional = collector._provisional
        provisional.seek(0)
        frame = provisional.read()
        assert b"Synthetic" in frame
        provisional.seek(0)
        provisional.write(frame.replace(b"Synthetic", b"Synthatic", 1))
        with pytest.raises(candidates.RankingSpoolError, match="changed"):
            collector.finish()


def test_body_oserror_is_not_relabelled_and_files_are_closed(settings):
    with pytest.raises(OSError, match="external transaction error"):
        with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
            provisional, final = collector._provisional, collector._final
            raise OSError("external transaction error")
    assert provisional.closed and final.closed


def test_spool_failure_irrevocably_invalidates_capture(settings, monkeypatch):
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:

        def unavailable(*_args):
            raise candidates.RankingSpoolError("synthetic disk failure")

        monkeypatch.setattr(collector, "_add_encoded", unavailable)
        with pytest.raises(candidates.RankingSpoolError, match="synthetic disk failure"):
            collector.add(candidates.Candidate(1, "Z"))
        with pytest.raises(candidates.RankingSpoolError, match="already complete"):
            collector.finish()


def test_key_error_irrevocably_invalidates_capture(settings, monkeypatch):
    original = candidates._candidate_rank_key

    def failing(candidate):
        if candidate.system_address == 2:
            raise ValueError("synthetic invalid rank")
        return original(candidate)

    monkeypatch.setattr(candidates, "_candidate_rank_key", failing)
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
        collector.add(candidates.Candidate(1, "A"))
        with pytest.raises(candidates.RankingKeyRejected, match="cannot be constructed"):
            collector.add(candidates.Candidate(2, "B"))
        with pytest.raises(candidates.RankingSpoolError, match="already complete"):
            collector.finish()


def test_row_count_error_invalidates_capture_before_index_grows(settings, monkeypatch):
    monkeypatch.setattr(candidates, "RANKING_MAX_ROWS", 1)
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
        collector.add(candidates.Candidate(1, "C"))
        with pytest.raises(candidates.RankingCapacityExceeded, match="rows"):
            collector.add(candidates.Candidate(2, "A"))
        assert len(collector._offsets) == 1
        with pytest.raises(candidates.RankingSpoolError, match="already complete"):
            collector.finish()


def test_charged_index_limit_rejects_before_append(settings, monkeypatch):
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
        collector.add(candidates.Candidate(1, "A"))
        first_charge = collector._index_bytes
        monkeypatch.setattr(candidates, "_RANKING_INDEX_MAX_CHARGED_BYTES", first_charge)
        with pytest.raises(candidates.RankingCapacityExceeded, match="index bytes"):
            collector.add(candidates.Candidate(2, "A"))
        assert collector._index_bytes == first_charge and len(collector._offsets) == 1
        with pytest.raises(candidates.RankingSpoolError, match="already complete"):
            collector.finish()


@pytest.mark.parametrize("invalid", [object(), float("nan")])
def test_unsupported_index_key_does_not_publish(settings, monkeypatch, invalid):
    monkeypatch.setattr(candidates, "_candidate_rank_key", lambda _candidate: (invalid,))
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
        with pytest.raises(candidates.RankingKeyRejected, match="unsupported"):
            collector.add(candidates.Candidate(1, "A"))
        assert not collector._offsets
        with pytest.raises(candidates.RankingSpoolError, match="already complete"):
            collector.finish()


def test_native_generator_emits_same_rows_and_sorted_keys(conn, settings):
    for address in range(1, 5):
        _system(conn, address, f"Synthetic {address}", "Li Yong-Rui", "Exploited", x=address)
        _res(conn, address, "res_high", "eddn", 1)
    rules, projection = load_rules(), rank_prose.canonical("fr")
    expected = candidates.generate_messages(conn, settings, rules, now=NOW)
    with candidates.incremental_ranking(projection, settings=settings) as collector:
        returned = candidates.generate_messages(conn, settings, rules, now=NOW, _stream_sink=collector.add)
        assert returned == []
        assert tuple(collector.finish()) == candidates.encode_ranking(expected, projection)


def test_historical_facade_does_not_forward_the_private_sink(monkeypatch):
    seen = []

    def legacy(
        _conn,
        _settings,
        _rules,
        *,
        now,
        commodities,
        methods,
        pace,
        reference_system,
        terms_lang,
        selection,
        role_snapshot,
    ):
        seen.append(True)
        return []

    monkeypatch.setattr(candidates, "generate", legacy)
    assert candidates.generate_messages(object(), object(), object()) == []
    assert seen == [True]


def test_earlier_spool_error_stops_later_evaluation(conn, settings, monkeypatch):
    for address in (1, 2):
        _system(conn, address, f"Synthetic {address}", "Li Yong-Rui", "Exploited", x=address)
        _res(conn, address, "res_high", "eddn", 1)
    original = candidates.evaluate_system
    calls = []

    def later_failure(*args, **kwargs):
        calls.append(True)
        if len(calls) == 2:
            raise ValueError("synthetic later evaluation")
        return original(*args, **kwargs)

    monkeypatch.setattr(candidates, "evaluate_system", later_failure)
    monkeypatch.setattr(candidates, "RANKING_MAX_ROW_BYTES", 1)
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
        with pytest.raises(candidates.RankingCapacityExceeded, match="row bytes"):
            candidates.generate_messages(conn, settings, load_rules(), now=NOW, _stream_sink=collector.add)
    assert len(calls) == 1


def test_three_targets_share_support_and_keep_exact_rows(conn, settings):
    power = "Arissa Lavigny-Duval"
    for address in range(1, 5):
        name = f"Synthetic {address}"
        _system(
            conn,
            address,
            name,
            power if address == 1 else None,
            "Fortified" if address == 1 else "Unoccupied",
            x=address,
        )
        if address > 1:
            repo.record_pp_observation(
                conn,
                PPObservation(
                    address, name, _ago(0.5), None, "eddn", "FSDJump", None, "Unoccupied", [power], 0.5, 10, 20, None, 1
                ),
                60,
            )
        _res(conn, address, "res_high", "eddn", 1)
        _ring(conn, address, name, 1, name + " 1", [(name + " 1 A Ring", "eRingClass_Icy")])
        repo.upsert_ring_signals(
            conn, address, name, 1, name + " 1 A Ring", {"bromellite": 2, "lowtemperaturediamond": 2}, _ago(1), "eddn"
        )
        if address > 1:
            _station(conn, 100 + address, address, "Synthetic Port", "L")
            repo.record_market_observations(
                conn,
                100 + address,
                _ago(1),
                None,
                "eddn",
                [MarketItem("bromellite", 40000, 0, 3000, 0), MarketItem("lowtemperaturediamond", 100000, 0, 3000, 0)],
                None,
            )
    rules, projection = load_rules(), rank_prose.canonical("fr")
    expected = candidates.generate_messages(conn, settings, rules, now=NOW)
    targets = [candidate for candidate in expected if candidate.pp_activity == "acquisition"]
    assert len(targets) == 3
    assert all(candidate.evidence["acquisition_source"]["name"] == "Synthetic 1" for candidate in targets)
    assert all(candidate.evidence["rings"] is targets[0].evidence["rings"] for candidate in targets)
    with candidates.incremental_ranking(projection, settings=settings) as collector:
        candidates.generate_messages(conn, settings, rules, now=NOW, _stream_sink=collector.add)
        assert tuple(collector.finish()) == candidates.encode_ranking(expected, projection)


@pytest.mark.parametrize(("language", "terms_code"), [("fr", "fr"), ("en", "en"), ("fr", "en"), ("en", "fr")])
def test_actual_shared_support_fields_stay_stable_after_later_evaluations(
    conn, settings, monkeypatch, language, terms_code
):
    """Compare immediate and final keys/frames, including shared ring and body evidence."""
    power = "Arissa Lavigny-Duval"
    for address in range(1, 9):
        name = f"Synthetic {address}"
        source = address in (1, 2)
        _system(conn, address, name, power if source else None, "Fortified" if source else "Unoccupied", x=address)
        if not source:
            repo.record_pp_observation(
                conn,
                PPObservation(
                    address, name, _ago(0.5), None, "eddn", "FSDJump", None, "Unoccupied", [power], 0.5, 10, 20, None, 1
                ),
                60,
            )
        _res(conn, address, "res_high", "eddn", 1)
        _ring(conn, address, name, 1, name + " 1", [(name + " 1 A Ring", "eRingClass_Icy")])
        repo.upsert_ring_signals(
            conn, address, name, 1, name + " 1 A Ring", {"bromellite": 2, "lowtemperaturediamond": 2}, _ago(1), "eddn"
        )
        repo.upsert_body(conn, address, name, 2, name + " 2", "Rocky body", "rocky", True, 850.0, 0.31, _ago(4), "eddn")
        repo.upsert_body_mining_locations(conn, address, name, 2, name + " 2", 3, _ago(3), "eddn")
        if not source:
            _station(conn, 100 + address, address, "Synthetic Port", "L")
            repo.record_market_observations(
                conn,
                100 + address,
                _ago(1),
                None,
                "eddn",
                [
                    MarketItem("bromellite", 40000, 0, 3000, 0),
                    MarketItem("lowtemperaturediamond", 100000, 0, 3000, 0),
                    MarketItem("bastnasite", 90000, 0, 3000, 0),
                    MarketItem("opal", 90000, 0, 3000, 0),
                ],
                None,
            )
    previous_language, previous_terms = i18n.current(), terms.current()
    i18n.install(language)
    terms.install(terms_code)
    try:
        projection = rank_prose.RankProseContext(i18n.interface(), terms_code)
        seen = []
        real_evaluate = candidates.evaluate_system

        def capture(*args, **kwargs):
            candidate = real_evaluate(*args, **kwargs)
            key = candidates._candidate_rank_key(candidate)
            frame = repo.encoded_candidate_bytes(
                repo.encode_candidate_values(
                    1, candidates.materialize_candidate(candidate, projection, display_facts=True).as_row()
                )
            )
            seen.append((candidate, key, frame))
            return candidate

        monkeypatch.setattr(candidates, "evaluate_system", capture)
        rows = candidates.generate_messages(
            conn,
            settings,
            load_rules(),
            now=NOW,
            methods=frozenset({"laser", "core", "planetary"}),
            terms_lang=terms_code,
        )
        assert len(rows) == len(seen) >= 8
        assert any(candidate.pp_activity == "acquisition" for candidate, _, _ in seen)
        assert any(candidate.evidence.get("bodies") for candidate, _, _ in seen)
        by_support = {}
        for candidate, _, _ in seen:
            source = candidate.evidence.get("acquisition_source") or {}
            if source.get("name") and candidate.evidence.get("bodies"):
                by_support.setdefault(source["name"], []).append(candidate)
        peers = next(group for group in by_support.values() if len(group) > 1)
        assert peers[0].evidence["rings"] is peers[1].evidence["rings"]
        assert peers[0].evidence["bodies"][0] is peers[1].evidence["bodies"][0]
        for candidate, key, frame in seen:
            assert candidates._candidate_rank_key(candidate) == key
            assert (
                repo.encoded_candidate_bytes(
                    repo.encode_candidate_values(
                        1, candidates.materialize_candidate(candidate, projection, display_facts=True).as_row()
                    )
                )
                == frame
            )
        expected = candidates.encode_ranking(rows, projection)
        with candidates.incremental_ranking(projection, settings=settings) as collector:
            candidates.generate_messages(
                conn,
                settings,
                load_rules(),
                now=NOW,
                methods=frozenset({"laser", "core", "planetary"}),
                terms_lang=terms_code,
                _stream_sink=collector.add,
            )
            assert tuple(collector.finish()) == expected
    finally:
        i18n.install(previous_language)
        terms.install(previous_terms)
