# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Les lettres des gisements au sol ne changent plus : un
gisement prend la lettre libre suivante de son emplacement quand il en reçoit une (tes récoltes : à leur première
récolte ; noté : à son enregistrement ; une capture : quand tu la qualifies), la base la garde (`ground_letters`,
schéma 48) et celle d'un gisement retiré n'est jamais redonnée. Sans fenêtre ; les positions sont celles de la sortie du
6 octobre 2026 rejouée par `tests/test_ground_survey.py`, synthétiques."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from emerit import ground
from emerit.config import Settings
from emerit.storage import db, repo, schema
from tests.test_ground_survey import (
    BODY,
    CENTER,
    RADIUS,
    RULES,
    SYSTEM,
    Replay,
    _at,
    _offset,
    _replay_morning,
    _rows,
    _stamp,
    _world,
)

HOME = "spot:1"
RHINO = RULES.rhino


def _sample(at: str, east: float, north: float, commodity: str = "iridium") -> ground.Sample:
    return ground.Sample(f"2026-07-06T{at}Z", BODY, *_offset(CENTER, east, north), commodity, 11, RADIUS)


def _noted(deposit_id: int, east: float, north: float, at: str, commodity: str | None = "iridium", **kw: Any) -> Any:
    return ground.GroundDeposit(
        deposit_id, BODY, *_offset(CENTER, east, north), commodity=commodity, created_at=f"2026-07-06T{at}Z", **kw
    )


def _given(children: list[dict[str, Any]], at: str, home: str = HOME) -> list[ground.Letter]:
    """Ce que `repo.freeze_ground_letters` garderait de ces lignes : les lettres données à l'instant."""
    return [
        ground.Letter(home, child["letter"], child["anchors"][0], f"2026-07-06T{at}Z")
        for child in children
        if child.get("fresh")
    ]


def _shown(children: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(child["letter"], child["kind"], child["commodity"]) for child in children]


def test_a_letter_once_shown_never_changes_and_a_removed_one_is_never_given_again() -> None:
    """D229 donnait les lettres dans l'ordre où tu avais vu chaque gisement : la capture de 14:01, qualifiée après coup,
    prenait le C du gisement noté au scanner à 14:02, qui devenait D. Désormais la lettre montrée reste : la capture
    qualifiée prend la lettre libre suivante ; le gisement noté retiré laisse son C, qui ne revient jamais."""
    samples = [_sample("13:11:00", 0.0, 0.0), _sample("13:18:00", 20.0, 0.0), _sample("14:00:00", 2000.0, 0.0)]
    scanned = _noted(5, -1500.0, 0.0, "14:02:00")
    capture = _noted(6, 0.0, 800.0, "14:01:00", commodity=None, source=ground.SCREENSHOT)
    children = ground.deposit_children(samples, [scanned, capture], RADIUS)
    assert _shown(children) == [
        (None, ground.CAPTURE, None),
        ("A", ground.HARVEST, "iridium"),
        ("B", ground.HARVEST, "iridium"),
        ("C", ground.SCANNER, "iridium"),
    ]
    letters = _given(children, "14:05:00")
    assert [(letter.letter, letter.anchor) for letter in letters] == [
        ("A", "harvest:2026-07-06T13:11:00Z"),
        ("B", "harvest:2026-07-06T14:00:00Z"),
        ("C", "deposit:5:2026-07-06T14:02:00Z"),
    ]
    qualified = replace(capture, commodity="alexandrite", source=ground.SCREENSHOT)
    children = ground.deposit_children(samples, [scanned, qualified], RADIUS, letters=letters)
    assert _shown(children) == [
        ("A", ground.HARVEST, "iridium"),
        ("B", ground.HARVEST, "iridium"),
        ("C", ground.SCANNER, "iridium"),
        ("D", ground.SCREENSHOT, "alexandrite"),  # sa capture date de 14:01 : sa lettre, de sa qualification
    ]
    letters += _given(children, "14:10:00")
    # le gisement noté au scanner retiré : son C n'est plus montré, et le gisement suivant prend E, jamais C
    later = _noted(7, 0.0, -900.0, "15:00:00", commodity="platinum")
    children = ground.deposit_children(samples, [qualified, later], RADIUS, letters=letters)
    assert [(child["letter"], child["commodity"], child["fresh"]) for child in children] == [
        ("A", "iridium", False),
        ("B", "iridium", False),
        ("D", "alexandrite", False),
        ("E", "platinum", True),
    ]
    assert [ground.letter_index(letter) for letter in ("A", "Z", "AA", "AZ", "BA", "", "a")] == [
        0,
        25,
        26,
        51,
        52,
        -1,
        -1,
    ]


def test_two_deposits_that_become_one_keep_the_oldest_letter() -> None:
    """Deux gisements de tes récoltes trop loin l'un de l'autre pour un seul cercle de 150 m ont reçu A et B ; tes
    récoltes suivantes, près du premier, les font tenir dans un seul cercle : un gisement, A, la plus ancienne lettre ;
    B n'est plus montré, et le gisement d'après prend C."""
    first = [_sample("13:11:00", -100.0, 0.0), *(_sample(f"13:{12 + i}:00", 100.0 + 5 * i, 0.0) for i in range(3))]
    children = ground.deposit_children(first, [], RADIUS)
    assert [child["letter"] for child in children] == ["A", "B"]
    letters = _given(children, "13:20:00")
    near = [_sample("13:30:00", -100.0, 0.0), _sample("13:37:00", -100.0, 0.0)]
    children = ground.deposit_children([*first, *near], [], RADIUS, letters=letters)
    assert [(child["letter"], child["harvest"]["harvests"]) for child in children] == [("A", 6)]
    elsewhere = _sample("14:00:00", 0.0, 900.0)
    children = ground.deposit_children([*first, *near, elsewhere], [], RADIUS, letters=letters)
    assert [(child["letter"], child["fresh"]) for child in children] == [("A", False), ("C", True)]


def test_a_deposit_noted_on_your_harvests_keeps_their_letter() -> None:
    """Un double-clic sur le gisement A de tes récoltes le note (son état, ta note) : le gisement noté, du même minerai,
    est celui-là et garde A ; retiré, ses récoltes gardent A ; déplacé ailleurs, il prend la lettre suivante. Un autre
    minerai noté au même endroit est un autre gisement (un gisement, un minerai)."""
    samples = [_sample("13:11:00", 0.0, 0.0), _sample("13:18:00", 30.0, 0.0)]
    letters = _given(ground.deposit_children(samples, [], RADIUS), "13:20:00")
    noted = _noted(9, 15.0, 0.0, "13:40:00", note="deux foreuses")
    children = ground.deposit_children(samples, [noted], RADIUS, letters=letters)
    assert [(child["letter"], child["kind"], child["note"], child["fresh"]) for child in children] == [
        ("A", ground.SCANNER, "deux foreuses", False)
    ]
    assert children[0]["anchors"] == ["deposit:9:2026-07-06T13:40:00Z", "harvest:2026-07-06T13:11:00Z"]
    assert [child["letter"] for child in ground.deposit_children(samples, [], RADIUS, letters=letters)] == ["A"]
    moved = replace(noted, latitude=_offset(CENTER, 0.0, 700.0)[0])
    children = ground.deposit_children(samples, [moved], RADIUS, letters=letters)
    assert [(child["letter"], child["kind"]) for child in children] == [("A", ground.HARVEST), ("B", ground.SCANNER)]
    other = _noted(10, 15.0, 0.0, "13:41:00", commodity="alexandrite")
    children = ground.deposit_children(samples, [other], RADIUS, letters=letters)
    assert [(child["letter"], child["commodity"]) for child in children] == [("A", "iridium"), ("B", "alexandrite")]


def test_the_deposits_to_number_of_a_body_share_one_set_of_letters() -> None:
    """Les groupes « à numéroter » n'ont pas de numéro pour les distinguer : leurs gisements prennent leurs lettres
    dans un seul jeu par corps (« Gisement B · Cedar Reach 3 » n'en désigne qu'un)."""
    samples = [_sample("13:11:00", 0.0, 0.0), _sample("14:11:00", 3000.0, 0.0)]
    rows = ground.body_rows([], samples)
    assert [(row["home"], [child["letter"] for child in row["children"]]) for row in rows] == [
        (ground.LOOSE_HOME, ["A"]),
        (ground.LOOSE_HOME, ["B"]),
    ]
    letters = [
        ground.Letter(row["home"], child["letter"], child["anchors"][0], "2026-07-06T14:20:00Z")
        for row in rows
        for child in row["children"]
    ]
    third = _sample("15:00:00", -3000.0, 0.0)
    rows = ground.body_rows([], [*samples, third], letters=letters)
    assert [child["letter"] for row in rows for child in row["children"]] == ["A", "B", "C"]


# --- en base : le lecteur des journaux, les saisies, la migration -------------------------------------------------


def _letters(settings: Settings) -> list[tuple[str, str, str]]:
    conn = db.connect_readonly(settings.db_path)
    try:
        return [(r["home"], r["letter"], r["anchor"]) for r in repo.ground_letters(conn, SYSTEM, BODY)]
    finally:
        conn.close()


def _freeze(conn: Any, at: str) -> int:
    return repo.freeze_ground_letters(conn, SYSTEM, BODY, RHINO.deposit_radius_m, RHINO.rig_range_m, at)


def test_your_harvests_take_their_letter_at_their_first_harvest(settings: Settings) -> None:
    writer = _world(settings)
    try:
        replay = Replay(settings, writer)
        replay.target(_at(12, 55, 31))
        replay.launch(_at(13, 3, 16))
        replay.harvest(_at(13, 11, 0), CENTER, 11)
        assert writer.barrier(10)
        spot = _query_spot(settings)
        assert _letters(settings) == [(f"spot:{spot}", "A", "harvest:2026-07-06T13:11:00Z")]
        conn = db.connect(settings.db_path)
        noted = repo.save_ground_deposit(
            conn, None, SYSTEM, BODY, spot, *_offset(CENTER, -1500.0, 0.0), "iridium", None, None,
            "2026-07-06T13:30:00Z",
        )  # fmt: skip
        assert _freeze(conn, "2026-07-06T13:30:00Z") == 1
        conn.commit()
        conn.close()
        moment = _at(14, 0, 0)
        for east in (0.0, 40.0, 0.0):
            replay.harvest(moment, _offset(CENTER, 2000.0 + east, 0.0), 11)
            moment += timedelta(minutes=3)
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    assert sorted(_letters(settings), key=lambda given: given[1]) == [
        (f"spot:{spot}", "A", "harvest:2026-07-06T13:11:00Z"),
        (f"spot:{spot}", "B", f"deposit:{noted}:2026-07-06T13:30:00Z"),
        (f"spot:{spot}", "C", "harvest:2026-07-06T14:00:00Z"),
    ]
    children = _rows(settings)[0]["children"]
    assert [(child["letter"], child["kind"], child["fresh"]) for child in children] == [
        ("A", ground.HARVEST, False),
        ("B", ground.SCANNER, False),
        ("C", ground.HARVEST, False),
    ]


def _query_spot(settings: Settings) -> int:
    conn = db.connect_readonly(settings.db_path)
    try:
        return int(conn.execute("SELECT id FROM ground_spots WHERE number = 17").fetchone()[0])
    finally:
        conn.close()


def test_a_failed_letter_never_fails_the_journal_batch(conn: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Les lettres se calculent dans le lot du lecteur des journaux : une erreur de calcul n'y fait rien perdre (la
    récolte s'écrit), elle attend la prochaine écriture."""

    def broken(*_args: Any, **_kw: Any) -> Any:
        raise ValueError("calcul impossible")

    monkeypatch.setattr(ground, "body_rows", broken)
    position = _offset(CENTER, 0.0, 0.0)
    ops = [
        (
            repo.insert_ground_sample,
            ("2026-07-06T13:11:00Z", "harvest", SYSTEM, BODY, *position, 0.0, 90.0, RADIUS, "srv", "iridium", 1),
        ),
        (repo.freeze_ground_letters, (SYSTEM, BODY, RHINO.deposit_radius_m, RHINO.rig_range_m, "2026-07-06T13:12:00Z")),
    ]
    repo.apply_many(conn, ops)
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM ground_samples").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM ground_letters").fetchone()[0] == 0


def _v47(path: Path) -> Any:
    conn = db.connect(path)
    schema.initialize(conn)
    conn.execute("DROP TABLE ground_letters")
    conn.execute("PRAGMA user_version = 47")
    spot = repo.save_ground_spot(
        conn, None, SYSTEM, BODY, 17, *CENTER, json.dumps([{"commodity": "iridium", "count": 6, "size": "L"}]), None,
        None, "2026-07-05T22:51:14Z",
    )  # fmt: skip
    conn.execute(
        "INSERT INTO ground_sorties (launched_at, system_address, body_name, number, ended_at, spot_id)"
        " VALUES ('2026-07-06T13:03:16Z', ?, ?, 17, '2026-07-06T15:26:57Z', ?)",
        (SYSTEM, BODY, spot),
    )
    for minute, east in ((11, 0.0), (18, 20.0), (25, -20.0)):
        position = _offset(CENTER, east, 0.0)
        at = _stamp(_at(13, minute))
        repo.insert_ground_sample(conn, at, "harvest", SYSTEM, BODY, *position, 0.0, 90.0, RADIUS, "srv", "iridium", 11)
    for minute in (0, 3):
        position = _offset(CENTER, 2000.0, 0.0)
        at = _stamp(_at(14, minute))
        repo.insert_ground_sample(conn, at, "harvest", SYSTEM, BODY, *position, 0.0, 90.0, RADIUS, "srv", "iridium", 11)
    for minute, (east, north) in ((1, (0.0, 800.0)), (4, (0.0, -800.0))):
        repo.insert_ground_capture(conn, _stamp(_at(14, minute)), SYSTEM, BODY, *_offset(CENTER, east, north), RADIUS)
    capture = conn.execute("SELECT id FROM ground_deposits WHERE created_at = '2026-07-06T14:01:00Z'").fetchone()[0]
    repo.save_ground_deposit(
        conn, int(capture), SYSTEM, BODY, spot, *_offset(CENTER, 0.0, 800.0), "alexandrite", None, None,
        "2026-07-06T14:30:00Z",
    )  # fmt: skip
    scanned = repo.save_ground_deposit(
        conn, None, SYSTEM, BODY, None, *_offset(CENTER, -1500.0, 0.0), "iridium", None, None,
        "2026-07-06T14:02:00Z",
    )  # fmt: skip
    conn.commit()
    return conn, spot, int(capture), scanned


def test_v48_keeps_the_letters_a_schema_47_base_showed(tmp_path: Path) -> None:
    """Schéma 48 (D232) : une base au schéma 47 reçoit `ground_letters`, vide, sans rien perdre ni changer de ses
    emplacements, récoltes, gisements et sorties ; deux fois de suite, rien ne bouge. À la première écriture (ou au
    lancement de la collecte), les lettres que D229 montrait s'y gardent telles quelles, même celles que D229 aurait
    décalées ensuite (la capture qualifiée de 14:01 garde son C, le gisement noté à 14:02 son D) ; puis un gisement retiré
    garde sa lettre pour lui, le suivant prend E."""
    conn, spot, capture, scanned = _v47(tmp_path / "v47.sqlite3")
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("ground_samples", "ground_deposits")}
    before = ground.body_rows(
        [ground.spot_from_row(dict(r)) for r in repo.ground_spots(conn, SYSTEM, BODY)],
        [ground.sample_from_row(dict(r)) for r in repo.ground_samples(conn, SYSTEM, BODY)],
        deposits=[ground.ground_deposit_from_row(dict(r)) for r in repo.ground_deposits(conn, SYSTEM, BODY)],
        sorties=[ground.sortie_from_row(dict(r)) for r in repo.ground_sorties(conn, SYSTEM)],
    )
    shown = [(child["letter"], child["kind"]) for child in before[0]["children"]]
    assert shown == [
        (None, ground.CAPTURE),
        ("A", ground.HARVEST),
        ("B", ground.HARVEST),
        ("C", ground.SCREENSHOT),
        ("D", ground.SCANNER),
    ]
    schema.initialize(conn)
    schema.initialize(conn)
    schema.migrate_v48(conn)  # rejouée : déjà là, rien ne bouge
    schema.initialize(conn)  # restore later schema versions after replaying this older migration
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION >= 48
    assert conn.execute("SELECT COUNT(*) FROM ground_letters").fetchone()[0] == 0
    assert {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in counts} == counts
    assert (
        conn.execute("SELECT number, deposits FROM ground_spots").fetchone()[1].startswith('[{"commodity": "iridium"')
    )
    # la collecte qui démarre : les lettres montrées, gardées
    assert repo.freeze_all_ground_letters(conn, RHINO.deposit_radius_m, RHINO.rig_range_m, "2026-07-06T20:00:00Z") == 4
    assert repo.freeze_all_ground_letters(conn, RHINO.deposit_radius_m, RHINO.rig_range_m) == 0  # idempotente
    home = f"spot:{spot}"
    assert [(r["home"], r["letter"], r["anchor"]) for r in repo.ground_letters(conn, SYSTEM, BODY)] == [
        (home, "A", "harvest:2026-07-06T13:11:00Z"),
        (home, "B", "harvest:2026-07-06T14:00:00Z"),
        (home, "C", f"deposit:{capture}:2026-07-06T14:01:00Z"),
        (home, "D", f"deposit:{scanned}:2026-07-06T14:02:00Z"),
    ]
    # retiré, le gisement noté D garde sa lettre ; le suivant, noté à 15:00, prend E
    assert _freeze(conn, "2026-07-06T20:01:00Z") == 0
    repo.delete_ground_deposit(conn, scanned)
    later = repo.save_ground_deposit(
        conn, None, SYSTEM, BODY, spot, *_offset(CENTER, 0.0, -2500.0), "platinum", None, None,
        "2026-07-06T20:02:00Z",
    )  # fmt: skip
    assert _freeze(conn, "2026-07-06T20:02:00Z") == 1
    letters = [ground.letter_from_row(dict(r)) for r in repo.ground_letters(conn, SYSTEM, BODY)]
    # SQLite redonne au gisement noté l'identifiant du gisement retiré : sa lettre, elle, ne revient pas
    assert later == scanned
    assert (letters[-1].letter, letters[-1].anchor) == ("E", f"deposit:{later}:2026-07-06T20:02:00Z")
    conn.close()


def test_the_collection_keeps_the_letters_of_an_older_database(settings: Settings) -> None:
    """Migration preserves the deposit letters assigned before the schema upgrade."""
    from emerit.app.engine import AppEngine
    from tests.test_ground_survey import NOTED, _harvests

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("DROP TABLE ground_letters")
    conn.execute("PRAGMA user_version = 47")
    deposits = json.dumps([{"commodity": "iridium", "count": 6, "size": "L"}])
    spot = repo.save_ground_spot(conn, None, SYSTEM, BODY, 17, *NOTED, deposits, None, None, "2026-07-05T22:51:14Z")
    moment = _at(13, 11, 0)
    for position, tonnes in _harvests():
        at = _stamp(moment)
        repo.insert_ground_sample(
            conn, at, "harvest", SYSTEM, BODY, *position, 0.0, 90.0, RADIUS, "srv", "iridium", tonnes
        )
        moment += timedelta(seconds=64)
    conn.close()
    engine = AppEngine(settings, enable_eddn=False)
    engine.start()
    try:
        assert engine.writer is not None and engine.writer.barrier(10)
    finally:
        engine.stop()
    assert _letters(settings) == [(f"spot:{spot}", "A", "harvest:2026-07-06T13:11:00Z")]
    rows = _rows(settings)
    assert [(row["number"], [child["letter"] for child in row["children"]]) for row in rows] == [(17, ["A"])]


def test_the_morning_replay_gives_a_single_letter(settings: Settings) -> None:
    writer = _world(settings)
    try:
        _replay_morning(Replay(settings, writer))
        assert writer.barrier(10)
    finally:
        writer.stop(timeout=10)
    assert [letter for _home, letter, _anchor in _letters(settings)] == ["A"]
