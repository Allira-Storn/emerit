"""Real engine and sale outcomes under synthetic concurrent input changes."""

from __future__ import annotations

from emerit import ranking_admission, trials
from emerit.app import engine as engine_module
from emerit.storage import db, repo
from tests.test_d418_derived_consistency import _seed
from tests.test_law_anchor import FORTIFIED_SYSTEM, RULES, _fortified_base, _fortified_sales
from tests.test_ship_roles_engine import NOW

pytest_plugins = ("tests.test_ship_roles_engine",)


def test_real_candidate_job_survives_irrelevant_commits_during_derivation(owner, monkeypatch):
    engine, settings, _requests = owner
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    other = db.connect(settings.db_path)
    _seed(other)
    finish = trials.Deriver.finish
    writes = []

    def noise(deriver):
        result = finish(deriver)
        other.execute("BEGIN IMMEDIATE")
        repo.set_meta(other, "synthetic:unrelated-during-ranking-derive", str(len(writes)))
        other.execute("COMMIT")
        writes.append(1)
        return result

    monkeypatch.setattr(trials.Deriver, "finish", noise)
    try:
        engine._job_candidates()
        assert writes == [1]
        publication = engine._ranking_publication
        assert publication is not None and publication.current
        assert repo.latest_candidate_run(engine._job_conn) is not None
        assert engine.ranking_still_current(engine.ranking_epoch())
        assert isinstance(publication.proof, ranking_admission.StoredProof)
    finally:
        other.close()


def test_focus_change_during_derivation_retries_and_changes_real_sale_estimate(settings, monkeypatch):
    conn = _fortified_base(settings)
    other = db.connect(settings.db_path)
    finish = trials.Deriver.finish
    attempts = []

    def new_focus(deriver):
        result = finish(deriver)
        attempts.append(1)
        if len(attempts) == 1:
            other.execute("BEGIN IMMEDIATE")
            repo.set_system_focus(other, FORTIFIED_SYSTEM, "Juniper Reach", "2025-04-23", True, "2025-04-23T07:00:00Z")
            other.execute("COMMIT")
        return result

    monkeypatch.setattr(trials.Deriver, "finish", new_focus)
    try:
        assert trials.ensure_derived(conn, settings, RULES)
        assert attempts == [1, 1]
        sale = _fortified_sales(conn)["C"]
        assert sale["expected_merits"] == sale["merits"] == 26_899
        assert sale["expected_focused"] is None
        assert trials.ensure_derived(conn, settings, RULES) is False
    finally:
        other.close()
        conn.close()
