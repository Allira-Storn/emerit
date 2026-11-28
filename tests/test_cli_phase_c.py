# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import sqlite3
from pathlib import Path

import pytest

from emerit import cli, terms
from tests.conftest import sample_events, write_journal


def _args(tmp_path: Path, *rest: str) -> list[str]:
    return ["--no-env-file", "--data-dir", str(tmp_path / "d"), "--journal-dir", str(tmp_path / "j"), *rest]


def test_trials_and_sheet_on_empty_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "j").mkdir()
    monkeypatch.setenv("EMERIT_OFFLINE_MODE", "true")
    assert cli.main(_args(tmp_path, "trials")) == 0
    assert "aucune session" in capsys.readouterr().out
    assert cli.main(_args(tmp_path, "sheet", "Nowhere", "Special")) == 1
    assert "système inconnu : Nowhere Special" in capsys.readouterr().out


def test_rescan_trials_sheet_and_status_with_journal(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    journal_dir = tmp_path / "j"
    journal_dir.mkdir()
    landable = {
        "timestamp": "2026-09-14T18:20:00Z",
        "event": "Scan",
        "ScanType": "Detailed",
        "BodyName": "Test Beta 3 a",
        "BodyID": 11,
        "StarSystem": "Test Beta",
        "SystemAddress": 1002,
        "PlanetClass": "Rocky body",
        "Landable": True,
        "SurfaceGravity": 2.5,
        "DistanceFromArrivalLS": 900.0,
    }
    write_journal(journal_dir, "Journal.2026-09-14T175900.01.log", [*sample_events(), landable])
    assert cli.main(_args(tmp_path, "backfill")) == 0
    db = sqlite3.connect(tmp_path / "d" / "emerit.sqlite3")
    assert db.execute("SELECT body_class, landable FROM bodies WHERE body_id = 11").fetchone() == ("rocky", 1)
    db.execute("DELETE FROM bodies")
    db.commit()
    db.close()
    assert cli.main(_args(tmp_path, "backfill", "--rescan")) == 0
    assert "0 nouveaux" in capsys.readouterr().out
    db = sqlite3.connect(tmp_path / "d" / "emerit.sqlite3")
    # la relecture rejoue les observations de corps planétaires (idempotentes), pas les autres
    assert db.execute("SELECT COUNT(*) FROM bodies").fetchone() == (1,)
    db.close()
    assert cli.main(_args(tmp_path, "trials", "--system", "Test Beta")) == 0
    output = capsys.readouterr().out
    assert "Test Beta" in output and "46.0" in output  # 460 mérites pour 10 t de platine
    assert cli.main(_args(tmp_path, "sheet", "Test", "Beta")) == 0
    output = capsys.readouterr().out
    # Test Beta est inoccupé, mais seules Li Yong-Rui et Aisling Duval y figurent : ta puissance ne peut pas l'acquérir
    # (D195), le système est écarté et la fiche le dit
    # « Inoccupé », le terme du client (D219), garde sa forme au milieu d'une phrase
    assert "Statut : écarté : Inoccupé hors de portée de ta puissance" in output
    assert "Effet : aucun : Inoccupé, ta puissance n'est pas de celles qui peuvent l'acquérir" in output
    db = sqlite3.connect(tmp_path / "d" / "emerit.sqlite3")
    db.execute(
        'UPDATE systems SET powers = \'["Li Yong-Rui", "Aisling Duval", "Arissa Lavigny-Duval"]\''
        " WHERE name = 'Test Beta'"
    )
    db.commit()
    db.close()
    assert cli.main(_args(tmp_path, "sheet", "Test", "Beta")) == 0
    output = capsys.readouterr().out
    # ta puissance y figure : un système inoccupé n'est plus écarté d'office ; sans appui de ta puissance à portée, son
    # minage ne se chiffre pas (le minerai d'ici ne paie rien), et la fiche le dit (2 octobre 2026)
    assert "FICHE D'ESSAI : Test Beta" in output and "Statut : écarté" not in output and "À faire sur place" in output
    assert "Acquisition ; minage sans appui chiffrable : le minerai d'ici ne paie rien" in output
    assert cli.main(_args(tmp_path, "candidates", "--methods", "core,laser", "--no-store")) == 0
    assert cli.main(_args(tmp_path, "sheet", "Test", "Beta", "--methods", "core")) == 0
    assert cli.main(_args(tmp_path, "trials", "--json", "--rebuild")) == 0
    assert '"summary"' in capsys.readouterr().out
    assert cli.main(_args(tmp_path, "status")) == 0
    assert "mined_sales_with_merits: 1" in capsys.readouterr().out
    assert cli.main(_args(tmp_path, "penalties", "Test", "Beta", "--ssp", "High", "--bfp", "standard")) == 0
    assert (
        f"SSP {terms.term('penalty_level', 'high')} / BFP {terms.term('penalty_level', 'standard')}"
        in capsys.readouterr().out
    )  # aucun réglage : le français
    assert cli.main(_args(tmp_path, "sheet", "Test", "Beta")) == 0
    # hors sape, un relevé se lit sans peser : « sans objet ici », le relevé ancien hors du score
    output = capsys.readouterr().out
    old = f"relevé ancien hors du score (SSP {terms.term('penalty_level', 'high')} / BFP {terms.term('penalty_level', 'standard')}"
    assert f"pénalités de déstabilisation : sans objet ici (acquisition), {old}" in output
    assert cli.main(_args(tmp_path, "penalties", "Test", "Beta", "--ssp", "bizarre")) == 2
    assert cli.main(_args(tmp_path, "penalties", "Test", "Beta", "--clear")) == 0
    assert "effacées" in capsys.readouterr().out


def test_import_dump_from_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import gzip
    import json

    from tests.test_sources import _galaxy_system

    (tmp_path / "j").mkdir()
    monkeypatch.setenv("EMERIT_OFFLINE_MODE", "true")
    dump = tmp_path / "galaxy_populated.json.gz"
    with gzip.open(dump, "wt", encoding="utf-8") as handle:
        handle.write("[" + chr(10) + json.dumps(_galaxy_system(7, "Seven", 5.0)) + "," + chr(10))
        handle.write(json.dumps(_galaxy_system(8, "Eight", 800.0)) + chr(10) + "]" + chr(10))
    assert cli.main(_args(tmp_path, "import-dump")) == 1  # référence inconnue dans une base vide
    assert cli.main(_args(tmp_path, "import-dump", "--center", "0,0,0")) == 3  # hors ligne sans fichier
    capsys.readouterr()
    assert cli.main(_args(tmp_path, "import-dump", "--file", str(dump), "--center", "0,0,0", "--radius", "100")) == 0
    out = capsys.readouterr().out
    assert "import terminé : 1 systèmes retenus sur 2 lus (1 hors rayon" in out
    assert cli.main(_args(tmp_path, "import-dump", "--file", str(dump), "--center", "bizarre")) == 2
    assert cli.main(_args(tmp_path, "import-dump", "--file", str(tmp_path / "absent.gz"), "--center", "0,0,0")) == 1
