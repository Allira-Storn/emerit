# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""L'érosion du tick n'est pas une déstabilisation (décision 5 de la refonte, 27 septembre 2026).

Au tick, le jeu inscrit d'un bloc au compteur de déstabilisation l'érosion hebdomadaire : (progression d'après tick, plafonnée à
1, moins 0,25) × taux × bande. Emerit la prenait pour une attaque et la prolongeait sur la semaine : « 15 en danger »
sur la tuile, « À défendre : 0 » juste dessous. Les relevés synthétiques reprennent ceux de la capture : HIP 16607,
Défendu à 54 041 « de déstabilisation » sept heures après le tick, qui est exactement l'érosion ; Gauts et Crucis Sector FW-W
b1-7, deux Exploités réellement déstabilisés dont le relevé a deux jours.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from emerit import alerts, i18n, share, sheet, strategy
from emerit.collector import prepare_database
from emerit.config import Settings
from emerit.powerplay import cycle_id, iso_utc
from emerit.rules import ControlRules
from emerit.storage import db, repo
from tests.strategy_text import french
from tests.test_strategy import ALD, BASE, RULES, START, _cards, _sample, _system

HIP, GAUTS, CRUCIS, DOUBLE = (BASE + 100 + i for i in range(4))
CAPTURE = START + timedelta(hours=72, minutes=5)  # dimanche 27/09 à 07:05 UTC : l'heure des captures
FRIDAY = START + timedelta(hours=30)  # vendredi 25/09 à 13:00 UTC : HIP 16607 y passait « À défendre »
SRC = Path(__file__).resolve().parents[1] / "src" / "emerit"


def _at(hours: float) -> str:
    """Un moment du cycle, en heures après le tick du jeudi 24/09 à 07:00 UTC."""
    return iso_utc(START + timedelta(hours=hours))


def _past(
    conn: sqlite3.Connection, address: int, moment: datetime, progress: float, r: int | None, u: int | None
) -> None:
    """Le dernier relevé d'un cycle passé, avec son état et sa progression : l'érosion s'y lit comme au cycle courant."""
    conn.execute(
        "INSERT INTO pp_observations (system_address, observed_at, source, event, controlling_power, powerplay_state,"
        " control_progress, reinforcement, undermining, cycle_id, change_kind)"
        " VALUES (?, ?, 'eddn', 'FSDJump', ?, 'Stronghold', ?, ?, ?, ?, 'sample')",
        (address, iso_utc(moment), ALD, progress, r, u, cycle_id(moment)),
    )


def _eroded(settings: Settings) -> sqlite3.Connection:
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN")
    # HIP 16607 : 45,5 % de sa bande, un seul relevé à 13:45, 54 041 au compteur de sape, rien d'autre de la semaine ;
    # aux deux cycles d'avant, le compteur n'était aussi que l'érosion, au-dessus d'un petit renfort
    _system(
        conn,
        HIP,
        "HIP 16607",
        0.0,
        power=ALD,
        state="Stronghold",
        progress=0.455359,
        undermining=54_041,
        observed=_at(6.75),
    )
    for weeks in (1, 2):
        _past(conn, HIP, START - timedelta(weeks=weeks) + timedelta(days=5), 0.4747, 10_000, 56_500)
    _system(
        conn,
        GAUTS,
        "Gauts",
        5.0,
        power=ALD,
        state="Exploited",
        progress=54_379 / 350_000,
        undermining=6_620,
        observed=_at(16.0),
    )
    _system(
        conn,
        CRUCIS,
        "Crucis Sector FW-W b1-7",
        8.0,
        power=ALD,
        state="Exploited",
        progress=8_751 / 350_000,
        reinforcement=1_027,
        undermining=2_875,
        observed=_at(25 + 10 / 60),
    )
    conn.execute("COMMIT")
    return conn


def _prefs(conn: sqlite3.Connection, **changes: Any) -> strategy.Prefs:
    prefs = strategy.load_prefs(conn, RULES, ALD, None)
    return replace(prefs, reference=(0.0, 0.0, 0.0), reference_name="HIP 16607", **changes)


def _names(view: dict[str, Any], section: str) -> list[str]:
    return [card["name"] for entry in view["sections"] if entry["key"] == section for card in entry["cards"]]


def _all_names(view: dict[str, Any]) -> set[str]:
    return {card["name"] for entry in view["sections"] for card in entry["cards"]}


@pytest.mark.parametrize("state", ["Exploited", "Fortified", "Stronghold"])
@pytest.mark.parametrize("progress", [0.2, -0.01])
def test_defense_window_uses_only_complete_pairs(settings: Settings, state: str, progress: float) -> None:
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    now = START + timedelta(hours=26)
    try:
        for reinforcement in (0, 20_000):
            for middle in (
                None,
                (reinforcement, 100_000),
                (None, 100_000),
                (reinforcement, None),
                (None, None),
                (0, 0),
            ):
                conn.execute("BEGIN IMMEDIATE")
                _system(
                    conn,
                    HIP,
                    "Test",
                    0.0,
                    power=ALD,
                    state=state,
                    progress=progress,
                    reinforcement=reinforcement,
                    undermining=100_000,
                    observed=_at(26),
                )
                _sample(conn, HIP, _at(1), reinforcement, 100_000)
                if middle is not None:
                    _sample(conn, HIP, _at(2), *middle)
                prefs = _prefs(conn, window_hours=24)
                data = strategy.detail(conn, RULES, prefs, HIP, now)
                value = data["reading"]
                measured_zero = middle == (0, 0)
                assert value["window_undermining"] == (value["undermining"] if measured_zero else 0)
                assert value["window_reinforcement"] == (reinforcement if measured_zero else 0)
                if state == "Stronghold" and progress > 0 and not reinforcement:
                    assert round(value["undermining"]) == 89_583
                view = strategy.build(conn, RULES, prefs, now)
                prepared = alerts.defense_alerts(view, alerts.PowerplayAuto(alerts=True))
                assert bool(prepared) == (progress < 0 or measured_zero)
                conn.rollback()
    finally:
        conn.close()


@pytest.mark.parametrize("progress", [0.2, -0.01])
@pytest.mark.parametrize("reinforcement,undermining", [(0, None), (None, 100_000), (None, None)])
def test_partial_latest_reading_preserves_position_but_cannot_confirm_an_attack(
    settings: Settings, progress: float, reinforcement: int | None, undermining: int | None
) -> None:
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    now = START + timedelta(hours=26)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _sample(conn, HIP, _at(2), 0, 0)
        _system(
            conn,
            HIP,
            "Test",
            0.0,
            power=ALD,
            state="Stronghold",
            progress=progress,
            reinforcement=reinforcement,
            undermining=undermining,
            observed=_at(26),
        )
        conn.commit()
        prefs = _prefs(conn, window_hours=24)
        view = strategy.build(conn, RULES, prefs, now)
        data = strategy.detail(conn, RULES, prefs, HIP, now)
        assert data["observed_at"] == _at(26) and data["progress"] == progress
        assert data["reinforcement"] == reinforcement
        assert data["reading"]["current"] and data["reading"]["pace"] is None
        assert data["track"]["projection"] is None
        assert all(w["undermining"] is w["reinforcement"] is w["projected"] is None for w in data["windows"])
        summary = view["power_summary"]
        assert summary["measured"] == summary["undermined"] == 0
        assert "incomplets" in strategy.undermined_text(summary, 24)
        assert "incomplete" in strategy.undermined_text(summary, 24, i18n.lang("en"))
        assert bool(alerts.defense_alerts(view, alerts.PowerplayAuto(alerts=True))) == (progress < 0)
        if progress < 0:
            card = _cards(view, "defend_now")["Test"]
            assert card["severity"] == "critique" and "recent" not in card["raw"]
        cells = french(strategy.table(conn, RULES, prefs, "power", now))["rows"][0]["cells"]
        assert [cell[0] for cell in cells[4:8]] == ["-", "-", "relevé incomplet", "-"]
    finally:
        conn.close()


@pytest.mark.parametrize("basis", ["none", "separate", "previous", "current"])
def test_real_undermining_requires_a_cycle_anchor(settings: Settings, basis: str) -> None:
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    now = START + timedelta(hours=26)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _past(conn, HIP, START - timedelta(hours=1), 0.522083, 0, 77_917)
        if basis in ("separate", "previous"):
            _past(conn, HIP, START + timedelta(hours=1), 0.522083, 0, 77_917 if basis == "previous" else None)
        _system(
            conn,
            HIP,
            "Test",
            0.0,
            power=ALD,
            state="Stronghold",
            progress=0.522083,
            reinforcement=0 if basis == "current" else None,
            undermining=77_917,
            observed=_at(26),
        )
        conn.commit()
        prefs = _prefs(conn)
        view = strategy.build(conn, RULES, prefs, now)
        data = strategy.detail(conn, RULES, prefs, HIP, now)
        value, summary = data["reading"], view["power_summary"]
        point = data["track"]["cycles"][-1]["points"][-1]
        assert point["at"] == _at(26) and point["counter"] == 77_917
        assert data["pp_series"][-1]["undermining"] == 77_917
        if basis in ("previous", "current"):
            assert value["erosion"] == pytest.approx(72_917, abs=1)
            assert point["undermining"] == value["undermining"] == pytest.approx(5_000, abs=1)
            assert summary["undermining"] == 5_000
        else:
            assert value["erosion"] is value["undermining"] is None
            assert summary["erosion"] is summary["undermining"] is None
            assert point["undermining"] is None
            assert "77 917" in sheet.fact_value(data["document"], "raw_undermining")
        if basis != "current":
            assert value["pace"] is value["window_undermining"] is None
            assert not alerts.defense_alerts(view, alerts.PowerplayAuto(alerts=True))
    finally:
        conn.close()


def test_bounded_pair_after_a_partial_reading_keeps_the_floor_but_has_no_projection(settings: Settings) -> None:
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    now = START + timedelta(hours=26)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _past(conn, HIP, START + timedelta(hours=1), -0.1625, None, 77_917)
        _system(
            conn,
            HIP,
            "Test",
            0.0,
            power=ALD,
            state="Stronghold",
            progress=-0.1625,
            reinforcement=1,
            undermining=100_020,
            observed=_at(26),
        )
        conn.commit()
        prefs = _prefs(conn)
        view = strategy.build(conn, RULES, prefs, now)
        data = strategy.detail(conn, RULES, prefs, HIP, now)
        reading = data["reading"]
        assert reading["bound"] and not reading["incomplete"]
        assert reading["erosion"] is reading["pace"] is reading["projected"] is None
        assert reading["counter"] == 100_020 and reading["undermining"] is None
        assert all(w["projected"] is None for w in data["windows"])
        card = french(_cards(view, "defend_now"))["Test"]
        assert card["severity"] == "critique" and "at_tick" not in card["raw"]
        assert alerts.defense_alerts(view, alerts.PowerplayAuto(alerts=True))
        reason = "aucune référence pour l'érosion"
        assert dict(card["metrics"])["Déstabilisation récente"] == reason
        assert reason in strategy.undermined_text(view["power_summary"], 24)
        for kind, position, projection in (("power", 2, 7), ("tick", 4, 5)):
            cells = french(strategy.table(conn, RULES, prefs, kind, now))["rows"][0]["cells"]
            assert cells[position][0].startswith("au plus −")
            assert cells[6][0] == reason and cells[projection][0] == "-"
        recent = next(section for section in data["document"].sections if section.key == "recent")
        assert all(row[3:] == [reason, "?"] for row in recent.blocks[0][1].rows)
    finally:
        conn.close()


@pytest.mark.parametrize("missing_first", [False, True])
def test_power_table_sorts_missing_and_measured_projections(settings: Settings, missing_first: bool) -> None:
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    now = START + timedelta(hours=26)
    try:
        below, zero, positive, unknown = (HIP, GAUTS, CRUCIS, DOUBLE) if missing_first else (DOUBLE, HIP, GAUTS, CRUCIS)
        conn.execute("BEGIN IMMEDIATE")
        _past(conn, below, START + timedelta(hours=1), -0.1625, None, 77_917)
        systems = [
            (below, "Below", -0.1625, 1, 100_020),
            (unknown, "Partial", 0.1, 0, None),
            (positive, "Positive", 0.2, 0, 0),
            (zero, "Zero", 0.0, 0, 0),
        ]
        for address, name, progress, r, u in systems if missing_first else reversed(systems):
            _system(
                conn,
                address,
                name,
                0.0,
                power=ALD,
                state="Stronghold",
                progress=progress,
                reinforcement=r,
                undermining=u,
                observed=_at(26),
            )
        conn.commit()
        prefs = _prefs(conn)
        rows = french(strategy.table(conn, RULES, prefs, "power", now))["rows"]
        assert [row["address"] for row in rows] == [below, zero, positive, unknown]
        projections = [row["cells"][7] for row in rows]
        assert all(math.isfinite(key) for _, key in projections)
        assert projections[0][0] == projections[3][0] == "-"
        assert projections[1][0] != "-" and projections[1][1] == 0 < projections[2][1]
        descending = sorted(rows, key=lambda row: row["cells"][7][1], reverse=True)
        assert descending == rows[::-1]
        view = strategy.build(conn, RULES, prefs, now)
        assert "at_tick" not in _cards(view, "defend_now")["Below"]["raw"]
        assert [a.address for a in alerts.defense_alerts(view, alerts.PowerplayAuto(alerts=True))] == [below]
    finally:
        conn.close()


@pytest.mark.parametrize("undermining", [None, 0])
def test_fragile_margin_only_mentions_the_tick_with_a_projection(settings: Settings, undermining: int | None) -> None:
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    try:
        _system(
            conn,
            HIP,
            "Test",
            0.0,
            power=ALD,
            state="Stronghold",
            progress=0.01,
            reinforcement=0,
            undermining=undermining,
            observed=_at(26),
        )
        view = strategy.build(conn, RULES, _prefs(conn), START + timedelta(hours=26))
        card = french(_cards(view, "defend_later"))["Test"]
        assert card["severity"] == "moyenne" and card["raw"]["margin"] > 0
        assert card["headline"] == ("marge actuelle mince" if undermining is None else "marge mince au tick")
    finally:
        conn.close()


@pytest.mark.parametrize("progress", [0.0, -0.01])
def test_hostile_floor_does_not_imply_an_ongoing_attack(settings: Settings, progress: float) -> None:
    from tests.test_tracking import LYR

    prepare_database(settings)
    conn = db.connect(settings.db_path)
    try:
        _system(
            conn,
            HIP,
            "Test",
            0.0,
            power=LYR,
            state="Exploited",
            progress=progress,
            reinforcement=None,
            undermining=0,
            observed=_at(26),
        )
        now = START + timedelta(hours=26)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_strategy_target(conn, "perso", str(HIP), "Test", _at(5), system_address=HIP)
        conn.commit()
        prefs = _prefs(conn)
        view = strategy.build(conn, RULES, prefs, now)
        card = french(_cards(view, "attack_now"))["Test"]
        section = french(strategy.section_table(view, "attack_now"))["rows"][0]["cells"]
        target = french(strategy.table(conn, RULES, prefs, "targets", now, view=view))["rows"][0]["cells"]
        assert "au rythme actuel" not in card["headline"]
        assert "suffit" not in dict(card["metrics"]).get("À déstabiliser", "")
        if progress < 0:
            assert card["headline"].startswith("déjà sous son plancher")
            assert "undermine" not in card["raw"]
            assert card["need_cp"] is card["need_merits"] is None
            assert section[7][0] == section[8][0] == target[6][0] == "-"
        else:
            assert card["raw"]["margin"] == 0 and card["raw"]["undermine"] == 1
            assert dict(card["metrics"])["À déstabiliser"].startswith("1 ")
            assert card["need_cp"] == section[7][1] == target[6][1] == 1
            assert card["need_merits"] == section[8][1] > 0
            assert target[6][0] == dict(card["metrics"])["À déstabiliser"].replace(" nets", "")
    finally:
        conn.close()


def test_reinforcement_alone_can_require_interpolation(settings: Settings) -> None:
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    try:
        _sample(conn, HIP, _at(1), 0, 100_000)
        _sample(conn, HIP, _at(20), None, 100_000)
        _system(
            conn,
            HIP,
            "Test",
            0.0,
            power=ALD,
            state="Stronghold",
            progress=0.2,
            reinforcement=25_000,
            undermining=100_000,
            observed=_at(26),
        )
        data = strategy.detail(conn, RULES, _prefs(conn, window_hours=6), HIP, START + timedelta(hours=26))
        value = data["reading"]
        assert value["window_undermining"] == 0
        assert value["window_reinforcement"] == pytest.approx(6_000)
        assert value["window_estimated"]
        assert next(w for w in data["windows"] if w["hours"] == 6)["estimated"]
    finally:
        conn.close()


def test_the_rules_file_carries_the_measured_erosion_rates() -> None:
    control = RULES.control
    assert control.tick_erosion == ControlRules().tick_erosion  # le fichier embarqué reprend les valeurs par défaut
    assert control.tick_erosion["Exploited"] == pytest.approx(1 / 12, abs=1e-6)
    assert control.tick_erosion["Fortified"] == pytest.approx(41 / 240, abs=1e-6)
    assert control.tick_erosion["Stronghold"] == pytest.approx(5 / 24, abs=1e-6)
    assert "2958 à 2960" in control.tick_erosion_source and "non linéaire" in control.tick_erosion_source
    # les relevés de la capture : HIP 16607 (Bastion), LTT 2684 (Exploité), Col 285 Sector PM-B b14-4 (plafonné)
    assert control.tick_erosion_cp("Stronghold", 0.455359, 0, 54_041) == pytest.approx(54_041.7, abs=1)
    assert control.tick_erosion_cp("Exploited", 160_558 / 350_000, 0, 6_641) == pytest.approx(6_642, abs=1)
    assert control.tick_erosion_cp("Stronghold", 0.846341, 2_591, 156_250) == pytest.approx(156_250, abs=1)
    # plafonnée à la bande entière ; jamais plus que le compteur de sape dont elle fait partie (Aphros, 29/09/2026 :
    # 3 942 d'érosion estimée pour 3 941 au compteur)
    capped = 0.75 * 5 / 24 * 1e6
    assert control.tick_erosion_cp("Stronghold", 1.4 - capped / 1e6, 0, capped) == pytest.approx(capped, abs=1)
    assert control.tick_erosion_cp("Stronghold", 1.4, 0, 3_941) == 3_941
    fortified = 0.25 * 41 / 240 * 650_000
    assert control.tick_erosion_cp("Fortified", 0.5 - fortified / 650_000, 0, fortified) == pytest.approx(
        fortified, abs=1
    )
    # nulle sous le plancher du decay, hors des trois états, sans progression, sur un relevé aberrant
    assert control.tick_erosion_cp("Exploited", 0.1, 0, 5_000) == 0.0
    assert control.tick_erosion_cp(None, 0.9, 0, 0) == 0.0 and control.tick_erosion_cp("Exploited", None, 0, 0) == 0.0
    assert control.tick_erosion_cp("Stronghold", 6_607.0, 0, 0) == 0.0


def test_the_erosion_of_hip_16607_is_not_undermining(settings: Settings) -> None:
    conn = _eroded(settings)
    ctx = strategy._context(conn, RULES, _prefs(conn), CAPTURE)
    value = strategy.reading(ctx, ctx.systems[HIP])
    assert value is not None and value.current
    assert value.erosion == pytest.approx(54_041.7, abs=1) and value.undermining == 0.0
    # la fenêtre finit au relevé de 13:45 et remonte jusqu'au tick : rien de sapé en 6 h 45, érosion retirée
    assert value.window_undermining == 0.0 and value.window_covered == pytest.approx(6.75)
    # le rythme ne prolonge plus l'érosion sur six jours : « descend en Fortifié » (−833 796) disparaît ; une fenêtre
    # qui remonte jusqu'au tick est la moyenne du cycle, et le dit
    assert value.pace == 0.0 and value.pace_source == "cycle" and value.projected == pytest.approx(455_359)
    # deux cycles « perdus » (56 500 de sape contre 10 000 de renfort) qui n'étaient que l'érosion : aucun ne l'est
    lost, seen, net = strategy._deficits(ctx, ctx.systems[HIP])
    assert (lost, seen) == (0, 2) and net == pytest.approx(-20_000, abs=1)
    assert strategy._weakened(ctx, ctx.systems[HIP], value.band) is None
    view = strategy.build(conn, RULES, _prefs(conn), CAPTURE)
    # aucune carte, pas même « perd du terrain » : aux cycles d'avant, le compteur n'était que l'érosion
    assert "HIP 16607" not in _all_names(view)
    summary = view["power_summary"]
    assert summary["erosion"] == pytest.approx(54_041, abs=1) and summary["undermining"] == 6_620 + 2_875
    # le vendredi, un relevé de moins de 24 h entrait dans la fenêtre : « attaqué : marge mince dans 2 j », gravité
    # élevée, alerte Discord. Gauts et Crucis, eux, sont réellement sapés et mesurés : ils sont à défendre.
    for hours in (24, 72):
        friday = strategy.build(conn, RULES, _prefs(conn, window_hours=hours), FRIDAY)
        assert "HIP 16607" not in _all_names(friday)
        assert set(_names(friday, "defend_now")) == {"Gauts", "Crucis Sector FW-W b1-7"}
        sent = alerts.defense_alerts(friday, alerts.PowerplayAuto(alerts=True))
        assert {alert.label for alert in sent} == {"Gauts", "Crucis Sector FW-W b1-7"}
    conn.close()


def test_real_undermining_is_measured_on_top_of_the_erosion(settings: Settings) -> None:
    conn = _eroded(settings)
    # un Bastion à 60 % d'après tick : 72 917 d'érosion au premier relevé, puis 5 000 de vraie sape
    conn.execute("BEGIN")
    erosion = 0.35 * 5 / 24 * 1_000_000
    _sample(conn, DOUBLE, _at(2), 0, round(erosion))
    _sample(conn, DOUBLE, _at(30), 0, round(erosion))
    _system(
        conn,
        DOUBLE,
        "Double",
        3.0,
        power=ALD,
        state="Stronghold",
        progress=0.6 - (erosion + 5_000) / 1e6,
        undermining=round(erosion) + 5_000,
        observed=_at(40),
    )
    conn.execute("COMMIT")
    for hours in (24, 72):
        ctx = strategy._context(conn, RULES, _prefs(conn, window_hours=hours), START + timedelta(hours=41))
        value = strategy.reading(ctx, ctx.systems[DOUBLE])
        assert value is not None and value.erosion == pytest.approx(erosion, abs=1)
        assert value.undermining == pytest.approx(5_000, abs=1)
        assert value.window_undermining == pytest.approx(5_000, abs=1)
    # sans relevé avant la fenêtre, l'interpolation depuis le tick ne porte que sur la sape réelle
    ctx = strategy._context(conn, RULES, _prefs(conn), FRIDAY)
    value = strategy.reading(ctx, ctx.systems[HIP])
    assert value is not None and value.window_undermining == 0.0  # 6 005 avant, pris pour une attaque
    conn.close()


def test_really_undermined_systems_without_a_fresh_reading_are_to_verify(settings: Settings) -> None:
    conn = _eroded(settings)
    view = strategy.build(conn, RULES, _prefs(conn), CAPTURE)
    titles = [(entry["key"], entry["title"], entry["horizon"]) for entry in view["sections"]]
    assert titles[:3] == [
        ("defend_now", "À défendre avant le tick", "urgent"),
        ("verify_now", "À vérifier sur place", "avant le tick"),
        ("attack_now", "À faire tomber ce cycle", "urgent"),
    ]
    assert _names(view, "defend_now") == []
    # la marge restante la plus mince d'abord (8 751 puis 54 379), pas la priorité divisée par l'effort
    assert _names(view, "verify_now") == ["Crucis Sector FW-W b1-7", "Gauts"]
    verify = french(_cards(view, "verify_now"))
    gauts = verify["Gauts"]
    assert gauts["severity"] == "moyenne" and gauts["headline"] == "chute projetée, non confirmée : relevé d'il y a 2 j"
    assert verify["Crucis Sector FW-W b1-7"]["headline"].endswith("relevé d'il y a 47 h")
    metrics = dict(gauts["metrics"])
    # la fenêtre finit au dernier relevé (point 7, 29/09/2026) : les 16 h du tick au relevé, dites comme telles
    assert metrics["Déstabilisation récente"] == "6 620 pts en 16 h, renforcement 0 (jusqu'au relevé d'il y a 2 j)"
    assert metrics["Cycle"] == "renforcement 0, déstabilisation réelle 6 620"
    assert gauts["actions"][0].startswith("Passe sur place ou attends un relevé EDDN")
    assert gauts["reasons"][0].startswith("Déstabilisation réelle de 6 620 pts ce cycle, mais relevé vieux de 2 j 8 h")
    assert "au rythme du cycle (déstabilisation nette 414 pts/h)" in gauts["reasons"][0]  # la fenêtre remonte au tick
    summary = view["power_summary"]
    assert (summary["defend"], summary["verify"]) == (0, 2)
    assert (summary["below_floor"], summary["falling"]) == (0, 2)
    # sans relevé frais, « non mesuré », jamais « 0 attaqués »
    assert (summary["measured"], summary["undermined"]) == (0, 0)
    # compté sur toute la puissance, hors rayon : il le dit, à côté de comptes qui, eux, sont ceux des listes
    assert strategy.undermined_text(summary, 24) == (
        "toute la puissance, déstabilisés sur 24 h : non mesuré, aucun relevé de moins de 24 h"
    )
    wide = strategy.build(conn, RULES, _prefs(conn, window_hours=72), CAPTURE)
    fresh = wide["power_summary"]
    # une fenêtre de 72 h ne rend pas frais des relevés de 47 h et plus : la sape récente ne s'y compte pas, comme
    # sur les cartes, et le texte dit pourquoi (il disait « aucun relevé depuis 72 h » à côté de relevés de 47 h)
    assert (fresh["measured"], fresh["undermined"]) == (0, 0)
    assert strategy.undermined_text(fresh, 72) == (
        "toute la puissance, déstabilisés sur 72 h : non mesuré, aucun relevé de moins de 24 h"
    )
    friday = strategy.build(conn, RULES, _prefs(conn, window_hours=72), FRIDAY)["power_summary"]
    assert (friday["measured"], friday["undermined"]) == (3, 2)
    assert strategy.undermined_text(friday, 72) == "toute la puissance, déstabilisés sur 72 h : 2"
    # une fenêtre de 72 h contient leurs relevés de 47 h et de 2 j, qui restent vieux de plus de 24 h : à vérifier sur
    # place, jamais « attaqué : marge mince » à défendre, et aucune alerte Discord sur ces relevés anciens
    assert _names(wide, "defend_now") == []
    assert _names(wide, "verify_now") == ["Crucis Sector FW-W b1-7", "Gauts"]
    assert (fresh["defend"], fresh["verify"]) == (0, 2)
    assert alerts.defense_alerts(wide, alerts.PowerplayAuto(alerts=True)) == []
    wide_gauts = french(_cards(wide, "verify_now")["Gauts"])
    assert wide_gauts["headline"] == "chute projetée, non confirmée : relevé d'il y a 2 j"
    assert wide_gauts["reasons"][0].startswith(
        "Déstabilisation réelle de 6 620 pts ce cycle, mais relevé vieux de 2 j 8 h"
    )
    # la marge s'épuise d'ici, comme le tick se compte d'ici : 131 h depuis le relevé d'il y a 56 h, soit 75 h
    assert any("la marge s'épuise dans 3 j 3 h, avant le tick (dans 4 j)" in r for r in wide_gauts["reasons"])
    assert not any("5 j 11 h" in r for r in wide_gauts["reasons"])
    # « À vérifier sur place » n'alerte jamais, même d'une gravité qui le permettrait
    assert alerts.defense_alerts(view, alerts.PowerplayAuto(alerts=True)) == []
    forged = {"cycle": view["cycle"], "sections": [{"key": "verify_now", "cards": [{**gauts, "severity": "critique"}]}]}
    assert alerts.defense_alerts(forged, alerts.PowerplayAuto(alerts=True, min_severity="élevée")) == []
    conn.close()


@pytest.mark.parametrize("radius", [None, 4.0, 6.0])
@pytest.mark.parametrize("hours", [6, 24, 72])
def test_the_tile_counts_are_the_lengths_of_the_lists(settings: Settings, radius: float | None, hours: int) -> None:
    conn = _eroded(settings)
    for now in (FRIDAY, CAPTURE):
        view = strategy.build(conn, RULES, _prefs(conn, radius_ly=radius, window_hours=hours), now)
        summary = view["power_summary"]
        assert summary["defend"] == len(_names(view, "defend_now"))
        assert summary["verify"] == len(_names(view, "verify_now"))
        # et Discord dit les mêmes nombres, ceux des listes du message
        header = share.digest(view, "powerplay", now, lang=share.FRENCH)["embeds"][0]["description"]
        assert f"**{summary['defend']} à défendre** · **{summary['verify']} à vérifier sur place**" in header
    conn.close()


def test_the_pages_show_real_undermining_and_erosion_apart(settings: Settings) -> None:
    conn = _eroded(settings)
    prefs = _prefs(conn)
    power = french(strategy.table(conn, RULES, prefs, "power", CAPTURE))
    columns = power["columns"]
    assert columns[8:10] == ["Déstabilisation réelle (cycle)", "Érosion du tick"]
    rows = {row["cells"][0][0]: [cell[0] for cell in row["cells"]] for row in power["rows"]}
    assert rows["HIP 16607"][8:10] == ["0", "54 041"] and rows["Gauts"][8:10] == ["6 620", "0"]
    assert power["subtitle"].startswith("Toute la puissance : 0 sous le plancher, 2 en chute projetée au tick.")
    tick = french(strategy.table(conn, RULES, prefs, "tick", CAPTURE))
    assert tick["columns"][7:9] == ["Déstabilisation réelle", "Érosion du tick"]
    changes = {row["cells"][0][0]: row["cells"][3][0] for row in tick["rows"]}
    assert changes == {"Gauts": "redevient inoccupé", "Crucis Sector FW-W b1-7": "redevient inoccupé"}
    # la fenêtre finit au dernier relevé de chaque système : celle de Gauts remonte au tick (moyenne du cycle), celle
    # de Crucis (relevé à 25 h du tick) non ; la page le dit au lieu de « au rythme des 24 dernières heures »
    assert (
        "mesuré sur les 24 h qui précèdent le dernier relevé pour 1 système(s), moyenne du cycle depuis le tick pour 1"
        " (relevé à moins de 24 h du tick)"
    ) in tick["subtitle"]
    detail = strategy.detail(conn, RULES, prefs, HIP, CAPTURE)
    assert detail is not None
    counters = sheet.fact_value(detail["document"], "counters")
    assert counters == "renforcement 0, déstabilisation réelle 0, érosion du tick 54 041"
    assert [c["undermining"] for c in detail["cycles"]] == pytest.approx([0.0, 0.0], abs=1)
    assert [round(c["erosion"]) for c in detail["cycles"]] == [56_500, 56_500]
    table = next(
        block[1]
        for section in detail["document"].sections
        if section.title.startswith("Cycles précédents")
        for block in section.blocks
        if block[0] == "table"
    )
    assert table.columns == ("Cycle", "Puissance", "Déstabilisation réelle", "Érosion du tick", "Renforcement")
    conn.close()


def test_discord_and_the_command_line_say_the_same_words(settings: Settings) -> None:
    conn = _eroded(settings)
    view = strategy.build(conn, RULES, _prefs(conn), CAPTURE)
    watch = (
        "**0 à défendre** · **2 à vérifier sur place** · toute la puissance, déstabilisés sur 24 h : non mesuré, aucun relevé"
        " de moins de 24 h"
    )
    digest = share.digest(view, "powerplay", CAPTURE, lang=share.FRENCH)
    assert watch in digest["embeds"][0]["description"]
    assert "Toute la puissance : 0 sous le plancher, 2 en chute projetée au tick" in digest["embeds"][0]["description"]
    verify = next(embed for embed in digest["embeds"] if embed["title"].startswith("À vérifier sur place"))
    assert verify["title"] == "À vérifier sur place (2)"
    assert verify["fields"][0]["name"].startswith("Crucis Sector FW-W b1-7")  # la marge la plus mince d'abord
    # un envoi automatique réduit au rayon compte ce qu'il liste : Gauts à 5 al reste, Crucis à 8 al sort
    narrow = share.digest(alerts.within(view, 6.0), "powerplay", CAPTURE, lang=share.FRENCH)["embeds"][0]["description"]
    assert "**0 à défendre** · **1 à vérifier sur place**" in narrow
    report = share.powerplay_report(view, [], CAPTURE, lang=share.FRENCH)
    head = report["embeds"][0]["description"]
    assert (
        watch in head
        and "Depuis le tick : renforcement 1 027, déstabilisation réelle 9 495, érosion du tick 54 041 pts" in head
    )
    text = strategy.text_report(view)
    assert "  0 à défendre · 2 à vérifier sur place ; toute la puissance, déstabilisés sur 24 h : non mesuré" in text
    assert "toute la puissance : 0 sous le plancher, 2 en chute projetée au tick" in text
    assert "cycle : renforcement 1 027, déstabilisation réelle 9 495, érosion du tick 54 041 pts" in text
    assert "À vérifier sur place (avant le tick) : 2" in text
    for message in (json.dumps(digest, ensure_ascii=False), json.dumps(report, ensure_ascii=False), text):
        assert "en danger" not in message and "attaqués" not in message
    conn.close()


def test_the_section_titles_follow_the_window_language() -> None:
    """La tuile est traduite, la liste où elle mène aussi : les titres des sections sont marqués pour la traduction."""
    i18n.install("en")
    try:
        assert strategy.section_title("verify_now", None, i18n.tr) == "To verify on site"
        assert strategy.section_title("faction_now", "Survey Union.", i18n.tr) == "Survey Union.: BGS emergencies"
    finally:
        i18n.install("fr")
    # Discord et le terminal gardent le français
    assert strategy.section_title("faction_now", "Survey Union.") == "Survey Union. : urgences BGS"
    assert strategy.section_title("defend_now", None) == "À défendre avant le tick"


def test_the_words_en_danger_and_attaques_are_gone() -> None:
    """Le compteur de la tuile ne dit plus « en danger » ni « N attaqués » : ni l'écran, ni Discord, ni le terminal."""
    for path in [*SRC.rglob("*.py"), SRC / "locale" / "en" / "LC_MESSAGES" / "emerit.po"]:
        text = path.read_text(encoding="utf-8")
        assert "en danger" not in text and "attaqués" not in text, path.name


def test_the_power_tile_counts_open_their_lists(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _eroded(settings)
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(
        replace(settings, reference_system="HIP 16607"), enable_journal=False, enable_eddn=False, clock=lambda: CAPTURE
    )
    window = MainWindow(engine, engine.settings)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        window.resize(1400, 900)
        window.show()
        page.refresh(force=True)
        app.processEvents()
        tile = page.summary_power
        assert tile.value_text() == "0 à défendre · 2 à vérifier sur place"
        # la tuile garde son chiffre et un libellé d'action ; ses autres lignes sont en tête du sous-onglet Puissance
        assert "Tous tes systèmes ›" in tile.lines.text()
        lines = page.tables["power"].head.text()
        assert "toute la puissance, déstabilisés sur 24 h : non mesuré, aucun relevé de moins de 24 h" in lines
        # texte riche : les milliers y sont tenus par une espace insécable (`fit.rich`), que Qt ne change pas
        assert "cycle : renforcement 1 027, déstabilisation réelle 9 495, érosion du tick 54 041 PC" in lines
        assert "en danger" not in lines and "attaqués" not in lines
        # un clic sur « 2 à vérifier sur place » mène à sa section, dans Maintenant ; ailleurs, la page de la puissance
        label = tile.parts[1][0]
        where = label.mapTo(window, label.rect().center())
        QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, where)
        app.processEvents()
        assert page.current_key() == "now" and page.current_table() is None and page.shown_section == "verify_now"
        assert page.now_board.section_boxes["verify_now"].isVisibleTo(page)
        where = tile.lines.mapTo(window, tile.lines.rect().center())
        QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, where)
        app.processEvents()
        assert page.current_key() == "power" and page.table_kind == "power"
        # en anglais, la liste où mène « 2 to verify on site » porte le même nom, traduit
        i18n.install("en")
        try:
            page.refresh(force=True)
            app.processEvents()
            assert tile.value_text() == "0 to defend · 2 to verify on site"
            page.show_subtab("now")  # Maintenant refait ses cartes à son affichage
            titles = [label.text() for label in page.now_board.section_boxes["verify_now"].findChildren(QLabel)]
            assert "To verify on site" in titles
        finally:
            i18n.install("fr")
    finally:
        window.timer.stop()
        window.stop_views()
        engine.unsubscribe(window.listener)
        window.quitting = True
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        engine.stop()
        app.processEvents()
