# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Le guidage au sol : le calcul de la direction (des deux côtés de 0°/360°, le
signe du virage, la flèche, l'arrivée, la vitesse et la durée), la lecture des coordonnées tapées (le tableau de la
section 7), l'itinéraire (ajout sans doublon, détour de « Y aller », réordonner pendant le guidage, enchaînement à
l'arrivée, ordre optimisé et son annulation, mémoire), puis la fenêtre hors écran : la barre et ses états, « ➤ » et
« + » du tableau « Au sol », l'éditeur, Ctrl+G, la mini-boussole qui ne prend jamais le focus, la ligne « Session de
minage » d'Ici."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import ground, guide
from emerit.config import Settings
from emerit.journal.status import SurfaceStatus
from emerit.storage import db, repo, schema
from tests.test_here_screen import window as base_window  # noqa: F401

IRIS_SYSTEM = 9_100_000_000_016
OPAL_RADIUS = 4_360_000.0  # le rayon de Opal Plain, en mètres
NOW = datetime(2026, 7, 6, 20, 0, 0, tzinfo=UTC)


@pytest.fixture
def window(base_window: Any) -> Any:  # noqa: F811 - imported fixture
    """Keep synthetic position readings independent of the real clock."""
    base_window.engine.clock = lambda: NOW
    return base_window


@pytest.fixture(autouse=True)
def _no_window_left() -> Iterator[None]:
    """La mini-boussole et l'éditeur surgissant sont des fenêtres à part, sans parent : aucune ne survit à son test,
    même raté."""
    yield
    from PySide6.QtWidgets import QApplication

    from emerit.app import guide_qt

    app = QApplication.instance()
    if isinstance(app, QApplication):
        for widget in app.topLevelWidgets():
            if isinstance(widget, guide_qt.GuideMini | guide_qt.RoutePopup | guide_qt.CoordinatesDialog):
                widget.close()


def _at(seconds: float = 0.0) -> str:
    return (NOW + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _status(
    latitude: float, longitude: float, heading: float | None = 105.0, *, seconds: float = 0.0, body: str = "Opal Plain"
) -> SurfaceStatus:
    return SurfaceStatus(_at(seconds), body, latitude, longitude, 1.0, heading, OPAL_RADIUS, "srv")


def _spot(number: int, latitude: float, longitude: float, spot_id: int | None = None) -> guide.Step:
    return guide.point(
        "Opal Plain",
        latitude,
        longitude,
        kind="spot",
        system_address=IRIS_SYSTEM,
        system="Iris Vale",
        spot_id=spot_id if spot_id is not None else number,
        number=number,
        deposits=[ground.Deposit("thortveitite")],
        radius=OPAL_RADIUS,
    )


def _north_of(status: SurfaceStatus, meters: float) -> tuple[float, float]:
    """Un point à `meters` au nord de ta position (un degré d'arc : R × π / 180 mètres)."""
    import math

    return float(status.latitude) + math.degrees(meters / OPAL_RADIUS), float(status.longitude)  # type: ignore[arg-type]


# --- la direction --------------------------------------------------------------------------------------------------


def test_the_turn_is_signed_on_both_sides_of_north() -> None:
    # ton cap juste à l'ouest du nord, le but juste à l'est : à droite, pas un tour complet
    assert guide.turn_deg(10.0, 350.0) == pytest.approx(20.0)
    assert guide.turn_deg(350.0, 10.0) == pytest.approx(-20.0)
    assert guide.turn_deg(0.0, 359.0) == pytest.approx(1.0) and guide.turn_deg(359.0, 0.0) == pytest.approx(-1.0)
    assert guide.turn_deg(180.0, 0.0) == pytest.approx(-180.0)  # derrière : le bout de l'intervalle
    # le cap à suivre d'un but presque au nord, de part et d'autre du méridien
    west = ground.bearing_deg(0.0, 0.0, 1.0, -0.01)
    east = ground.bearing_deg(0.0, 0.0, 1.0, 0.01)
    assert 359.0 < west < 360.0 and 0.0 < east < 1.0
    # roulant cap 359,5 : l'un est à gauche, l'autre à droite, tous deux dans l'axe
    here = _status(0.0, 0.0, 359.5, body="Opal Plain")
    left = guide.guidance(here, guide.point("Opal Plain", 1.0, -0.01))
    right = guide.guidance(here, guide.point("Opal Plain", 1.0, 0.01))
    assert left is not None and right is not None
    assert left.turn is not None and right.turn is not None and left.turn < 0 < right.turn
    assert left.aligned and right.aligned and left.arrow == right.arrow == "↑"


def test_arrows_and_words_of_a_turn() -> None:
    from emerit.app import guide_qt

    assert [guide.arrow_for(t) for t in (0, 22.4, 22.6, 90, 135, 180, -180, -90, -45, -22.6)] == [
        "↑",
        "↑",
        "↗",
        "→",
        "↘",
        "↓",
        "↓",
        "←",
        "↖",
        "↖",
    ]
    assert guide.arrow_for(None) == guide.NO_HEADING == "•"
    assert [guide.turn_kind(t) for t in (5.0, -5.0, 5.1, -150.0, -150.1, 180.0, None)] == [
        "ahead",
        "ahead",
        "right",
        "left",
        "around",
        "around",
        None,
    ]
    assert [guide_qt.turn_text(t) for t in (32.4, -15.0, 3.0, 170.0, None)] == [
        "à droite de 32°",
        "à gauche de 15°",
        "droit devant",
        "demi-tour",
        "",
    ]
    assert guide_qt.heading_text(237.4) == "cap 237°" and guide_qt.heading_text(359.7) == "cap 0°"


def test_arrival_radius_is_100_m_for_a_spot_or_a_point_and_30_m_for_a_harvest() -> None:
    here = _status(-36.2300, 70.5900)
    for kind, radius in (("spot", 100.0), ("point", 100.0), ("harvest", 30.0)):
        for meters, arrived in ((radius - 1.0, True), (radius + 1.0, False)):
            latitude, longitude = _north_of(here, meters)
            found = guide.guidance(here, guide.point("Opal Plain", latitude, longitude, kind=kind))
            assert found is not None and found.arrived is arrived, (kind, meters)
            assert found.distance == pytest.approx(meters, abs=0.05)
    # pas sur son corps, ou sans position : aucune direction
    assert guide.guidance(_status(-36.23, 70.59, body="Cedar Reach 3"), guide.point("Opal Plain", 0, 0)) is None
    assert guide.guidance(None, guide.point("Opal Plain", 0, 0)) is None


def test_speed_from_two_readings_and_the_duration_beyond_200_m() -> None:
    first = _status(-36.2300, 70.5900, seconds=0)
    latitude, longitude = _north_of(first, 20.0)
    second = _status(latitude, longitude, seconds=2)
    trail = guide.trail_with(guide.trail_with((), first), second)
    assert guide.speed_of(trail, NOW + timedelta(seconds=3)) == pytest.approx(10.0, abs=0.01)
    # la même seconde lue deux fois : la seconde lecture remplace la première
    again = guide.trail_with(trail, second)
    assert again == trail and len(guide.trail_with(trail, _status(latitude, longitude, 90.0, seconds=2))) == 2
    # sous 1 m/s : arrêté ; au-delà de 10 s entre deux lectures, ou une dernière lecture trop vieille : rien
    slow = guide.trail_with((first,), _status(*_north_of(first, 1.5), seconds=2))
    assert guide.speed_of(slow, NOW + timedelta(seconds=2)) is None
    late = guide.trail_with((first,), _status(*_north_of(first, 200.0), seconds=11))
    assert guide.speed_of(late, NOW + timedelta(seconds=11)) is None
    assert guide.speed_of(trail, NOW + timedelta(seconds=13)) is None
    other = guide.trail_with((first,), _status(latitude, longitude, seconds=2, body="Cedar Reach 3"))
    assert guide.speed_of(other, NOW + timedelta(seconds=2)) is None
    # la durée : la distance à ta vitesse, au-delà de 200 m seulement
    far = guide.point("Opal Plain", *_north_of(second, 1200.0))
    near = guide.point("Opal Plain", *_north_of(second, 150.0))
    assert guide.guidance(second, far, 10.0).eta == pytest.approx(120.0, abs=0.1)  # type: ignore[union-attr]
    assert guide.guidance(second, near, 10.0).eta is None  # type: ignore[union-attr]
    assert guide.guidance(second, far, None).eta is None  # type: ignore[union-attr]
    from emerit.app import guide_qt

    assert [guide_qt.eta_text(s) for s in (40, 120, 3900, None)] == ["≈ 40 s", "≈ 2 min", "≈ 1 h 05", ""]


# --- les coordonnées tapées (section 7) -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "read"),
    [
        ("-36,2150 / 70,6123", (-36.215, 70.6123)),
        ("-36.2150/70.6123", (-36.215, 70.6123)),
        ("-36,2150 70,6123", (-36.215, 70.6123)),
        ("-36.2150 -70.6123", (-36.215, -70.6123)),  # le tiret collé au nombre est un signe
        ("-36.2150 - 70.6123", (-36.215, 70.6123)),  # le tiret entouré d'espaces sépare
        ("36.2150-70.6123", (36.215, 70.6123)),
        ("-36.2150--70.6123", (-36.215, -70.6123)),
        ("-36.2150, 70.6123", (-36.215, 70.6123)),
        ("-36,2150,70,6123", (-36.215, 70.6123)),  # trois virgules : celle du milieu sépare
        ("−36,2150 / 70,6123", (-36.215, 70.6123)),  # le « − » typographique
        ("−36,2150 ; 70,6123", (-36.215, 70.6123)),
        (" -36.2150   70.6123 ", (-36.215, 70.6123)),
        ("-36.2150° / 70.6123°", (-36.215, 70.6123)),
    ],
)
def test_typed_coordinates_are_read_as_written(typed: str, read: tuple[float, float]) -> None:
    assert ground.read_coordinates(typed) == (read, None)
    assert ground.parse_coordinates(typed) == read


def test_ambiguous_or_unreadable_coordinates_are_refused() -> None:
    assert ground.read_coordinates("12,5,13") == (None, ground.AMBIGUOUS)  # deux lectures possibles au même rang
    for bad in ("95 / 10", "abc", "x//x//37,0004 / 357792", "36.2150"):
        assert ground.read_coordinates(bad) == (None, ground.UNREADABLE), bad
    assert ground.read_coordinates("") == (None, None) and ground.read_coordinates("   ") == (None, None)


def test_the_field_shows_one_simple_form_and_reads_the_others(window: Any) -> None:  # noqa: F811
    from emerit import i18n
    from emerit.app import guide_qt

    field = guide_qt.CoordinatesField(place=lambda: "Opal Plain")
    assert field.edit.placeholderText() == "-36,2150 / 70,6123"
    assert "-36.2150/70.6123" in field.edit.toolTip() and "Ctrl+G" in field.edit.toolTip()
    field.setText("-36.2150 - 70.6123")
    assert field.readout.text() == "lu : -36,2150 / 70,6123" and field.go_button.isEnabled()
    field.setText("12,5,13")
    assert field.readout.text() == "deux lectures possibles : écris « -36,2150 / 70,6123 »"
    assert not field.go_button.isEnabled()
    i18n.install("en")
    try:
        english = guide_qt.CoordinatesField(place=lambda: "Opal Plain")
        assert english.edit.placeholderText() == "-36.2150 / 70.6123"
        english.setText("-36,2150 / 70,6123")
        assert english.readout.text() == "read as: -36.2150 / 70.6123"
    finally:
        i18n.install("fr")


# --- l'itinéraire ---------------------------------------------------------------------------------------------------


def _three() -> tuple[guide.Route, guide.Step, guide.Step, guide.Step]:
    route = guide.Route()
    route, a, _ = guide.add(route, _spot(3, -36.2150, 70.6123))
    route, b, _ = guide.add(route, _spot(8, -36.4012, 70.0087))
    route, c, _ = guide.add(route, guide.point("Opal Plain", -36.0500, 70.9000, kind="harvest"))
    return route, a, b, c


def test_adding_never_doubles_a_step() -> None:
    route, a, b, c = _three()
    assert [s.key for s in route.steps] == [1, 2, 3] and route.current is None  # « + » ne lance pas de guidage
    again, found, already = guide.add(route, _spot(3, -36.2150, 70.6123))
    assert already and found.key == a.key and again is route
    # le même point à la quatrième décimale près (un groupe de récoltes devenu emplacement noté) : le même but
    _same, found, already = guide.add(route, guide.point("Opal Plain", -36.05004, 70.90004))
    assert already and found.key == c.key
    added, steps = guide.add_many(route, [_spot(3, -36.2150, 70.6123), _spot(9, -35.0, 69.0)])
    assert [s.number for s in steps] == [9] and len(added.steps) == 4


def test_go_there_inserts_a_detour_and_the_route_resumes_after_it() -> None:
    route, a, b, c = _three()
    # sans itinéraire en cours : le premier point devient la seule étape
    alone, step = guide.go_to(guide.Route(), _spot(3, -36.2150, 70.6123))
    assert [s.key for s in alone.steps] == [step.key] and alone.current == step.key
    route = guide.start(route)
    assert route.current == a.key
    detour_point = guide.point("Opal Plain", -36.3000, 70.3000)
    route, detour = guide.go_to(route, detour_point)
    assert [s.key for s in route.steps] == [detour.key, a.key, b.key, c.key] and route.current == detour.key
    route, following = guide.arrive(route, 12.0)
    assert following is not None and following.key == a.key and route.current == a.key  # rien n'est perdu
    # « Y aller » sur une étape déjà là : elle devient l'étape en cours, sans doublon
    route, again = guide.go_to(route, _spot(8, -36.4012, 70.0087))
    assert again.key == b.key and route.current == b.key and len(route.steps) == 4


def test_reordering_during_guidance_keeps_the_current_step() -> None:
    route, a, b, c = _three()
    route = guide.start(route)
    route = guide.move(route, a.key, 2)
    assert [s.key for s in route.steps] == [b.key, c.key, a.key] and route.current == a.key
    route = guide.move_by(route, a.key, -1)
    assert [s.key for s in route.steps] == [b.key, a.key, c.key] and route.current == a.key
    # une étape atteinte reste en tête : rien ne passe devant elle
    route, _ = guide.arrive(route, 20.0)
    assert route.steps[0].key == a.key and route.steps[0].reached and route.current == c.key
    assert guide.move(route, a.key, 2) is route
    assert [s.key for s in guide.move(route, c.key, 0).steps] == [a.key, c.key, b.key]
    assert [s.key for s in guide.reverse(route).steps] == [a.key, c.key, b.key]


def test_arrival_chains_to_the_next_unreached_step() -> None:
    route, a, b, c = _three()
    route = guide.start(route)
    route = guide.skip(route)  # « Suivant ▸ » : a reste à atteindre
    assert route.current == b.key and not route.get(a.key).reached  # type: ignore[union-attr]
    route, following = guide.arrive(route, 35.0)
    # b atteinte passe en tête, le guidage suit l'ordre : c, puis a (l'enchaînement revient au début)
    assert [s.key for s in route.steps] == [b.key, a.key, c.key] and following is not None
    assert following.key == c.key and route.get(b.key).arrived_m == 35.0  # type: ignore[union-attr]
    route, following = guide.arrive(route, 10.0)
    assert following is not None and following.key == a.key
    route, following = guide.arrive(route, 5.0)
    assert following is None and route.finished and route.current == a.key  # fini : la barre le dit jusqu'à ✕
    # ✕ arrête, l'itinéraire reste ; « Recommencer » remet tout à atteindre
    stopped = guide.stop(route)
    assert stopped.current is None and len(stopped.steps) == 3 and stopped.finished
    again = guide.restart(stopped)
    assert not again.finished and again.current is None and guide.start(again).current == b.key


def test_remove_stop_resume_and_clear() -> None:
    route, a, b, c = _three()
    route = guide.start(route)
    route = guide.remove(route, a.key)
    assert route.current == b.key and [s.key for s in route.steps] == [b.key, c.key]
    paused = guide.stop(route)
    assert paused.current is None and paused.paused == b.key
    assert guide.stop(paused) is paused  # sans guidage, ✕ ne change rien
    resumed = guide.start(paused)
    assert resumed.current == b.key and resumed.paused is None
    jumped = guide.set_current(resumed, c.key)  # double-clic : aller ici
    assert jumped.current == c.key
    assert guide.clear(jumped).steps == () and guide.clear(jumped).current is None
    # retirer la dernière étape en cours arrête le guidage
    alone, step = guide.go_to(guide.Route(), _spot(3, -36.2150, 70.6123))
    assert guide.remove(alone, step.key).current is None


def test_optimise_the_order_and_undo_it() -> None:
    here = _status(-36.0, 70.0)
    route = guide.Route()
    # quatre emplacements en zigzag : l'ordre tapé fait des allers et retours
    for number, latitude in ((1, -36.03), (2, -36.09), (3, -36.01), (4, -36.06)):
        route, _step, _ = guide.add(route, _spot(number, latitude, 70.0))
    route = guide.start(route)
    optimised = guide.optimise(route, here)
    assert [s.number for s in optimised.steps] == [3, 1, 4, 2]
    assert optimised.current == optimised.steps[0].key  # le guidage part du plus proche
    after, before = optimised.gain  # type: ignore[misc]
    assert after < before and after == pytest.approx(
        ground.distance_m(-36.0, 70.0, -36.09, 70.0, OPAL_RADIUS), rel=1e-6
    )
    undone = guide.undo_optimise(optimised)
    assert [s.number for s in undone.steps] == [1, 2, 3, 4] and undone.current == route.current
    assert undone.undo is None and undone.gain is None
    # ailleurs que sur leur corps : depuis la première étape, qui reste la première
    away = guide.optimise(route, _status(0.0, 0.0, body="Cedar Reach 3"))
    assert away.steps[0].number == 1 and [s.number for s in away.steps] == [1, 3, 4, 2]
    # un changement efface l'ordre d'avant
    assert guide.reverse(optimised).undo is None
    # 2-opt : un croisement défait (le plus proche d'abord seul ferait un détour)
    points = [(0.0, 1.0), (0.0, 2.0), (0.0, -0.5), (0.0, 3.0)]
    order = guide.best_order((0.0, 0.0), points)
    assert order == [2, 0, 1, 3]


def test_the_route_survives_in_json_and_tolerates_junk() -> None:
    route, a, b, c = _three()
    route = guide.start(route)
    route, _ = guide.arrive(route, 42.0)
    again = guide.Route.from_json(route.as_json())
    assert again == route and again.steps[0].arrived_m == 42.0 and again.steps[0].deposits == ("thortveitite",)
    # une étape mémorisée avant la décision 52 porte ses minerais en listes (le nom, le nombre de gisements, avant D242
    # la taille) : seul le nom se lit
    for older_deposits in ([["thortveitite", 5, "M"]], [["thortveitite", 5]], [["thortveitite", None]]):
        older = json.loads(route.as_json())
        older["steps"][0]["deposits"] = older_deposits
        assert guide.Route.from_json(json.dumps(older)).steps[0].deposits == ("thortveitite",)
    assert guide.Route.from_json(None) == guide.Route() and guide.Route.from_json("pas du json") == guide.Route()
    junk = {
        "steps": [
            {"body": "Opal Plain", "latitude": 1.0, "longitude": 2.0, "key": 5},
            {"body": "Opal Plain", "latitude": 1.5, "longitude": 2.5, "key": 5},  # une clé en double : une nouvelle
            {"body": "", "latitude": 1.0, "longitude": 2.0},  # sans corps : ignorée
            {"body": "Opal Plain", "latitude": 95.0, "longitude": 2.0},  # hors des bornes : ignorée
            {"body": "Opal Plain", "latitude": 3.0, "longitude": 4.0, "reached": True, "kind": "?"},
        ],
        "current": 99,
        "next_key": 2,
    }
    loaded = guide.Route.from_json(json.dumps(junk))
    assert [s.latitude for s in loaded.steps] == [3.0, 1.0, 1.5]  # l'atteinte en tête
    assert len({s.key for s in loaded.steps}) == 3 and loaded.next_key > max(s.key for s in loaded.steps)
    assert loaded.current is None and loaded.steps[0].kind == "point"


def test_the_states_of_the_guidance() -> None:
    route, a, b, c = _three()
    assert guide.view(route, None).state == guide.OFF
    route = guide.start(route)
    here = _status(-36.2300, 70.5900)
    shown = guide.view(route, here, (), NOW)
    assert shown.state == guide.ON_WAY and shown.position == 1 and shown.total == 3 and shown.guidance is not None
    assert guide.view(route, None, (), NOW).state == guide.UNKNOWN
    assert guide.view(route, _status(0, 0, body="Cedar Reach 3"), (), NOW).state == guide.ELSEWHERE
    stale = guide.view(route, here, (), NOW + timedelta(minutes=2))
    assert stale.state == guide.ON_WAY and stale.stale and stale.age == pytest.approx(120.0)
    arrived, following = guide.arrive(route, 35.0)
    record = guide.Arrival(arrived.steps[0], NOW, following.key if following else None)
    assert guide.view(arrived, here, (), NOW + timedelta(seconds=4), record).state == guide.ARRIVED
    assert guide.view(arrived, here, (), NOW + timedelta(seconds=6), record).state == guide.ON_WAY
    # sur une lecture fraîche dans le rayon : l'arrivée est due ; sur une lecture ancienne, non
    there = _status(-36.2150, 70.6124)
    assert guide.view(route, there, (), NOW).arrival_due
    assert not guide.view(route, there, (), NOW + timedelta(minutes=5)).arrival_due
    done = guide.Route()
    done, step = guide.go_to(done, _spot(3, -36.2150, 70.6123))
    done, _ = guide.arrive(done, 20.0)
    assert guide.view(done, here, (), NOW).state == guide.FINISHED


# --- le moteur ------------------------------------------------------------------------------------------------------


def _engine(settings: Settings) -> Any:
    from emerit.app.engine import AppEngine

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.close()
    return AppEngine(settings, enable_journal=False, enable_eddn=False)


def test_the_engine_remembers_the_route_and_chains_on_arrival(settings: Settings) -> None:
    engine = _engine(settings)
    events: list[tuple[str, dict[str, Any]]] = []
    engine.subscribe(lambda kind, payload: events.append((kind, payload)))
    reading = [_status(-36.2300, 70.5900)]
    engine.surface_status = lambda: reading[0]
    engine.clock = lambda: NOW
    first = engine.go_to(_spot(3, -36.2150, 70.6123))
    second, already = engine.add_to_route(_spot(8, -36.4012, 70.0087))
    assert not already and engine.add_to_route(_spot(8, -36.4012, 70.0087))[1]
    assert [kind for kind, _ in events].count("guide") == 2
    shown = engine.guidance_tick()
    assert shown.state == guide.ON_WAY and shown.step is not None and shown.step.key == first.key
    # tu arrives à 20 m de l'emplacement 3 : il est atteint, le guidage passe seul au 8
    reading[0] = _status(-36.21518, 70.6123, seconds=1)
    engine.clock = lambda: NOW + timedelta(seconds=1)
    shown = engine.guidance_tick()
    assert shown.state == guide.ARRIVED and shown.step is not None and shown.step.key == second.key
    assert shown.arrived is not None and shown.arrived.key == first.key and events[-1][1]["reason"] == "arrived"
    assert engine.flush_writes(10)
    conn = db.connect_readonly(settings.db_path)
    try:
        stored = repo.get_meta(conn, guide.ROUTE_META_KEY)
    finally:
        conn.close()
    # la méta `ground:route` : relue par un autre lancement, l'itinéraire reprend où il en était
    again = _engine(settings)
    route = again.route()
    assert stored and route.current == second.key and [s.reached for s in route.steps] == [True, False]
    engine.stop()
    again.stop()


def test_the_nearest_workable_spot_is_on_your_body(settings: Settings) -> None:
    engine = _engine(settings)
    conn = db.connect(settings.db_path)
    for number, latitude, state in ((3, -36.2150, None), (8, -36.2400, "exhausted"), (9, -36.3, None)):
        repo.save_ground_spot(conn, None, IRIS_SYSTEM, "Opal Plain", number, latitude, 70.59, "[]", state, None, _at())
    repo.save_ground_spot(
        conn, None, IRIS_SYSTEM, "Opal Plain", 10, None, None, "[]", None, None, _at()
    )  # sans position
    conn.commit()
    conn.close()
    engine.surface_status = lambda: _status(-36.2400, 70.59)
    found = engine.nearest_workable_spot(IRIS_SYSTEM)
    assert found is not None and found["spot"].number == 3  # le 8, plus près, est épuisé
    engine.surface_status = lambda: _status(-36.2400, 70.59, body="Cedar Reach 3")
    assert engine.nearest_workable_spot(IRIS_SYSTEM) is None
    engine.stop()


# --- la fenêtre, hors écran ----------------------------------------------------------------------------------------


def _opal_plain(window: Any, reading: SurfaceStatus | None) -> Any:  # noqa: F811
    window.engine.clock = lambda: guide.moment(reading.at) if reading is not None else NOW
    conn = db.connect(window.engine.settings.db_path)
    try:
        repo.upsert_body_mining_locations(conn, IRIS_SYSTEM, "Iris Vale", 6, "Opal Plain", 21, _at(), "journal")
        for number, latitude, longitude, state in (
            (3, -36.2150, 70.6123, None),
            (8, -36.4012, 70.0087, None),
            (12, -35.9050, 71.3001, "exhausted"),
        ):
            deposits = ground.deposits_json([ground.Deposit("thortveitite")])
            repo.save_ground_spot(
                conn, None, IRIS_SYSTEM, "Opal Plain", number, latitude, longitude, deposits, state, None, _at()
            )
        conn.commit()
    finally:
        conn.close()
    window.engine.surface_status = lambda: reading
    window.open_system(IRIS_SYSTEM, "Iris Vale", facet="ground")
    return window.consulted.ground_panel


def _rows(panel: Any, column: int) -> list[str]:
    return [panel.table.item(r, column).text() for r in range(panel.table.rowCount())]


def test_go_there_and_add_from_the_ground_table(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from PySide6.QtWidgets import QApplication

    from emerit.app import ground_qt

    panel = _opal_plain(window, _status(-36.2300, 70.5900, 105.0))
    headers = [panel.table.horizontalHeaderItem(c).text() for c in range(panel.table.columnCount())]
    assert headers[:3] == ["N°", "➤", "+"] and "Direction" in headers and "Cap" not in headers
    assert _rows(panel, ground_qt.NUMBER_COLUMN) == [str(number) for number in range(1, 22)]
    noted_rows = [
        row for row, (entry, child) in enumerate(panel.lines) if child is None and entry.get("spot") is not None
    ]
    assert [panel.table.item(row, ground_qt.NUMBER_COLUMN).text() for row in noted_rows] == ["3", "8", "12"]
    first, second, third = noted_rows
    proposed = next(row for row, (entry, _child) in enumerate(panel.lines) if entry.get("proposed"))
    panel._cell_clicked(proposed, ground_qt.ADD_COLUMN)
    assert not window.engine.route().steps
    # la colonne Direction : la flèche relative à ton cap et le cap à suivre, comme la barre
    assert panel.table.item(first, ground_qt.DIRECTION_COLUMN).text() == "↖ 50°"
    # + sur deux lignes : elles s'ajoutent, sans guidage ; la ligne dit son étape
    panel._cell_clicked(first, ground_qt.ADD_COLUMN)
    panel._cell_clicked(second, ground_qt.ADD_COLUMN)
    assert [panel.table.item(row, ground_qt.ADD_COLUMN).text() for row in noted_rows] == ["✓ 1", "✓ 2", "+"]
    assert window.engine.route().current is None
    assert window.guide.bar.isHidden()
    panel._cell_clicked(first, ground_qt.ADD_COLUMN)  # déjà là : la barre d'état le dit, rien ne double
    assert (
        len(window.engine.route().steps) == 2
        and "déjà dans l'itinéraire (étape 1)" in window.statusBar().currentMessage()
    )
    # ➤ : le guidage part vers l'emplacement 3, la barre paraît
    panel._cell_clicked(first, ground_qt.GO_COLUMN)
    route = window.engine.route()
    assert route.current == route.steps[0].key and not window.guide.bar.isHidden()
    bar = window.guide.bar
    assert bar.step.text() == "Étape 1/2 · Emplacement 3 · Opal Plain" and bar.distance.text() == "1,8 km"
    assert (bar.heading.text(), bar.turn.text(), bar.arrow.glyph) == ("cap 50°", "à gauche de 55°", "↖")
    # le clic droit : les deux actions et « Copier les coordonnées » ; puis (D229) « + Gisement… » de l'emplacement,
    # (lot C, S-02) entre le modifier et le supprimer, chacun sa touche à côté
    menu = panel.row_menu(third)
    assert [a.text() for a in menu.actions()] == [
        "➤ Y aller",
        "+ Ajouter à l'itinéraire",
        "Copier les coordonnées",
        "",
        "Modifier l'emplacement…\tEntrée",
        "+ Gisement…",
        "Supprimer l'emplacement…\tSuppr",
    ]
    assert menu.actions()[3].isSeparator()
    menu.actions()[2].trigger()
    assert QApplication.clipboard().text() == "-35,9050 / 71,3001"
    menu = panel.row_menu(second)
    assert menu.actions()[1].text() == "✓ déjà dans l'itinéraire (étape 2)" and not menu.actions()[1].isEnabled()
    # le champ de coordonnées de la saisie : ➤ sur le corps de l'onglet
    panel.coordinates.setText("-36,3000 70,3000")
    assert panel.coordinates_field.readout.text() == "lu : -36,3000 / 70,3000"
    panel.coordinates_field.go()
    route = window.engine.route()
    assert route.current_step is not None and route.current_step.kind == "point" and len(route.steps) == 3
    assert route.steps[0].key == route.current  # un détour : avant l'emplacement 3
    window.guide.close_mini()


def test_the_bar_says_each_state_and_fits_944_px(window: Any) -> None:  # noqa: F811
    from emerit.app import guide_qt

    route, a, b, c = _three()
    route = guide.start(route)
    here = _status(-36.2300, 70.5900, 105.0)
    first = _status(-36.2400, 70.5900, 105.0, seconds=-2)
    trail = guide.trail_with(guide.trail_with((), first), here)
    moving = guide_qt.bar_text(guide.view(route, here, trail, NOW))
    assert (moving.glyph, moving.distance, moving.heading, moving.turn) == ("↖", "1,8 km", "cap 50°", "à gauche de 55°")
    assert moving.eta.startswith("≈ ") and moving.step == "Étape 1/3 · Emplacement 3 · Opal Plain"
    stopped = guide_qt.bar_text(guide.view(route, here, (), NOW))
    assert stopped.eta == "" and stopped.distance == "1,8 km"
    ahead = guide_qt.bar_text(guide.view(route, _status(-36.2300, 70.5900, 50.0), (), NOW))
    assert ahead.glyph == "↑" and ahead.tone == "ok" and ahead.turn == "droit devant" and ahead.turn_ok
    blind = guide_qt.bar_text(guide.view(route, _status(-36.2300, 70.5900, None), (), NOW))
    assert blind.glyph == "•" and blind.turn == "" and blind.heading == "cap 50°"
    away = guide_qt.bar_text(guide.view(route, _status(0, 0, body="Cedar Reach 3"), (), NOW))
    assert (
        away.glyph == "◌"
        and away.message == "Emplacement 3 · Opal Plain (Iris Vale) : le guidage reprend quand tu y es"
    )
    unknown = guide_qt.bar_text(guide.view(route, None, (), NOW))
    assert unknown.message == "Ta position n'est pas lue : le jeu est-il lancé ?"
    old = guide_qt.bar_text(guide.view(route, here, (), NOW + timedelta(minutes=2)))
    assert old.age == "Position lue il y a 2 min" and old.tone == "muted"
    arrived, following = guide.arrive(route, 35.0)
    record = guide.Arrival(arrived.steps[0], NOW, following.key if following else None)
    text = guide_qt.bar_text(guide.view(arrived, here, (), NOW, record))
    assert text.glyph == "✓" and text.message.startswith("Arrivé : emplacement 3 (35 m) — étape 2/3 : emplacement 8, ")
    done, _ = guide.go_to(guide.Route(), _spot(3, -36.2150, 70.6123))
    done, _ = guide.arrive(done, 35.0)
    finished = guide_qt.bar_text(guide.view(done, here, (), NOW))
    assert finished.message == "Arrivé : emplacement 3 (35 m) — itinéraire fini (1 étape)"
    # la barre elle-même : trop étroite, la durée part d'abord, puis le cap passe dans l'infobulle de la flèche
    bar = window.guide.bar
    shown = guide.view(route, here, trail, NOW)
    bar.show_view(shown)
    bar.resize(1900, 30)
    bar._fit()
    assert not bar.eta.isHidden() and not bar.heading.isHidden()
    base, heading, eta = bar.widths()
    bar.resize(base + heading + eta // 2, 30)
    bar._fit()
    assert bar.eta.isHidden() and not bar.heading.isHidden()
    bar.resize(base + heading // 2, 30)
    bar._fit()
    assert bar.eta.isHidden() and bar.heading.isHidden() and "cap 50°" in bar.arrow.toolTip()
    assert not bar.distance.isHidden() and not bar.turn.isHidden()
    bar.show_view(guide.view(guide.Route(), here))
    assert bar.isHidden()  # sans but : absente


def test_the_route_editor_reorders_optimises_and_clears(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractItemView, QMessageBox

    from emerit.app import guide_qt

    window.engine.surface_status = lambda: _status(-36.0, 70.0)
    for number, latitude in ((1, -36.03), (2, -36.09), (3, -36.01)):
        window.engine.add_to_route(_spot(number, latitude, 70.0))
    editor = guide_qt.RouteEditor(window.guide)
    assert editor.undo_button.text() == "Annuler"
    from emerit import i18n

    assert i18n.lang("en").pgettext("défaire", "Annuler") == "Undo"
    assert i18n.lang("en").tr("Annuler") == "Cancel"
    names = lambda: [editor.table.item(r, guide_qt.NAME).text() for r in range(editor.table.rowCount())]  # noqa: E731
    assert names() == ["Emplacement 1", "Emplacement 2", "Emplacement 3"]
    assert editor.start_button.text() == "Démarrer" and not editor.start_button.isHidden()
    # Alt+↑ sur l'emplacement 3, ↓ sur le 1, puis la poignée tirée (la place finale calculée comme au dépôt)
    editor.table.setCurrentCell(2, guide_qt.NAME)
    QTest.keyClick(editor.table, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    assert names()[1] == "Emplacement 3" and editor.table.currentRow() == 1
    editor._clicked(0, guide_qt.DOWN)
    assert names() == ["Emplacement 3", "Emplacement 1", "Emplacement 2"]
    position = QAbstractItemView.DropIndicatorPosition
    assert guide_qt.drop_index(2, position.BelowItem, 3, 0) == 2
    assert guide_qt.drop_index(0, position.AboveItem, 3, 2) == 0
    assert guide_qt.drop_index(-1, position.OnViewport, 3, 0) == 2
    editor._moved(2, 0)
    assert names()[0] == "Emplacement 2"
    # « Démarrer » : vers la première étape, le 2 (le plus loin) ; les distances de toi, puis d'une étape à l'autre
    editor.start_button.click()
    assert editor.table.item(0, guide_qt.MARK).text() == "➤" and editor.start_button.isHidden()
    window.guide.tick()
    assert editor.table.item(0, guide_qt.DISTANCE).text().endswith("de toi")
    assert editor.table.item(1, guide_qt.DISTANCE).text().endswith("après")
    assert editor.total.text().startswith("Total : ")
    # « Optimiser l'ordre » : le plus proche d'abord, le gain dit, « Annuler » rend l'ordre d'avant
    before = names()
    editor.optimise_button.click()
    assert names() == ["Emplacement 3", "Emplacement 1", "Emplacement 2"]
    assert editor.gain.text().startswith("Ordre optimisé · ") and " au lieu de " in editor.gain.text()
    assert window.engine.route().current == window.engine.route().steps[0].key
    editor.undo_button.click()
    assert names() == before and editor.gain_box.isHidden()
    # double-clic : aller ici ; la ligne en cours porte ➤
    editor._double_clicked(2, guide_qt.NAME)
    assert window.engine.route().current == window.engine.route().steps[2].key
    assert editor.table.item(2, guide_qt.MARK).text() == "➤" and editor.table.item(0, guide_qt.MARK).text() == ""
    # « Vider » demande confirmation : non, rien ne part ; oui, l'itinéraire est vide
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.No)
    editor.clear_button.click()
    assert len(window.engine.route().steps) == 3
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    editor.clear_button.click()
    assert window.engine.route().steps == () and not editor.empty.isHidden()
    assert editor.empty.text() == "Ajoute des étapes avec + sur les lignes du tableau, ou tape des coordonnées."
    window.guide.close_mini()


def test_the_route_editor_and_the_bar_work_from_the_keyboard(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Lot C, S-02 : Entrée guide vers l'étape choisie, comme un double-clic ; Suppr la retire, comme ✕, et l'infobulle
    de ✕ le dit ; le nom de l'étape de la barre a l'air de ce qu'il est (en couleur d'accent, il ouvre la fiche), il
    prend le focus et Entrée ou Espace l'ouvrent ; un but sans système n'ouvre rien et n'en a pas l'air."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from emerit.app import guide_qt, theme

    window.engine.surface_status = lambda: _status(-36.0, 70.0)
    for number, latitude in ((1, -36.03), (2, -36.09), (3, -36.01)):
        window.engine.add_to_route(_spot(number, latitude, 70.0))
    editor = guide_qt.RouteEditor(window.guide)
    numbers = lambda: [s.number for s in window.engine.route().steps]  # noqa: E731
    assert editor.table.item(0, guide_qt.REMOVE).toolTip() == "Retirer de l'itinéraire (Suppr)"
    assert editor.table.item(0, guide_qt.NAME).toolTip().endswith("Double-clic ou Entrée : aller ici")
    editor.table.setCurrentCell(1, guide_qt.NAME)
    QTest.keyClick(editor.table, Qt.Key.Key_Return)
    assert window.engine.route().current == window.engine.route().steps[1].key
    editor.table.setCurrentCell(2, guide_qt.NAME)
    QTest.keyClick(editor.table, Qt.Key.Key_Delete)
    assert numbers() == [1, 2]
    # le nom de l'étape de la barre : la fiche de son système, au clavier aussi
    window.guide.tick()
    bar = window.guide.bar
    assert bar.step.text().endswith("Emplacement 2 · Opal Plain")
    assert bar.step.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert f"color: {theme.color('accent')}" in bar.step.styleSheet() and ":focus" in bar.step.styleSheet()
    opened: list[tuple[int, str, str | None]] = []
    monkeypatch.setattr(window, "open_system", lambda address, name, facet=None: opened.append((address, name, facet)))
    QTest.keyClick(bar.step, Qt.Key.Key_Return)
    QTest.keyClick(bar.step, Qt.Key.Key_Space)
    assert opened == [(IRIS_SYSTEM, "Iris Vale", "ground")] * 2
    # un but sans système (des coordonnées tapées) : rien à ouvrir, une étiquette
    window.engine.clear_route()
    window.guide.go_to(guide.point("Opal Plain", -36.05, 70.0, radius=OPAL_RADIUS))
    window.guide.tick()
    assert bar.step.focusPolicy() == Qt.FocusPolicy.NoFocus and bar.step.styleSheet() == ""
    window.guide.close_mini()


def test_the_facet_route_column_adds_all_workable_spots(window: Any) -> None:  # noqa: F811
    from emerit.app import guide_qt

    panel = _opal_plain(window, _status(-36.2300, 70.5900))
    editor = panel.route_editor
    assert editor is not None and not editor.all_button.isHidden()
    editor.all_button.click()
    route = window.engine.route()
    assert [s.number for s in route.steps] == [3, 8]  # le 12 est épuisé
    assert panel.route_toggle.text() == "▾ Itinéraire (2)"
    panel.route_toggle.setChecked(False)
    assert editor.isHidden() and panel.route_toggle.text() == "▸ Itinéraire (2)"
    assert window.engine.ui_state("ground_route") == "0"
    # la barre surgissante montre le même itinéraire
    window.engine.start_route()
    popup = window.guide.show_route_popup(window.guide.bar.route_button)
    assert popup.editor.table.rowCount() == 2 and not popup.editor.coordinates_button.isHidden()
    assert editor.coordinates_button.isHidden()  # la facette a son champ, dans la saisie
    popup.editor.coordinates_button.click()  # « Aller à des coordonnées… » : le dialogue de Ctrl+G
    assert not popup.isVisible() and window.guide.dialog is not None and window.guide.dialog.isVisible()
    window.guide.dialog.close()
    # un clic sur le nom de l'étape : la fiche de son système, facette « Au sol », sur son corps
    window.guide.open_step(window.engine.route().current_step)
    assert window.tabs.currentWidget() is window.consulted and window.consulted.facet() == "ground"
    assert panel.body == "Opal Plain"
    assert guide_qt.step_label(route.steps[0]) == "Emplacement 3 · Opal Plain"
    window.guide.close_mini()


def test_ctrl_g_goes_to_typed_coordinates(window: Any) -> None:  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    window.engine.surface_status = lambda: _status(-36.2300, 70.5900)
    window.engine.live.snapshot = lambda _now=None: {
        "system_address": IRIS_SYSTEM,
        "star_system": "Iris Vale",
        "arrived_at": _at(-60),
    }
    shortcut = window.guide.shortcut
    assert shortcut.key().toString() == "Ctrl+G"
    shortcut.activated.emit()
    dialog = window.guide.dialog
    assert dialog is not None and dialog.isVisible() and dialog.body.currentText() == "Opal Plain"
    dialog.field.setText("-36.2150/70.6123")
    dialog.field.add()  # + : à l'itinéraire, le dialogue reste
    assert len(window.engine.route().steps) == 1 and dialog.isVisible()
    assert dialog.message.text() == "déjà dans l'itinéraire (étape 1)" or dialog.message.text() == ""
    dialog.field.setText("-36,4012 - 70,0087")
    dialog.field.go()  # ➤ : guidé, le dialogue se ferme
    route = window.engine.route()
    assert not dialog.isVisible() and route.current_step is not None
    assert (route.current_step.latitude, route.current_step.longitude) == (-36.4012, 70.0087)
    assert route.current_step.body == "Opal Plain"
    # sans corps lu ni écrit : le dialogue le demande
    window.engine.surface_status = lambda: None
    window.guide.open_coordinates()
    dialog.body.setEditText("")
    dialog.field.setText("-36.4012 70.0087")
    before = window.engine.route()
    QTest.keyClick(dialog.field.edit, Qt.Key.Key_Return)
    dialog.field.go()
    assert "Choisis ou écris le corps" in dialog.body_note.text() and dialog.isVisible()
    assert window.engine.route() == before
    dialog.close()
    window.guide.close_mini()


def test_the_mini_compass_never_takes_focus(window: Any) -> None:  # noqa: F811
    from PySide6.QtCore import Qt

    window.engine.surface_status = lambda: _status(-36.2300, 70.5900)
    window.guide.go_to(_spot(3, -36.2150, 70.6123))
    mini = window.guide.mini
    assert mini is not None and mini.isVisible() and mini.parent() is None
    flags = mini.windowFlags()
    for flag in (
        Qt.WindowType.Tool,
        Qt.WindowType.FramelessWindowHint,
        Qt.WindowType.WindowStaysOnTopHint,
        Qt.WindowType.WindowDoesNotAcceptFocus,
    ):
        assert flags & flag == flag, flag
    assert mini.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert mini.focusPolicy() == Qt.FocusPolicy.NoFocus and not mini.isActiveWindow()
    assert (mini.big.text(), mini.middle.text()) == ("1,8 km", "à gauche de 55°") and mini.arrow.glyph == "↖"
    assert mini.width() == 240 and mini.height() == 88
    # tirée ailleurs, sa place se mémorise
    mini.move(321, 123)
    mini.remember()
    assert window.engine.ui_state("guide_mini_geometry") == "321,123"
    # le réglage l'éteint ; le guidage arrêté la ferme
    window.guide_mini_check.setChecked(False)
    assert not mini.isVisible() and window.engine.ui_state("guide_mini") == "off"
    window.guide_mini_check.setChecked(True)
    assert mini.isVisible()
    window.guide.stop()
    assert not mini.isVisible() and window.guide.bar.isHidden()
    window.guide.close_mini()


def test_the_session_line_offers_the_nearest_workable_spot(window: Any) -> None:  # noqa: F811
    from emerit.app import guide_qt, here_qt

    class Engine:
        def nearest_workable_spot(self, address: int) -> dict[str, Any]:
            spot = ground.Spot(7, "Opal Plain", 3, -36.2150, 70.6123, [ground.Deposit("thortveitite")])
            return {"system_address": address, "spot": spot, "distance": 1800.0, "radius": OPAL_RADIUS}

    task = {"glyph": "·", "tone": "text", "label": "Session de minage", "detail": "33 t", "who": "fait", "tip": ""}
    todo = {"groups": [{"key": "done", "title": "Fait", "count": 1, "tasks": [dict(task, kind="session")]}]}
    linked = guide_qt.mining_link(todo, Engine(), IRIS_SYSTEM, "Iris Vale")
    link = linked["groups"][0]["tasks"][0]["link"]
    assert link["text"] == "➤ emplacement 3, le plus proche à exploiter" and link["step"].spot_id == 7
    # ailleurs que dans le système, ou sans session : rien
    sale = {"groups": [{"tasks": [dict(task, kind="sale")]}]}
    assert "link" not in guide_qt.mining_link(sale, Engine(), 1, "x")["groups"][0]["tasks"][0]
    away = {"groups": [{"tasks": [dict(task, kind="session")]}]}
    assert (
        "link" not in guide_qt.mining_link(away, Engine(), None, None)["groups"][0]["tasks"][0]
    )  # pas dans ce système
    tasks = here_qt.TaskList()
    followed: list[Any] = []
    tasks.on_link = followed.append
    tasks.show_todo({**linked, "empty": "", "gaps": []})
    row = tasks.rows[0]
    assert row["link"] is link and "le plus proche à exploiter" in row["widget"].text()
    row["widget"].linkActivated.emit("guide")
    assert followed == [link]
    # dans la fenêtre : le lien guide vers l'emplacement
    window.here.here_tasks.on_link(link)
    assert window.engine.route().current_step is not None and window.engine.route().current_step.spot_id == 7
    window.guide.close_mini()


def test_the_editor_removes_reverses_and_restarts_and_esc_stops(window: Any) -> None:  # noqa: F811
    from emerit.app import guide_qt

    reading = [_status(-36.2300, 70.5900)]
    window.engine.surface_status = lambda: reading[0]
    # l'heure de tes lectures : plus vieille qu'une minute, une lecture ne fait plus arriver (`guide.STALE_SECONDS`) ;
    # à l'heure réelle, le test ne passait que jusqu'à 20:01 UTC le 06/10/2026
    window.engine.clock = lambda: NOW + timedelta(seconds=1)
    for number, latitude in ((1, -36.2150), (2, -36.2600), (3, -36.3000), (4, -36.3400)):
        window.engine.add_to_route(_spot(number, latitude, 70.5900))
    editor = guide_qt.RouteEditor(window.guide)
    numbers = lambda: [s.number for s in window.engine.route().steps]  # noqa: E731
    editor._clicked(3, guide_qt.REMOVE)  # ✕ sur l'emplacement 4
    assert numbers() == [1, 2, 3]
    editor.reverse_button.click()
    assert numbers() == [3, 2, 1]
    editor.start_button.click()
    assert window.engine.route().current_step.number == 3  # type: ignore[union-attr]
    # tu arrives sur le 3 : atteint, en tête, grisé et coché ; le guidage passe au 2
    reading[0] = _status(-36.3000, 70.5900, seconds=1)
    window.guide.tick()
    assert (
        editor.table.item(0, guide_qt.MARK).text() == "✓"
        and editor.table.item(0, guide_qt.DISTANCE).text() == "atteinte"
    )
    assert window.engine.route().current_step.number == 2  # type: ignore[union-attr]
    assert not editor.restart_button.isHidden() and editor.table.item(0, guide_qt.HANDLE).text() == ""
    # Échap, la barre ayant le focus : le guidage s'arrête, l'itinéraire reste, « Reprendre » le relance
    window.guide.bar.escape.activated.emit()
    assert window.engine.route().current is None and window.guide.bar.isHidden()
    assert editor.start_button.text() == "Reprendre" and not editor.start_button.isHidden()
    editor.restart_button.click()
    assert not any(s.reached for s in window.engine.route().steps) and editor.restart_button.isHidden()
    assert editor.start_button.text() == "Démarrer"
    window.guide.close_mini()
