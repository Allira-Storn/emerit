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
