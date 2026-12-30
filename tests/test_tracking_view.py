# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Suivi Powerplay d'un système, à l'écran (29 septembre 2026) : l'encadré « Où en est ce système », la jauge du jeu,
les courbes de la fiche (renforcement et déstabilisation du cycle, position dans la bande, repères BGS), et tes parts dans l'écran Ici
et l'écran Bilan. Une règle affichée est une règle appliquée : chaque chiffre vient de la lecture de l'écran Stratégie
(`strategy.reading`) ou de ton bilan (`emerit.tracking`), jamais recalculé à part.

Le cycle rejoué de `tests.test_tracking` (relevés EDDN synthétiques, journaux synthétiques, dossiers temporaires) :
Aster 42 sous son plancher, progression enroulée décodée ; Maison, Consolidé d'Arissa, érosion du tick au compteur et
renforcement à l'Emergency Defence ; Pressé relevé avant tes actions (part au-delà de 100 %) ; Vide, une course
d'acquisition ; Sans relevé. S'y ajoutent, pour les courbes, un système passé d'une puissance à l'autre et un Défendu
descendu en Consolidé."""

from __future__ import annotations

import html
import json
import math
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import contribution, strategy, terms, tracking
from emerit.app import present, track_view
from emerit.config import Settings
from emerit.powerplay import POWERPLAY_STATES, iso_utc
from tests.strategy_text import french
from tests.test_tracking import (
    ACQ,
    ALD,
    CONTROL,
    CYCLE,
    EAGER,
    FORTIFIED,
    HOME,
    LHS,
    LOST,
    LYR,
    NOW,
    RULES,
    START,
    VALE,
    _obs,
    _prefs,
    _prepare,
    _system,
    _thin,
    _wrapped,
)

ZT, FW, AD = "Zemina Torval", "Felicia Winters", "Aisling Duval"
SWITCHED, FALLEN = 301, 302


def _text(lines: list[str]) -> str:
    """Les lignes de l'encadré en clair : balises retirées, entités rendues."""
    return html.unescape(re.sub(r"<[^>]+>", "", "\n".join(lines)))


@pytest.mark.parametrize(
    "code,unit,explanation", [("fr", "PC", "points de contrôle (PC)"), ("en", "CP", "control points (CP)")]
)
def test_powerplay_controls_explain_their_unit_in_both_languages(code, unit, explanation):
    from emerit import i18n

    lang = i18n.lang(code)
    assert explanation in lang.tr(track_view.BOX_HELP)
    assert explanation in lang.tr(track_view.HERE_HELP)
    for text in track_view.HERE_LIVE.values():
        assert f"{{0}} {unit}" in lang.tr(text)
        assert "{0} pts" not in lang.tr(text)


def _reading(at: datetime) -> str:
    """« relevé de 08:00 », à l'heure locale de la machine ; « relevé du 28/09 à 20:00 » quand il n'est pas du jour de
    NOW : l'estimation en direct date son relevé à ton heure."""
    local = at.astimezone()
    if local.date() == NOW.astimezone().date():
        return f"relevé de {local:%H:%M}"
    return f"relevé du {local:%d/%m} à {local:%H:%M}"


def _detail(settings: Settings, address: int) -> tuple[Any, dict[str, Any]]:
    conn = _prepare(settings)
    prefs = _prefs()
    view = strategy.build(conn, RULES, prefs, NOW)
    data = strategy.detail(conn, RULES, prefs, address, NOW, view=view)
    assert data is not None
    return conn, data


def _histories(conn: Any) -> None:
    """Deux historiques de 14 jours : Andceeth (Exploité de Zemina Torval au cycle 2958, inoccupé au 2959, Exploité de
    Felicia Winters au 2960) et Shapsugabus (Défendu d'Aisling Duval tombé en Consolidé au tick du 24/09)."""
    conn.execute("BEGIN IMMEDIATE")
    # les 14 jours partent du 15/09 12:00, au milieu du cycle 2958 (10/09 → 17/09)
    old, mid = START - timedelta(days=14), START - timedelta(days=7)
    for hours, progress, r, u in ((5 * 24 + 13, 0.30, 5_000, 0), (6 * 24 + 10, 0.20, 5_000, 35_000)):
        _obs(conn, SWITCHED, iso_utc(old + timedelta(hours=hours)), state="Exploited", power=ZT, progress=progress,
             reinforcement=r, undermining=u)  # fmt: skip
    _obs(conn, SWITCHED, iso_utc(mid + timedelta(hours=10)), state="Unoccupied", power=None, progress=None,
         reinforcement=None, undermining=None, conflict=[{"Power": FW, "ConflictProgress": 0.5}])  # fmt: skip
    for hours, progress, r, u in ((5, 0.05, 1_000, 0), (50, 0.08, 11_500, 0)):
        _obs(conn, SWITCHED, iso_utc(START + timedelta(hours=hours)), state="Exploited", power=FW, progress=progress,
             reinforcement=r, undermining=u)  # fmt: skip
    _system(conn, SWITCHED, "Andceeth", 60.0, state="Exploited", power=FW, progress=0.08, reinforcement=11_500,
            undermining=0, at=iso_utc(START + timedelta(hours=50)))  # fmt: skip
    for hours, progress in ((30, 0.40), (100, -0.05)):
        _obs(conn, FALLEN, iso_utc(mid + timedelta(hours=hours)), state="Stronghold", power=AD, progress=progress,
             reinforcement=0, undermining=int((0.40 - progress) * 1e6))  # fmt: skip
    for hours, progress, u in ((3, 0.20, 0), (40, 0.10, 65_000)):
        _obs(conn, FALLEN, iso_utc(START + timedelta(hours=hours)), state="Fortified", power=AD, progress=progress,
             reinforcement=0, undermining=u)  # fmt: skip
    _system(conn, FALLEN, "Shapsugabus", 70.0, state="Fortified", power=AD, progress=0.10, reinforcement=0,
            undermining=65_000, at=iso_utc(START + timedelta(hours=40)))  # fmt: skip
    conn.execute("COMMIT")


# --- l'encadré « Où en est ce système » -------------------------------------------------------------------------------


def test_the_box_says_where_the_system_stands_with_the_strategy_numbers(settings: Settings) -> None:
    """Aster 42 : les compteurs, l'écart, la position décodée sous le plancher, le tick à ce rythme, ta part et ce que
    tu as fait pour la faction suivie — les chiffres de la lecture de Stratégie et de `tracking`, écrits tels quels."""
    conn, data = _detail(settings, LHS)
    reading = data["reading"]
    box = track_view.track_box(data, my_power=ALD)
    text = _text(box["lines"])
    assert box["title"] == "Où en est ce système" and "estimation" in box["tip"]
    lines = text.splitlines()
    assert lines[0] == _thin(f"Cycle {CYCLE} · tick le 01/10 07:00 UTC, dans 43 h · dernier relevé il y a 6 h")
    assert lines[1] == _thin(
        "Renforcement 60 587 PC (Li Yong-Rui défend) · déstabilisation réelle 105 000 PC (les autres puissances)"
    )
    # la position est la progression décodée de la fiche, la marge celle de la lecture
    assert track_view.pct(data["progress"]) == "−1,4 %" and track_view.signed(reading["margin"]) == _thin("−4 828")
    assert lines[2] == _thin(
        "Écart du cycle : la déstabilisation mène de 44 413 PC · position −1,4 % dans sa bande (Exploité),"
        " −4 828 PC sous le plancher"
    )
    # tu as sapé 1 000 points après le relevé de 06:00 UTC : les compteurs estimés en direct et le conseil (le relevé
    # a six heures), avant la projection au tick, qui reste sur les relevés
    assert lines[3] == _thin(
        f"En direct, estimé : déstabilisation réelle au moins 106 000 PC ({_reading(datetime(2026, 9, 29, 6, tzinfo=UTC))} :"
        " 105 000, plus tes 1 000 points depuis) · position estimée −1,7 % dans sa bande (−1,4 % au relevé)"
    )
    assert lines[4] == (
        "⚠ Dernier gain il y a 2 h : le jeu met jusqu'à 1 h à inscrire tes points, un relevé pris plus tôt ne les"
        " montre pas ; ce délai est passé : recharge la partie sur place (menu principal, puis Continuer) pour un"
        " relevé frais"
    )
    projected = reading["projected"] / reading["band"]
    assert lines[5] == _thin(
        f"Au tick, au rythme des 24 h (déstabilisation nette {track_view.num(reading['pace'])} PC/h) : marge"
        f" {track_view.signed(reading['projected'])} PC, position {track_view.pct(projected)} → redevient inoccupé"
    )
    # ta part : `tracking.mine_text` et `part_text`, puis l'estimation telle qu'elle est appliquée, dite
    mine = data["track"]["mine"]
    assert lines[6] == (
        f"Toi : {tracking.mine_text(mine, control_units=True)} · "
        f"{tracking.part_text(mine, control_units=True)} · estimation : chaque gain ÷ 4,6 mérites par"
        " point, à l'entier inférieur (mesuré)"
    )
    assert lines[7] == "M.A. Faction Corp. ici depuis le tick : 1 mission (+2)"
    # les chiffres portent la couleur de leur courbe quand la fenêtre la donne ; une autre puissance qui tombe est une
    # bonne nouvelle pour toi : l'issue au ton « ok »
    colors = {"rival": "#111111", "undermine": "#222222", "ok": "#333333", "danger": "#444444"}
    painted = track_view.track_box(data, colors, my_power=ALD)["lines"]
    assert _thin("<span style='color:#111111'><b>60 587</b></span>") in painted[1]
    assert _thin("<span style='color:#222222'><b>105 000</b></span>") in painted[1]
    assert "<span style='color:#333333'><b>redevient inoccupé</b></span>" in painted[5]
    conn.close()


def test_the_box_of_your_own_system_names_your_power_the_tick_erosion_and_the_emergency_rate(
    settings: Settings,
) -> None:
    conn, data = _detail(settings, HOME)
    box = track_view.track_box(data, {"danger": "#444444"}, my_power=ALD)
    text = _text(box["lines"])
    erosion = track_view.num(data["reading"]["erosion"])
    assert _thin("Renforcement 5 000 PC (Arissa Lavigny-Duval défend : ta puissance)") in text
    assert f"érosion du tick {erosion} PC, pas une déstabilisation" in text
    assert "→ descend en Exploité" in text  # l'état d'en dessous, lu dans les règles
    assert "<span style='color:#444444'><b>descend en Exploité</b></span>" in box["lines"][5]  # ta puissance tombe
    # ton renfort d'après le relevé de 18:00, Maison sous son plancher, compte à l'Emergency Defence, et l'encadré dit
    # le taux appliqué
    assert _thin("Toi : ≈ 1 500 PC de renforcement (4 600 mérites)") in text
    assert (
        _thin("ta part : 20 % du renforcement (≈ 1 000 / 5 000 PC) ; ≈ 500 PC de plus après le dernier relevé") in text
    )
    assert "estimation : 2,6 mérites par point, 4,0 sous le plancher (Emergency Defence)" in text
    assert "enroulée" in box["tip"]  # la progression du dernier relevé, décodée
    conn.close()


def test_the_box_of_a_race_a_stale_reading_and_a_share_beyond_100_percent(settings: Settings) -> None:
    conn = _prepare(settings)
    prefs = _prefs()
    race = strategy.detail(conn, RULES, prefs, ACQ, NOW)
    text = _text(track_view.track_box(race, my_power=ALD)["lines"])
    assert _thin("Course d'acquisition : Arissa Lavigny-Duval 12 000 PC (10 % du seuil), Li Yong-Rui 6 000 PC") in text
    assert _thin("conflit à 36 000 PC, acquisition à 120 000 PC") in text
    assert "Au tick : personne n'a encore atteint le seuil d'acquisition" in text
    assert "8,3 % des points de ta puissance" in text
    # la course d'un cycle précédent n'est jamais dite comme la course en cours ; son âge en cycles est compté
    old = dict(race, observed_at=iso_utc(START - timedelta(hours=40)))
    stale = _text(track_view.track_box(old, my_power=ALD)["lines"])
    assert "Aucun relevé de la course ce cycle : au dernier (il y a 7 j, cycle précédent)" in stale
    assert "personne n'a encore atteint" not in stale
    older = dict(race, observed_at=iso_utc(START - timedelta(days=30)))
    assert "il y a 5 cycles" in _text(track_view.track_box(older, my_power=ALD)["lines"])
    # sans relevé du cycle : le dernier, daté comme la fiche (en jours entiers), et ta sape non mesurée
    lost = strategy.detail(conn, RULES, prefs, LOST, NOW)
    text = _text(track_view.track_box(lost, my_power=ALD)["lines"])
    assert "Aucun relevé de ce cycle : le dernier date il y a 9 j (cycle précédent), position 30,0 %" in text
    assert dict(lost["document"].facts)["Relevé"].startswith("il y a 9 j")
    assert "déstabilisation du système non relevée sur la période" in text
    lost_gauge = track_view.gauge_view(lost)
    assert lost_gauge is not None and not lost_gauge["quantitative"]
    assert lost_gauge["state_context"]["key"] == lost["state"]
    # un état contrôlé que le relevé ne rattache à aucune puissance n'est jamais « inoccupé »
    orphan = dict(lost, power=None, track={**lost["track"], "defender": None})
    assert "inoccupé" not in _text(track_view.track_box(orphan, my_power=ALD)["lines"])
    # au-delà de 100 % : le relevé EDDN est plus ancien que tes actions, et l'encadré le dit
    eager = strategy.detail(conn, RULES, prefs, EAGER, NOW)
    text = _text(track_view.track_box(eager, my_power=ALD)["lines"])
    assert _thin("200 % de la déstabilisation (≈ 2 000 / 1 000 PC)") in text
    assert "au-delà de 100 % : relevé EDDN plus ancien que tes actions" in text
    conn.close()


def test_a_progress_at_the_lowest_the_game_writes_is_recomputed_or_said_at_most(settings: Settings) -> None:
    """Un Défendu écrit au plus bas (−16,26 %) : recalculé depuis le relevé lisible du cycle, la fiche le juge sur sa
    vraie progression ; sans relevé pour le recalculer, la position et la marge se disent comme des majorants."""
    conn = _prepare(settings)
    prefs = _prefs()
    conn.execute("BEGIN IMMEDIATE")
    _obs(conn, 401, iso_utc(START + timedelta(hours=2)), state="Stronghold", power=ALD, progress=0.20,
         reinforcement=0, undermining=0)  # fmt: skip
    _obs(conn, 401, iso_utc(START + timedelta(hours=30)), state="Stronghold", power=ALD,
         progress=_wrapped("Stronghold", -0.1626), reinforcement=10_000, undermining=460_000)  # fmt: skip
    _system(conn, 401, "Bastion bas", 5.0, state="Stronghold", power=ALD, progress=_wrapped("Stronghold", -0.1626),
            reinforcement=10_000, undermining=460_000, at=iso_utc(START + timedelta(hours=30)))  # fmt: skip
    _system(conn, 402, "Bastion seul", 6.0, state="Stronghold", power=ALD, progress=_wrapped("Stronghold", -0.1626),
            reinforcement=0, undermining=400_000, at=iso_utc(START + timedelta(hours=30)))  # fmt: skip
    conn.execute("COMMIT")
    data = strategy.detail(conn, RULES, prefs, 401, NOW)
    assert data is not None
    assert data["progress"] == pytest.approx(0.20 + (10_000 - 460_000) / 1e6)  # −25 %, pas −16,26 %
    assert data["reading"]["margin"] == pytest.approx(-250_000) and not data["reading"]["bound"]
    assert data["track"]["recomputed"] == 1 and data["pp_series"][-1]["status"] == "recomputed"
    assert "recalculé(s) depuis les compteurs" in dict(data["document"].facts)["Décodage"]
    box = track_view.track_box(data, my_power=ALD)
    assert "position −25,0 %" in _text(box["lines"]) and "recalculée depuis les compteurs" in box["tip"]
    gauge = track_view.gauge_view(data, my_power=ALD)
    assert gauge is not None and "Le jeu n'écrit pas la progression sous −16,2 %" in gauge["tip"]
    chart = track_view.progress_chart(data)
    assert "recalculé(s) depuis les compteurs" in chart["tip"] and "fond" not in chart["tip"]
    alone = strategy.detail(conn, RULES, prefs, 402, NOW)
    assert alone is not None and alone["reading"]["bound"]
    assert dict(alone["document"].facts)["Marge"].startswith("au plus −162")
    text = _text(track_view.track_box(alone, my_power=ALD)["lines"])
    assert "position au plus −16,3 %" in text and "au plus −162" in text
    assert track_view.gauge_view(alone, my_power=ALD)["bound"]
    conn.close()


def test_the_tick_outcome_follows_the_rules_of_the_strategy_tables_and_your_side() -> None:
    track = {"state": "Exploited", "upper_state": "Fortified", "lower_state": "Unoccupied"}
    assert track_view.tick_outcome(track, -0.01) == ("redevient inoccupé", "danger")
    assert track_view.tick_outcome(track, 0.5) == ("reste Exploité", "muted")
    assert track_view.tick_outcome(track, 1.0) == ("monte en Consolidé", "ok")
    # ton camp : ta puissance qui tombe, un danger ; une autre qui tombe, une bonne nouvelle ; qui monte, à surveiller
    assert track_view.tick_outcome(track, -0.01, mine=True)[1] == "danger"
    assert track_view.tick_outcome(track, -0.01, mine=False)[1] == "ok"
    assert track_view.tick_outcome(track, 1.2, mine=False)[1] == "warn"
    top = {"state": "Stronghold", "upper_state": None, "lower_state": "Fortified"}
    assert track_view.tick_outcome(top, 2.2) == ("reste Défendu", "muted")
    assert track_view.tick_outcome(top, -0.2) == ("descend en Consolidé", "danger")
    assert track_view.tick_outcome(top, -0.2, hq=True)[0].startswith("capitale")


# --- la jauge du jeu ------------------------------------------------------------------------------------------------


def test_the_gauge_draws_the_strategy_reading_in_fractions_of_the_band(settings: Settings) -> None:
    conn, data = _detail(settings, HOME)
    view = track_view.gauge_view(data, my_power=ALD)
    gauge, reading = data["track"]["gauge"], data["reading"]
    assert view is not None and view["mine"]
    assert (view["state"], view["upper"], view["lower"]) == ("Consolidé", "Défendu", "Exploité")
    # les deux segments partent du début du cycle : érosion et sape réelle vers le bas, renfort vers le haut
    assert view["start"] - view["erosion"] - view["undermining"] + view["reinforcement"] == pytest.approx(
        view["current"], abs=1e-6
    )
    assert (view["start"], view["current"]) == (gauge["start"], gauge["current"])
    # le plus bas que le jeu écrive n'est qu'une borne de la valeur écrite : ni fond ni trait de la jauge
    assert view["lowest_written"] == gauge["lowest_written"] == pytest.approx(-CONTROL.lowest_written["Fortified"])
    # les libellés en points sont ceux de la lecture de Stratégie
    assert view["undermining_cp"] == reading["undermining"] and view["erosion_cp"] == reading["erosion"]
    assert view["projected"] == pytest.approx(reading["projected"] / FORTIFIED)
    assert view["projected_margin"] == reading["projected"] and view["outcome"] == "descend en Exploité"
    assert view["tone"] == "danger"
    assert _thin("renforcement 5 000 PC") in view["tip"] and "Défendu" in view["tip"]
    # un système d'une autre puissance : le renfort est au camp d'en face
    lhs = strategy.detail(conn, RULES, _prefs(), LHS, NOW)
    assert track_view.gauge_view(lhs, my_power=ALD)["mine"] is False
    conn.close()


def test_the_here_screen_reads_the_same_gauge_without_the_dashboard(settings: Settings) -> None:
    """L'écran Ici lit un seul système (`strategy.system_gauge`) : la même jauge et la même projection que la fiche,
    et la même ligne que l'encadré, en court, l'issue au tick d'abord."""
    conn = _prepare(settings)
    prefs = _prefs()
    for address in (LHS, HOME, ACQ, LOST):
        full = strategy.detail(conn, RULES, prefs, address, NOW)
        light = strategy.system_gauge(conn, RULES, prefs, address, NOW)
        assert light is not None and full is not None
        assert light["track"]["gauge"] == full["track"]["gauge"]
        assert light["track"]["projection"] == full["track"]["projection"]
        assert light["track"]["live"] == full["track"]["live"]  # la même estimation en direct que la fiche
        assert light["reading"] == full["reading"]
    assert strategy.system_gauge(conn, RULES, prefs, 999_999, NOW) is None
    data = strategy.system_gauge(conn, RULES, prefs, LHS, NOW)
    line = track_view.here_line(data, my_power=ALD)
    projected = track_view.pct(data["track"]["gauge"]["projected"])
    assert line is not None and line["text"] == _thin(
        f"Powerplay ici (relevé il y a 6 h) : Exploité, Li Yong-Rui · au tick {projected} : redevient inoccupé ·"
        " renforcement 60 587, déstabilisation réelle 105 000, position −1,4 %"
    )
    assert line["tone"] == "ok"  # une autre puissance tombe : une bonne nouvelle pour toi
    assert track_view.here_line(strategy.system_gauge(conn, RULES, prefs, HOME, NOW), my_power=ALD)["tone"] == "danger"
    assert "Où en est" not in line["tip"] and "M.A. Faction Corp." not in line["tip"]  # ta part est dans ton bilan
    race = track_view.here_line(strategy.system_gauge(conn, RULES, prefs, ACQ, NOW), my_power=ALD)
    assert race is not None and _thin("course d'acquisition · Arissa Lavigny-Duval 12 000 PC") in race["text"]
    stale = track_view.here_line(strategy.system_gauge(conn, RULES, prefs, LOST, NOW), my_power=ALD)
    assert stale is not None and stale["text"] == (
        "Powerplay ici : Exploité, Li Yong-Rui · aucun relevé de ce cycle (dernier il y a 9 j)"
    )
    conn.close()


# --- les courbes de la fiche ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("reinforcement,undermining", [(None, 0), (0, None), (None, None), (0, 0)])
def test_incomplete_counters_keep_their_own_dates_and_the_position(
    settings: Settings, reinforcement: int | None, undermining: int | None
) -> None:
    from emerit import i18n

    conn = _prepare(settings)
    first, last = iso_utc(START + timedelta(hours=1)), iso_utc(NOW - timedelta(hours=1))
    try:
        conn.execute("BEGIN IMMEDIATE")
        _obs(conn, 303, first, state="Stronghold", power=ALD, progress=0.1, reinforcement=15, undermining=25)
        _system(
            conn,
            303,
            "Test",
            1.0,
            state="Stronghold",
            power=ALD,
            progress=0.2,
            reinforcement=reinforcement,
            undermining=undermining,
            at=last,
        )
        conn.commit()
        data = strategy.detail(conn, RULES, _prefs(), 303, NOW)
        point = data["pp_series"][-1]
        assert (point["at"], point["reinforcement"], point["undermining"]) == (last, reinforcement, undermining)
        position = track_view.progress_chart(data)["series"][0]
        assert position["segments"][-1][-1] == (last, 0.2)
        series = {s["key"]: s for s in track_view.counter_chart(data, my_power=ALD)["series"]}
        for kind, value, old in (("reinforcement", reinforcement, 15), ("undermining", undermining, 25)):
            line = series[kind]
            if value is None:
                assert line["segments"][-1][-1] == (first, old)
                assert line["end"] is None
            else:
                assert (last, 0) in line["segments"][-1]
                assert line["end"].endswith(" 0")
        for code, missing in (("fr", "relevé incomplet"), ("en", "incomplete reading")):
            i18n.install(code)
            lines = track_view.track_box(data, my_power=ALD)["lines"]
            assert "20" in _text(lines[2:3])
            assert _text(lines[1:2]).count("?") == (reinforcement, undermining).count(None)
            assert (missing in _text(lines)) == (None in (reinforcement, undermining))
            assert i18n.lang(code).tr(track_view.PACE_NONE) not in _text(lines)
    finally:
        i18n.install("fr")
        conn.close()


def test_personal_share_names_the_older_counter_reading(settings: Settings) -> None:
    from emerit import i18n

    conn = _prepare(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _system(
            conn,
            LHS,
            "Aster 42",
            10.0,
            state="Exploited",
            power=LYR,
            progress=0.2,
            reinforcement=70_000,
            undermining=None,
            at=iso_utc(NOW.replace(hour=11)),
        )
        conn.commit()
        data = strategy.detail(conn, RULES, _prefs(), LHS, NOW)
        for code, later, ambiguous in (
            ("fr", "après ce relevé", "après le dernier relevé"),
            ("en", "after this reading", "after the last reading"),
        ):
            i18n.install(code)
            box = track_view.track_box(data, my_power=ALD)
            line = next(line for line in _text(box["lines"]).splitlines() if later in line)
            assert "06:00 UTC" in line and ambiguous not in line
            assert "11:00 UTC" in track_view.state_context(data)["provenance"]
    finally:
        i18n.install("fr")
        conn.close()


def test_sheet_distinguishes_incomplete_readings_from_early_readings(settings: Settings) -> None:
    from types import SimpleNamespace

    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app.powerplay_qt import PowerplayPanel

    app = QApplication.instance() or QApplication([])
    conn = _prepare(settings)
    engine = SimpleNamespace(clock=lambda: NOW, rules=RULES, live=SimpleNamespace(snapshot=lambda now: {}))
    panel = PowerplayPanel(engine, lambda decision: False, my_power=lambda: ALD)
    try:
        panel.show()
        for address, r, u, progress, hours in (
            (304, 0, None, 0.2, 26),
            (305, None, 77_917, 0.522083, 26),
            (306, 0, 0, 0.2, 0.1),
            (307, 1, 100_020, -0.1625, 26),
        ):
            missing = r is None or u is None
            when = START + timedelta(hours=hours)
            conn.execute("BEGIN IMMEDIATE")
            if address == 307:
                _obs(
                    conn,
                    address,
                    iso_utc(START + timedelta(hours=1)),
                    state="Stronghold",
                    power=ALD,
                    progress=progress,
                    reinforcement=None,
                    undermining=77_917,
                )
            if address == 304:
                for offset in (1, 2):
                    _obs(
                        conn,
                        address,
                        iso_utc(START + timedelta(hours=offset)),
                        state="Stronghold",
                        power=ALD,
                        progress=progress,
                        reinforcement=0,
                        undermining=100_000,
                    )
            _system(
                conn,
                address,
                "Test",
                1.0,
                state="Stronghold",
                power=ALD,
                progress=progress,
                reinforcement=r,
                undermining=u,
                at=iso_utc(when),
            )
            conn.commit()
            data = strategy.detail(conn, RULES, _prefs(), address, when)
            for code, expected in (
                ("fr", "relevé incomplet" if missing else "trop peu de temps"),
                ("en", "incomplete reading" if missing else "too soon"),
            ):
                if address == 307:
                    expected = "aucune référence pour l'érosion" if code == "fr" else "no baseline for erosion"
                i18n.install(code)
                panel.show_detail(data, "")
                for width in (944, 1520, 1920):
                    panel.resize(width, 793)
                    for _ in range(3):
                        app.processEvents()
                    box = panel.track_box
                    text = box.plain_text().replace("\xa0", " ").replace("\u202f", " ")
                    assert box.isVisible() and expected in text
                    if missing:
                        assert box.gauge.band.isHidden()
                        banner = box.gauge.unavailable_label.text()
                        assert track_view.pct(progress) in banner
                        assert ("compteurs incomplets" if code == "fr" else "incomplete counters") in banner
                        assert "09:00 UTC" in text
                    if address == 307:
                        assert box.gauge.band.isHidden()
                        banner = box.gauge.unavailable_label.text()
                        assert expected in banner and track_view.pct(progress) in banner
                        assert ("au plus" if code == "fr" else "at most") in banner
                    if address == 305:
                        assert ("Compteur brut" if code == "fr" else "Raw undermining") in text
                        assert ("77 917" if code == "fr" else "77,917") in text
                        assert ("réelle ?" if code == "fr" else "real undermining ?") in text
                        assert not track_view.counter_chart(data)["series"]
                    assert box.text.height() >= box.text.heightForWidth(box.text.width())
    finally:
        panel.close()
        panel.deleteLater()
        i18n.install("fr")
        conn.close()


def test_the_counter_chart_resets_at_each_tick_and_keeps_erosion_and_your_part_apart(settings: Settings) -> None:
    conn, data = _detail(settings, HOME)
    chart = track_view.counter_chart(data, my_power=ALD)
    series = {entry["key"]: entry for entry in chart["series"]}
    assert set(series) == {
        "reinforcement",
        "undermining",
        "erosion",
        "mine:reinforcement",
        "gap:ally",
        "gap:undermine",
        "live:reinforcement",
    }
    reinforcement, undermining = series["reinforcement"], series["undermining"]
    assert reinforcement["label"] == "Renforcement (Arissa Lavigny-Duval défend)" and reinforcement["color"] == "ally"
    assert (
        undermining["label"] == "Déstabilisation réelle (les autres puissances)" and undermining["color"] == "undermine"
    )
    # le premier relevé vient 2 h après le tick : de 0 à lui, un tronçon en pointillé, sans entrée de légende
    for key in ("gap:ally", "gap:undermine"):
        gap = series[key]
        assert gap["style"] == "dot" and gap["legend"] is False and gap["segments"][-1][0] == (iso_utc(START), 0.0)
    assert reinforcement["segments"][-1][0][0] == "2026-09-24T09:00:00Z"
    # la dernière valeur est celle de la lecture de Stratégie, écrite au bout, et le compteur la garde jusqu'à
    # l'instant de la fiche (le survol ne va pas plus loin)
    assert undermining["segments"][-1][-2][1] == pytest.approx(data["reading"]["undermining"])
    assert undermining["segments"][-1][-1] == (iso_utc(NOW), pytest.approx(data["reading"]["undermining"]))
    # tu as renforcé de 500 points après le relevé : le bout du renfort est l'estimation en direct, en pointillé à sa
    # couleur, en paliers à tes gains, du relevé à l'instant de la fiche ; le relevé garde son trait plein
    assert undermining["end"] == _thin("déstabilisation 300 000") and reinforcement["end"] is None
    live = series["live:reinforcement"]
    assert live["end"] == _thin("renforcement au moins 5 500") and live["style"] == "dot" and live["color"] == "ally"
    assert live["label"] == "Renforcement en direct, estimé (dernier relevé + tes points depuis)" and live["step"]
    assert live["segments"] == [
        [("2026-09-28T18:00:00Z", 5_000.0), ("2026-09-28T19:00:00Z", 5_500.0), (iso_utc(NOW), 5_500.0)]
    ]
    assert "l'estimation en direct" in chart["tip"]
    # l'érosion : une marche grise pointillée, à la valeur du cycle ; jamais dans la sape
    erosion = series["erosion"]
    assert erosion["style"] == "dot" and erosion["step"] and erosion["color"] == "chart_state"
    assert erosion["segments"][-1][0] == (iso_utc(START), pytest.approx(data["track"]["cycles"][-1]["erosion"]))
    # ta part : en tirets à ta couleur, cumulée depuis le tick, estimée
    mine = series["mine:reinforcement"]
    assert mine["style"] == "dash" and mine["color"] == "followed" and mine["step"]
    # la légende dit les mérites par point appliqués à tes gains : 2,6, puis 4,0 sous le plancher (Emergency Defence)
    assert mine["label"] == "Toi : renforcement (estimée, 2,6 / 4,0 mérites par point)"
    assert mine["end"] == _thin("toi ≈ 1 500")
    assert mine["segments"][-1][0] == (iso_utc(START), 0.0)
    assert mine["segments"][-1][-1] == (iso_utc(NOW), pytest.approx(data["track"]["mine"]["cp"]))
    assert chart["focus"] is None and chart["notes"] == []
    # chez une autre puissance : son renfort au camp d'en face, ta sape ; chaque cycle repart de 0 à son tick
    lhs = strategy.detail(conn, RULES, _prefs(), LHS, NOW)
    keys = {entry["key"]: entry for entry in track_view.counter_chart(lhs, my_power=ALD)["series"]}
    assert keys["reinforcement"]["color"] == "rival" and "mine:undermining" in keys
    assert [segment[0] for segment in keys["undermining"]["segments"]] == [
        (iso_utc(START - timedelta(days=7)), 0.0),
        (iso_utc(START), 0.0),
    ]
    conn.close()


def test_the_counter_chart_follows_the_current_cycle_when_the_previous_one_dwarfs_it() -> None:
    """Lumen Vale en début de cycle : 18 899 de renforcement contre 409 456 au cycle d'avant, écrasé sur 3 px. L'axe suit
    le cycle en cours ; le cycle d'avant sort du cadre et sa valeur se dit en haut, au bout de son cycle."""
    previous, current = START - timedelta(days=7), START
    cycles = [
        {"cycle": CYCLE - 1, "start": iso_utc(previous), "tick": iso_utc(current), "power": ALD, "erosion": 0.0,
         "points": [{"at": iso_utc(previous + timedelta(hours=1)), "reinforcement": 10_000.0, "undermining": 0.0},
                    {"at": iso_utc(current - timedelta(hours=1)), "reinforcement": 409_456.0, "undermining": 900.0}]},
        {"cycle": CYCLE, "start": iso_utc(current), "tick": iso_utc(current + timedelta(days=7)), "power": ALD,
         "erosion": 0.0, "points": [{"at": iso_utc(current + timedelta(hours=1)), "reinforcement": 18_899.0,
                                     "undermining": 126.0}]},
    ]  # fmt: skip
    data = {"generated_at": iso_utc(current + timedelta(hours=3)),
            "track": {"cycle": CYCLE, "defender": ALD, "state": "Stronghold", "cycles": cycles}}  # fmt: skip
    chart = track_view.counter_chart(data, my_power=ALD)
    assert chart["focus"] == (0.0, pytest.approx(18_899 * track_view.FOCUS_HEADROOM))
    assert chart["notes"] == [(iso_utc(current), _thin(f"↑ cycle {CYCLE - 1} : renforcement 409 456"))]
    assert "L'axe suit le cycle en cours" in chart["tip"]


def test_the_charts_name_each_owner_and_state_of_the_14_days(settings: Settings) -> None:
    """Andceeth : Exploité de Zemina Torval, inoccupé, puis Exploité de Felicia Winters. La courbe de position trace
    deux périodes, jamais reliées à travers le cycle inoccupé, chacune nommée par sa puissance ; le renforcement de Zemina
    ne se légende pas « Felicia Winters défend ». Shapsugabus : son ancienne période de Défendu en trait fin, en % de
    sa bande ; le changement nommé avec son sens ; le plancher du Consolidé depuis qu'il l'est."""
    conn = _prepare(settings)
    _histories(conn)
    prefs = _prefs()
    switched = strategy.detail(conn, RULES, prefs, SWITCHED, NOW)
    assert switched is not None
    chart = track_view.progress_chart(switched)
    labels = [(entry["key"], entry["label"]) for entry in chart["series"]]
    assert labels[0] == (f"position:Exploited:{ZT}", _thin(f"Position en Exploité (bande de 350 000), {ZT}"))
    assert labels[1] == ("position", f"Position (Exploité, {FW})")
    assert [len(segment) for segment in chart["series"][0]["segments"]] == [2]  # jamais relié à la période d'après
    assert [label for _at, label in chart["v_lines"]] == ["redevient inoccupé ↓", "monte en Exploité ↑"]
    counter = track_view.counter_chart(switched, my_power=ALD)
    owners = {entry["key"]: entry["label"] for entry in counter["series"]}
    assert owners["reinforcement"] == f"Renforcement ({FW} défend)"
    assert owners[f"reinforcement:{ZT}"] == f"Renforcement ({ZT} défend)"
    fallen = strategy.detail(conn, RULES, prefs, FALLEN, NOW)
    assert fallen is not None
    chart = track_view.progress_chart(fallen)
    old, current = chart["series"][0], chart["series"][1]
    assert old["color"] == "chart_state" and old["width"] < current["width"] and old["end"] == "Défendu"
    assert old["label"] == _thin(f"Position en Défendu (bande de 1 000 000), {AD}")
    assert [label for _at, label in chart["v_lines"]] == ["descend en Consolidé ↓"]
    floor = next(line for line in chart["h_lines"] if line["value"] == 0.0)
    assert floor["start"] == iso_utc(START + timedelta(hours=3))  # le plancher du Fortifié, depuis qu'il l'est
    # un état contrôlé sans puissance dans un relevé : la période continue (un relais EDDN l'omet parfois)
    rows = [
        {"at": "2026-09-25T01:00:00Z", "progress": 0.1, "state": "Exploited", "power": LYR, "cycle": CYCLE},
        {"at": "2026-09-25T02:00:00Z", "progress": 0.1, "state": "Exploited", "power": None, "cycle": CYCLE},
    ]
    assert len(track_view._periods(rows)) == 1 and track_view._changes(rows) == []
    conn.close()


def test_the_race_chart_shows_each_power_and_the_thresholds(settings: Settings) -> None:
    conn, data = _detail(settings, ACQ)
    chart = track_view.counter_chart(data, my_power=ALD)
    assert chart["title"].startswith("Course d'acquisition du cycle")
    keys = [entry["key"] for entry in chart["series"]]
    assert keys[0] == f"race:{ALD}" and "mine:acquisition" in keys
    assert chart["series"][0]["color"] == "ally" and chart["series"][0]["label"] == f"{ALD} : ta puissance"
    assert chart["series"][0]["end"] == _thin("12 000")
    # de 0 au premier relevé, un jour après le tick : le chemin n'est pas relevé, en pointillé
    assert f"gap:race:{ALD}" in keys and "du tick au premier relevé" in chart["tip"]
    assert [(line["value"], line["include"]) for line in chart["h_lines"]] == [(36_000.0, False), (120_000.0, True)]
    # une course relevée au cycle d'avant seulement : sa valeur au bout le dit
    past = {**data["track"], "cycle": CYCLE + 1}
    stale = track_view.counter_chart({**data, "track": past}, my_power=ALD)
    assert stale["series"][0]["end"] == _thin(f"12 000 (cycle {CYCLE})")
    conn.close()


def test_the_progress_chart_names_its_lines_goes_below_the_floor_and_counts_what_is_left_out(
    settings: Settings,
) -> None:
    conn, data = _detail(settings, LHS)
    chart = track_view.progress_chart(data)
    assert chart["title"] == "Position dans la bande d'état, en % de la bande (14 jours)" and chart["percent"]
    position, projection = chart["series"]
    # tu as sapé depuis le relevé : la position estimée en direct se dit au bout, après celle du relevé
    assert position["label"] == "Position (Exploité, Li Yong-Rui)" and position["end"] == "−1,4 % · estimée −1,7 %"
    assert "« estimée » : la position du dernier relevé" in chart["tip"]
    # décodée, la courbe descend sous le plancher ; l'illisible reste écarté, et l'infobulle le dit
    values = [value for segment in position["segments"] for _at, value in segment]
    assert min(values) < 0 and len(values) == len([r for r in data["pp_series"] if r["progress"] is not None])
    assert position["segments"][-1][-1] == (data["pp_series"][-1]["at"], pytest.approx(data["progress"]))
    assert "2 relevé(s) sous le plancher écrit(s) « enroulé(s) » par le jeu, décodé(s)" in chart["tip"]
    assert "1 relevé(s) illisible(s) écarté(s)" in chart["tip"]
    # la projection au tick est celle de la lecture, en pointillé, partie du bout de la courbe ; elle n'étire pas l'axe
    # et se dit au survol dans la zone à venir
    track = data["track"]["projection"]
    assert projection["style"] == "dot" and projection["segments"] == [
        [(track["from_at"], track["from_progress"]), (track["tick_at"], track["progress"])]
    ]
    assert (track["from_at"], track["from_progress"]) == position["segments"][-1][-1]
    assert projection["bounded"] and projection["future"]
    assert projection["label"] == "Projection au tick, au rythme des 24 h"
    assert projection["end"] == f"au tick {track_view.pct(track['progress'])}"
    # le plancher et le cran suivant nommés avec les états des règles ; le cran suivant, loin, se dit au bord ; plus
    # de « fond de la chute » : le jeu n'arrête que la valeur écrite
    lines = {line["value"]: line for line in chart["h_lines"]}
    assert lines[0.0]["label"] == "plancher : sous 0 %, le système tombe au tick (redevient inoccupé)"
    assert lines[0.0]["include"] and lines[1.0]["label"] == "cran suivant : Consolidé" and not lines[1.0]["include"]
    assert set(lines) == {0.0, 1.0} and lines[0.0]["start"] is None and chart["v_lines"] == []
    conn.close()


def test_the_influence_chart_marks_your_actions_for_the_followed_faction(settings: Settings) -> None:
    conn, data = _detail(settings, LHS)
    markers = track_view.influence_markers(data)
    assert markers == {
        "markers": [("2026-09-26T15:00:00Z", "26/09 15h UTC · 1 mission (+2)")],
        "label": "tes actions pour M.A. Faction Corp.",
    }
    conn.close()


def test_the_hover_says_the_value_of_the_segment_under_the_pointer_only() -> None:
    """Le survol ne prolonge jamais une courbe au-delà de son segment (l'érosion du cycle d'avant reprise dans le
    cycle en cours, 116 887 dans un cycle sans relevé) ; il interpole une courbe non étagée comme son trait (la
    projection figée à 7,9 % pendant que le pointillé descendait vers −5 %) ; après « maintenant », il ne dit que la
    projection."""
    from PySide6.QtGui import QColor

    from emerit.app.charts_qt import Series

    tick = START.timestamp()
    erosion = Series("érosion", QColor(), [[(tick - 7 * 86400, 28_785.0), (tick, 28_785.0)]], step=True)
    assert erosion.value_at(tick - 86400) == 28_785.0 and erosion.value_at(tick + 86400) is None
    projection = Series("projection", QColor(), [[(tick, 0.079), (tick + 100.0, -0.05)]], future=True)
    assert projection.value_at(tick + 50.0) == pytest.approx((0.079 - 0.05) / 2)
    assert projection.value_at(tick + 150.0) is None and projection.value_at(tick - 1.0) is None
    steps = Series("toi", QColor(), [[(tick, 0.0), (tick + 10.0, 5.0), (tick + 100.0, 5.0)]], step=True)
    assert steps.value_at(tick + 50.0) == 5.0 and steps.value_at(tick + 5.0) == 0.0


# --- tes parts : écran Bilan, écran Ici -------------------------------------------------------------------------------


def test_the_share_column_and_the_recap_head_read_tracking(settings: Settings) -> None:
    conn = _prepare(settings)
    data = contribution.load(conn, RULES, power=ALD, faction=VALE, squad=(), period="tick", now=NOW)
    systems = {s["name"]: s for g in data["groups"] for s in g["systems"]}
    cells = {name: track_view.share_cell(system) for name, system in systems.items()}
    assert cells["Maison"][:2] == [
        _thin("20 % du renforcement, ≈ 500 PC pas encore relevés"),
        pytest.approx(0.2, 1e-3),
    ]
    assert cells["Aster 42"][0] == _thin("23 % de la déstabilisation, ≈ 1 000 PC pas encore relevés")
    assert cells["Pressé"][:2] == ["200 % de la déstabilisation ⚠ au-delà du compteur relevé", pytest.approx(2.0)]
    assert cells["Sans relevé"][:2] == ["déstabilisation non relevée", -1.0]
    assert cells["Vide"][0] == "8,3 % de ta puissance"
    # l'infobulle : chaque part en entier et l'estimation appliquée, puis d'où vient la part
    assert cells["Pressé"][2].startswith("Ta part : 200 % de la déstabilisation") and "estimation" in cells["Pressé"][2]
    assert "4,0 sous le plancher (Emergency Defence)" in cells["Maison"][2]
    rows = present.activity_rows(data)
    index = present.SHARE_COLUMN_INDEX
    assert present.activity_columns()[index] == "Ta part" and index not in present.ACTIVITY_NUMERIC  # un texte
    assert present.ACTIVITY_NUMERIC[-1] == len(present.ACTIVITY_COLUMNS) - 2
    assert {row["cells"][0][0]: row["cells"][index][0] for row in rows}[
        "Pressé"
    ] == "200 % de la déstabilisation ⚠ au-delà du compteur relevé"
    # l'en-tête : tes parts en total, `tracking.total_text`
    assert track_view.share_totals(data["totals"]) == [
        tracking.total_text(data["totals"]["share"][kind], control_units=True) for kind in tracking.ORDER
    ]
    help_text = present.activity_column_help(index, ALD, RULES.control.counter_lag_minutes)
    assert help_text.startswith("Ta part du compteur du système sur la période")
    # le retard du compteur dit par l'infobulle est la règle que portent les parts, jamais sa valeur par défaut
    assert "le jeu met jusqu'à 1 h à inscrire tes points" in help_text
    assert "le jeu met jusqu'à 1 h à inscrire tes points" in cells["Pressé"][2]
    slower = replace(RULES, control=replace(RULES.control, counter_lag_minutes=90.0))
    late = contribution.load(conn, slower, power=ALD, faction=VALE, squad=(), period="tick", now=NOW)
    pressed = next(s for g in late["groups"] for s in g["systems"] if s["name"] == "Pressé")
    assert "le jeu met jusqu'à 1 h 30 à inscrire tes points" in track_view.share_cell(pressed)[2]
    assert "le jeu met jusqu'à 1 h 30 à inscrire tes points" in present.activity_column_help(index, ALD, 90.0)
    # sur une période close, une part en attente ne dit plus « après le dernier relevé »
    closed = {
        "share": {"undermining": {**systems["Aster 42"]["share"]["undermining"], "status": "pending", "closed": True}}
    }
    assert track_view.share_cell(closed)[0] == "déstabilisation : aucun relevé après toi"
    # une part à peine au-delà de la marge : « > 100 % », jamais « 100 % ⚠ »
    over = {"share": {"undermining": {**systems["Pressé"]["share"]["undermining"], "share": 1.004}}}
    assert track_view.share_cell(over)[0] == "> 100 % de la déstabilisation ⚠ au-delà du compteur relevé"
    conn.close()


def test_your_recap_here_says_your_share_of_the_cycle_is_an_estimate(settings: Settings) -> None:
    conn = _prepare(settings)
    here = contribution.at_system(
        conn, RULES, power=ALD, faction=VALE, squad=(), address=LHS, period="tick", now=NOW, local=UTC
    )
    summary = present.here_summary(here)
    expected = "ta part du cycle ici, estimée : " + tracking.share_text(
        here["system"]["share"]["undermining"], control_units=True
    )
    assert html.escape(expected, quote=False) in summary["lines"]
    assert html.escape(expected, quote=False) in present.here_activity_html(here)
    week = contribution.at_system(
        conn, RULES, power=ALD, faction=VALE, squad=(), address=LHS, period="7d", now=NOW, local=UTC
    )
    lines = present.here_summary(week)["lines"]
    assert any(line.startswith("ta part ici sur la période, estimée : ") for line in lines)
    assert track_view.share_estimates(here["system"]["share"]) == [
        "estimation : chaque gain ÷ 4,6 mérites par point, à l'entier inférieur (mesuré)"
    ]
    conn.close()


def test_the_display_texts_are_translated(settings: Settings) -> None:
    from emerit import i18n

    conn, data = _detail(settings, LHS)
    try:
        i18n.install("en")
        box = track_view.track_box(data, my_power=ALD)
        text = _text(box["lines"])
        assert box["title"] == "Where this system stands"
        assert "Reinforcement" in text and "(Li Yong-Rui defends)" in text and "drops to unoccupied" in text
        # la ligne de la faction suivie, traduite : jamais « agents de puissance abattus » dans l'interface anglaise
        assert "M.A. Faction Corp. here since the tick: 1 mission (+2)" in text
        work = {"missions": 2, "influence_up": 4, "bounties": 12_900_000, "power_kills": 16, "faction_kills": 1}
        from emerit import share

        english = share.work_line(work, "Survey Union.", i18n.tr)
        # le séparateur aussi, à l'anglaise (D201) ; le français garde « ; » espacé
        assert english == (
            "2 missions (+4), bounties 12,9 M cr; 16 power agents shot down in its jurisdiction;"
            " ⚠ 1 ship of Survey Union. or its police shot down"
        )
        assert " ; " in share.work_line(work, "Survey Union.")
        assert "abattu" not in english and "primes" not in english
        # les repères BGS et leur date
        markers = track_view.influence_markers(data)
        assert markers["markers"] == [("2026-09-26T15:00:00Z", "26 Sep 15:00 UTC · 1 mission (+2)")]
        assert markers["label"] == "your actions for M.A. Faction Corp."
        chart = track_view.progress_chart(data)
        assert chart["title"].startswith("Position in the state band")
        assert track_view.duration(50) == "2 d 2 h" and track_view.age(80) == "3 d ago"
        # la cellule « en attente » et la légende du Bilan
        pending = {"share": {"undermining": {"kind": "undermining", "merits": 10, "status": "pending"}}}
        assert track_view.share_cell(pending)[0] == "undermining: after the last reading"
        note = present.activity_note(RULES)
        assert note.startswith("From your journals.") and "Emergency Defence" in note and "Ta part" not in note
    finally:
        i18n.install("fr")
    # le rapport Discord garde le français
    from emerit import share

    assert share.work_line({"power_kills": 2}) == "2 agents de puissance abattus dans sa juridiction"
    conn.close()


# --- la fenêtre -------------------------------------------------------------------------------------------------------


def _window(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any]:
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _prepare(settings).close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_strategy_faction(VALE)
    # les préférences du cycle rejoué : sa faction suivie n'a pas d'historique local à résoudre
    monkeypatch.setattr(engine, "strategy_prefs", _prefs)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    window = MainWindow(engine, engine.settings)
    return app, engine, window


def _close(app: Any, engine: Any, window: Any) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer

    for timer in window.findChildren(QTimer):
        timer.stop()
    window.stop_views()
    engine.unsubscribe(window.listener)
    window.quitting = True
    window.close()
    engine.stop()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_the_sheet_shows_the_box_the_gauge_and_the_three_charts(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import Qt

    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        window.resize(1520, 793)
        window.show()
        page.refresh(force=True)
        window.open_system(LHS, None, facet="powerplay")  # la fiche consultée (lot B, tranche 4)
        page = window.consulted.powerplay_panel
        for _ in range(5):
            app.processEvents()
        data = window.consulted._powerplay_details[LHS]
        projected = track_view.pct(data["track"]["gauge"]["projected"])
        # `fit.rich` tient les milliers d'un bloc, et « ≈ » collé au nombre qui le suit
        text = page.track_box.plain_text().replace("≈ ", "≈ ").replace(" ", " ")
        assert page.track_box.title.text() == "Où en est ce système"
        assert (
            _thin("déstabilisation réelle 105 000 PC") in text
            and "redevient inoccupé" in text
            and "ta part : 23 %" in text
        )
        # la jauge : ses libellés disent ses chiffres (jamais la couleur seule)
        labels = page.track_box.gauge.labels()
        assert "0 % plancher" in labels and "100 % · Consolidé" in labels
        # tes 1 000 points d'après le relevé : la sape « au moins », la position du relevé et la position estimée
        assert _thin("déstabilisation −106 000 au moins") in labels and _thin("renforcement +60 587") in labels
        assert "relevé −1,4 % → estimé −1,7 %" in labels and f"au tick {projected}" in labels
        # trois courbes, dans l'ordre ; la légende toujours dessinée, même pour une seule courbe
        counter, progress, influence = page.detail_charts()
        assert counter.title.startswith("Renforcement et déstabilisation du cycle")
        assert counter.legend_labels()[:2] == [
            "Renforcement (Li Yong-Rui défend)",
            "Déstabilisation réelle (les autres puissances)",
        ]
        assert counter.end_texts() == [
            _thin("renforcement 60 587"),
            _thin("toi ≈ 25 001"),
            _thin("déstabilisation au moins 106 000"),
        ]
        assert progress.end_texts()[0] == "−1,4 % · estimée −1,7 %"
        assert progress.title == "Position dans la bande d'état, en % de la bande (14 jours)"
        assert "↑ cran suivant : Consolidé" in progress.legend_labels()
        assert progress.series[1].style == Qt.PenStyle.DotLine and counter.series[2].style == Qt.PenStyle.DashLine
        assert "1 relevé(s) illisible(s) écarté(s)" in progress.toolTip()
        # l'axe du temps est commun, des 14 jours au tick qui vient (jamais au tick d'avant), et les marges aussi
        tick = datetime(2026, 10, 1, 7, tzinfo=UTC).timestamp()
        assert counter.x_range == progress.x_range == influence.x_range and counter.x_range[1] == tick
        assert counter.x_range[0] >= (NOW - timedelta(days=14)).timestamp()
        assert counter._margins == progress._margins == influence._margins
        assert counter.now == NOW.timestamp()
        # le survol dit la valeur de chaque courbe à l'instant pointé, jusqu'à « maintenant »
        layout = counter._layout()
        x = layout.plot.left() + (NOW.timestamp() - 3600 - layout.x0) / (layout.x1 - layout.x0) * layout.plot.width()
        hover = counter.hover_text(x)
        assert (
            _thin("Déstabilisation réelle (les autres puissances) : 105 000") in hover
            and "Toi : déstabilisation" in hover
        )
        later = (
            layout.plot.left() + (NOW.timestamp() + 3600 - layout.x0) / (layout.x1 - layout.x0) * layout.plot.width()
        )
        assert "Déstabilisation réelle" not in counter.hover_text(later) and "Toi" not in counter.hover_text(later)
        layout = progress._layout()
        later = (
            layout.plot.left() + (NOW.timestamp() + 3600 - layout.x0) / (layout.x1 - layout.x0) * layout.plot.width()
        )
        assert "Projection au tick" in progress.hover_text(later) and "Position (" not in progress.hover_text(later)
        # les repères BGS : ta mission pour la faction suivie
        assert influence.markers and influence.marker_label == "tes actions pour M.A. Faction Corp."
        moment = datetime(2026, 9, 26, 15, tzinfo=UTC).timestamp()
        layout = influence._layout()
        x = layout.plot.left() + (moment - layout.x0) / (layout.x1 - layout.x0) * layout.plot.width()
        assert "▲ 26/09 15h UTC · 1 mission (+2)" in influence.hover_text(x)
        # les courbes se dessinent sans erreur ; leurs libellés ne se recouvrent jamais et restent dans le cadre
        for chart in (counter, progress, influence, page.track_box.gauge):
            chart.grab()
        for chart in (counter, progress):
            # dans la hauteur du cadre (les valeurs au bout des courbes débordent à droite, dans la marge)
            plot = chart._layout().plot
            rects = [rect for _text, rect in chart.drawn]
            where = (chart.title, [(text, rect.getRect()) for text, rect in chart.drawn], plot.getRect())
            assert rects and all(
                plot.top() - 1 <= rect.top() and rect.bottom() <= plot.bottom() + 1 and rect.right() <= chart.width()
                for rect in rects
            ), where
            assert not any(a.intersects(b) for i, a in enumerate(rects) for b in rects[i + 1 :]), where
        assert data["track"]["gauge"] is not None
        # Acquisition retains its state context while hiding every quantitative band component.
        window.open_system(ACQ, None, facet="powerplay")
        for _ in range(3):
            app.processEvents()
        assert page.counter_chart.title.startswith("Course d'acquisition") and page.pp_chart.isHidden()
        gauge = page.track_box.gauge
        assert not gauge.isHidden() and gauge.view is not None
        assert gauge.view["quantitative"] is False
        context = gauge.view["state_context"]
        assert context["key"] == "Unoccupied"
        assert not {"current", "projected", "start", "live", "erosion_cp"}.intersection(gauge.view)
        assert gauge.band.isHidden() and gauge.band.view is None and gauge.band.labels() == []
        assert gauge.band.placed == gauge.band.raised == gauge.placed == gauge.raised == []
        assert gauge.band_title.isHidden() and gauge.marker_row.isHidden()
        assert all(label.isHidden() and label.text() == "" for label in gauge.marker_labels)
        assert not gauge.state_label.isHidden() and context["state"] in gauge.state_label.text()
        assert not gauge.rail.isHidden() and all(not label.isHidden() for label in gauge.category_labels)
        assert [entry["key"] for entry in context["categories"]] == list(POWERPLAY_STATES)
        assert [entry["key"] for entry in context["categories"] if entry["selected"]] == ["Unoccupied"]
        detail = window.consulted._powerplay_details[ACQ]
        assert context["observed_at"] == detail["observed_at"] == "2026-09-28T12:00:00Z"
        assert context["source"] == (detail.get("pp_source") or None)
        assert not gauge.provenance_label.isHidden() and gauge.provenance_label.text() == context["provenance"]
        assert not gauge.unavailable_label.isHidden()
        assert gauge.unavailable_label.text() == track_view.ACQUISITION_SEPARATE
        window.hide()
    finally:
        _close(app, engine, window)


def test_below_the_floor_the_position_chart_stays_readable(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sous le plancher, le cas que la tranche sert : une projection à −300 % n'écrase pas la bande (l'axe ne la suit
    pas, sa valeur se dit au bord avec une flèche), et les noms des traits ne s'empilent pas."""
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication

    from emerit.app.charts_qt import HLine, LineChart, Series

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    start = START.timestamp()
    chart = LineChart("position")
    chart.resize(700, 200)
    chart.set_data(
        [
            Series(
                "position", QColor("gray"), [[(start + 3600 * h, 0.05 - 0.004 * h) for h in range(40)]], end="−11 %"
            ),
            Series(
                "projection",
                QColor("gray"),
                [[(start + 40 * 3600, -0.11), (start + 7 * 86400, -3.0)]],
                end="au tick −300,0 %",
                bounded=True,
                future=True,
            ),  # fmt: skip
        ],
        h_lines=[
            HLine(0.0, "plancher : sous 0 %, le système tombe au tick (descend en Exploité)", True, QColor("red")),
            HLine(1.0, "cran suivant : Défendu", False, QColor("green")),
        ],
        v_lines=[(start, "tick"), (start + 7 * 86400, "tick")],
        x_range=(start - 86400, start + 7 * 86400),
        now=start + 40 * 3600,
    )
    chart.grab()
    layout = chart._layout()
    # la bande 0-10 % garde de la place : l'axe ne descend pas jusqu'à −300 %
    assert layout.y0 > -0.3 and layout.plot.height() > 100
    texts = [text for text, _rect in chart.drawn]
    assert "au tick −300,0 % ↓" in texts and "maintenant" in texts
    rects = [rect for _text, rect in chart.drawn]
    assert not any(a.intersects(b) for i, a in enumerate(rects) for b in rects[i + 1 :])
    assert all(rect.top() >= layout.plot.top() - 1 for rect in rects)  # jamais au-dessus du cadre, sur la légende
    app.processEvents()


def test_the_gauge_labels_read_left_to_right_under_their_marks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lumen Vale : début 6,2 %, maintenant 8,0 %, au tick 9,8 % — trois repères serrés. « maintenant » sous son
    triangle, les autres dans l'ordre de leurs repères, jamais « au tick » sous le triangle de la position."""
    from PySide6.QtWidgets import QApplication

    from emerit.app.track_qt import PowerplayGauge

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    view = {
        "state": "Défendu", "upper": None, "lower": "Consolidé", "mine": True, "start": 0.062, "after_erosion": 0.062,
        "erosion": 0.0, "undermining": 0.0001, "reinforcement": 0.018, "current": 0.080, "projected": 0.098,
        "reinforcement_cp": 18_899.0, "undermining_cp": 126.0, "erosion_cp": 0.0, "margin": 80_000.0,
        "projected_margin": 98_000.0, "outcome": "reste Défendu", "tone": "muted", "bound": False,
        "lowest_written": -0.1625,
    }  # fmt: skip
    # HIP 104026 : au tick 219,5 %, tout au bout de la jauge ; son libellé reste à droite, jamais à gauche du début
    far = {**view, "start": 1.0, "current": 1.063, "projected": 2.195, "undermining": 0.012, "reinforcement": 0.23}
    for compact, shown in ((False, view), (True, view), (False, far)):
        gauge = PowerplayGauge(compact=compact)
        gauge.resize(800 if not compact else 520, gauge.sizeHint().height())  # la police des tests est plus large
        gauge.set_view(shown)
        gauge.grab()
        placed = gauge.placed
        order = [key for key, _x, _start, _end in sorted(placed, key=lambda item: item[2])]
        marks = [key for key, _x, _start, _end in sorted(placed, key=lambda item: item[1])]
        assert order == marks and "now" in order and "tick" in order, (compact, placed)
        now = next(item for item in placed if item[0] == "now")
        assert now[2] <= now[1] <= now[3]  # sous son triangle
        assert not any(
            a[3] > b[2]
            for a, b in zip(sorted(placed, key=lambda i: i[2]), sorted(placed, key=lambda i: i[2])[1:], strict=False)
        )
    app.processEvents()


def test_the_sheet_puts_its_charts_beside_the_text_on_a_wide_page(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import QElapsedTimer, Qt
    from PySide6.QtTest import QTest

    from emerit.app.powerplay_qt import DETAIL_CHART_MIN, DETAIL_TEXT_WIDTH

    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        window.resize(1920, 1009)
        window.show()
        window.open_system(HOME, None, facet="powerplay")  # la fiche consultée (lot B, tranche 4)
        page = window.consulted.powerplay_panel
        owner = window.consulted
        admission = QElapsedTimer()
        admission.start()
        while (
            owner._loading is not None
            or owner.guide_address != HOME
            or owner._powerplay_shown != HOME
            or owner._powerplay_pending is not None
        ) and admission.elapsed() < 2000:
            app.processEvents()
            QTest.qWait(10)
        assert (
            owner._loading is None
            and owner.guide_address == HOME
            and owner._powerplay_shown == HOME
            and owner._powerplay_pending is None
        ), (owner._loading, owner.guide_address, owner._powerplay_shown, owner._powerplay_pending)
        for _ in range(5):
            app.processEvents()
        split = page.detail_split
        assert split.orientation() == Qt.Orientation.Horizontal
        assert split.sizes()[1] >= DETAIL_TEXT_WIDTH - 2  # le texte garde de quoi montrer ses tables
        # chaque courbe garde une zone de tracé lisible : la colonne défile plutôt
        for chart in page.detail_charts()[:2]:
            assert chart.height() >= DETAIL_CHART_MIN and chart._layout().plot.height() >= 100, chart.title
        split.setSizes([800, 720])
        wide = split.sizes()
        wide_room = split.width() - split.handleWidth()
        wide_viewport = owner._guide_scroll.viewport().width()
        wide_scrollbar = owner._guide_scroll.verticalScrollBar().isVisible()
        assert sum(wide) == wide_room > 0
        window.resize(1520, 793)
        for _ in range(5):
            app.processEvents()
        assert split.orientation() == Qt.Orientation.Vertical
        window.resize(1920, 1009)
        for _ in range(5):
            app.processEvents()
        returned = split.sizes()
        returned_room = split.width() - split.handleWidth()
        geometry = (
            wide,
            returned,
            wide_room,
            returned_room,
            wide_viewport,
            owner._guide_scroll.viewport().width(),
            wide_scrollbar,
            owner._guide_scroll.verticalScrollBar().isVisible(),
        )
        assert split.orientation() == Qt.Orientation.Horizontal, geometry
        assert Qt.Orientation.Horizontal in page._detail_states, geometry
        assert returned[1] == wide[1], geometry
        assert returned[0] == wide[0] + returned_room - wide_room, geometry
        assert sum(returned) == returned_room > 0, geometry
        for chart in page.detail_charts()[:2]:
            assert chart.height() >= DETAIL_CHART_MIN and chart._layout().plot.height() >= 100, chart.title
        window.hide()
    finally:
        _close(app, engine, window)


def test_the_here_banner_shows_the_gauge_and_the_recap_your_share(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.app import theme

    app, engine, window = _window(settings, monkeypatch)
    try:
        window.here.guide_address = LHS
        window.here.refresh_here(force=True)
        assert not window.here.here_gauge.isHidden() and not window.here.here_pp_line.isHidden()
        assert window.here.here_pp_line.text().startswith(
            "Powerplay ici (relevé il y a 6 h) : Exploité, Li Yong-Rui · au tick"
        )
        assert theme.color("ok") in window.here.here_pp_line.styleSheet()  # une autre puissance tombe
        assert any(label.startswith("au tick −") for label in window.here.here_gauge.labels())
        assert "ta part du cycle ici, estimée : 23 % de la déstabilisation" in window.here.here_lines.text()
        window.here.guide_address = 999_999  # hors de la table des systèmes : ni ligne ni jauge
        window.here.refresh_here(force=True)
        assert window.here.here_gauge.isHidden() and window.here.here_pp_line.isHidden()
    finally:
        _close(app, engine, window)


def test_the_recap_screen_has_a_share_column_and_the_shares_in_its_head(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import Qt

    from emerit.app import present as present_module

    app, engine, window = _window(settings, monkeypatch)
    try:
        squad = window.squad_page
        squad.set_period("tick")
        squad.refresh(force=True)
        index = present_module.SHARE_COLUMN_INDEX
        header = squad.table.horizontalHeaderItem(index)
        assert header.text() == "Ta part" and header.toolTip().startswith("Ta part du compteur")
        # chaque en-tête a son aide (lot B, tranche 2 : elle disait le nom seul)
        assert (
            squad.table.horizontalHeaderItem(3).toolTip()
            == "Tes mérites de renforcement dans ce système sur la période."
        )
        cells = {squad.table.item(row, 0).text(): squad.table.item(row, index) for row in range(squad.table.rowCount())}
        assert cells["Pressé"].text() == "200 % de la déstabilisation ⚠ au-delà du compteur relevé"
        assert "au-delà de 100 %" in cells["Pressé"].toolTip()
        assert not cells["Pressé"].textAlignment() & Qt.AlignmentFlag.AlignRight  # un texte, aligné à gauche
        # `fit.rich` tient les milliers d'un bloc, et « ≈ » collé au nombre qui le suit
        head = squad.card_merits.lines.text().replace("≈ ", "≈ ").replace(" ", " ")
        assert _thin("ta déstabilisation : ≈ 27 101 PC, 25 % de la déstabilisation relevée") in head
        merits = squad.card_merits.lines.text().replace("≈ ", "≈ ").replace(" ", " ")
        assert _thin("ton renforcement : ≈ 1 500 PC, 20 % du renforcement relevé") in merits
        # la tuile dit que ses parts sont une estimation, et le taux appliqué
        assert "à l'entier inférieur (mesuré)" in squad.card_merits.toolTip()
        assert "Ta part :" in squad.note.text()
    finally:
        _close(app, engine, window)


def test_the_new_window_modules_write_no_colour_literal() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "emerit" / "app"
    literal = re.compile(
        r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|QColor\(\s*\d|Qt\.GlobalColor\.(?!transparent)|QColor\(\s*\"[a-z]"
    )
    for name in ("charts_qt.py", "track_qt.py", "track_view.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert not literal.search(text), (name, literal.search(text))


def _linear(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _lab(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    r, g, b = rgb
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116

    return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))


def _de2000(first: tuple[float, float, float], second: tuple[float, float, float]) -> float:
    """CIEDE2000 entre deux couleurs Lab (Sharma, Wu, Dalal 2005)."""
    (l1, a1, b1), (l2, a2, b2) = first, second
    c1, c2 = math.hypot(a1, b1), math.hypot(a2, b2)
    mean = (c1 + c2) / 2
    g = 0.5 * (1 - math.sqrt(mean**7 / (mean**7 + 25**7)))
    a1, a2 = a1 * (1 + g), a2 * (1 + g)
    c1, c2 = math.hypot(a1, b1), math.hypot(a2, b2)
    h1 = math.degrees(math.atan2(b1, a1)) % 360
    h2 = math.degrees(math.atan2(b2, a2)) % 360
    dl, dc = l2 - l1, c2 - c1
    dh = 0.0 if c1 * c2 == 0 else (h2 - h1 if abs(h2 - h1) <= 180 else h2 - h1 - 360 * math.copysign(1, h2 - h1))
    dh_big = 2 * math.sqrt(c1 * c2) * math.sin(math.radians(dh / 2))
    lm, cm = (l1 + l2) / 2, (c1 + c2) / 2
    if c1 * c2 == 0:
        hm = h1 + h2
    elif abs(h1 - h2) <= 180:
        hm = (h1 + h2) / 2
    else:
        hm = (h1 + h2 + 360) / 2 if h1 + h2 < 360 else (h1 + h2 - 360) / 2
    t = (
        1
        - 0.17 * math.cos(math.radians(hm - 30))
        + 0.24 * math.cos(math.radians(2 * hm))
        + 0.32 * math.cos(math.radians(3 * hm + 6))
        - 0.20 * math.cos(math.radians(4 * hm - 63))
    )
    sl = 1 + 0.015 * (lm - 50) ** 2 / math.sqrt(20 + (lm - 50) ** 2)
    sc, sh = 1 + 0.045 * cm, 1 + 0.015 * cm * t
    rt = -2 * math.sqrt(cm**7 / (cm**7 + 25**7)) * math.sin(math.radians(60 * math.exp(-(((hm - 275) / 25) ** 2))))
    return math.sqrt((dl / sl) ** 2 + (dc / sc) ** 2 + (dh_big / sh) ** 2 + rt * (dc / sc) * (dh_big / sh))


# simulation d'une vision dichromate, sévérité 1 (Machado, Oliveira, Fernandes 2009), en RGB linéaire
DICHROMACY = {
    "normal": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "deutéranopie": ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413), (-0.011820, 0.042940, 0.968881)),
    "protanopie": ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216), (-0.003882, -0.048116, 1.051998)),
}


def _seen(color: str, vision: str) -> tuple[float, float, float]:
    rgb = [_linear(int(color[i : i + 2], 16) / 255) for i in (1, 3, 5)]
    matrix = DICHROMACY[vision]
    mixed = [min(1.0, max(0.0, sum(row[k] * rgb[k] for k in range(3)))) for row in matrix]
    return _lab((mixed[0], mixed[1], mixed[2]))


def test_the_palette_keeps_your_part_apart_from_the_ticks_for_a_colour_blind_reader() -> None:
    """Les traits du tick avaient presque la couleur de « Toi » (ΔE00 1,3 en deutéranopie, relecture du 29/09/2026) :
    un neutre, désormais ; ta part, la déstabilisation et le renforcement restent distincts deux à deux, en clair comme en sombre."""
    from emerit.app import theme

    for palette in (theme.LIGHT, theme.DARK):
        for name in ("ally", "rival", "undermine", "followed"):
            assert getattr(theme.LIGHT, name) != getattr(theme.DARK, name)  # déclinée pour chaque fond
        pairs = [("followed", "chart_tick"), ("followed", "undermine"), ("followed", "rival"), ("undermine", "ally")]
        for first, second in pairs:
            for vision in DICHROMACY:
                distance = _de2000(_seen(getattr(palette, first), vision), _seen(getattr(palette, second), vision))
                assert distance >= 10, (first, second, vision, round(distance, 1))


# --- un majorant se dit « au plus » partout, la jauge dit son rythme (points 2 à 4, 29/09/2026) ---------------------


def _spaces(text: str) -> str:
    """Les espaces fines insécables d'Emerit (milliers, avant « % ») en espaces ordinaires, pour comparer."""
    return text.replace("\u202f", " ").replace("\xa0", " ")


def _bound_alone(settings: Settings) -> Any:
    """Un Défendu d'Arissa écrit au plus bas (−16,26 %), sans relevé du cycle pour le recalculer : un majorant."""
    conn = _prepare(settings)
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, 402, "Bastion seul", 6.0, state="Stronghold", power=ALD, progress=_wrapped("Stronghold", -0.1626),
            reinforcement=0, undermining=400_000, at=iso_utc(START + timedelta(hours=30)))  # fmt: skip
    conn.execute("COMMIT")
    return conn


def test_a_bound_margin_says_at_most_on_cards_pages_discord_the_terminal_and_the_box(settings: Settings) -> None:
    """HR 2204 disait « Marge −350 000 pts (-100,0 % de la bande) » sans « au plus » : sa progression écrite au plus
    bas, sans relevé pour la recalculer, n'est qu'un majorant. La carte, la page de la puissance, Discord, le terminal,
    l'encadré, le bandeau Ici et la courbe le disent, et l'effort tiré d'un majorant se dit « au moins »."""
    from emerit import share

    conn = _bound_alone(settings)
    prefs = _prefs()
    view = strategy.build(conn, RULES, prefs, NOW)
    card = french(next(c for s in view["sections"] for c in s["cards"] if c["address"] == 402))
    metrics = {label: _spaces(value) for label, value in card["metrics"]}
    # le signe moins de la marge, jamais un trait d'union devant le pourcentage
    assert metrics["Marge"] == "au plus −162 600 pts (au plus −16,3 % de la bande)"
    assert metrics["Au tick"].startswith("au plus −") and metrics["Renforcement utile"].startswith("au moins ")
    assert any(_spaces(reason).startswith("Sous son plancher d'au moins 162 600 pts") for reason in card["reasons"])
    page = french(strategy.table(conn, RULES, prefs, "power", NOW))
    row = next(r for r in page["rows"] if r["address"] == 402)
    assert _spaces(row["cells"][2][0]) == "au plus −162 600" and _spaces(row["cells"][3][0]) == "au plus −16,3 %"
    assert row["cells"][7][0].startswith("au plus −")
    tick = french(strategy.table(conn, RULES, prefs, "tick", NOW))
    row = next(r for r in tick["rows"] if r["address"] == 402)
    assert _spaces(row["cells"][4][0]) == "au plus −16,3 %" and row["cells"][5][0].startswith("au plus −")
    assert "au plus −162 600 pts" in _spaces(strategy.text_report(view))
    digest = share.digest(view, "powerplay", NOW, lang=share.FRENCH)
    assert "au plus −162 600 pts" in _spaces(json.dumps(digest, ensure_ascii=False))
    # l'encadré, la jauge, la courbe et le bandeau de l'écran Ici
    data = strategy.detail(conn, RULES, prefs, 402, NOW, view=view)
    text = _text(track_view.track_box(data, my_power=ALD)["lines"])
    tick_line = next(line for line in text.splitlines() if line.startswith("Au tick"))
    assert "marge au plus −" in tick_line and "position au plus −200,3 % → descend en Consolidé" in _spaces(tick_line)
    gauge = track_view.gauge_view(data, my_power=ALD)
    assert gauge is not None and "Au tick, au rythme des 24 h : au plus −" in gauge["tip"]
    assert "majorant" in gauge["tip"] and "Emerit la recalcule" not in gauge["tip"]
    end = next(s for s in track_view.progress_chart(data)["series"] if s["key"] == "projection")["end"]
    assert end.startswith("au tick au plus −")
    here = track_view.here_line(strategy.system_gauge(conn, RULES, prefs, 402, NOW), my_power=ALD)
    assert here is not None and "au tick au plus −" in here["text"]
    conn.close()


def test_the_gauge_tip_says_the_pace_it_projects_at() -> None:
    """« au rythme de la fenêtre » ou « du cycle » selon la lecture (`pace_source`) : une fenêtre qui remonte jusqu'au
    tick est la moyenne du cycle ; sous le plus bas écrit, recalculée ou majorant, jamais les deux à la fois."""
    view = {
        "state": "Exploité", "upper": "Consolidé", "lower": "inoccupé", "start": 0.12, "erosion_cp": 0.0,
        "undermining_cp": 40_000.0, "reinforcement_cp": 1_000.0, "current": 0.0086, "margin": 3_000.0,
        "projected": -0.05, "outcome": "redevient inoccupé", "lowest_written": -1.0, "bound": False,
        "pace_source": "24 h",
    }  # fmt: skip
    assert "Au tick, au rythme des 24 h : −5,0 % (redevient inoccupé)." in track_view.gauge_tip(view)
    cycle = track_view.gauge_tip({**view, "pace_source": "cycle"})
    assert "Au tick, au rythme du cycle : −5,0 % (redevient inoccupé)." in cycle and "fenêtre" not in cycle
    low = {**view, "current": -1.0, "projected": -1.2}
    assert "Emerit la recalcule depuis les compteurs" in track_view.gauge_tip(low)
    bound = track_view.gauge_tip({**low, "bound": True})
    assert "au plus −120,0" in bound and "majorant" in bound and "Emerit la recalcule" not in bound


def test_the_tick_label_stays_at_the_edge_with_an_arrow_when_the_projection_is_far_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HR 2204 (Exploité, écrit à −100 % sans relevé pour le recalculer) se projette à −1 718,6 % : « maintenant »
    occupe le bord gauche, et le libellé « au tick » se taisait. Il reste, de l'autre côté de « maintenant », sa flèche
    disant de quel côté il sort, « au plus » puisque c'est un majorant."""
    from PySide6.QtWidgets import QApplication

    from emerit.app.track_qt import PowerplayGauge

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    view = {
        "state": "Exploité", "upper": "Consolidé", "lower": "inoccupé", "mine": False, "start": 0.05,
        "after_erosion": 0.05, "erosion": 0.0, "undermining": 1.05, "reinforcement": 0.0, "current": -1.0,
        "projected": -17.186, "reinforcement_cp": 0.0, "undermining_cp": 367_500.0, "erosion_cp": 0.0,
        "margin": -350_000.0, "projected_margin": -6_015_100.0, "outcome": "redevient inoccupé", "tone": "ok",
        "bound": True, "lowest_written": -1.0,
    }  # fmt: skip
    # la police des tests est plus large que Segoe UI 9 : la jauge compacte à 640 px (520 px suffisent avec les polices
    # de Windows), la jauge complète étroite (420 px) où « début » cède sa place, voire où « au tick » monte d'une ligne
    for compact, width in ((False, 800), (True, 640), (False, 420)):
        gauge = PowerplayGauge(compact=compact)
        gauge.resize(width, gauge.sizeHint().height())
        gauge.set_view(view)
        gauge.grab()
        words = gauge.labels()
        assert f"◂ au tick au plus {track_view.pct(-17.186)}" in words
        assert f"progression relevée au plus {track_view.pct(-1.0)}" in words
        placed = {key: (x, start, end) for key, x, start, end in gauge.placed}
        assert "now" in placed and ("tick" in placed or "tick" in gauge.raised), (compact, width, gauge.placed)
        if "tick" in placed:
            assert placed["tick"][1] >= placed["now"][2]  # après « maintenant », qui tient le bord
            assert placed["tick"][2] <= width  # jamais hors de la jauge
    app.processEvents()


def test_the_box_help_reads_the_rate_from_the_rules(settings: Settings) -> None:
    """« ÷ 4,6 » n'est plus écrit en dur dans l'infobulle de l'encadré : elle dit le taux des règles."""
    conn, data = _detail(settings, LHS)
    assert "(en déstabilisation, la partie entière de chaque gain ÷ 4,6, mesuré)" in track_view.track_box(data)["tip"]
    changed = {**data, "track": {**data["track"], "rates": {**data["track"]["rates"], "undermining": 5.06}}}
    assert "chaque gain ÷ 5,06, mesuré" in track_view.track_box(changed)["tip"]
    assert "avantage d'escadron" in track_view.track_box(data)["tip"]
    conn.close()


def test_the_recap_cells_and_the_strategy_bar_speak_english(settings: Settings) -> None:
    """Point 9 : « ★ Cible d'escadron », « Ta puissance », « Exploité de Li Yong-Rui » dans le Bilan, « toutes » et
    « partout » dans la barre de Stratégie restaient en français dans l'interface anglaise. Discord garde le français."""
    from emerit import i18n, share
    from emerit.app import strategy_qt

    conn = _prepare(settings)
    data = contribution.load(conn, RULES, power=ALD, faction=VALE, squad=(LHS,), period="tick", now=NOW)
    try:
        i18n.install("en")
        terms.install(terms.resolve(None, i18n.current()))  # comme la fenêtre : les termes suivent l'interface
        rows = {row["cells"][0][0]: row["cells"] for row in present.activity_rows(data)}
        assert rows["★ Aster 42"][1][0] == "★ Squadron target" and rows["★ Aster 42"][2][0] == "Exploited, Li Yong-Rui"
        assert rows["Maison"][1][0] == "Your power" and rows["Maison"][2][0] == "Fortified, Arissa Lavigny-Duval"
        assert rows["Vide"][2][0] == "unoccupied"
        assert strategy_qt.radius_label(None) == "everywhere" and strategy_qt.radius_label(50.0) == "50 LY"
        assert i18n.tr(strategy_qt.ALL_POWERS_WORDS) == "all"
        assert i18n.tr(strategy_qt.POWERS_COUNT_WORDS).format(3) == "3 powers"
    finally:
        i18n.install("fr")
    # Discord garde les termes du client français, même quand ceux de l'affichage sont anglais
    assert share.where_text({"state": "Fortified", "power": ALD}, lang="fr") == "Consolidé d'Arissa Lavigny-Duval"
    assert share.where_text({"state": "Exploited", "power": LYR}, lang="fr") == "Exploité de Li Yong-Rui"
    terms.install("fr")
    assert strategy_qt.radius_label(None) == "partout" and strategy_qt.radius_label(100.0) == "100 AL"
    conn.close()
