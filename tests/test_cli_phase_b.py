# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
from pathlib import Path

import pytest

from emerit import cli


def _args(tmp_path: Path, *rest: str) -> list[str]:
    return ["--no-env-file", "--data-dir", str(tmp_path / "d"), "--journal-dir", str(tmp_path / "j"), *rest]


def test_network_commands_refuse_offline_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EMERIT_OFFLINE_MODE", "true")
    assert cli.main(_args(tmp_path, "markets")) == cli.EXIT_OFFLINE
    assert cli.main(_args(tmp_path, "sites")) == cli.EXIT_OFFLINE
    assert cli.main(_args(tmp_path, "powerplay-refresh")) == cli.EXIT_OFFLINE
    assert cli.main(_args(tmp_path, "enrich", "Sol")) == cli.EXIT_OFFLINE
    assert "hors ligne" in capsys.readouterr().out


def test_network_commands_respect_the_floor_shared_with_the_application(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """D168 : un passage fait à l'instant (par l'application ou la ligne de commande) : le suivant attend le
    plancher ; un système enrichi il y a peu n'est pas redemandé."""
    from datetime import UTC, datetime

    from emerit.powerplay import iso_utc
    from emerit.storage import db, repo, schema

    data = tmp_path / "d"
    data.mkdir()
    conn = db.connect(data / "emerit.sqlite3")
    schema.initialize(conn)
    now = datetime.now(UTC)
    conn.execute("BEGIN IMMEDIATE")
    for name in ("markets", "sites", "powerplay", "history"):
        repo.set_meta(conn, f"job:{name}:finished_at", iso_utc(now))
    repo.upsert_system(conn, 10477373803, "Sol", 0.0, 0.0, 0.0, iso_utc(now))
    repo.mark_enriched(conn, 10477373803, iso_utc(now))
    conn.execute("COMMIT")
    conn.close()
    assert cli.main(_args(tmp_path, "markets")) == cli.EXIT_PACED
    assert cli.main(_args(tmp_path, "sites")) == cli.EXIT_PACED
    assert cli.main(_args(tmp_path, "powerplay-refresh")) == cli.EXIT_PACED
    assert cli.main(_args(tmp_path, "history", "catch-up")) == cli.EXIT_PACED
    assert cli.main(_args(tmp_path, "enrich", "Sol")) == 0
    out = capsys.readouterr().out
    assert out.count("plancher") == 4 and "permis dans 30 min" in out and "plancher de 24 h" in out
    assert "Sol (10477373803): enrichi il y a moins de 30 jours, rien demandé" in out


def test_candidates_on_empty_database(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(_args(tmp_path, "candidates")) == 0
    assert "aucun candidat" in capsys.readouterr().out
    assert (tmp_path / "d" / "emerit.sqlite3").is_file()


def test_config_shows_phase_b_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EMERIT_REQUIRED_PAD", "large")
    monkeypatch.setenv("EMERIT_POWER", "A. Lavigny-Duval")
    assert cli.main(_args(tmp_path, "config")) == 0
    output = capsys.readouterr().out
    assert (
        "required_pad = L" in output
        and "power = Arissa Lavigny-Duval" in output
        and "reference_system = Kamadhenu" in output
    )


def test_restart_and_cli_recover_failed_collections_and_keep_success_dates(settings, conn, monkeypatch, capsys):
    from datetime import UTC, datetime, timedelta

    from emerit.app.engine import AppEngine
    from emerit.app.jobs import NETWORK_FLOORS
    from emerit.storage import repo

    failed = datetime(2026, 11, 25, 21, 17, 8, tzinfo=UTC)
    now = failed + timedelta(seconds=3)
    previous = failed - timedelta(days=2)
    names = ("sites", "markets", "history", "enrich")
    conn.execute("BEGIN IMMEDIATE")
    for name in names:
        repo.record_job_run(conn, name, "test", previous.isoformat(), previous.isoformat(), "ok", None)
        repo.set_meta(conn, f"job:{name}:finished_at", previous.isoformat())
        repo.record_job_run(conn, name, "test", failed.isoformat(), failed.isoformat(), "erreur", None)
    repo.upsert_system(conn, 42, "Recent", 0, 0, 0, previous.isoformat())
    repo.mark_enriched(conn, 42, previous.isoformat())
    conn.commit()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: now)
    try:
        engine._register_jobs()
        for name in names:
            job = engine.scheduler.get(name)
            assert (job.last_finished_at, job.last_status, job.last_ok_at) == (failed, "erreur", previous)
            floor = NETWORK_FLOORS[name]
            assert job.due_at == failed + max(floor, timedelta(minutes=30))
            engine.scheduler.request(name, trigger="test")
            assert job.due_at == failed + floor
            deadline = failed + floor
            with pytest.raises(cli.collection_pass.CollectionPaced) as paced:
                with cli._cli_collection(
                    settings, conn, name, clock=lambda at=deadline: at - timedelta(microseconds=1)
                ):
                    pytest.fail("The previous attempt still owns the deadline")
            assert paced.value.wait == timedelta(microseconds=1)
            with cli._cli_collection(settings, conn, name, clock=lambda at=deadline: at):
                pass
        assert repo.get_meta(conn, "job:markets:finished_at") == previous.isoformat()
    finally:
        engine.stop()

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(cli, "datetime", Frozen)
    # A recent known dump remains readable and an unknown name must not contact a community service.
    monkeypatch.setattr(cli, "_client", lambda *_: object())
    assert cli.cmd_enrich(settings, ["Recent"]) == 0
    assert cli.cmd_enrich(settings, ["Unknown"]) == cli.EXIT_PACED
    assert "Recent (42)" in capsys.readouterr().out


def test_newer_cli_result_and_same_second_application_error_restore_their_own_dates(settings, conn):
    from datetime import UTC, datetime, timedelta

    from emerit.app.engine import AppEngine
    from emerit.storage import repo

    failed = datetime(2026, 11, 25, 21, tzinfo=UTC)
    cli_success = failed + timedelta(microseconds=1)
    conn.execute("BEGIN IMMEDIATE")
    for name, stamp in (("markets", cli_success), ("sites", failed)):
        repo.record_job_run(conn, name, "test", failed.isoformat(), failed.isoformat(), "erreur", None)
        repo.set_meta(conn, f"job:{name}:finished_at", stamp.isoformat())
    repo.set_meta(conn, "job:enrich:finished_at", cli_success.isoformat())
    conn.commit()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: cli_success)
    try:
        engine._register_jobs()
        market = engine.scheduler.get("markets")
        assert (market.last_status, market.last_finished_at, market.last_ok_at) == ("ok", cli_success, cli_success)
        sites = engine.scheduler.get("sites")
        assert (sites.last_status, sites.last_finished_at, sites.last_ok_at) == ("erreur", failed, failed)
        enrich = engine.scheduler.get("enrich")
        assert (enrich.last_status, enrich.last_finished_at, enrich.last_ok_at) == (None, cli_success, None)
    finally:
        engine.stop()
