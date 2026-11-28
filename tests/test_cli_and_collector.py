# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import json
from pathlib import Path

import pytest

from emerit import cli
from emerit.collector import run_backfill, run_collector
from emerit.config import Settings
from emerit.storage import db
from tests.conftest import market_json, sample_events, write_journal


def test_config_command_prints_effective_settings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(
        ["--no-env-file", "--data-dir", str(tmp_path / "d"), "--journal-dir", str(tmp_path / "j"), "config"]
    )
    assert code == 0
    output = capsys.readouterr().out
    assert "db_path" in output and str(tmp_path / "j") in output


def test_status_without_database(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(
        ["--no-env-file", "--data-dir", str(tmp_path / "d"), "--journal-dir", str(tmp_path / "j"), "status"]
    )
    assert code == 1
    assert "aucune base" in capsys.readouterr().out


def test_backfill_then_status(settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", sample_events())
    assert run_backfill(settings) == 0
    code = cli.main(
        ["--no-env-file", "--data-dir", str(settings.data_dir), "--journal-dir", str(settings.journal_dir), "status"]
    )
    assert code == 0
    output = capsys.readouterr().out
    assert "journal_events: 13" in output
    assert "systems_with_powerplay: 2" in output
    assert "stronghold_carriers" in output


def test_collector_end_to_end_without_eddn(settings: Settings) -> None:
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", sample_events())
    (settings.journal_dir / "Market.json").write_text(json.dumps(market_json()), encoding="utf-8")
    assert run_collector(settings, duration=1.5, enable_eddn=False) == 0
    conn = db.connect_readonly(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == 13
        assert conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 1
        assert conn.execute("SELECT trigger FROM market_snapshots").fetchone()[0] == "startup"
        runs = conn.execute("SELECT started_at, stopped_at, version FROM collector_runs").fetchone()
        assert runs["stopped_at"] is not None and runs["version"]
        assert conn.execute("SELECT COUNT(*) FROM signal_sightings").fetchone()[0] == 2
    finally:
        conn.close()


def test_collector_refuses_missing_journal_dir(settings: Settings) -> None:
    from dataclasses import replace

    missing = replace(settings, journal_dir=settings.journal_dir / "absent")
    assert run_collector(missing, duration=0.1, enable_eddn=False) == 2


def test_logging_without_stderr_only_writes_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import logging
    import sys

    from emerit.logging_setup import configure_logging

    monkeypatch.setattr(sys, "stderr", None)
    configure_logging("INFO", tmp_path / "logs")
    logging.getLogger("emerit.test").info("sans console")
    for handler in list(logging.getLogger().handlers):
        handler.flush()
    assert (tmp_path / "logs" / "emerit.log").read_text(encoding="utf-8").strip().endswith("sans console")
    assert not any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        for h in logging.getLogger().handlers
    )
