# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
from pathlib import Path

import pytest

from emerit.catalog import MINEABLE_COMMODITIES
from emerit.config import ConfigError, load_settings, parse_env_file


def test_parse_env_file_handles_quotes_comments_and_prefix(tmp_path: Path) -> None:
    env = tmp_path / "env"
    env.write_text(
        "# commentaire\n"
        'EMERIT_JOURNAL_DIR="C:/Jeux/Elite Dangerous"\n'
        "EMERIT_DATA_DIR=\n"
        "EMERIT_LOG_LEVEL=debug # niveau\n"
        "export EMERIT_BUBBLE_RADIUS_LY='800'\n"
        "AUTRE=valeur\n",
        encoding="utf-8",
    )
    values = parse_env_file(env)
    assert values["EMERIT_JOURNAL_DIR"] == "C:/Jeux/Elite Dangerous"
    assert values["EMERIT_DATA_DIR"] == ""
    assert values["EMERIT_LOG_LEVEL"] == "debug"
    assert values["EMERIT_BUBBLE_RADIUS_LY"] == "800"
    assert "AUTRE" not in values


def test_precedence_overrides_then_environ_then_file(tmp_path: Path) -> None:
    env = tmp_path / "env"
    env.write_text(
        "EMERIT_JOURNAL_DIR=fromfile\nEMERIT_DATA_DIR=datafile\nEMERIT_LOG_LEVEL=WARNING\n", encoding="utf-8"
    )
    settings = load_settings(
        env,
        overrides={"EMERIT_JOURNAL_DIR": "fromcli", "EMERIT_LOG_LEVEL": None},
        environ={"EMERIT_DATA_DIR": "dataenv", "EMERIT_LOG_LEVEL": "DEBUG"},
    )
    assert settings.journal_dir == Path("fromcli")
    assert settings.data_dir == Path("dataenv")
    assert settings.log_level == "DEBUG"


def test_defaults_and_watchlist_parsing(tmp_path: Path) -> None:
    base = {"EMERIT_JOURNAL_DIR": str(tmp_path / "j"), "EMERIT_DATA_DIR": str(tmp_path / "d")}
    settings = load_settings(None, environ=base)
    assert settings.commodity_watchlist == MINEABLE_COMMODITIES
    assert settings.eddn_enabled and settings.journal_backfill and not settings.keep_carrier_markets
    assert settings.db_path == tmp_path / "d" / "emerit.sqlite3"

    everything = load_settings(None, environ={**base, "EMERIT_COMMODITY_WATCHLIST": "*"})
    assert everything.commodity_watchlist is None

    custom = load_settings(None, environ={**base, "EMERIT_COMMODITY_WATCHLIST": "Platinum, $painite_name;"})
    assert custom.commodity_watchlist == frozenset({"platinum", "painite"})

    names = load_settings(
        None, environ={**base, "EMERIT_STRONGHOLD_CARRIER_NAMES": "Stronghold Carrier|Festungsträger"}
    )
    assert names.stronghold_carrier_names == ("Stronghold Carrier", "Festungsträger")


def test_data_dir_inside_journal_dir_is_refused(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    with pytest.raises(ConfigError):
        load_settings(None, environ={"EMERIT_JOURNAL_DIR": str(journal), "EMERIT_DATA_DIR": str(journal / "emerit")})


def test_invalid_values_are_reported(tmp_path: Path) -> None:
    base = {"EMERIT_JOURNAL_DIR": str(tmp_path / "j"), "EMERIT_DATA_DIR": str(tmp_path / "d")}
    with pytest.raises(ConfigError):
        load_settings(None, environ={**base, "EMERIT_EDDN_ENABLED": "peut-être"})
    with pytest.raises(ConfigError):
        load_settings(None, environ={**base, "EMERIT_BUBBLE_RADIUS_LY": "loin"})
    with pytest.raises(ConfigError):
        load_settings(None, environ={**base, "EMERIT_LOG_LEVEL": "VERBOSE"})


def test_describe_has_no_surprises(tmp_path: Path) -> None:
    settings = load_settings(
        None, environ={"EMERIT_JOURNAL_DIR": str(tmp_path / "j"), "EMERIT_DATA_DIR": str(tmp_path / "d")}
    )
    described = settings.describe()
    assert described["journal_dir"] == str(tmp_path / "j")
    assert "platinum" in described["commodity_watchlist"]


def test_window_choices_apply_on_restart_with_explicit_launch_options_taking_precedence(settings, conn, monkeypatch):
    from emerit import cli
    from emerit import startup_preferences as prefs
    from emerit.app.engine import AppEngine

    engine = AppEngine(settings)
    original = engine.startup_options()
    changes = {
        "offline_mode": True,
        "eddn_enabled": True,
        "journal_backfill": True,
        "update_check": False,
        "jobs_enabled": False,
        "keep_carrier_markets": True,
        "commodity_watchlist": "Painite, $platinum_name;",
        "log_level": "DEBUG",
        "archive_days": 3,
        "markets_interval_hours": 1.5,
    }
    try:
        handle = engine.save_startup_options(changes)
        handle.result(10)
        assert handle.committed and not handle.error
        assert handle.receipt["commodity_watchlist"] == "painite, platinum"
        assert engine.startup_options() == {**original, **handle.receipt}
        assert not engine.settings.offline_mode
        monkeypatch.setenv("EMERIT_UPDATE_CHECK", "true")
        args = cli.build_parser().parse_args(
            [
                "--no-env-file",
                "--data-dir",
                str(settings.data_dir),
                "--journal-dir",
                str(settings.journal_dir),
                "--log-level",
                "WARNING",
                "ui",
                "--no-eddn",
                "--no-journal",
            ]
        )
        restarted = prefs.for_launch(cli.settings_from_args(args))
        assert restarted.offline_mode and restarted.keep_carrier_markets and restarted.update_check
        assert not restarted.eddn_enabled and not restarted.journal_backfill and not restarted.jobs_enabled
        assert restarted.markets_interval_hours == 1.5 and restarted.archive_days == 3
        assert restarted.log_level == "WARNING" and restarted.commodity_watchlist == {"painite", "platinum"}
        assert {"log_level", "update_check", "eddn_enabled", "journal_backfill"} <= restarted.locked_startup_options
        assert "locked_startup_options" not in restarted.describe()
        locked = AppEngine(restarted)
        try:
            with pytest.raises(ValueError):
                locked.save_startup_options({"update_check": False, "offline_mode": False})
        finally:
            locked.stop()
        assert prefs.for_launch(settings).log_level == "DEBUG"
    finally:
        engine.stop()


def test_startup_preferences_reject_bad_edits_and_merge_independent_changes(settings, conn):
    from dataclasses import replace

    from emerit import startup_preferences as prefs
    from emerit.app.engine import AppEngine
    from emerit.storage import db, repo

    engine = AppEngine(settings)
    try:
        original = engine.startup_options()
        for changes in (
            {"market_max_age_hours": settings.market_fresh_hours - 1},
            {"markets_interval_hours": 0.1},
            {"offline_mode": 1},
            {"journal_poll_seconds": float("nan")},
            {"archive_days": 0.5},
            {"reference_system": "new"},
            {"update_url": "https://example.invalid"},
        ):
            with pytest.raises(ValueError):
                engine.save_startup_options(changes)
        assert engine.startup_options() == original
        # Another committed edit makes a draft inconsistent just before this save.
        with db.write_transaction(conn):
            prefs.save(conn, settings, {"market_fresh_hours": 300.0})
        refused = engine.save_startup_options({"market_max_age_hours": 200.0, "offline_mode": True})
        with pytest.raises(ValueError):
            refused.result(10)
        assert not refused.committed and engine.startup_options() == original
        assert repo.get_meta(conn, prefs.META_PREFIX + "offline_mode") is None
        handle = engine.save_startup_options({"enrich_per_run": 0, "commodity_watchlist": "*"})
        handle.result(10)
        restarted = prefs.for_launch(settings)
        assert restarted.enrich_per_run == 0 and restarted.commodity_watchlist is None
        assert restarted.market_fresh_hours == 300
        with db.write_transaction(conn):
            prefs.save(conn, settings, {"commodity_watchlist": "", "market_max_age_hours": 10, "market_fresh_hours": 1})
        assert prefs.for_launch(settings).commodity_watchlist == MINEABLE_COMMODITIES
        with db.write_transaction(conn):
            repo.set_meta(conn, prefs.META_PREFIX + "offline_mode", "damaged")
            repo.set_meta(conn, prefs.META_PREFIX + "log_level", '"unknown level"')
        recovered = prefs.for_launch(settings)
        assert recovered.offline_mode and recovered.log_level == settings.log_level
        assert recovered.enrich_per_run == 0 and recovered.market_max_age_hours == 10
        explicit = replace(settings, locked_startup_options=frozenset({"offline_mode"}), offline_mode=False)
        assert not prefs.for_launch(explicit).offline_mode
        with db.write_transaction(conn):
            prefs.save(conn, settings, {"offline_mode": False, "log_level": "WARNING"})
        repaired = prefs.for_launch(settings)
        assert not repaired.offline_mode and repaired.log_level == "WARNING"
    finally:
        engine.stop()
