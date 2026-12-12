"""The real ranking owner seals and reads its own synthetic basket evidence."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime

import pytest

from emerit import candidates, i18n, net, powerplay, rank_prose, sheet, terms, trials
from emerit.app import engine as engine_module
from emerit.app import live, present, views
from emerit.powerplay import parse_timestamp
from emerit.records import StationSighting
from emerit.storage import db, repo
from tests.test_candidates import _res, _ring
from tests.test_mining_loops import AMBER, LINDEN, SUPPORT, TARGET, _afternoon

NOW = parse_timestamp("2026-10-03T12:42:00Z")


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.mark.parametrize("initial_mining", [True, False])
def test_actual_producer_seals_receipt_and_market_change_retires_its_admission(settings, monkeypatch, initial_mining):
    from emerit import collector

    for module in (engine_module, live, collector, powerplay, trials):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setattr(
        net.HttpClient, "request", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network"))
    )
    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False, reference_system="Appui")
    connection = _afternoon(settings)
    try:
        _res(connection, TARGET, "res_high", "journal", 2)
        _ring(connection, SUPPORT, "Appui", 3, "Appui 3", [("Appui 3 A Ring", "eRingClass_Icy")])
        seen = "2026-10-03T12:38:00Z"
        repo.upsert_ring_signals(
            connection, SUPPORT, "Appui", 3, "Appui 3 A Ring", {"bromellite": 2, "tritium": 1}, seen, "journal"
        )
        for market, name, services in ((AMBER, "<Amber & Co>", ["dock", "rearm"]), (LINDEN, "Linden", ["dock"])):
            repo.upsert_station(
                connection,
                StationSighting(
                    market,
                    TARGET,
                    "Cible",
                    name,
                    "Outpost",
                    None,
                    1600.0,
                    None,
                    services,
                    False,
                    False,
                    seen,
                    "journal",
                    max_pad="L",
                ),
            )
        if not initial_mining:
            repo.set_chosen_activities(connection, {"bounty_hunting"})
        connection.commit()
    finally:
        connection.close()
    engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        if not initial_mining:
            engine.activities = frozenset({"bounty_hunting"})
        engine._job_role_context()
        full_native_rows = {}
        generate = candidates.generate_messages

        def capture_native(*args, **kwargs):
            sink = kwargs["_stream_sink"]

            def retain(candidate):
                if candidate.system_address == TARGET:
                    context = rank_prose.RankProseContext(i18n.interface(), terms.current())
                    full_native_rows[TARGET] = candidates.materialize_candidate(candidate, context).as_row()
                sink(candidate)

            return generate(*args, **{**kwargs, "_stream_sink": retain})

        monkeypatch.setattr(candidates, "generate_messages", capture_native)
        engine._job_candidates()
        publication = engine._ranking_publication
        assert publication is not None and publication.current
        page = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 100)
        assert page["ranking_state"] == "current"
        row = next(item for item in page["rows"] if item["system_address"] == TARGET)
        if not initial_mining:
            # A hunting-only ranking doesn't value ore. Re-enabling mining must
            # rebuild the complete receipt even if the system is already ranked.
            assert row["best_activity"] == "bounty_hunting"
            assert "mining_basket_receipt" not in row["evidence"]
            assert all(a["key"] != "sell_mined_resources" for a in row["activity_scores"])
            engine.set_activities({"bounty_hunting", "sell_mined_resources"})
            engine._job_candidates()
            page = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 100)
            assert page["ranking_state"] == "current"
            row = next(item for item in page["rows"] if item["system_address"] == TARGET)
        receipt = row["evidence"]["mining_basket_receipt"]
        assert receipt["state"] == "complete" and receipt["branch"] == "historical"
        assert row["best_activity"] == "sell_mined_resources"
        mining = next(a for a in row["activity_scores"] if a["key"] == "sell_mined_resources")
        assert candidates.mining_decision_available(mining) and mining["merits_per_hour"] > 0
        assert [(item["commodity"], item["tons"]) for item in receipt["rows"]] == [
            ("bromellite", 194),
            ("tritium", 20),
        ]
        for language in ("fr", "en"):
            lang = i18n.lang(language, strict=True)
            targets = present._synthesis_targets_section(row, row["evidence"], engine.rules, None, None, lang=lang)
            assert ("historical mix" if language == "en" else "panier historique") in str(targets.blocks)
            section = sheet._score_section(
                row["merit_score"], activities=row["activity_scores"], candidate=row, lang=lang, terms_code=language
            )
            document = sheet.Document("Synthetic", "", [], [section])
            rendered = sheet.render_text(document, lang=lang)
            assert ("Historical mix" if language == "en" else "panier historique") in rendered
            assert "bromellite" in rendered.lower() and "tritium" in rendered.lower()
        raw = db.connect(settings.db_path)
        try:
            stored = json.loads(
                raw.execute(
                    "SELECT evidence FROM candidates WHERE system_address = ? ORDER BY run_id DESC LIMIT 1", (TARGET,)
                ).fetchone()[0]
            )
            assert stored["mining_basket_receipt"] == receipt
            assert raw.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
        finally:
            raw.close()
        if not initial_mining:
            # The native Engine seals its publication; exercise the explicit legacy rerank API on a
            # separate unsealed synthetic run containing the actual producer's row, never mutate the seal.
            raw = db.connect(settings.db_path)
            try:
                legacy_row = full_native_rows[TARGET]
                assert legacy_row["evidence"]["mining_basket_receipt"] == receipt
                assert repo.CANDIDATE_PROJECTION_PARAMETER not in legacy_row["evidence"]
                run = repo.insert_candidate_run(
                    raw,
                    generated_at=NOW.isoformat(),
                    power=settings.power,
                    mode="acquisition",
                    reference_system="Appui",
                    parameters={},
                    candidate_count=1,
                )
                repo.insert_candidate(raw, run, 1, legacy_row)
                for chosen in ({"sell_mined_resources"}, {"bounty_hunting"}, {"sell_mined_resources"}):
                    assert candidates.rerank(raw, run, frozenset(chosen)) == 1
                    stored_row = raw.execute("SELECT * FROM candidates WHERE run_id = ?", (run,)).fetchone()
                    current = views._decode_candidate(stored_row)
                    assert current["evidence"]["merit_score"]["merits_per_hour"] > 0
                    for language in ("fr", "en"):
                        lang = i18n.lang(language, strict=True)
                        section = sheet._score_section(
                            current["merit_score"],
                            activities=current["activity_scores"],
                            ticked=current["chosen_activities"],
                            candidate=current,
                            lang=lang,
                            terms_code=language,
                        )
                        text = sheet.render_text(sheet.Document("Synthetic", "", [], [section]), lang=lang)
                        assert ("Historical mix" if language == "en" else "panier historique") in text
                        tooltip = present.destination_score_help(current, lang=lang, terms_code=language)
                        if chosen == {"sell_mined_resources"}:
                            assert (
                                "estimation du minage indisponible"
                                if language == "fr"
                                else "mining estimate unavailable"
                            ) not in tooltip
            finally:
                raw.close()
            return
        prior_epoch = page["ranking_epoch"]
        engine.set_markets_excluded(TARGET, [AMBER]).result(10)
        assert not engine.ranking_still_current(prior_epoch)
        assert (
            engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 100)["ranking_state"] != "current"
        )
    finally:
        engine.stop()
