# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Surface survey reconstruction from a generated waypoint, harvests, vehicle events and captures."""

from __future__ import annotations

import json
import math
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from emerit import ground
from emerit.config import Settings
from emerit.journal import surface_sortie
from emerit.journal.status import FLAG_HAS_LAT_LONG, FLAG_IN_MAIN_SHIP, FLAG_IN_SRV
from emerit.journal.tailer import JournalTailer
from emerit.rules import load_rules
from emerit.storage import db, repo, schema
from emerit.storage.writer import Writer

RULES = load_rules()
SYSTEM = 9_100_000_000_015  # une adresse de système d'essai
SYSTEM_NAME = "Cedar Reach"
BODY = "Cedar Reach 3"
BODY_ID = 8
RADIUS = 620_000.0  # synthetic body radius in metres
NOTED = (22.6800, 43.6400)  # synthetic waypoint
DAY = datetime(2026, 7, 6, tzinfo=UTC)
LOCATION_RAW = "$SAA_Unknown_Signal:#type=$PlanetaryMiningLocation_Name;:#index=17;"
LOCATION_NAME = "Signal : Emplacement d'extraction planétaire (17)"
# les sept positions de foreuse, en mètres (est, nord) du centre du gisement, et leurs récoltes : six foreuses de 7 ou
# 8 récoltes, une récolte isolée d'une tonne ; R1 et R2 à 215 m l'une de l'autre, aux deux bords du cercle
RIGS = [(110.0, 14.0), (-107.0, -19.0), (20.0, 105.0), (-30.0, -100.0), (60.0, -70.0), (-70.0, 65.0)]
ISOLATED = (5.0, -5.0)


def _at(hour: int, minute: int, second: int = 0) -> datetime:
    return DAY.replace(hour=hour, minute=minute, second=second)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _offset(origin: tuple[float, float], east: float, north: float) -> tuple[float, float]:
    """Un point à `east` mètres à l'est et `north` mètres au nord d'un autre, sur Cedar Reach 3."""
    latitude = origin[0] + math.degrees(north / RADIUS)
    longitude = origin[1] + math.degrees(east / (RADIUS * math.cos(math.radians(origin[0]))))
    return latitude, longitude


CENTER = _offset(NOTED, 0.0, 110.0)  # le centre du gisement A, à 110 m de la position notée


def _harvests() -> list[tuple[tuple[float, float], int]]:
    """Generate repeated collections from six positions and one isolated sample."""
    counts = [7, 7, 6, 6, 6, 6]
    order: list[int] = []
    for turn in range(max(counts)):
        order.extend(index for index, count in enumerate(counts) if turn < count)
    out: list[tuple[tuple[float, float], int]] = []
    for position, index in enumerate(order):
        east, north = RIGS[index]
        jitter = ((position * 7) % 9 - 4) * 0.75  # le Rhino ne se gare jamais exactement au même endroit
        tonnes = 8 if position % 7 == 3 and position < 35 else 9
        out.append((_offset(CENTER, east + jitter, north - jitter), tonnes))
        if position == 20:
            out.append((_offset(CENTER, *ISOLATED), 1))
    return out


class Replay:
    """Une sortie rejouée : chaque évènement s'ajoute au journal, `Status.json` est réécrit (sa date avance), et le
    lecteur des journaux lit ce qui est nouveau, comme en direct."""

    def __init__(self, settings: Settings, writer: Writer) -> None:
        self.settings = settings
        self.writer = writer
        self.tailer = JournalTailer(settings, writer)
        self.path = settings.journal_dir / "Journal.2026-07-06T124500.01.log"
        self.status_path = settings.journal_dir / "Status.json"
        self.mtime = 1_800_000_000.0

    def journal(self, *events: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.tailer.run_once()

    def status(
        self,
        moment: datetime,
        position: tuple[float, float] | None,
        *,
        vehicle: str = "srv",
        destination: dict[str, Any] | None = None,
    ) -> None:
        flags = FLAG_IN_SRV if vehicle == "srv" else FLAG_IN_MAIN_SHIP
        data: dict[str, Any] = {"timestamp": _stamp(moment), "event": "Status", "Flags": flags, "Flags2": 0}
        if position is not None:
            data.update(
                {
                    "Flags": flags | FLAG_HAS_LAT_LONG,
                    "Latitude": position[0],
                    "Longitude": position[1],
                    "Altitude": 0,
                    "Heading": 90,
                    "BodyName": BODY,
                    "PlanetRadius": RADIUS,
                }
            )
        if destination is not None:
            data["Destination"] = destination
        self.status_path.write_text(json.dumps(data), encoding="utf-8")
        self.mtime += 10
        os.utime(self.status_path, (self.mtime, self.mtime))

    def target(self, moment: datetime, number: int = 17, body: int = BODY_ID) -> None:
        """Depuis le vaisseau, au-dessus du corps : l'emplacement d'extraction ciblé."""
        raw = LOCATION_RAW.replace("17", str(number))
        destination = {"System": SYSTEM, "Body": body, "Name": raw, "Name_Localised": LOCATION_NAME}
        self.status(moment, _offset(NOTED, -900.0, 300.0), vehicle="ship", destination=destination)
        self.tailer.note_target()

    def launch(self, moment: datetime, *, body: str = BODY) -> None:
        self.status(moment, _offset(NOTED, -900.0, 300.0))  # le Rhino part du vaisseau en vol, loin du gisement
        if body != BODY:
            data = json.loads(self.status_path.read_text(encoding="utf-8"))
            data["BodyName"] = body
            self.status_path.write_text(json.dumps(data), encoding="utf-8")
            self.mtime += 10
            os.utime(self.status_path, (self.mtime, self.mtime))
        self.journal(
            {"timestamp": _stamp(moment), "event": "LaunchSRV", "SRVType": "mev_rhino", "SRVType_Localised": "Rhino",
             "Loadout": "default", "ID": 1, "PlayerControlled": True}
        )  # fmt: skip

    def harvest(self, moment: datetime, position: tuple[float, float], tonnes: int) -> None:
        """Une récolte : la position du Rhino à sa première tonne, puis une tonne par seconde."""
        self.status(moment, position)
        refined = {"Type": "$iridium_name;", "Type_Localised": "Iridium"}
        self.journal(
            *(
                {"timestamp": _stamp(moment + timedelta(seconds=second)), "event": "MiningRefined", **refined}
                for second in range(tonnes)
            )
        )

    def screenshot(self, moment: datetime, position: tuple[float, float]) -> None:
        """Une capture d'écran (F10) : le jeu y écrit le corps et ta position exacte."""
        self.status(moment, position)
        self.journal(
            {"timestamp": _stamp(moment), "event": "Screenshot", "Filename": "\\ED_Pictures\\Screenshot_0001.bmp",
             "Width": 1920, "Height": 1080, "System": SYSTEM_NAME, "Body": BODY, "Latitude": position[0],
             "Longitude": position[1], "Heading": 92, "Altitude": 0.5}
        )  # fmt: skip

    def dock(self, moment: datetime) -> None:
        self.journal({"timestamp": _stamp(moment), "event": "DockSRV", "SRVType": "mev_rhino", "ID": 1})


def _world(settings: Settings) -> Writer:
    """Une base d'essai : Cedar Reach 3 (19 emplacements, rocheux), le système où tu es ; l'écrivain démarré."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    repo.upsert_body(
        conn, SYSTEM, SYSTEM_NAME, BODY_ID, BODY, "Rocky body", "rocky", True, 1200.0, 0.12, "2026-07-06T12:40:00Z",
        "journal",
    )  # fmt: skip
    repo.upsert_body_mining_locations(conn, SYSTEM, SYSTEM_NAME, BODY_ID, BODY, 19, "2026-07-06T12:41:00Z", "journal")
    conn.commit()
    conn.close()
    writer = Writer(settings.db_path, flush_interval=0.05)
    writer.start()
    assert writer.wait_ready(10)
    location = {
        "timestamp": "2026-07-06T12:45:00Z",
        "event": "Location",
        "StarSystem": SYSTEM_NAME,
        "SystemAddress": SYSTEM,
        "Docked": False,
    }
    (settings.journal_dir / "Journal.2026-07-06T124500.01.log").write_text(json.dumps(location) + "\n")
    return writer


def _rows(settings: Settings, body: str = BODY) -> list[dict[str, Any]]:
    conn = db.connect_readonly(settings.db_path)
    try:
        spots = [ground.spot_from_row(dict(r)) for r in repo.ground_spots(conn, SYSTEM, body)]
        samples = [ground.sample_from_row(dict(r)) for r in repo.ground_samples(conn, SYSTEM, body)]
        deposits = [ground.ground_deposit_from_row(dict(r)) for r in repo.ground_deposits(conn, SYSTEM, body)]
        sorties = [ground.sortie_from_row(dict(r)) for r in repo.ground_sorties(conn, SYSTEM)]
        letters = [ground.letter_from_row(dict(r)) for r in repo.ground_letters(conn, SYSTEM, body)]
    finally:
        conn.close()
    return ground.body_rows(
        spots,
        samples,
        deposits=deposits,
        sorties=sorties,
        deposit_reach=RULES.rhino.deposit_radius_m,
        sortie_reach=RULES.rhino.rig_range_m,
        letters=letters,
    )


def _query(settings: Settings, sql: str) -> list[dict[str, Any]]:
    conn = db.connect_readonly(settings.db_path)
    try:
        return [dict(row) for row in conn.execute(sql)]
    finally:
        conn.close()


def _replay_morning(replay: Replay) -> list[tuple[tuple[float, float], int]]:
    """replay morning."""
    replay.target(_at(12, 55, 31))
    replay.launch(_at(13, 3, 16))
    harvests = _harvests()
    moment = _at(13, 11, 0)
    for position, tonnes in harvests:
        replay.harvest(moment, position, tonnes)
        moment += timedelta(seconds=64)
    return harvests


# --- les règles et les noms d'une cible --------------------------------------------------------------------------


def test_the_rhino_rules_say_the_rig_range_and_the_radius_of_a_deposit() -> None:
    rhino = RULES.rhino
    assert (rhino.rig_range_m, rhino.rig_warn_m, rhino.rig_alert_m) == (4500.0, 3500.0, 4200.0)
    assert rhino.deposit_radius_m == 150.0 and rhino.sortie_target_minutes == 60.0
    assert [rhino.rig_level(d) for d in (None, 1200.0, 3500.0, 3501.0, 4200.0, 4201.0, 5000.0)] == [
        None,
        None,
        None,
        "warn",
        "warn",
        "alert",
        "alert",
    ]
    assert "portée de 4,5 km a été rapportée en jeu" in rhino.source
    assert "150 m sur la base de 45 observations dans 114 m" in rhino.source
    assert "déploiement des foreuses n'est pas consigné" in rhino.source


def test_the_numbers_of_a_targeted_location_as_the_game_writes_them() -> None:
    assert ground.destination_number(LOCATION_RAW) == 17
    assert ground.destination_number(LOCATION_NAME) == 17
    assert ground.destination_number("Signal : Emplacement d'extraction planétaire (3) ") == 3
    assert ground.destination_number("Cedar Reach 3") is None


def test_synthetic_sortie_creates_the_targeted_spot_and_deposit_a(settings: Settings) -> None:
    """The sortie of the 6th creates spot 17 and its deposit a."""
    writer = _world(settings)
    try:
        replay = Replay(settings, writer)
        harvests = _replay_morning(replay)
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    target = _query(settings, "SELECT value FROM meta WHERE key = 'ground:last_target'")
    assert json.loads(target[0]["value"]) == {
        "at": "2026-07-06T12:55:31Z",
        "system_address": SYSTEM,
        "body_id": BODY_ID,
        "body": BODY,  # nommé par la table des corps
        "number": 17,
    }
    sorties = _query(settings, "SELECT * FROM ground_sorties")
    assert [(s["launched_at"], s["body_name"], s["number"], s["ended_at"]) for s in sorties] == [
        ("2026-07-06T13:03:16Z", BODY, 17, None)
    ]
    spots = _query(settings, "SELECT * FROM ground_spots")
    assert [(s["number"], s["source"], s["deposits"]) for s in spots] == [(17, "auto", "[]")]
    first = harvests[0][0]
    assert (spots[0]["latitude"], spots[0]["longitude"]) == pytest.approx(first)
    assert sorties[0]["spot_id"] == spots[0]["id"]
    rows = _rows(settings)
    assert len(rows) == 1 and rows[0]["number"] == 17
    summary = rows[0]["harvest"]
    # la récolte isolée d'une tonne n'est pas une foreuse : six, celles du Rhino (D231)
    assert (summary["harvests"], summary["tonnes"], summary["drills"]) == (39, 338, 6)
    assert [d.commodity for d in rows[0]["deposits"]] == ["iridium"]  # rien de noté : ce que tu y as récolté
    deposits = rows[0]["children"]
    assert [(d["kind"], d["letter"]) for d in deposits] == [("harvest", "A")]
    a = deposits[0]
    assert (a["harvest"]["harvests"], a["harvest"]["tonnes"], a["harvest"]["drills"]) == (39, 338, 6)  # D231
    spread = max(
        ground.distance_m(s.latitude, s.longitude, a["latitude"], a["longitude"], RADIUS) for s in a["samples"]
    )
    widest = max(
        ground.distance_m(p.latitude, p.longitude, q.latitude, q.longitude, RADIUS)
        for p in a["samples"]
        for q in a["samples"]
    )
    assert spread <= RULES.rhino.deposit_radius_m and 200.0 < widest < 2 * RULES.rhino.deposit_radius_m
    assert ground.distance_m(*NOTED, a["latitude"], a["longitude"], RADIUS) == pytest.approx(110.0, abs=8.0)
    # les deux premières récoltes, à plus de 150 m l'une de l'autre : une passe seule en ferait deux gisements
    first, second = a["samples"][:2]
    gap = ground.distance_m(first.latitude, first.longitude, second.latitude, second.longitude, RADIUS)
    assert gap > 2 * RULES.rhino.deposit_radius_m * 0.7 and gap > RULES.rhino.deposit_radius_m


def _harvest(moment: datetime, east_north: tuple[float, float], tonnes: int = 11) -> ground.Sample:
    return ground.Sample(_stamp(moment), BODY, *_offset(CENTER, *east_north), "iridium", tonnes, RADIUS)


def test_never_more_rigs_than_the_rhino_carries() -> None:
    five = [(-160.0, 0.0), (-80.0, 50.0), (0.0, 0.0), (80.0, 50.0), (160.0, 0.0)]
    sixth, stray = (40.0, 100.0), (41.0, 0.0)  # la sixième à sa place ; son essai, à 41 m de la troisième
    start = _at(13, 11, 2)
    samples = [_harvest(_at(13, 20, 6), stray, 1)]
    for turn in range(19):
        moment = start + timedelta(minutes=7 * turn)
        samples += [_harvest(moment + timedelta(seconds=35 * index), spot) for index, spot in enumerate(five)]
        if turn >= 3:  # la sixième, à sa place à partir de 13:35
            samples.append(_harvest(moment + timedelta(seconds=200), sixth))

    def until(hour: int, minute: int) -> list[ground.Sample]:
        return [sample for sample in samples if sample.at <= _stamp(_at(hour, minute))]

    def far_from(heads: list[ground.Sample], spot: tuple[float, float]) -> bool:
        latitude, longitude = _offset(CENTER, *spot)
        return all(ground.distance_m(h.latitude, h.longitude, latitude, longitude, RADIUS) > 30 for h in heads)

    assert ground.drill_count(until(13, 14), RADIUS) == 5  # posées une à une, chacune récoltée une fois
    assert ground.drill_count(until(13, 21), RADIUS) == 6  # la sixième, à l'essai
    heads = ground.drill_heads(until(13, 40), RADIUS)
    assert len(heads) == 6 and far_from(heads, stray)  # partie de l'essai pour sa place
    assert ground.drill_count(samples, RADIUS) == 6
    assert ground.harvest_summary(samples, RADIUS)["drills"] == 6
    # sept positions récoltées tour à tour (des relevés qui s'écartent) : jamais plus que les six du Rhino
    seven = [*five, sixth, (-40.0, -100.0)]
    crowded = [_harvest(start + timedelta(minutes=7 * turn, seconds=30 * i), spot) for turn in range(4) for i, spot in
               enumerate(seven)]  # fmt: skip
    assert ground.drill_count(crowded, RADIUS) == 6 and len(ground.drill_heads(crowded, RADIUS)) == 6
    assert ground.drill_count(crowded, RADIUS, carried=4) == 4
    # une sortie de plus, 40 min après : deux foreuses ailleurs ; les six de la première ont été relevées
    later = start + timedelta(hours=3)
    second = [_harvest(later + timedelta(minutes=7 * turn, seconds=40 * i), (500.0 + 90 * i, 0.0)) for turn in range(3)
              for i in range(2)]  # fmt: skip
    assert ground.drill_count([*samples, *second], RADIUS) == 6
    assert len(ground.drill_heads([*samples, *second], RADIUS)) == 2
    assert ground.drill_count(second, RADIUS) == 2


def test_a_deposit_says_how_many_drills_worked_on_it_at_once() -> None:
    five = [(-160.0, 0.0), (-80.0, 50.0), (0.0, 0.0), (80.0, 50.0), (160.0, 0.0)]
    sixth, stray = (40.0, 100.0), (41.0, 0.0)
    start = _at(13, 11, 2)
    samples = [_harvest(_at(13, 20, 6), stray, 1)]
    for turn in range(19):
        moment = start + timedelta(minutes=7 * turn)
        samples += [_harvest(moment + timedelta(seconds=35 * index), spot) for index, spot in enumerate(five)]
        if turn >= 3:
            samples.append(_harvest(moment + timedelta(seconds=200), sixth))
    assert ground.drill_peak(samples, RADIUS) == (6, "2026-07-06T13:35:22Z")
    summary = ground.harvest_summary(samples, RADIUS)
    assert (summary["drills"], summary["drills_at"]) == (6, "2026-07-06T13:35:22Z")
    assert ground.drill_peak([], RADIUS) == (0, None)
    # une sortie partagée : quatre foreuses sur A, deux sur B à 2 km ; l'emplacement en a fait travailler six
    shared = [
        _harvest(start + timedelta(minutes=7 * turn, seconds=30 * index), spot)
        for turn in range(4)
        for index, spot in enumerate([*five[:4], (2000.0, 0.0), (2090.0, 0.0)])
    ]
    children = ground.deposit_children(shared, [], RADIUS)
    assert [(child["letter"], child["harvest"]["drills"]) for child in children] == [("A", 4), ("B", 2)]
    assert ground.harvest_summary(shared, RADIUS)["drills"] == 6
    # deux sorties sur A : deux foreuses le 05/10, cinq le 06/10 ; le gisement dit son meilleur jour
    before = [
        _harvest(start - timedelta(days=1) + timedelta(minutes=7 * turn, seconds=35 * index), spot)
        for turn in range(5)
        for index, spot in enumerate(five[:2])
    ]
    better = [_harvest(start + timedelta(minutes=7 * turn, seconds=35 * index), spot) for turn in range(3)
              for index, spot in enumerate(five)]  # fmt: skip
    assert ground.drill_peak([*before, *better], RADIUS) == (5, "2026-07-06T13:13:22Z")
    assert ground.drill_peak(before, RADIUS) == (2, "2026-07-05T13:11:37Z")


def test_positioned_rigs_count_the_chosen_ore_at_one_available_site() -> None:
    start = _at(12, 0)
    harvests = [
        replace(
            _harvest(start + timedelta(minutes=4 * turn, seconds=i), (60 * i, 0)),
            commodity=ore,
            radius=RADIUS if ore == "iridium" else None,
        )
        for turn in range(2)
        for i, ore in enumerate(("monazite", "monazite", "iridium"))
    ]
    rows = ground.body_rows([], harvests)
    assert ground.working_rigs_by_commodity(rows, RADIUS, 6) == {"monazite": 2, "iridium": 1}
    for state in ("skip", "exhausted"):
        assert ground.working_rigs_by_commodity([dict(rows[0], state=state)], RADIUS, 6) == {}
        closed = [dict(child, state=state) for child in rows[0]["children"]]
        assert ground.working_rigs_by_commodity([dict(rows[0], children=closed)], RADIUS, 6) == {}
    revisited = [
        _harvest(start + timedelta(days=day, minutes=minute), (east, 0))
        for day, east in enumerate((0, 80, 0))
        for minute in (0, 4)
    ]
    assert ground.drill_count(revisited, RADIUS) == 1
    assert ground.working_rigs_by_commodity(ground.body_rows([], revisited), RADIUS, 6) == {"iridium": 1}

    # Two short sorties revisit the same site before the inferred gap would expire.
    close = [_harvest(start + timedelta(minutes=m), (east, 0)) for m, east in ((1, 0), (4, 0), (9, 80), (12, 80))]
    visits = [
        ground.Sortie(_stamp(start + timedelta(minutes=begin)), BODY, 7, _stamp(start + timedelta(minutes=end)))
        for begin, end in ((0, 6), (8, 15))
    ]
    rows = ground.body_rows([], close, sorties=visits)
    assert rows[0]["harvest"]["drills"] == rows[0]["children"][0]["harvest"]["drills"] == 1
    assert ground.working_rigs_by_commodity(rows, RADIUS, 6, visits) == {"iridium": 1}
    reconnected = [replace(visits[0], resumptions=((visits[1].launched_at, visits[1].ended_at),))]
    rows = ground.body_rows([], close, sorties=reconnected)
    assert rows[0]["harvest"]["drills"] == 1
    assert ground.working_rigs_by_commodity(rows, RADIUS, 6, reconnected) == {"iridium": 1}

    # The other deposit's rigs explain the move even after the player marks it depleted.
    mono = [
        replace(_harvest(start + timedelta(minutes=m), (east, 0)), commodity="monazite")
        for m, east in ((0, 0), (2, 0), (14, 80), (16, 80))
    ]
    six = [
        _harvest(start + timedelta(minutes=m, seconds=30 * i), (270 + 60 * (i % 3), 60 * (i // 3)))
        for m in (3, 9)
        for i in range(6)
    ]
    rows = ground.body_rows([], [*mono, *six])
    children = {child["commodity"]: child for child in rows[0]["children"]}
    assert children["monazite"]["harvest"]["drills"] == 1
    assert ground.working_rigs_by_commodity(rows, RADIUS, 6) == {"monazite": 1, "iridium": 6}
    children["iridium"]["state"] = "exhausted"
    assert ground.working_rigs_by_commodity(rows, RADIUS, 6) == {"monazite": 1}


def test_a_second_group_two_km_away_is_deposit_b_of_the_same_spot(settings: Settings) -> None:
    """Dans la même sortie, trois récoltes à 2 km du gisement A (« un autre gisement qui m'intéresse est à moins de
    4.5km ») : bien au-delà des 500 m qui rangent une récolte à l'emplacement le plus proche, elles reviennent au n° 17
    (sa sortie) et y font un gisement B ; le retour à bord clôt la sortie. L'emplacement noté d'avance garde sa position
    (110 m du gisement) : il n'est pas recréé."""
    writer = _world(settings)
    conn = db.connect(settings.db_path)
    deposits = ground.deposits_json([ground.Deposit("iridium")])
    repo.save_ground_spot(conn, None, SYSTEM, BODY, 17, *NOTED, deposits, None, None, "2026-07-05T21:00:00Z")
    conn.commit()
    conn.close()
    try:
        replay = Replay(settings, writer)
        _replay_morning(replay)
        far = _offset(CENTER, 2000.0, 0.0)
        moment = _at(14, 0, 0)
        for east in (0.0, 40.0, 0.0):
            replay.harvest(moment, _offset(far, east, 0.0), 11)
            moment += timedelta(minutes=3)
        replay.dock(_at(14, 20, 0))
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    spots = _query(settings, "SELECT number, source, latitude FROM ground_spots")
    assert spots == [{"number": 17, "source": "manual", "latitude": NOTED[0]}]
    assert _query(settings, "SELECT ended_at FROM ground_sorties") == [{"ended_at": "2026-07-06T14:20:00Z"}]
    rows = _rows(settings)
    assert len(rows) == 1  # aucun groupe à numéroter : tout revient au n° 17
    children = rows[0]["children"]
    assert [(d["letter"], d["harvest"]["harvests"], d["harvest"]["drills"]) for d in children] == [
        ("A", 39, 6),
        ("B", 3, 2),
    ]
    assert ground.distance_m(
        children[0]["latitude"], children[0]["longitude"], children[1]["latitude"], children[1]["longitude"], RADIUS
    ) == pytest.approx(2000.0, abs=30.0)
    assert rows[0]["harvest"]["harvests"] == 42 and [d.commodity for d in rows[0]["deposits"]] == ["iridium"]


@pytest.mark.parametrize("restart", [False, True])
def test_confirmed_rhino_reconnect_keeps_numbered_captures_only_in_active_segments(settings: Settings, restart):
    writer = _world(settings)
    try:
        replay = Replay(settings, writer)
        replay.target(_at(13, 0))
        replay.launch(_at(13, 1))
        replay.harvest(_at(13, 2), CENTER, 3)
        replay.journal({"timestamp": _stamp(_at(13, 4)), "event": "Shutdown"})
        replay.journal({"timestamp": _stamp(_at(13, 9)), "event": "LoadGame", "Ship": "MEV_Rhino"})
        if restart:
            assert writer.barrier(10)
            replay.tailer = JournalTailer(settings, writer)
        replay.screenshot(_at(13, 9, 1), CENTER)
        replay.journal(
            {
                "timestamp": _stamp(_at(13, 10)),
                "event": "Location",
                "Docked": False,
                "InSRV": True,
                "StarSystem": SYSTEM_NAME,
                "SystemAddress": SYSTEM,
                "Body": BODY,
                "BodyID": BODY_ID,
                "BodyType": "Planet",
            }
        )
        if restart:
            assert writer.barrier(10)
            replay.tailer = JournalTailer(settings, writer)
        replay.screenshot(_at(13, 12), _offset(CENTER, 2200.0, 0.0))
        replay.harvest(_at(13, 13), _offset(CENTER, 2800.0, 0.0), 4)
        replay.screenshot(_at(13, 14), _offset(CENTER, -2200.0, 0.0))
        replay.dock(_at(13, 14))
        replay.screenshot(_at(13, 15), CENTER)
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    conn = db.connect_readonly(settings.db_path)
    try:
        sorties = [ground.sortie_from_row(dict(r)) for r in repo.ground_sorties(conn, SYSTEM)]
        assert len(sorties) == 1 and sorties[0].number == 17
        assert [sorties[0].covers(_stamp(_at(13, minute))) for minute in (2, 4, 9, 10, 12, 14, 15)] == [
            True,
            False,
            False,
            True,
            True,
            False,
            False,
        ]
        deposits = [ground.ground_deposit_from_row(dict(r)) for r in repo.ground_deposits(conn, SYSTEM)]
        assert [d.created_at for d in deposits] == [_stamp(_at(13, 12)), _stamp(_at(13, 14))]
        spots = [ground.spot_from_row(dict(r)) for r in repo.ground_spots(conn, SYSTEM)]
        assert all(
            ground.deposit_home(d, spots, sorties, RADIUS, ground.GROUND_SPOT_RADIUS_M) == spots[0].id for d in deposits
        )
    finally:
        conn.close()
    numbered = next(r for r in _rows(settings) if r.get("number") == 17)
    assert numbered["harvest"]["harvests"] == 2
    if restart:
        conn = db.connect(settings.db_path)
        try:
            # Recreate the previous schema and the player's deliberate removal of their F10.
            conn.execute("DROP TABLE ground_sortie_resumptions")
            conn.execute("ALTER TABLE ground_deposits DROP COLUMN sortie_interval")
            conn.execute("ALTER TABLE ground_samples DROP COLUMN sortie_interval")
            conn.execute("PRAGMA user_version=60")
            repo.delete_ground_deposit(conn, conn.execute("SELECT id FROM ground_deposits").fetchone()[0])
            conn.commit()
            assert not ground.sortie_from_row(dict(repo.ground_sorties(conn, SYSTEM)[0])).covers(_stamp(_at(13, 12)))
            schema.migrate_v61(conn)
            schema.migrate_v61(conn)
            schema.initialize(conn)
            rebuilt = ground.sortie_from_row(dict(repo.ground_sorties(conn, SYSTEM)[0]))
            retained = [ground.ground_deposit_from_row(dict(r)) for r in repo.ground_deposits(conn, SYSTEM)]
            assert rebuilt == sorties[0] and [d.created_at for d in retained] == [_stamp(_at(13, 14))]
            assert (
                ground.deposit_home(retained[0], spots, [rebuilt], RADIUS, ground.GROUND_SPOT_RADIUS_M) == spots[0].id
            )
        finally:
            conn.close()


def test_cold_rhino_capture_requires_native_position_and_does_not_adopt_a_number(settings):
    writer = _world(settings)
    try:
        replay = Replay(settings, writer)
        replay.target(_at(13, 0))
        replay.journal({"timestamp": _stamp(_at(13, 1)), "event": "LoadGame", "Ship": "MEV_Rhino"})
        replay.screenshot(_at(13, 1, 2), CENTER)
        replay.journal(
            {
                "timestamp": _stamp(_at(13, 2)),
                "event": "Location",
                "InSRV": True,
                "Docked": False,
                "SystemAddress": SYSTEM,
                "StarSystem": SYSTEM_NAME,
                "Body": BODY,
                "BodyID": BODY_ID,
            }
        )
        replay.screenshot(_at(13, 3), CENTER)
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    assert _query(settings, "SELECT created_at FROM ground_deposits") == [{"created_at": _stamp(_at(13, 3))}]
    assert _query(settings, "SELECT number FROM ground_sorties") == []
    assert _query(settings, "SELECT number FROM ground_spots") == []


@pytest.mark.parametrize(
    "changed", ["body", "address", "scope", "model", "ship", "unknown_vehicle", "body_id", "missing_load"]
)
def test_resumed_number_requires_the_same_identified_vehicle_and_body(changed):
    def observed(ride, kind, data, scope="player"):
        return surface_sortie.observe(
            ride, kind, _stamp(_at(13, 0)), data, scope, SYSTEM, BODY, lambda key: key in {"rhino", "another_srv"}
        )

    first = observed(None, "LaunchSRV", {"SRVType": "rhino", "Body": BODY, "BodyID": BODY_ID})
    paused = observed(first, "Shutdown", {})
    vehicle = {"ship": "ship", "model": "another_srv", "unknown_vehicle": ""}.get(changed, "rhino")
    scope = "other" if changed == "scope" else "player"
    load = paused if changed == "missing_load" else observed(paused, "LoadGame", {"Ship": vehicle}, scope)
    where = {
        "Body": "Other" if changed == "body" else BODY,
        "SystemAddress": SYSTEM + 1 if changed == "address" else SYSTEM,
        "BodyID": BODY_ID + 1 if changed == "body_id" else BODY_ID,
        "InSRV": True,
        "Docked": False,
    }
    result = observed(load, "Location", where, scope)
    assert result is None or result.launched_at is None


def test_a_numbered_sortie_keeps_its_harvests_and_captures_within_the_rig_range(settings: Settings) -> None:
    """D232 : une sortie numérotée ne prend ses récoltes et ses captures que jusqu'à la portée des foreuses de son
    emplacement (`[mining.rhino] rig_range_m`, 4,5 km : un autre gisement à moins de 4,5 km est « probablement le même
    numéro de groupe », au-delà rien ne le dit). À 4 km, un gisement B du n° 17 ; à 6 km, la règle des 500 m : sous
    l'emplacement 9 noté à 200 m de là, sinon un emplacement « à numéroter »."""
    writer = _world(settings)
    nine = _offset(CENTER, 6000.0, 1000.0)
    conn = db.connect(settings.db_path)
    repo.save_ground_spot(conn, None, SYSTEM, BODY, 9, *nine, "[]", None, None, "2026-07-05T21:00:00Z")
    conn.commit()
    conn.close()
    try:
        replay = Replay(settings, writer)
        _replay_morning(replay)
        moment = _at(14, 0, 0)
        for east, north in ((4000.0, 0.0), (4020.0, 0.0), (6000.0, 0.0), (6030.0, 0.0), (6000.0, 1200.0)):
            replay.harvest(moment, _offset(CENTER, east, north), 11)
            moment += timedelta(minutes=3)
        replay.screenshot(_at(14, 30, 0), _offset(CENTER, 6000.0, 30.0))  # tout près des récoltes à 6 km
        replay.screenshot(_at(14, 31, 0), _offset(CENTER, -6000.0, 0.0))  # loin de tout
        replay.screenshot(_at(14, 32, 0), _offset(CENTER, 3000.0, 3000.0))  # à 4,2 km du n° 17 : à lui
        replay.dock(_at(14, 40, 0))
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    spot17 = _query(settings, "SELECT latitude, longitude FROM ground_spots WHERE number = 17")[0]
    rows = {row["key"] if row["number"] is None else row["number"]: row for row in _rows(settings)}
    assert sorted(key for key in rows if isinstance(key, int)) == [9, 17] and len(rows) == 4
    seventeen = [(c["letter"], c["kind"], (c["harvest"] or {}).get("harvests")) for c in rows[17]["children"]]
    assert seventeen[0][1] == ground.CAPTURE  # la capture à 4,2 km, à qualifier
    assert seventeen[1:] == [("A", ground.HARVEST, 39), ("B", ground.HARVEST, 2)]
    far = ground.distance_m(*_offset(CENTER, 3000.0, 3000.0), spot17["latitude"], spot17["longitude"], RADIUS)
    assert 4000.0 < far < RULES.rhino.rig_range_m
    # à 6 km : sous le n° 9, noté à 200 m de la récolte la plus au nord ; les deux autres, à numéroter, avec la capture
    assert [c["harvest"]["harvests"] for c in rows[9]["children"]] == [1]
    loose = [row for key, row in rows.items() if isinstance(key, str)]
    assert sorted((len(row["children"]), row["harvest"]["harvests"]) for row in loose) == [(1, 0), (2, 2)]
    beside = next(row for row in loose if row["harvest"]["harvests"] == 2)
    assert [c["kind"] for c in beside["children"]] == [ground.MATCHED_CAPTURE, ground.HARVEST]
    assert beside["children"][0]["proposal"]["kind"] == ground.SAME  # « c'est le même » que ses récoltes


def test_a_noted_spot_without_position_takes_the_first_harvest_of_its_sortie(settings: Settings) -> None:
    """L'emplacement 17 noté depuis le vaisseau, son numéro et ses minerais sans position : la première récolte de sa
    sortie numérotée la lui donne (sans elle, la portée des foreuses ne se mesurerait pas) ; sa source et ses minerais
    restent, et une position notée ne bouge jamais."""
    writer = _world(settings)
    conn = db.connect(settings.db_path)
    deposits = ground.deposits_json([ground.Deposit("iridium")])
    repo.save_ground_spot(conn, None, SYSTEM, BODY, 17, None, None, deposits, None, None, "2026-07-05T21:00:00Z")
    conn.commit()
    conn.close()
    try:
        replay = Replay(settings, writer)
        replay.target(_at(12, 55, 31))
        replay.launch(_at(13, 3, 16))
        first = _offset(CENTER, 100.0, 0.0)
        replay.harvest(_at(13, 11, 0), first, 11)
        replay.harvest(_at(13, 18, 0), _offset(CENTER, 5000.0, 0.0), 11)  # à 4,9 km : au-delà de la portée
        replay.dock(_at(13, 30, 0))
        replay.target(_at(13, 40, 0))
        replay.launch(_at(13, 41, 0))
        replay.harvest(_at(13, 50, 0), _offset(CENTER, -300.0, 0.0), 11)
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    spots = _query(settings, "SELECT number, latitude, longitude, deposits, source FROM ground_spots")
    assert len(spots) == 1 and (spots[0]["latitude"], spots[0]["longitude"]) == pytest.approx(first)
    assert (spots[0]["source"], spots[0]["deposits"]) == ("manual", deposits)
    rows = _rows(settings)
    assert [(row["number"], row["harvest"]["harvests"]) for row in rows] == [(17, 2), (None, 1)]


def test_a_sortie_without_a_fresh_target_on_its_body_keeps_the_rule_of_500_m(settings: Settings) -> None:
    """Une cible de plus d'une heure, ou sur un autre corps : la sortie ne porte aucun numéro, rien n'est créé ; ses
    récoltes se rangent comme avant (D215 : à numéroter, loin de tout emplacement noté)."""
    writer = _world(settings)
    try:
        replay = Replay(settings, writer)
        replay.target(_at(11, 50, 0))
        replay.launch(_at(13, 3, 16))  # 71 minutes plus tard
        replay.harvest(_at(13, 11, 0), CENTER, 11)
        replay.dock(_at(13, 20, 0))
        replay.target(_at(13, 30, 0))
        replay.launch(_at(13, 31, 0), body="Cedar Reach 4")  # le bon moment, un autre corps
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    assert (
        _query(settings, "SELECT * FROM ground_sorties") == [] and _query(settings, "SELECT * FROM ground_spots") == []
    )
    rows = _rows(settings)
    assert [(row["spot"], row["harvest"]["harvests"]) for row in rows] == [(None, 1)]


def test_captures_during_the_sortie_are_deposits_to_qualify_or_proposals(settings: Settings) -> None:
    """Une capture d'écran (F10) prise pendant la sortie est le point GPS d'un gisement à extraire : loin de tout
    gisement connu, une ligne à qualifier, en tête de l'emplacement de la sortie ; à 60 m d'un gisement noté, la mise à
    jour proposée (il prendra sa position) ; à 40 m du gisement A de tes récoltes, « c'est le même ». Hors sortie, une
    capture ne dit rien d'un gisement. Le lecteur relancé au milieu de la sortie la sait toujours en cours."""
    writer = _world(settings)
    try:
        replay = Replay(settings, writer)
        replay.screenshot(_at(12, 50, 0), CENTER)  # dans le vaisseau, avant la sortie : rien
        _replay_morning(replay)
        replay.screenshot(_at(14, 1, 0), _offset(CENTER, 0.0, 800.0))  # loin de tout gisement
        assert writer.barrier(10)
        conn = db.connect(settings.db_path)
        scanned = _offset(CENTER, -1500.0, 0.0)
        noted = repo.save_ground_deposit(
            conn, None, SYSTEM, BODY, None, *scanned, "iridium", None, None, "2026-07-06T14:02:00Z"
        )
        conn.commit()
        conn.close()
        # Emerit relancé pendant la sortie : le lecteur des journaux reprend après le lancement
        replay.tailer = JournalTailer(settings, writer)
        replay.screenshot(_at(14, 3, 0), _offset(scanned, 60.0, 0.0))
        replay.screenshot(_at(14, 4, 0), _offset(CENTER, 0.0, 40.0))
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    captures = _query(settings, "SELECT * FROM ground_deposits WHERE source = 'screenshot' ORDER BY created_at")
    assert [c["created_at"] for c in captures] == [
        "2026-07-06T14:01:00Z",
        "2026-07-06T14:03:00Z",
        "2026-07-06T14:04:00Z",
    ]
    assert all(c["commodity"] is None and c["radius"] == RADIUS for c in captures)
    rows = _rows(settings)
    assert len(rows) == 1 and rows[0]["number"] == 17
    children = rows[0]["children"]
    # les captures à qualifier en tête, dans l'ordre de leur prise ; puis A (tes récoltes) et B (noté)
    assert [(d["kind"], d["letter"]) for d in children] == [
        ("capture", None),
        ("capture", None),
        (ground.MATCHED_CAPTURE, None),
        ("harvest", "A"),
        ("scanner", "B"),
    ]
    far, update, same = (d["proposal"] for d in children[:3])
    assert far is None
    assert update["kind"] == ground.UPDATE and update["letter"] == "B" and update["deposit_id"] == noted
    assert update["distance"] == pytest.approx(60.0, abs=1.0)
    assert same["kind"] == ground.SAME and same["letter"] == "A" and same["deposit_id"] is None
    # « Mettre à jour » : le gisement noté prend la position de la capture, la capture s'efface
    conn = db.connect(settings.db_path)
    repo.merge_ground_capture(conn, int(captures[1]["id"]), noted, "2026-07-06T14:05:00Z")
    conn.commit()
    conn.close()
    kept = _query(settings, f"SELECT latitude, longitude FROM ground_deposits WHERE id = {noted}")
    assert (kept[0]["latitude"], kept[0]["longitude"]) == (captures[1]["latitude"], captures[1]["longitude"])
    assert len(_query(settings, "SELECT id FROM ground_deposits WHERE source = 'screenshot'")) == 2


def test_a_capture_far_from_any_spot_waits_under_a_spot_to_number(settings: Settings) -> None:
    """Une capture prise pendant une sortie sans numéro, loin de tout emplacement noté (à plus de 500 m) : un gisement à
    qualifier sous un emplacement « à numéroter », à sa position ; près d'un emplacement noté (à 500 m au plus), sous
    lui."""
    writer = _world(settings)
    conn = db.connect(settings.db_path)
    repo.save_ground_spot(conn, None, SYSTEM, BODY, 5, *NOTED, "[]", None, None, "2026-07-05T21:00:00Z")
    conn.commit()
    conn.close()
    try:
        replay = Replay(settings, writer)
        replay.launch(_at(13, 3, 16))
        replay.screenshot(_at(13, 5, 0), _offset(NOTED, 3000.0, 0.0))
        replay.screenshot(_at(13, 6, 0), _offset(NOTED, 300.0, 0.0))
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    rows = _rows(settings)
    assert [(row["number"], [d["kind"] for d in row["children"]]) for row in rows] == [
        (5, ["capture"]),
        (None, ["capture"]),
    ]
    loose = rows[1]
    assert (loose["latitude"], loose["longitude"]) == pytest.approx(_offset(NOTED, 3000.0, 0.0))
    assert loose["key"].startswith("loose:deposit:")


# --- la portée des foreuses ------------------------------------------------------------------------------------------


def _head(east: float, north: float) -> ground.Sample:
    latitude, longitude = _offset(CENTER, east, north)
    return ground.Sample("2026-07-06T13:11:00Z", BODY, latitude, longitude, "iridium", 11, RADIUS)


def test_the_rig_range_warns_at_3_5_km_and_alerts_at_4_2_km() -> None:
    heads = [_head(0.0, 0.0), _head(100.0, 0.0)]
    for north, level in ((3000.0, None), (3800.0, "warn"), (4300.0, "alert")):
        here = _offset(CENTER, 0.0, north)
        found = ground.rig_range(heads, *here, RADIUS, RULES.rhino)
        assert found is not None and found.rigs == 2 and found.level == level, north
        assert found.farthest_m == pytest.approx(math.hypot(100.0, north), rel=0.002)
        assert (found.range_m, found.warn_m, found.alert_m) == (4500.0, 3500.0, 4200.0)
    assert ground.rig_range([], *CENTER, RADIUS, RULES.rhino) is None
    # un gisement à plus de 4,5 km de tes foreuses : y aller en les laissant les détruirait
    far = _offset(CENTER, 4700.0, 0.0)
    references = [(h.latitude, h.longitude) for h in heads]
    assert ground.beyond_rigs(*far, references, RADIUS, 4500.0) == pytest.approx(4700.0, rel=0.002)
    assert ground.beyond_rigs(*_offset(CENTER, 3900.0, 0.0), references, RADIUS, 4500.0) is None


def test_the_rig_range_says_since_when_the_farthest_drill_was_harvested() -> None:
    """D232 (D231 précisée) : le jeu n'écrit rien quand tu relèves une foreuse ; elle reste comptée jusqu'à la fin de la
    sortie. L'infobulle de la portée dit depuis quand la plus lointaine n'a pas été récoltée : son âge te laisse juger
    si l'alerte vaut encore (relevée, elle ne risque rien)."""
    from emerit.app import present

    near = [_harvest(_at(13, 11) + timedelta(minutes=7 * turn), (0.0, 0.0)) for turn in range(4)]
    far = [_harvest(_at(13, 12), (900.0, 0.0)), _harvest(_at(13, 19), (900.0, 0.0))]  # relevée après 13:19 ?
    drills = ground.posed_drills([*near, *far], RADIUS)
    assert [(head.at, last) for head, last in drills] == [
        ("2026-07-06T13:11:00Z", "2026-07-06T13:32:00Z"),
        ("2026-07-06T13:12:00Z", "2026-07-06T13:19:00Z"),
    ]
    here = _offset(CENTER, -3000.0, 0.0)  # à 3,9 km de la plus lointaine
    found = ground.rig_range([h for h, _ in drills], *here, RADIUS, RULES.rhino, [last for _, last in drills])
    assert found is not None and found.level == "warn" and found.farthest_last == "2026-07-06T13:19:00Z"
    line = present.rig_range_line(found, now=_at(13, 44))
    assert line is not None and line["tip"].endswith(
        "La plus lointaine n'a pas été récoltée depuis 25 min (sa dernière récolte, à 13:19 UTC) : si tu l'as relevée"
        " depuis, elle ne risque rien."
    )
    later = present.rig_range_line(found, now=_at(14, 24))
    assert later is not None and "depuis 1 h 05 (sa dernière récolte, à 13:19 UTC)" in later["tip"]
    # sans l'instant de la dernière récolte (une portée faite d'ailleurs), l'infobulle ne l'invente pas
    bare = present.rig_range_line(ground.rig_range([h for h, _ in drills], *here, RADIUS, RULES.rhino))
    assert bare is not None and "récoltée depuis" not in bare["tip"]


def test_the_engine_says_the_rig_range_of_the_sortie_in_progress(settings: Settings) -> None:
    """En direct : pendant une sortie du Rhino (le suivi l'a vue partir), les foreuses sont les positions des récoltes
    depuis son lancement ; la portée suit ta position, et la vue du guidage la porte pendant un guidage. Ailleurs que
    dans le Rhino, rien."""
    from dataclasses import replace

    from emerit import guide
    from emerit.app.engine import AppEngine
    from emerit.journal.status import SurfaceStatus

    writer = _world(settings)
    writer.stop(timeout=10)
    conn = db.connect(settings.db_path)
    for at, (east, north) in (("2026-07-06T12:00:00Z", (-900.0, 0.0)), ("2026-07-06T13:11:00Z", (0.0, 0.0))):
        position = _offset(CENTER, east, north)
        repo.insert_ground_sample(conn, at, "harvest", SYSTEM, BODY, *position, 0.0, 90.0, RADIUS, "srv", "iridium", 11)
    position = _offset(CENTER, 100.0, 0.0)
    repo.insert_ground_sample(
        conn, "2026-07-06T13:12:00Z", "harvest", SYSTEM, BODY, *position, 0.0, 90.0, RADIUS, "srv", "iridium", 11
    )
    conn.commit()
    conn.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    try:
        engine.live.feed_events(
            [
                {"timestamp": "2026-07-06T12:45:00Z", "event": "Location", "StarSystem": SYSTEM_NAME,
                 "SystemAddress": SYSTEM, "Docked": False},
                {"timestamp": "2026-07-06T13:03:16Z", "event": "LaunchSRV", "SRVType": "mev_rhino", "ID": 1},
            ]
        )  # fmt: skip
        here = SurfaceStatus("2026-07-06T13:40:00Z", BODY, *_offset(CENTER, 0.0, 3800.0), 0.0, 0.0, RADIUS, "srv")
        engine.surface_status = lambda: here
        found = engine.rig_range()
        # la récolte de midi, d'une autre sortie, ne compte pas : deux foreuses ; la plus lointaine, récoltée à 13:12
        assert found is not None and found.rigs == 2 and found.level == "warn"
        assert found.farthest_last == "2026-07-06T13:12:00Z"
        ship = replace(here, vehicle="ship")
        assert engine.rig_range(ship) is None
        engine.go_to(guide.point(BODY, *CENTER, system_address=SYSTEM, radius=RADIUS))
        shown = engine.guidance_view()
        assert shown.rigs is not None and shown.rigs.farthest_m == pytest.approx(found.farthest_m)
        engine.live.feed_events([{"timestamp": "2026-07-06T13:45:00Z", "event": "DockSRV", "ID": 1}])
        assert engine.rig_range() is None
    finally:
        engine.stop()


def test_a_probed_or_scanned_body_refreshes_the_ground_facet(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.app import jobs
    from emerit.app.engine import AppEngine
    from emerit.records import EventRow

    address, events = 9100000000017, []
    probe = {"timestamp": "2026-07-06T18:21:42Z", "event": "SAASignalsFound", "BodyName": "Juniper Vale B 3",
             "SystemAddress": address, "BodyID": 10, "Signals": [{"Type": "$PlanetaryMiningLocation_Name;", "Count": 19}]}  # fmt: skip
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine.subscribe(lambda kind, payload: events.append((kind, payload)))
    monkeypatch.setattr(jobs.Scheduler, "request", lambda *args, **kwargs: None)  # le moteur n'est pas lancé
    try:
        for name in ("SAASignalsFound", "FSSBodySignals", "Scan"):
            events.clear()
            row = EventRow(
                1, 0, probe["timestamp"], name, address, "Juniper Vale", None, 10, json.dumps({**probe, "event": name})
            )
            engine._on_rows([row])
            assert ("ground", {"system_address": address, "journal": True}) in events, name
        events.clear()
        engine._on_rows([EventRow(2, 0, "2026-07-06T18:08:04Z", "FSDJump", address, "Juniper Vale", None, None, "{}")])
        assert not [kind for kind, _payload in events if kind == "ground"]
    finally:
        engine.stop()


# --- les gisements d'un emplacement, la sortie numérotée : les règles une à une ------------------------------------


def test_a_harvest_deposit_near_a_noted_one_is_that_deposit_and_letters_go_on() -> None:
    """Un gisement de tes récoltes à 150 m au plus d'un gisement noté est celui-là (une ligne : le gisement noté, ses
    récoltes en plus) ; plus loin, un gisement à part ; les lettres suivent l'ordre où tu les as vus, et passent Z."""
    noted = ground.GroundDeposit(1, BODY, *_offset(CENTER, 60.0, 0.0), commodity="iridium",
                                 created_at="2026-07-06T13:05:00Z")  # fmt: skip
    near = [_head(0.0, 0.0), _head(10.0, 0.0)]
    far = [_replace_at(_head(900.0, 0.0), "2026-07-06T13:30:00Z")]
    children = ground.deposit_children([*near, *far], [noted], RADIUS)
    assert [(c["kind"], c["letter"], (c["harvest"] or {}).get("harvests")) for c in children] == [
        ("scanner", "A", 2),
        ("harvest", "B", 1),
    ]
    assert (children[0]["latitude"], children[0]["longitude"]) == _noted_position(noted)  # sa position notée reste
    assert [ground.deposit_letter(i) for i in (0, 25, 26, 27, 51, 52)] == ["A", "Z", "AA", "AB", "AZ", "BA"]


def _replace_at(sample: ground.Sample, at: str) -> ground.Sample:
    from dataclasses import replace

    return replace(sample, at=at)


def _noted_position(deposit: ground.GroundDeposit) -> tuple[float, float]:
    return deposit.latitude, deposit.longitude


def test_the_number_of_a_sortie_needs_the_same_system_the_same_body_and_one_hour() -> None:
    """La cible d'emplacement vaut pour une sortie lancée sur son corps, dans son système, dans l'heure qui suit (une
    heure pile comprise) ; une sortie couvre les instants de son lancement à sa fin."""
    target = {"at": "2026-07-06T12:55:31Z", "system_address": SYSTEM, "body": BODY, "number": 17}
    number = ground.sortie_number
    assert number(target, "2026-07-06T13:55:31Z", SYSTEM, "cedar reach 3", 60.0) == 17  # la casse ne compte pas
    assert number(target, "2026-07-06T13:55:32Z", SYSTEM, BODY, 60.0) is None
    assert number(target, "2026-07-06T12:55:30Z", SYSTEM, BODY, 60.0) is None  # avant la cible
    assert number(target, "2026-07-06T13:03:16Z", SYSTEM + 1, BODY, 60.0) is None
    assert number({**target, "number": 0}, "2026-07-06T13:03:16Z", SYSTEM, BODY, 60.0) is None
    assert number(None, "2026-07-06T13:03:16Z", SYSTEM, BODY, 60.0) is None
    sortie = ground.Sortie("2026-07-06T13:03:16Z", BODY, 17, ended_at="2026-07-06T14:20:00Z")
    assert sortie.covers("2026-07-06T13:03:16Z") and sortie.covers("2026-07-06T14:19:59Z")
    assert not sortie.covers("2026-07-06T14:20:00Z") and not sortie.covers(None)
    assert ground.Sortie("2026-07-06T13:03:16Z", BODY, 17).covers("2026-07-07T00:00:00Z")  # en cours


# --- le schéma 47 ----------------------------------------------------------------------------------------------------


def test_v47_adds_the_deposits_and_the_numbered_sorties(tmp_path: Path) -> None:
    """Schéma 47 (D229) : une base au schéma 46 reçoit `ground_deposits` et `ground_sorties`, vides, sans toucher à ses
    emplacements ni à ses récoltes ; deux fois de suite, rien ne change. Une capture relue (même instant) ne se double
    pas."""
    conn = db.connect(tmp_path / "v46.sqlite3")
    schema.initialize(conn)
    conn.execute("DROP TABLE ground_deposits")
    conn.execute("DROP TABLE ground_sorties")
    conn.execute(
        "INSERT INTO ground_spots (system_address, body_name, number, latitude, longitude, deposits, created_at,"
        ' updated_at) VALUES (?, ?, 17, 22.68, 43.64, \'[{"commodity": "iridium", "count": 6, "size": "L"}]\','
        " 'x', 'x')",
        (SYSTEM, BODY),
    )
    conn.execute("PRAGMA user_version = 46")
    conn.commit()
    schema.initialize(conn)
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION >= 47
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"ground_deposits", "ground_sorties"} <= tables
    assert conn.execute("SELECT COUNT(*) FROM ground_deposits").fetchone()[0] == 0
    assert conn.execute("SELECT number, deposits FROM ground_spots").fetchone()[0] == 17
    schema.migrate_v47(conn)  # rejouée : déjà là, rien ne bouge
    for _ in range(2):
        repo.insert_ground_capture(conn, "2026-07-06T13:47:00Z", SYSTEM, BODY, 22.685, 43.63, RADIUS)
    assert conn.execute("SELECT COUNT(*) FROM ground_deposits").fetchone()[0] == 1
    conn.close()
