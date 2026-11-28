# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Premier lancement sans `.env` (décision D163) : la puissance vient de la configuration, du choix mémorisé en base ou
des journaux, le lieu de départ du siège de la puissance ; sans rien, la ligne de commande le dit."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from emerit import cli, profile
from emerit.config import Settings
from emerit.journal import identity
from emerit.rules import load_rules
from emerit.storage import db, repo, schema
from tests.conftest import write_journal

RULES = load_rules()


def _ev(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2026-09-20T{stamp}Z", "event": event, **fields}


def _session(name: str, *events: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        _ev("10:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("10:00:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        *events,
    ]


def test_the_pledged_power_is_read_from_the_newest_session(tmp_path: Path) -> None:
    journals = tmp_path / "journal"
    journals.mkdir()
    assert identity.pledged_power(None) is None and identity.pledged_power(journals) is None
    write_journal(
        journals,
        "Journal.2026-09-18T100000.01.log",
        _session("a", _ev("10:00:06", "Powerplay", Power="Zemina Torval", Rank=10, Merits=1, TimePledged=1)),
    )
    assert identity.pledged_power(journals) == "Zemina Torval"
    # une session plus récente : le jeu écrit l'abréviation, et un changement en cours de session l'emporte
    write_journal(
        journals,
        "Journal.2026-09-19T100000.01.log",
        _session(
            "b",
            _ev("10:00:06", "Powerplay", Power="A. Lavigny-Duval", Rank=10, Merits=1, TimePledged=1),
            _ev("11:00:00", "PowerplayLeave", Power="A. Lavigny-Duval"),
            _ev("11:00:10", "PowerplayJoin", Power="Denton Patreus"),
        ),
    )
    assert identity.pledged_power(journals) == "Denton Patreus"
    # un fichier de suite sans en-tête ne dit rien : la session précédente fait foi
    write_journal(journals, "Journal.2026-09-19T110000.02.log", [_ev("11:30:00", "Music", MusicTrack="NoTrack")])
    assert identity.pledged_power(journals) == "Denton Patreus"
    # la session la plus récente sans engagement : aucune puissance, même si une plus ancienne en avait une
    write_journal(journals, "Journal.2026-09-20T100000.01.log", _session("c"))
    assert identity.pledged_power(journals) is None


def test_the_profile_resolves_power_and_reference_in_order(tmp_path: Path) -> None:
    journals = tmp_path / "journal"
    journals.mkdir()
    write_journal(
        journals,
        "Journal.2026-09-20T100000.01.log",
        _session("a", _ev("10:00:06", "Powerplay", Power="Aisling Duval", Rank=10, Merits=1, TimePledged=1)),
    )
    settings = Settings(journal_dir=journals, data_dir=tmp_path / "data")
    assert settings.power == "" and settings.reference_system == ""
    # journaux seuls
    done = profile.complete(settings, RULES, None)
    assert done.power == "Aisling Duval" and done.reference_system == RULES.headquarters["Aisling Duval"] == "Cubeo"
    # le choix mémorisé en base passe avant les journaux
    settings.data_dir.mkdir()
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, profile.POWER_META_KEY, "Edmund Mahon")
    conn.execute("COMMIT")
    done = profile.complete(settings, RULES, conn)
    assert done.power == "Edmund Mahon" and done.reference_system == "Gateway"
    conn.close()
    # la configuration passe avant les journaux, et un lieu de départ configuré reste
    configured = Settings(
        journal_dir=journals, data_dir=tmp_path / "data", power="Zemina Torval", reference_system="Maison"
    )
    assert profile.complete(configured, RULES, None) is configured
    # le choix mémorisé dans la fenêtre passe avant la configuration, comme la fenêtre l'applique à son lancement :
    # la ligne de commande calcule la même puissance (donc le même périmètre des envois Discord)
    conn = db.connect(settings.db_path)
    done = profile.complete(configured, RULES, conn)
    conn.close()
    assert done.power == "Edmund Mahon" and done.reference_system == "Maison"
    assert profile.default_reference(None, RULES) == "" and profile.default_reference("Inconnue", RULES) == ""


def test_the_command_line_says_when_no_power_is_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("EMERIT_POWER", raising=False)
    journals = tmp_path / "journal"
    journals.mkdir()
    args = ["--no-env-file", "--data-dir", str(tmp_path / "data"), "--journal-dir", str(journals)]
    assert cli.main([*args, "strategy"]) == 2
    assert "aucune puissance connue" in capsys.readouterr().out
    assert cli.main([*args, "config"]) == 0  # la configuration s'affiche sans puissance
    out = capsys.readouterr().out
    assert "power = " in out and "reference_system = " in out
    write_journal(
        journals,
        "Journal.2026-09-20T100000.01.log",
        _session("a", _ev("10:00:06", "Powerplay", Power="A. Lavigny-Duval", Rank=10, Merits=1, TimePledged=1)),
    )
    assert cli.main([*args, "config"]) == 0
    out = capsys.readouterr().out
    assert "power = Arissa Lavigny-Duval" in out and "reference_system = Kamadhenu" in out


def test_the_command_line_uses_the_ship_pad_chosen_in_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Le pad de ton vaisseau choisi dans « Ce que j'évalue » (`ui:required_pad`) passe avant `EMERIT_REQUIRED_PAD`,
    comme dans la fenêtre : `emerit sheet` et `emerit candidates` évaluent et disent le même pad qu'elle (la fiche se
    réclame de « ton profil »). Une valeur illisible laisse la configuration."""
    monkeypatch.delenv("EMERIT_REQUIRED_PAD", raising=False)
    journals = tmp_path / "journal"
    journals.mkdir()
    settings = Settings(
        journal_dir=journals, data_dir=tmp_path / "data", power="Zemina Torval", reference_system="Maison"
    )
    assert settings.required_pad == "M" and profile.complete(settings, RULES, None) is settings
    settings.data_dir.mkdir()
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, profile.PAD_META_KEY, "L")
    conn.execute("COMMIT")
    assert profile.complete(settings, RULES, conn).required_pad == "L"
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, profile.PAD_META_KEY, "XL")
    conn.execute("COMMIT")
    assert profile.complete(settings, RULES, conn) is settings
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, profile.PAD_META_KEY, "S")
    conn.execute("COMMIT")
    conn.close()
    args = ["--no-env-file", "--data-dir", str(settings.data_dir), "--journal-dir", str(journals), "config"]
    assert cli.complete_profile(settings).required_pad == "S"
    assert cli.main(args) == 0
    assert "required_pad = S" in capsys.readouterr().out
