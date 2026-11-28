# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Fixtures communes : configuration synthétique, jamais de `.env` réel ni de journaux réels."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from emerit.config import Settings
from emerit.storage import db, schema

TS = "2026-09-14T18:00:00Z"


def ensure_windows_fonts() -> None:
    """Load only missing offscreen faces and verify the glyphs our widgets render."""
    from PySide6.QtCore import QFile, QIODevice
    from PySide6.QtGui import QFont, QFontDatabase, QRawFont

    def renders_sample(font: QFont, sample: str) -> bool:
        face = QRawFont.fromFont(font)
        if not face.isValid() or face.familyName() != font.family() or face.weight() != font.weight():
            return False
        glyphs = face.glyphIndexesForString(sample)
        return len(glyphs) == len(sample) and all(glyphs)

    for filename, family, weight, sample in (
        ("segoeui.ttf", "Segoe UI", QFont.Weight.Normal, "ÉMarchés 0123456789"),
        ("segoeuib.ttf", "Segoe UI", QFont.Weight.Bold, "ÉMarchés A0123456789"),
        ("seguisym.ttf", "Segoe UI Symbol", QFont.Weight.Normal, "✓★☆"),
    ):
        font = QFont(family, 9, weight)

        if renders_sample(font, sample):
            continue
        # FreeType can refuse paths when the Windows C runtime runs out of FILE streams.
        # QFile can still read the exact face into memory through its native Windows handle.
        font_file = QFile(str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / filename))
        assert font_file.open(QIODevice.OpenModeFlag.ReadOnly), (filename, font_file.errorString())
        try:
            font_id = QFontDatabase.addApplicationFontFromData(font_file.readAll())
        finally:
            font_file.close()
        assert font_id >= 0 and family in QFontDatabase.applicationFontFamilies(font_id), filename
        assert renders_sample(font, sample), (filename, family, weight, sample)


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    _PROFILE = tempfile.mkdtemp(prefix="emerit-tests-")
    for _name, _folder in (("USERPROFILE", "profil"), ("LOCALAPPDATA", "local"), ("APPDATA", "roaming")):
        os.environ[_name] = os.path.join(_PROFILE, _folder)
        os.makedirs(os.environ[_name], exist_ok=True)
    atexit.register(shutil.rmtree, _PROFILE, ignore_errors=True)
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
    import ctypes

    _kernel = ctypes.WinDLL("kernel32")
    _kernel.SetErrorMode(_kernel.GetErrorMode() | 0x0001 | 0x0002)  # ni boîte d'erreur critique, ni de plantage
    _kernel.WerSetFlags(0x0020)  # ni rapport d'erreurs de Windows avec fenêtre
# Give local-time tests a consistent POSIX timezone. On Windows, keep the native timezone rules.
# The reference Discord previews use an explicit offset in their test.
if hasattr(time, "tzset"):
    os.environ["TZ"] = "Europe/Paris"
    time.tzset()


def commodity(symbol: str, *, short: bool = False) -> str:
    """Le nom d'une marchandise tel que l'affichage le montre (décision 3) : le terme du client des termes affichés,
    `short` sa forme courte, celle des colonnes étroites. Les assertions suivent le terme, jamais un mot écrit."""
    from emerit import terms

    return terms.term("commodity", symbol, short=short)


@pytest.fixture(scope="session", autouse=True)
def _qt_application() -> Iterator[None]:
    """Une application Qt existe avant le premier test, dès qu'un des modules de tests du processus se sert de Qt. Un
    test qui crée un widget sans s'en assurer passait dans la suite, derrière un autre qui l'avait créée, et arrêtait
    net le processus dès qu'il était lancé seul ou en premier (`0xC0000409`, sans message) : une part des « plantages
    natifs de cause inconnue » de novembre 2026. Un processus dont aucun module n'a importé Qt n'en reçoit pas : le
    cœur se teste sans, et un test le vérifie (`test_activities_market_facts_p0.py`, lancé dans son propre processus
    par `tools/run_tests.py`)."""
    if "PySide6.QtWidgets" not in sys.modules:
        yield
        return
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    if os.name == "nt":
        application.setFont(QFont("Segoe UI", 9))
    yield
    del application


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("EMERIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("EMERIT_ENV_FILE", "")
    # une puissance du jeu pour les commandes : sans elle, rien ne la dit dans les journaux synthétiques (D163)
    monkeypatch.setenv("EMERIT_POWER", "Arissa Lavigny-Duval")


@pytest.fixture(autouse=True)
def _french_system(monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit import i18n

    monkeypatch.setattr(i18n, "system_language", lambda: "fr")


@pytest.fixture(autouse=True)
def _french_game_terms() -> Iterator[None]:
    """Les termes du jeu affichés sont globaux (`terms.install`, posé par la fenêtre et la ligne de commande) : chaque
    test commence et finit dans ceux du client français, la langue source."""
    from emerit import terms

    terms.install("fr")
    yield
    terms.install("fr")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir()
    return Settings(
        journal_dir=journal_dir,
        data_dir=tmp_path / "data",
        eddn_enabled=False,
        journal_poll_seconds=0.01,
        power="Arissa Lavigny-Duval",  # une puissance du jeu : les tests n'ont pas de journaux qui la disent
        reference_system="Kamadhenu",
    )


@pytest.fixture
def conn(settings: Settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    connection = db.connect(settings.db_path)
    schema.initialize(connection)
    yield connection
    connection.close()


def write_journal(journal_dir: Path, name: str, events: list[dict[str, Any]], *, partial: str | None = None) -> Path:
    path = journal_dir / name
    lines = [json.dumps(event, ensure_ascii=False) for event in events]
    content = "\n".join(lines) + ("\n" if lines else "")
    if partial is not None:
        content += partial
    path.write_text(content, encoding="utf-8")
    return path


def sample_events() -> list[dict[str, Any]]:
    """Séquence réaliste et anonymisée, inspirée des formes réelles des journaux 4.4."""
    return [
        {
            "timestamp": "2026-09-14T17:59:00Z",
            "event": "Fileheader",
            "part": 1,
            "language": "French/FR",
            "Odyssey": True,
            "gameversion": "4.4.1.1",
            "build": "r332841/r0 ",
        },
        {
            "timestamp": "2026-09-14T17:59:10Z",
            "event": "LoadGame",
            "Commander": "Secret",
            "FID": "F0000",
            "Ship": "Type11",
            "Credits": 123456,
            "Loan": 0,
            "GameMode": "Open",
        },
        {
            "timestamp": TS,
            "event": "Location",
            "Docked": False,
            "StarSystem": "Test Alpha",
            "SystemAddress": 1001,
            "StarPos": [10.0, 20.0, 30.0],
            "ControllingPower": "A. Lavigny-Duval",
            "Powers": ["A. Lavigny-Duval"],
            "PowerplayState": "Exploited",
            "PowerplayStateControlProgress": 0.25,
            "PowerplayStateReinforcement": 100,
            "PowerplayStateUndermining": 50,
        },
        {"timestamp": "2026-09-14T18:00:05Z", "event": "Music", "MusicTrack": "NoTrack"},
        {
            "timestamp": "2026-09-14T18:01:00Z",
            "event": "FSDJump",
            "StarSystem": "Test Beta",
            "SystemAddress": 1002,
            "StarPos": [11.0, 21.0, 31.0],
            "Powers": ["Li Yong-Rui", "Aisling Duval"],
            "PowerplayState": "Unoccupied",
            "PowerplayConflictProgress": [
                {"Power": "Li Yong-Rui", "ConflictProgress": 0.4},
                {"Power": "Aisling Duval", "ConflictProgress": 0.1},
            ],
        },
        {
            "timestamp": "2026-09-14T18:01:30Z",
            "event": "FSSSignalDiscovered",
            "SystemAddress": 1002,
            "SignalName": "$MULTIPLAYER_SCENARIO79_TITLE;",
            "SignalName_Localised": "Site d'extraction de ressources [Danger]",
            "SignalType": "ResourceExtraction",
        },
        {
            "timestamp": "2026-09-14T18:01:31Z",
            "event": "FSSSignalDiscovered",
            "SystemAddress": 1002,
            "SignalName": "ABC-123",
            "SignalType": "FleetCarrier",
            "IsStation": True,
        },
        {
            "timestamp": "2026-09-14T18:01:32Z",
            "event": "FSSSignalDiscovered",
            "SystemAddress": 1002,
            "SignalName": "Porte-vaisseaux de forteresse",
            "SignalType": "StationMegaShip",
            "IsStation": True,
        },
        {
            "timestamp": "2026-09-14T18:02:00Z",
            "event": "Scan",
            "ScanType": "Detailed",
            "BodyName": "Test Beta 2",
            "BodyID": 7,
            "SystemAddress": 1002,
            "DistanceFromArrivalLS": 1500.5,
            "ReserveLevel": "PristineResources",
            "Rings": [{"Name": "Test Beta 2 A Ring", "RingClass": "eRingClass_Metalic", "MassMT": 1.0e10}],
        },
        {
            "timestamp": "2026-09-14T18:02:30Z",
            "event": "SAASignalsFound",
            "BodyName": "Test Beta 2 A Ring",
            "BodyID": 8,
            "SystemAddress": 1002,
            "Signals": [
                {"Type": "Platinum", "Type_Localised": "Platine", "Count": 2},
                {"Type": "$SAA_SignalType_Biological;", "Count": 1},
            ],
        },
        {
            "timestamp": "2026-09-14T18:10:00Z",
            "event": "MiningRefined",
            "Type": "$platinum_name;",
            "Type_Localised": "Platine",
        },
        {
            "timestamp": "2026-09-14T18:30:00Z",
            "event": "Docked",
            "StationName": "Test Terminal",
            "StationType": "Outpost",
            "MarketID": 555,
            "StarSystem": "Test Beta",
            "SystemAddress": 1002,
            "DistFromStarLS": 38.2,
            "LandingPads": {"Small": 2, "Medium": 1, "Large": 0},
            "StationServices": ["dock", "commodities"],
            "StationEconomy": "$economy_Extraction;",
        },
        {
            "timestamp": "2026-09-14T18:30:30Z",
            "event": "Market",
            "MarketID": 555,
            "StationName": "Test Terminal",
            "StationType": "Outpost",
            "StarSystem": "Test Beta",
        },
        {
            "timestamp": "2026-09-14T18:31:00Z",
            "event": "MarketSell",
            "MarketID": 555,
            "Type": "platinum",
            "Type_Localised": "Platine",
            "Count": 10,
            "SellPrice": 57520,
            "TotalSale": 575200,
            "AvgPricePaid": 0,
        },
        {
            "timestamp": "2026-09-14T18:31:05Z",
            "event": "PowerplayMerits",
            "Power": "A. Lavigny-Duval",
            "MeritsGained": 460,
            "TotalMerits": 10000,
        },
    ]


def market_json(market_id: int = 555, timestamp: str = "2026-09-14T18:30:30Z") -> dict[str, Any]:
    return {
        "timestamp": timestamp,
        "event": "Market",
        "MarketID": market_id,
        "StationName": "Test Terminal",
        "StationType": "Outpost",
        "StarSystem": "Test Beta",
        "Items": [
            {
                "id": 128049152,
                "Name": "$platinum_name;",
                "Name_Localised": "Platine",
                "Category": "$MARKET_category_metals;",
                "BuyPrice": 0,
                "SellPrice": 57520,
                "MeanPrice": 55505,
                "StockBracket": 0,
                "DemandBracket": 2,
                "Stock": 0,
                "Demand": 2742,
                "Consumer": True,
                "Producer": False,
                "Rare": False,
            },
            {
                "id": 128049171,
                "Name": "$beer_name;",
                "Name_Localised": "Bière",
                "Category": "$MARKET_category_foods;",
                "BuyPrice": 200,
                "SellPrice": 180,
                "MeanPrice": 190,
                "StockBracket": 3,
                "DemandBracket": 0,
                "Stock": 5000,
                "Demand": 0,
                "Consumer": False,
                "Producer": True,
                "Rare": False,
            },
        ],
    }
