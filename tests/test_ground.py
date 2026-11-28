# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Emplacements d'extraction au sol : la lecture de `Status.json`, la
position de chaque récolte du Rhino, le rangement des récoltes par emplacement, la distance et le cap, la saisie et la
facette « Au sol » de la fiche."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from emerit import ground
from emerit.app import ground_qt
from emerit.config import Settings
from emerit.journal.status import FLAG_HAS_LAT_LONG, FLAG_IN_SRV, StatusWatcher, parse_status, read_status
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_here_screen import window  # noqa: F401
from tests.test_message_lang import ACCENTED, DECIMAL_COMMA, FRENCH_WORDS

IRIS_SYSTEM = 9_100_000_000_016
OPAL_RADIUS = 4_360_000.0
DEPOSITS, DISTANCE, HARVESTS = ground_qt.DEPOSITS_COLUMN, ground_qt.DISTANCE_COLUMN, ground_qt.HARVESTS_COLUMN


def _status(at: str, body: str, latitude: float, longitude: float, **more: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "timestamp": at,
        "event": "Status",
        "Flags": FLAG_IN_SRV | FLAG_HAS_LAT_LONG,
        "Flags2": 0,
        "Latitude": latitude,
        "Longitude": longitude,
        "Altitude": 1,
        "Heading": 105,
        "BodyName": body,
        "PlanetRadius": OPAL_RADIUS,
    }
    data.update(more)
    return data


# --- Status.json ---------------------------------------------------------------------------------------------------


def test_the_status_says_where_you_are_and_in_what(tmp_path: Path) -> None:
    status = parse_status(_status("2026-07-05T20:09:17Z", "Cedar Reach 3", -12.348, 16.873248))
    assert status is not None and status.on_surface and status.vehicle == "srv"
    assert (status.body, status.latitude, status.longitude, status.heading) == (
        "Cedar Reach 3",
        -12.348,
        16.873248,
        105,
    )
    # à pied, l'autre drapeau ; en vol, sans position
    foot = parse_status({**_status("2026-07-05T20:12:00Z", "Opal Plain", 1.0, 2.0), "Flags2": 1})
    assert foot is not None and foot.vehicle == "foot"
    away = parse_status({"timestamp": "2026-07-05T20:13:00Z", "event": "Status", "Flags": 1 << 24, "Flags2": 0})
    assert away is not None and not away.on_surface and away.vehicle == "ship"
    # la cible : son nom brut
    target = parse_status(
        _status(
            "2026-07-05T20:14:00Z",
            "Opal Plain",
            1.0,
            2.0,
            Destination={"System": IRIS_SYSTEM, "Body": 6, "Name": "X 3"},
        )
    )
    assert target is not None and target.destination == "X 3" and target.destination_body == 6
    # un fichier vide, en cours d'écriture ou absent : aucune lecture, jamais une erreur
    path = tmp_path / "Status.json"
    assert read_status(path) is None
    path.write_text("", encoding="utf-8")
    assert read_status(path) is None
    path.write_text('{"timestamp":"2026', encoding="utf-8")
    assert read_status(path) is None
    path.write_text(json.dumps(_status("2026-07-05T20:15:00Z", "Opal Plain", 3.0, 4.0)), encoding="utf-8")
    watcher = StatusWatcher(path)
    first = watcher.poll()
    assert first is not None and first.latitude == 3.0
    path.write_text('{"timestamp":"2026', encoding="utf-8")  # le jeu l'écrit : la dernière lecture valable reste
    assert watcher.poll() == first


# --- géométrie, coordonnées tapées, numéro d'une cible ------------------------------------------------------------


def test_distance_and_bearing_on_the_body() -> None:
    # un degré d'arc sur un corps de rayon R : R × π / 180
    assert ground.distance_m(0, 0, 1, 0, 1000.0) == pytest.approx(1000 * 3.141592653589793 / 180)
    assert ground.distance_m(-36.2150, 70.6123, -36.2160, 70.6130, OPAL_RADIUS) == pytest.approx(87.4, abs=0.1)
    # le cap de la boussole du jeu : 0 au nord, sens horaire
    assert [round(ground.bearing_deg(0, 0, *target)) for target in ((1, 0), (0, 1), (-1, 0), (0, -1))] == [
        0,
        90,
        180,
        270,
    ]


def test_typed_coordinates_and_target_numbers() -> None:
    assert ground.parse_coordinates("-36,2150 / 70,6123") == (-36.215, 70.6123)
    assert ground.parse_coordinates(" -36.2150 70.6123 ") == (-36.215, 70.6123)
    assert ground.parse_coordinates("−36,2150 ; 70,6123") == (-36.215, 70.6123)
    for bad in ("x//x//37,0004 / 357792", "95 / 10", "abc", ""):
        assert ground.parse_coordinates(bad) is None, bad
    assert ground.destination_number("Emplacement d’extraction planétaire 3") == 3
    assert ground.destination_number("$PlanetaryMiningLocation_Name; #12") == 12
    assert ground.destination_number("Planetary Mining Location 7") == 7  # l'anglais, supposé
    # un corps, une station : ce ne sont pas des emplacements
    assert ground.destination_number("Cedar Reach 3") is None and ground.destination_number("Amber Quay") is None
    spots = [ground.Spot(1, "Opal Plain", 1), ground.Spot(2, "Opal Plain", 2), ground.Spot(3, "Opal Plain", 4)]
    assert ground.first_free_number(spots) == 3


# --- les récoltes rangées par emplacement --------------------------------------------------------------------------


def _sample(at: str, latitude: float, longitude: float, commodity: str = "thortveitite", tonnes: int = 12) -> Any:
    return ground.Sample(at, "Opal Plain", latitude, longitude, commodity, tonnes, OPAL_RADIUS)


def test_harvests_go_to_the_nearest_spot_and_the_rest_waits_for_a_number() -> None:
    spots = [
        ground.Spot(10, "Opal Plain", 3, -36.2150, 70.6123, [ground.Deposit("thortveitite")]),
        ground.Spot(11, "Opal Plain", 8, -36.3000, 70.7000),
        ground.Spot(12, "Opal Plain", 9),  # sans position : rien ne peut lui revenir
    ]
    near = [
        _sample("2026-07-04T20:28:16Z", -36.2151, 70.6124),
        _sample("2026-07-04T20:35:00Z", -36.2151, 70.6124),  # la même foreuse
        _sample("2026-07-04T20:36:00Z", -36.2158, 70.6131, tonnes=1),  # une seconde foreuse, à 105 m
    ]
    far = [_sample("2026-07-04T21:00:00Z", -35.0000, 69.0000, "grandidierite", 11)]
    rows = ground.body_rows(spots, near + far)
    assert [row["number"] for row in rows] == [3, 8, 9, None]
    first = rows[0]["harvest"]
    assert (first["harvests"], first["tonnes"], first["drills"]) == (3, 25, 2)
    assert first["commodities"] == [("thortveitite", 25)] and first["last"] == "2026-07-04T20:36:00Z"
    assert rows[1]["harvest"]["harvests"] == 0 and rows[2]["harvest"]["harvests"] == 0
    # loin de tout emplacement noté : un groupe à numéroter, à sa position, avec ses minerais récoltés
    loose = rows[3]
    assert loose["spot"] is None and (loose["latitude"], loose["longitude"]) == (-35.0, 69.0)
    assert [deposit.commodity for deposit in loose["deposits"]] == ["grandidierite"]
    found = ground.nearest(rows, -36.2150, 70.6123, OPAL_RADIUS)
    assert found is not None and found[0]["number"] == 3 and found[1] < 1.0


def test_deposits_survive_the_database_round_trip() -> None:
    deposits = [ground.Deposit("thortveitite"), ground.Deposit("Hélium")]
    again = ground.deposits_from_json(ground.deposits_json(deposits))
    assert [d.commodity for d in again] == ["thortveitite", "Hélium"]
    assert ground.deposits_json(deposits[:1]) == '[{"commodity": "thortveitite"}]'
    # la taille (avant D242) et le nombre de gisements (avant la décision 52) d'un minerai noté restent en base, et ne
    # se lisent plus
    assert ground.deposits_from_json('[{"commodity": "iridium", "count": 6, "size": "L"}]') == [
        ground.Deposit("iridium")
    ]
    assert ground.deposits_from_json("pas du json") == []


# --- la position de chaque récolte, notée en direct par le lecteur des journaux --------------------------------------


def _refined(at: datetime) -> dict[str, Any]:
    return {
        "timestamp": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "event": "MiningRefined",
        "Type": "$thortveitite_name;",
        "Type_Localised": "Thortveitite",
    }


def test_the_tailer_notes_where_each_rhino_harvest_happened(settings: Settings) -> None:
    from emerit.journal.tailer import JournalTailer
    from emerit.storage.writer import Writer

    now = datetime.now(UTC).replace(microsecond=0)
    start = now - timedelta(seconds=20)
    events = [
        {
            "timestamp": (start - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "event": "Location",
            "StarSystem": "Iris Vale",
            "SystemAddress": IRIS_SYSTEM,
            "Docked": False,
        },
        # une ancienne récolte, relue après coup : sans position
        _refined(start - timedelta(hours=3)),
        # la récolte en cours : trois tonnes d'une rafale, puis une autre récolte vingt secondes plus tard
        *(_refined(start + timedelta(seconds=1.3 * i)) for i in range(3)),
        _refined(start + timedelta(seconds=19)),
    ]
    write_journal(settings.journal_dir, "Journal.2026-07-05T200000.01.log", events)
    (settings.journal_dir / "Status.json").write_text(
        json.dumps(_status(now.strftime("%Y-%m-%dT%H:%M:%SZ"), "Opal Plain", -36.2150, 70.6123)), encoding="utf-8"
    )
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    writer = Writer(settings.db_path, flush_interval=0.05)
    writer.start()
    assert writer.wait_ready(10)
    try:
        tailer = JournalTailer(settings, writer)
        tailer.run_once()
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    conn = db.connect_readonly(settings.db_path)
    try:
        rows = [dict(row) for row in repo.ground_samples(conn, IRIS_SYSTEM)]
    finally:
        conn.close()
    assert [(row["reason"], row["body_name"], row["commodity"], row["tonnes"]) for row in rows] == [
        ("harvest", "Opal Plain", "thortveitite", 3),
        ("harvest", "Opal Plain", "thortveitite", 1),
    ]
    assert rows[0]["latitude"] == -36.2150 and rows[0]["radius"] == OPAL_RADIUS and rows[0]["vehicle"] == "srv"


# --- le moteur et la facette « Au sol » ----------------------------------------------------------------------------


def _written(window: Any) -> None:  # noqa: F811
    """L'écriture de la fenêtre faite (son fil à elle), puis son évènement « ground » livré à l'interface."""
    from PySide6.QtWidgets import QApplication

    assert window.engine.flush_writes(10)
    for _ in range(5):
        QApplication.processEvents()


def _bodies(window: Any) -> None:  # noqa: F811
    conn = db.connect(window.engine.settings.db_path)
    try:
        repo.upsert_body_mining_locations(conn, 1700, "Twin", 3, "Twin 3", 21, "2026-07-05T18:54:27Z", "journal")
        repo.insert_ground_sample(
            conn,
            "2026-07-05T19:14:40Z",
            "harvest",
            1700,
            "Twin 3",
            -12.3480,
            16.8732,
            1.0,
            105.0,
            620000.0,
            "srv",
            "iridium",
            11,
        )
        conn.commit()
    finally:
        conn.close()


def test_the_ground_facet_notes_a_spot_here_and_measures_from_you(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from emerit.journal.status import SurfaceStatus

    _bodies(window)
    here = SurfaceStatus("2026-07-05T20:09:17Z", "Twin 3", -12.3480, 16.8732, 1.0, 105.0, 620000.0, "srv")
    monkeypatch.setattr(window.engine, "clock", lambda: datetime(2026, 7, 5, 20, 9, 17, tzinfo=UTC))
    monkeypatch.setattr(window.engine, "surface_status", lambda: here)
    window.open_system(1700, "Twin", facet="ground")
    sheet = window.consulted
    panel = sheet.ground_panel
    assert sheet.facet() == "ground" and panel.bodies.count() == 1
    assert panel.bodies.tabText(0) == "Twin 3 · 0 noté · 21 annoncés"
    # la récolte d'iridium faite ici, loin de tout emplacement noté : à numéroter, à 0 m, avec son minerai
    loose = next(r for r, (entry, child) in enumerate(panel.lines) if entry.get("number") is None and child is None)
    assert panel.table.rowCount() == 22 and panel.table.item(loose, 0).text() == "▸ à numéroter"
    # (D220 : les deux actions du guidage, ➤ et +, viennent juste après le numéro)
    assert "Iridium" in panel.table.item(loose, DEPOSITS).text() and panel.table.item(loose, DISTANCE).text() == "0 m"
    assert (
        "Tu es sur Twin 3, en véhicule de surface" in panel.live.text()
        and "récoltes à numéroter à 0 m" in panel.live.text()
    )
    # « Ici » : ta position et le premier numéro libre ; deux minerais ; « Enregistrer »
    panel.take_here()
    assert panel.coordinates.text() == "-12,3480 / 16,8732" and panel.number.value() == 1
    panel.commodity.setEditText("Thortv")  # la complétion de ton client
    panel.commodity.setEditText("Thortveitite")
    panel.add_deposit()
    panel.commodity.setEditText("Iridium")
    panel.add_deposit()
    panel.commodity.setEditText("Iridium")
    panel.add_deposit()  # une fois chacun : le nombre de gisements ne se note plus (décision 52)
    assert panel.deposits_label.text() == "Thortveitite · Iridium" and not hasattr(panel, "count")
    panel.note.setText("deux foreuses")
    panel.save()
    _written(window)
    rows = [panel.table.item(r, 0).text() for r in range(panel.table.rowCount()) if not panel._entry(r).get("proposed")]
    assert rows == ["▸ 1"] and panel.bodies.tabText(0) == "Twin 3 · 1 noté · 21 annoncés"
    assert panel.table.item(0, DEPOSITS).text() == "Thortveitite · Iridium"
    assert panel.table.item(0, HARVESTS).text().startswith("1 récolte · 11 t")  # la récolte lui revient
    assert "emplacement 1 à 0 m" in panel.live.text()
    # A new draft under a known number is a child deposit and needs its own mineral.
    panel.clear_form()
    panel.number.setValue(1)
    panel.coordinates.setText("-33,8000 / 4,2000")
    panel.save()
    assert panel.title.text() == "Nouveau gisement de l'emplacement 1"
    assert panel.ore_validation.text() == "choisis le minerai du gisement" and not panel.message.text()
    # double-clic : la ligne dans la saisie ; « Supprimer », confirmé
    panel.clear_form()
    panel._edit_row(0, 0)
    assert panel.editing is not None and panel.number.value() == 1 and panel.delete_button.isEnabled()
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kw: QMessageBox.StandardButton.Yes)
    panel.delete()
    _written(window)
    assert any(panel.table.item(r, 0).text() == "▸ à numéroter" for r in range(panel.table.rowCount()))


def test_the_ground_facet_says_when_you_are_elsewhere_and_speaks_english(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from emerit import i18n

    _bodies(window)
    monkeypatch.setattr(window.engine, "surface_status", lambda: None)
    i18n.install("en")
    try:
        window.open_system(1700, "Twin", facet="ground")
        panel = window.consulted.ground_panel
        texts = [panel.live.text(), panel.title.text()]
        texts += [panel.table.horizontalHeaderItem(c).text() for c in range(panel.table.columnCount())]
        loose = next(r for r, (entry, child) in enumerate(panel.lines) if entry.get("number") is None and child is None)
        texts += [panel.table.item(loose, c).text() for c in range(panel.table.columnCount())]
        found = []
        for text in texts:
            text = text.replace("Twin", "")
            found += [m.group(0) for p in (ACCENTED, FRENCH_WORDS, DECIMAL_COMMA) for m in p.finditer(text)]
        assert found == [], (found, texts)
        assert (
            "Your position has not been read yet" in panel.live.text()
            and panel.table.item(loose, 0).text() == "▸ to number"
        )
        assert re.fullmatch(r"-12\.3480 / 16\.8732", panel.table.item(loose, ground_qt.COORDINATES_COLUMN).text())
    finally:
        i18n.install("fr")


def test_the_tailer_notes_each_target_in_the_system_once(settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    """Une mesure (D224) : les journaux du jeu n'écrivent rien quand tu cibles un emplacement d'extraction ou un
    gisement ; `Status.json` porte la cible (son nom brut et traduit, son corps). Le lecteur des journaux en écrit une
    ligne dans le journal d'Emerit, une fois par cible, position comprise quand elle est lue ; une cible hors du système
    (sans corps, loin d'un corps) n'en écrit pas, et une cible quittée puis reprise s'écrit de nouveau. Un emplacement
    d'extraction ciblé devient le dernier emplacement ciblé (D229, méta `ground:last_target`), son corps nommé par celui
    où tu es quand la table des corps ne le connaît pas."""
    import logging
    import os

    from emerit.journal.tailer import JournalTailer
    from emerit.storage.writer import Writer

    path = settings.journal_dir / "Status.json"
    stamp = [1_800_000_000.0]

    def write(**destination: Any) -> None:
        data = _status("2026-07-06T20:00:00Z", "Opal Plain", -36.2150, 70.6123)
        if destination:
            data["Destination"] = destination
        path.write_text(json.dumps(data), encoding="utf-8")
        stamp[0] += 10
        os.utime(path, (stamp[0], stamp[0]))

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    writer = Writer(settings.db_path, flush_interval=0.05)
    writer.start()
    assert writer.wait_ready(10)
    tailer = JournalTailer(settings, writer)
    caplog.set_level(logging.INFO, logger="emerit.journal.tailer")

    def lines() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.getMessage().startswith("cible : ")]

    location = {"System": IRIS_SYSTEM, "Body": 6, "Name": "$PlanetaryMiningLocation_Name; #index=3;"}
    write(**location, Name_Localised="Emplacement d'extraction planétaire 3")
    tailer.note_target()
    tailer.note_target()
    assert lines() == [
        "cible : \"Emplacement d'extraction planétaire 3\" (brut '$PlanetaryMiningLocation_Name; #index=3;', corps de la"
        " cible 6), toi sur Opal Plain à -36.2150 / 70.6123, véhicule srv"
    ]
    write(System=IRIS_SYSTEM, Name="Amber Quay")  # sans corps : un saut ou une station lointaine, loin d'un corps
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["Latitude"], data["Longitude"]
    data["Flags"] = 0
    path.write_text(json.dumps(data), encoding="utf-8")
    stamp[0] += 10
    os.utime(path, (stamp[0], stamp[0]))
    tailer.note_target()
    assert len(lines()) == 1
    write()  # plus de cible
    tailer.note_target()
    write(**location, Name_Localised="Emplacement d'extraction planétaire 3")
    tailer.note_target()
    assert len(lines()) == 2
    assert writer.barrier(10)
    writer.stop(timeout=10)
    conn = db.connect_readonly(settings.db_path)
    try:
        kept = repo.ground_target(conn)
    finally:
        conn.close()
    assert kept == {
        "at": "2026-07-06T20:00:00Z",
        "system_address": IRIS_SYSTEM,
        "body_id": 6,
        "body": "Opal Plain",
        "number": 3,
    }
