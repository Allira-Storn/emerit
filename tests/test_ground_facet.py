# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Surface mining integration tests with a synthetic journal."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest

from emerit import ground, guide
from emerit.app import ground_qt, guide_qt, present, theme
from emerit.i18n import tr
from emerit.journal.status import SurfaceStatus
from emerit.storage import db, repo
from tests.conftest import commodity
from tests.test_ground_survey import (
    BODY,
    BODY_ID,
    CENTER,
    NOTED,
    RADIUS,
    RULES,
    SYSTEM,
    SYSTEM_NAME,
    _at,
    _harvests,
    _offset,
    _stamp,
)
from tests.test_here_screen import window  # noqa: F401
from tests.test_message_lang import ACCENTED, DECIMAL_COMMA, FRENCH_WORDS

NUMBER, DEPOSITS, HARVESTS = ground_qt.NUMBER_COLUMN, ground_qt.DEPOSITS_COLUMN, ground_qt.HARVESTS_COLUMN
DISTANCE = ground_qt.DISTANCE_COLUMN
FAR = _offset(CENTER, 2000.0, 0.0)  # le second groupe de récoltes, à 2 km du gisement A
SCANNED = _offset(CENTER, -1500.0, 0.0)  # un gisement noté au scanner du Rhino
FIVE = _offset(NOTED, -5000.0, 0.0)  # l'emplacement n° 5, à 5 km à l'ouest


def _survey(window: Any) -> dict[str, int]:  # noqa: F811
    conn = db.connect(window.engine.settings.db_path)
    try:
        repo.upsert_body(
            conn, SYSTEM, SYSTEM_NAME, BODY_ID, BODY, "Rocky body", "rocky", True, 1200.0, 0.12, "2026-07-06T12:40:00Z",
            "journal",
        )  # fmt: skip
        repo.upsert_body_mining_locations(
            conn, SYSTEM, SYSTEM_NAME, BODY_ID, BODY, 19, "2026-07-06T12:41:00Z", "journal"
        )
        harvests = _harvests()
        spot = repo.save_ground_spot(
            conn, None, SYSTEM, BODY, 17, *harvests[0][0], "[]", None, None, "2026-07-06T13:11:00Z", "auto"
        )
        repo.save_ground_spot(conn, None, SYSTEM, BODY, 5, *FIVE, "[]", None, None, "2026-07-05T21:00:00Z")
        conn.execute(
            "INSERT INTO ground_sorties (launched_at, system_address, body_name, number, ended_at, spot_id)"
            " VALUES ('2026-07-06T13:03:16Z', ?, ?, 17, '2026-07-06T14:20:00Z', ?)",
            (SYSTEM, BODY, spot),
        )
        moment = _at(13, 11, 0)
        for position, tonnes in harvests:
            repo.insert_ground_sample(
                conn, _stamp(moment), "harvest", SYSTEM, BODY, *position, 0.0, 90.0, RADIUS, "srv", "iridium", tonnes
            )
            moment += timedelta(seconds=64)
        for minute, east in ((0, 0.0), (3, 40.0), (6, 0.0)):
            repo.insert_ground_sample(
                conn, _stamp(_at(14, minute)), "harvest", SYSTEM, BODY, *_offset(FAR, east, 0.0), 0.0, 90.0, RADIUS,
                "srv", "iridium", 11,
            )  # fmt: skip
        scanned = repo.save_ground_deposit(
            conn, None, SYSTEM, BODY, None, *SCANNED, "iridium", None, None, "2026-07-06T14:02:00Z"
        )
        for minute, position in (
            (1, _offset(CENTER, 0.0, 800.0)),
            (3, _offset(SCANNED, 60.0, 0.0)),
            (4, _offset(CENTER, 0.0, 40.0)),
        ):
            repo.insert_ground_capture(conn, _stamp(_at(14, minute)), SYSTEM, BODY, *position, RADIUS)
        conn.commit()
    finally:
        conn.close()
    return {"spot": spot, "scanned": scanned}


def test_prospecting_hint_updates_only_the_affected_open_survey(window: Any) -> None:  # noqa: F811
    from contextlib import closing

    from PySide6.QtWidgets import QApplication

    from tests.test_body_volcanism import ADDRESS, FSS, SCAN_MESSAGE, SIGNAL, apply
    from tests.test_body_volcanism import SYSTEM as name

    settings = window.engine.settings
    with closing(db.connect(settings.db_path)) as conn:
        apply(conn, settings, SCAN_MESSAGE, FSS)
        window.show()
        window.open_system(ADDRESS, name, facet="ground")
        panel = window.consulted.ground_panel
        assert "Piste" in panel.bodies.tabText(0)
        assert "présence à confirmer" in panel.summary.text()
        assert "Dunn Actual" in panel.summary.toolTip() and "122" in panel.summary.toolTip()
        previous = panel._data_version
        window.engine._eddn_body_committed(ADDRESS + 1)
        window.refresh_periodic()
        QApplication.processEvents()
        assert panel._data_version == previous
        apply(conn, settings, dict(SCAN_MESSAGE, timestamp=SIGNAL, Volcanism=""))
        window.engine._eddn_body_committed(ADDRESS)
        window.refresh_periodic()
        QApplication.processEvents()
        assert panel._data_version > previous
        assert "Piste" not in panel.bodies.tabText(0)
        assert "Dunn Actual" not in panel.summary.toolTip()
        assert "Volcanisme" in panel.summary.text() and "Aucun" in panel.summary.text()


def _written(window: Any) -> None:  # noqa: F811
    from PySide6.QtWidgets import QApplication

    assert window.engine.flush_writes(10)
    for _ in range(5):
        QApplication.processEvents()


def _open(window: Any, reading: SurfaceStatus | None) -> Any:  # noqa: F811
    window.engine.clock = lambda: guide.moment(reading.at) if reading is not None else _at(14, 30)
    window.engine.surface_status = lambda: reading
    panel = window.consulted.ground_panel
    # An explicit cold reset must also discard the previous synthetic presentation.
    if panel.address is None and panel.data is None and panel._cache_key is not None:
        window.sheet_cache.discard(panel._cache_key)
    window.open_system(SYSTEM, SYSTEM_NAME, facet="ground")
    panel = window.consulted.ground_panel
    panel._open_form()  # These legacy cases exercise entry controls, not the initial folded context.
    return panel


def _column(panel: Any, column: int) -> list[str]:
    return [
        panel.table.item(r, column).text() for r in range(panel.table.rowCount()) if not panel._entry(r).get("proposed")
    ]


def _location_row(panel: Any, number: int) -> int:
    return next(r for r, (entry, child) in enumerate(panel.lines) if entry.get("number") == number and child is None)


def _row(panel: Any, text: str) -> int:
    return next(r for r in range(panel.table.rowCount()) if panel.table.item(r, DEPOSITS).text().startswith(text))


def _a_gap(position: tuple[float, float]) -> str:
    """La distance d'un point au centre du gisement A (la moyenne de ses 39 récoltes), comme la facette l'écrit."""
    centre = ground.centroid([ground.Sample("", BODY, *p, "iridium", t, RADIUS) for p, t in _harvests()])
    return present.distance_text(ground.distance_m(*position, *centre, RADIUS))


def _status(position: tuple[float, float], vehicle: str = "srv") -> SurfaceStatus:
    return SurfaceStatus("2026-07-06T14:30:00Z", BODY, position[0], position[1], 0.0, 90.0, RADIUS, vehicle)


def test_the_facet_says_the_body_and_folds_a_spot_on_its_deposits(window: Any) -> None:  # noqa: F811
    """L'en-tête du corps : ses 19 emplacements, deux notés, un visité, les minerais vus (l'iridium), puis ceux que son
    type admet ; la ligne de l'emplacement 17 se déplie sur ses gisements A, B (tes récoltes, le second à 2 km) et C
    (noté au scanner), une ligne chacun ; ses trois captures restent en tête, repliée ou non, en couleur
    d'avertissement ; le tri range les emplacements, chacun suivi des siens."""
    _survey(window)
    panel = _open(window, None)
    assert panel.bodies.tabText(0) == "Cedar Reach 3 · 2 notés · 19 annoncés"
    summary = panel.summary.text()
    assert summary.startswith("Cedar Reach 3 · 19 emplacements · 2 notés · 1 visité · <b>minerais vus : Iridium</b>")
    # les possibles du meilleur potentiel au moins bon (décision 25, D236) : aucune station du système ne les achète
    # ici, donc au prix moyen galactique (D232 ; sans prix relevé dans cette base, celui de la table mesurée des prix
    # par état), dit avec chacun
    means = RULES.state_prices.means
    rocky = [c for c in RULES.planetary if "rocky" in RULES.planetary[c] and c != "iridium"]
    ranked = sorted(rocky, key=lambda c: (-means.get(c, 0), commodity(c).casefold()))
    assert [commodity(c) for c in ranked[:3]] == ["Alexandrite", "Monazite", commodity("grandidierite")]
    first = ["Alexandrite (≈\xa0205 k cr)", "Monazite (≈\xa0195 k cr)", f"{commodity('grandidierite')} (≈\xa0185 k cr)"]
    assert f"possibles (rocheux) : {', '.join(first)}, " in summary
    assert f"{len(ranked) - 3}&nbsp;autres&nbsp;▸" in summary and 'href="possible"' in summary
    tip = panel.summary.toolTip().split("\n")[-1]
    assert "qu'aucune station du système n'achète : Alexandrite (≈ 205 k cr), Monazite (≈ 195 k cr)" in tip
    assert "Iridium" not in tip and tip.endswith(f"{commodity('copper')} (≈ 631 cr)")
    # repliée : l'emplacement 5, le 17 et ses trois captures, rien d'autre
    assert _column(panel, NUMBER) == ["5", "▸ 17", "", "", ""]
    assert _column(panel, DEPOSITS)[2:] == [
        "capture F10 à qualifier",
        "capture F10 · à 60 m de C",
        "F10 · Iridium → A",
    ]
    warn = theme.color("warn")
    assert panel.table.item(_row(panel, "capture F10 à qualifier"), DEPOSITS).foreground().color().name() == warn
    # six foreuses au plus à la fois, celles du Rhino : deux d'entre elles parties au gisement B, la récolte isolée
    # n'en était pas une (D231)
    assert _column(panel, HARVESTS)[1] == "42 récoltes · 371 t · 6 foreuses"
    # en infobulle de ses récoltes, les foreuses actives de chacun de ses gisements (D242)
    assert panel.table.item(_location_row(panel, 17), HARVESTS).toolTip() == (
        "Au plus 6 foreuses au travail en même temps à cet emplacement ; par gisement : A 6, B 2"
    )
    # un clic sur « ▸ 17 » : ses gisements, une ligne chacun, dans l'ordre où tu les as vus ; chacun ses foreuses
    # actives (D242), ses récoltes et ses tonnes
    panel._cell_clicked(_location_row(panel, 17), NUMBER)
    assert _column(panel, NUMBER)[:2] == ["5", "▾ 17"]
    assert (
        panel.table.item(_location_row(panel, 17), HARVESTS).toolTip() == ""
    )  # dépliée : les lignes de ses gisements le disent
    assert _column(panel, DEPOSITS)[5:] == [
        "· A : Iridium · 6 foreuses",
        "· B : Iridium · 2 foreuses",
        "· C : Iridium · saisi",
    ]
    assert _column(panel, HARVESTS)[5:] == ["39 récoltes · 338 t", "3 récoltes · 33 t", "-"]
    a_tip, b_tip = (
        panel.table.item(_row(panel, text), DEPOSITS).toolTip().split("\n") for text in ("· A : ", "· B : ")
    )
    assert a_tip[0].startswith("Un gisement de tes récoltes : celles à moins de 150 m de son centre")
    assert a_tip[0].endswith("Double-clic : le noter (son état, ta note).")
    assert a_tip[1] == "Foreuses actives : 6 y ont travaillé en même temps (le 06/07/2026), toutes celles du Rhino."
    assert b_tip[1] == (
        "Foreuses actives : 2 au plus y ont travaillé en même temps (le 06/07/2026) ; ce gisement en prend au moins"
        " autant."
    )
    assert (
        panel.table.item(_row(panel, "· C : "), DEPOSITS).toolTip() == ""
    )  # noté au scanner, sans récolte : rien à en dire
    # le tri sur la distance (tu es à 100 m du gisement A) : le 17 d'abord, ses gisements à sa suite
    panel.engine.surface_status = lambda: _status(_offset(CENTER, 100.0, 0.0))
    panel.sort_by(DISTANCE)
    assert _column(panel, NUMBER)[0] == "▾ 17" and _column(panel, NUMBER)[-1] == "5"
    assert _column(panel, DEPOSITS)[4:7] == [
        "· A : Iridium · 6 foreuses",
        "· B : Iridium · 2 foreuses",
        "· C : Iridium · saisi",
    ]
    panel.sort_by(DISTANCE)  # dans l'autre sens : le 5 d'abord, le 17 toujours suivi des siens
    assert _column(panel, NUMBER)[:2] == ["5", "▾ 17"] and _column(panel, DEPOSITS)[-1].startswith("· C : ")
    # ➤ sur le gisement B : le guidage mène à ce gisement précis
    panel._cell_clicked(_row(panel, "· B : "), ground_qt.GO_COLUMN)
    step = window.engine.route().current_step
    assert step is not None and step.kind == "deposit" and (step.number, step.label) == (17, "B")
    assert window.guide.bar.step.text() == "Gisement 17 B · Cedar Reach 3"
    assert step.arrival_m == guide.ARRIVAL_HARVEST_M
    window.guide.close_mini()


def test_a_capture_is_qualified_from_the_ordered_list_of_ores(window: Any) -> None:  # noqa: F811
    """Un clic sur une capture : la saisie d'un gisement, son minerai à choisir dans une liste qui propose d'abord ceux
    vus sur ce corps, puis ceux que son type admet, puis les autres ; enregistrée, elle garde sa source et sa position,
    rangée à l'emplacement de sa sortie ; son minerai devient vu."""
    ids = _survey(window)
    panel = _open(window, None)
    panel._cell_clicked(_row(panel, "capture F10 à qualifier"), DEPOSITS)
    assert panel.form_mode == "deposit" and panel.title.text() == "Capture F10 à qualifier, emplacement 17"
    assert panel.number_pair.isHidden() and panel.add_button.isHidden() and panel.proposal_box.isHidden()
    items = [panel.commodity.itemText(i) for i in range(panel.commodity.count())]
    # Seen first, then a separator; entry choices follow names while keeping their price decoration.
    assert items[0].startswith("Iridium — ≈") and items[0].endswith("/t, moyenne galactique") and items[1] == ""
    rocky = [label.split(" — ")[0] for label in items[2 : items.index("", 2)]]
    assert rocky[0] == "Alexandrite"
    assert rocky.index(commodity("grandidierite")) < rocky.index("Monazite")
    assert "Tritium" not in rocky and "Tritium" in [label.split(" — ")[0] for label in items[items.index("", 2) :]]
    panel.commodity.setEditText("Alexandrite")
    panel.save()
    _written(window)
    conn = db.connect_readonly(window.engine.settings.db_path)
    try:
        row = conn.execute("SELECT * FROM ground_deposits WHERE commodity = 'alexandrite'").fetchone()
    finally:
        conn.close()
    # sa taille ne se note plus (D242) : la colonne reste vide
    assert row["source"] == "screenshot" and row["size"] is None and row["spot_id"] == ids["spot"]
    assert row["created_at"] == "2026-07-06T14:01:00Z"
    assert "minerais vus : Alexandrite, Iridium" in panel.summary.text()  # du plus cher au moins cher (D232)
    # qualifiée, sa ligne s'est dépliée sur elle, choisie, et la barre d'état le dit (D237)
    assert _column(panel, NUMBER)[1] == "▾ 17"
    assert panel.table.item(panel.table.currentRow(), DEPOSITS).text() == "· D : Alexandrite · capture"
    assert "gisement ajouté à l'emplacement 17, à " in panel.message.text()
    # qualifiée, la capture de 14:01 prend la lettre libre suivante : le gisement noté à 14:02 garde son C, que tu avais
    # vu (D232 ; D229 le décalait en D)
    assert _column(panel, DEPOSITS)[4:] == [
        "· A : Iridium · 6 foreuses",
        "· B : Iridium · 2 foreuses",
        "· C : Iridium · saisi",
        "· D : Alexandrite · capture",
    ]
    conn = db.connect_readonly(window.engine.settings.db_path)
    try:
        given = [(r["home"], r["letter"], r["anchor"]) for r in repo.ground_letters(conn, SYSTEM, BODY)]
    finally:
        conn.close()
    home = f"spot:{ids['spot']}"
    assert sorted(given) == [
        (home, "A", "harvest:2026-07-06T13:11:00Z"),
        (home, "B", "harvest:2026-07-06T14:00:00Z"),
        (home, "C", f"deposit:{ids['scanned']}:2026-07-06T14:02:00Z"),
        (home, "D", f"deposit:{row['id']}:2026-07-06T14:01:00Z"),
    ]


def test_a_capture_near_a_deposit_proposes_the_update(window: Any) -> None:  # noqa: F811
    """À 60 m d'un gisement noté : « Mettre à jour C » (il prend la position de la capture, la capture s'efface) ; à
    40 m du gisement A de tes récoltes : « C'est le même » (la capture s'efface) ; « Ajouter à part » en fait un
    gisement de plus."""
    ids = _survey(window)
    panel = _open(window, None)
    panel._cell_clicked(_row(panel, "capture F10 · à 60 m"), DEPOSITS)
    assert not panel.proposal_box.isHidden()
    assert panel.proposal_label.text() == "À 60 m du gisement C (Iridium, noté) : il prend la position de la capture ?"
    assert panel.proposal_apply.text() == "Mettre à jour C"
    panel.proposal_apply.click()
    _written(window)
    conn = db.connect_readonly(window.engine.settings.db_path)
    try:
        moved = conn.execute("SELECT latitude, longitude FROM ground_deposits WHERE id = ?", (ids["scanned"],))
        latitude, longitude = moved.fetchone()
    finally:
        conn.close()
    assert (latitude, longitude) == pytest.approx(_offset(SCANNED, 60.0, 0.0))
    assert "à 60 m" not in " ".join(_column(panel, DEPOSITS))
    near = "F10 · Iridium → A"
    panel._cell_clicked(_row(panel, near), DEPOSITS)
    same = r"Capture associée au gisement A, à 4\d m de la capture : Iridium constaté dans ses récoltes\."
    assert re.fullmatch(same, panel.proposal_label.text())
    assert panel.proposal_apply.isHidden()
    menu = panel.row_menu(_row(panel, near))
    assert [a.text() for a in menu.actions()][4:] == [
        "Modifier la capture…\tEntrée",
        "Supprimer…\tSuppr",
    ]
    panel.add_apart()
    _written(window)
    from PySide6.QtTest import QTest

    for _ in range(50):
        if not panel._pending_form:
            break
        QTest.qWait(20)
    assert not panel._pending_form
    assert not panel.proposal_box.isHidden() and panel.form_mode == "deposit"
    assert panel.proposal is None and panel._proposal_dismissed
    panel.clear_form()  # Explicitly leave the entry before inspecting this same capture afresh.
    raw = f"capture F10 · à {_a_gap(_offset(CENTER, 0.0, 40.0))}"
    panel._cell_clicked(_row(panel, raw), DEPOSITS)
    assert panel._proposal_dismissed
    panel.add_apart()  # Explicitly allow matching again; no observation is removed.
    _written(window)
    assert _row(panel, near) >= 0
    assert _column(panel, DEPOSITS).count("capture F10 à qualifier") == 1  # la lointaine attend toujours


def test_note_a_deposit_here_or_on_the_row_of_a_spot(window: Any) -> None:  # noqa: F811
    """« Noter ici » : dans le Rhino à moins de 500 m d'un emplacement, un gisement à ta position, à cet emplacement ;
    « + Gisement… » au clic droit d'un emplacement ; sans position, la saisie dit pourquoi."""
    ids = _survey(window)
    panel = _open(window, _status(_offset(CENTER, 100.0, 0.0), "ship"))
    assert not panel.new_deposit_button.isEnabled()  # No row selected and no Rhino position.
    here = _offset(_harvests()[0][0], 0.0, 120.0)
    panel.engine.surface_status = lambda: _status(here)
    panel._render()
    assert not panel.new_deposit_button.isHidden() and panel.new_deposit_button.isEnabled()
    assert panel.new_deposit_button.toolTip().startswith("Un gisement à ta position, à l'emplacement 17")
    panel.note_here()
    assert panel.title.text() == "Nouveau gisement de l'emplacement 17"
    assert panel.coordinates.text() == _coordinates(here)
    panel.commodity.setEditText("Monazite")
    panel.save()
    _written(window)
    conn = db.connect_readonly(window.engine.settings.db_path)
    try:
        row = conn.execute("SELECT * FROM ground_deposits WHERE commodity = 'monazite'").fetchone()
    finally:
        conn.close()
    # le nombre de gisements ne s'écrit plus (décision 52) : sa colonne reste en base, vide
    assert (row["source"], row["count"], row["spot_id"]) == ("scanner", None, ids["spot"])
    menu = panel.row_menu(_location_row(panel, 5))
    deposit = next(a for a in menu.actions() if a.text() == "+ Gisement…")
    assert menu.actions()[-1].text() == "Supprimer l'emplacement…\tSuppr"  # supprimer, en dernier (lot C, S-02)
    deposit.trigger()
    assert panel.title.text() == "Nouveau gisement de l'emplacement 5" and panel.form_mode == "deposit"
    assert panel.coordinates.text() == _coordinates(here)  # sur le corps : ta position, que tu changes
    panel.coordinates.clear()
    panel.commodity.setEditText("Iridium")
    panel.save()
    assert (
        panel.coordinates_field.readout.text()
        == "un gisement a besoin de sa position : « Ma position », ou ses coordonnées"
        and not panel.message.text()
    )
    panel.clear_form()
    assert panel.form_mode == "spot" and not panel.number_pair.isHidden()


def _coordinates(position: tuple[float, float]) -> str:
    from emerit.app import guide_qt

    return guide_qt.coordinates_text(*position)


def _sortie(window: Any) -> None:  # noqa: F811
    """Le suivi a vu le Rhino partir à 13:03:16 dans ce système : la sortie est en cours."""
    window.engine.live.feed_events(
        [
            {"timestamp": "2026-07-06T12:45:00Z", "event": "Location", "StarSystem": SYSTEM_NAME,
             "SystemAddress": SYSTEM, "Docked": False},
            {"timestamp": "2026-07-06T13:03:16Z", "event": "LaunchSRV", "SRVType": "mev_rhino", "ID": 1},
        ]
    )  # fmt: skip


def test_the_rig_range_is_said_live_in_the_facet_and_the_bar(window: Any) -> None:  # noqa: F811
    """Dans le Rhino, pendant la sortie : la ligne en direct dit la distance à ta foreuse la plus lointaine (celles que
    tes récoltes ont situées), « ⚠ » et en couleur d'avertissement au-delà de 3,5 km, « reviens » et en couleur de
    danger au-delà de 4,2 km (lot C, S-01 : les mots disent le niveau, la couleur le double) ; la barre de guidage la
    dit pendant un guidage, et la garde à 944 px ; un emplacement à plus de 4,5 km de tes foreuses le dit."""
    _survey(window)
    _sortie(window)
    west = _offset(CENTER, -1600.0, 0.0)  # à 3,6 km du gisement B, ta foreuse la plus lointaine
    panel = _open(window, _status(west))
    rigs = window.engine.rig_range()
    assert rigs is not None and rigs.rigs == 6 and rigs.level == "warn"  # six au plus (D231)
    line = present.rig_range_line(rigs)
    assert (
        line is not None
        and line["text"] == "⚠ Si elle est encore posée : foreuse à 3,6 km, autodestruction au-delà de 4,5 km"
    )
    assert line["text"] not in panel.live.text() and not panel.rigs_recovered.isHidden()
    # depuis quand la plus lointaine n'a pas été récoltée (D232) : la seconde foreuse du gisement B, à 40 m de la
    # première, récoltée une fois, à 14:03
    assert "(6 foreuses)" in line["tip"]
    assert "(sa dernière récolte, à 14:03 UTC)" in line["tip"]
    # l'emplacement 5, à 7 km de tes foreuses : y aller en les laissant les détruirait
    five = next(r for r in range(panel.table.rowCount()) if panel.table.item(r, NUMBER).text() == "5")
    assert panel.table.item(five, DISTANCE).foreground().color().name() == theme.color("warn")
    assert panel.table.item(five, DISTANCE).toolTip().startswith("À 7,0 km de la position supposée de foreuse")
    # la barre de guidage, pendant un guidage
    panel._cell_clicked(five, ground_qt.GO_COLUMN)
    window.guide.tick()
    bar = window.guide.bar
    assert bar.rigs.text() == "⚠ si posée : 3,6 km (4,5 km max)" and theme.color("warn") in bar.rigs.styleSheet()
    assert bar.rigs.toolTip().startswith(line["text"])
    assert "(sa dernière récolte, à 14:03 UTC)" in bar.rigs.toolTip()
    base, heading, eta = bar.widths()
    bar.resize(base + heading // 2, 30)
    bar._fit()
    assert bar.heading.isHidden() and not bar.rigs.isHidden()
    # à 4,3 km : l'alerte, ses mots et sa couleur
    farther = _offset(CENTER, -2300.0, 0.0)
    window.engine.surface_status = lambda: _status(farther)
    window.guide.tick()
    assert theme.color("danger") in bar.rigs.styleSheet() and bar.rigs.text() == "⚠ si posée, reviens (4,3 km)"
    window.guide.close_mini()


def test_the_mini_compass_says_the_rig_range_during_a_sortie(window: Any) -> None:  # noqa: F811
    """D232 : la mini-boussole, la seule surface d'Emerit vue par-dessus le jeu, dit aussi la portée de tes foreuses
    quand un guidage la tient ouverte pendant une sortie du Rhino, dans les couleurs de la barre ; elle ne s'ouvre jamais
    pour elle (sans guidage, rien), et reprend ses 88 px quand la sortie s'arrête."""
    _survey(window)
    _sortie(window)
    panel = _open(window, _status(_offset(CENTER, -1600.0, 0.0)))  # à 3,6 km de ta foreuse la plus lointaine
    window.guide.tick()
    assert window.guide.mini is None or window.guide.mini.isHidden()  # la sortie seule n'ouvre rien
    five = next(r for r in range(panel.table.rowCount()) if panel.table.item(r, NUMBER).text() == "5")
    panel._cell_clicked(five, ground_qt.GO_COLUMN)
    window.guide.tick()
    mini = window.guide.mini
    assert mini is not None and mini.isVisible() and not mini.rigs.isHidden()
    assert mini.rigs.text() == "⚠ si posée : 3,6 km (4,5 km max)" and mini.rigs.text() == window.guide.bar.rigs.text()
    assert not mini.rigs.is_elided()  # la forme courte tient dans la mini-boussole
    assert theme.color("warn") in mini.rigs.styleSheet() and "font-weight: 600" in mini.rigs.styleSheet()
    assert mini.width() == 240 and mini.height() > 88
    tip = mini.toolTip()
    assert tip.startswith("⚠ Si elle est encore posée : foreuse à 3,6 km, autodestruction au-delà de 4,5 km\n")
    assert "La plus lointaine n'a pas été récoltée depuis" in tip and tip.endswith(tr(guide_qt.MINI_TIP))
    # à 4,3 km : en danger, comme la barre
    window.engine.surface_status = lambda: _status(_offset(CENTER, -2300.0, 0.0))
    window.guide.tick()
    assert theme.color("danger") in mini.rigs.styleSheet() and mini.rigs.text() == "⚠ si posée, reviens (4,3 km)"
    assert not mini.rigs.is_elided()
    # de retour à bord : la ligne part, la boussole reprend sa taille
    window.engine.live.feed_events([{"timestamp": "2026-07-06T14:45:00Z", "event": "DockSRV", "ID": 1}])
    window.guide.tick()
    assert mini.rigs.isHidden() and mini.height() == 88 and mini.toolTip() == tr(guide_qt.MINI_TIP)
    window.guide.close_mini()


def test_note_here_beyond_the_rig_range_goes_under_a_location_to_number(window: Any) -> None:  # noqa: F811
    """D232 : dans une sortie numérotée, « Noter ici » range le gisement à l'emplacement de la sortie jusqu'à la portée
    des foreuses (4,5 km de lui) ; au-delà, la règle des 500 m, puis un emplacement « à numéroter » : là où irait une
    capture prise au même endroit. L'infobulle dit pourquoi."""
    _survey(window)
    conn = db.connect(window.engine.settings.db_path)
    conn.execute("UPDATE ground_sorties SET ended_at = NULL")  # la sortie du n° 17 est en cours
    conn.close()
    far = _offset(CENTER, 0.0, -5000.0)  # à 5 km du n° 17, à 7 km du n° 5
    panel = _open(window, _status(far))
    assert not panel.new_deposit_button.isHidden() and panel.new_deposit_button.isEnabled()
    assert panel.new_deposit_button.toolTip() == (
        "Un gisement à ta position, sous un emplacement à numéroter : l'emplacement 17 de ta sortie est à 5,0 km,"
        " au-delà de la portée de tes foreuses (4,5 km), et aucun emplacement noté n'est à moins de 500 m"
    )
    panel.note_here()
    assert panel.title.text() == "Nouveau gisement, emplacement à numéroter"
    panel.commodity.setEditText(commodity("platinum"))
    panel.save()
    _written(window)
    conn = db.connect_readonly(window.engine.settings.db_path)
    try:
        saved = conn.execute("SELECT * FROM ground_deposits WHERE commodity = 'platinum'").fetchone()
    finally:
        conn.close()
    assert saved["spot_id"] is None and (saved["latitude"], saved["longitude"]) == pytest.approx(far)
    loose = [row for row in panel.rows if row["spot"] is None]
    assert [(child["letter"], child["commodity"]) for row in loose for child in row["children"]] == [("A", "platinum")]
    # à 4 km du n° 17 : à lui
    panel.engine.surface_status = lambda: _status(_offset(CENTER, 0.0, -4000.0))
    panel._render()
    assert panel.new_deposit_button.toolTip().startswith("Un gisement à ta position, à l'emplacement 17")
    # sans sortie numérotée, loin de tout : à numéroter, sans parler de sortie
    conn = db.connect(window.engine.settings.db_path)
    conn.execute("UPDATE ground_sorties SET ended_at = '2026-07-06T14:20:00Z'")
    conn.close()
    window.engine._emit("ground", {"system_address": SYSTEM})
    _written(window)
    panel.show_system(SYSTEM, SYSTEM_NAME)
    _written(window)
    panel.engine.surface_status = lambda: _status(far)
    panel._render()
    assert panel.new_deposit_button.toolTip() == (
        "Un gisement à ta position, sous un emplacement à numéroter (aucun emplacement noté à moins de 500 m) : son"
        " minerai"
    )


def test_the_body_header_weighs_the_ores_at_the_galactic_mean_price(window: Any) -> None:  # noqa: F811
    """Keep the header's price ranking while the entry choices follow the displayed ore names."""
    _survey(window)
    conn = db.connect(window.engine.settings.db_path)
    conn.execute(
        "INSERT INTO commodity_means (commodity, mean_price, observed_at) VALUES ('thortveitite', 400000,"
        " '2026-07-06T17:39:26Z')"
    )
    conn.close()
    panel = _open(window, None)
    first = [f"{commodity('thortveitite')} (≈\xa0400 k cr)", "Alexandrite (≈\xa0205 k cr)", "Monazite (≈\xa0195 k cr)"]
    assert f"possibles (rocheux) : {', '.join(first)}, " in panel.summary.text()
    assert 'href="possible"' in panel.summary.text() and "29&nbsp;autres&nbsp;▸" in panel.summary.text()
    tip = panel.summary.toolTip()
    assert f"qu'aucune station du système n'achète : {commodity('thortveitite')} (≈ 400 k cr), Alexandrite" in tip
    items = [panel.commodity.itemText(i) for i in range(panel.commodity.count())]
    rocky = items[2 : items.index("", 2)]
    assert rocky[0].startswith("Alexandrite — ≈ 205 k cr/t")
    assert f"{commodity('thortveitite')} — ≈ 400 k cr/t, moyenne galactique" in rocky


def test_the_here_banner_says_the_rig_range_in_the_system_you_are_in(window: Any) -> None:  # noqa: F811
    """Le bandeau de l'écran Ici dit la portée de tes foreuses sur sa ligne, quand tu es dans le système affiché ; sa
    seconde la relit sur ta position, et l'efface quand la sortie s'arrête."""
    rigs = ground.RigRange(9, 4300.0, "alert", 4500.0, 3500.0, 4200.0)
    candidate = {"system_name": SYSTEM_NAME, "best_commodity": "iridium", "merits_per_hour_est": 30000.0}
    live = {"system_address": SYSTEM, "star_system": SYSTEM_NAME}
    banner = present.here_banner({"candidate": candidate}, live, RULES, rigs=rigs)
    assert banner is not None and banner["rigs"]["tone"] == "danger"
    assert banner["rigs"]["text"] == (
        "⚠ Si elle est encore posée, reviens vers la foreuse à 4,3 km : autodestruction au-delà de 4,5 km"
    )
    away = present.here_banner({"candidate": candidate}, None, RULES, rigs=rigs)
    assert away is not None and away["rigs"] is None
    near = present.rig_range_line(ground.RigRange(2, 1200.0, None, 4500.0, 3500.0, 4200.0))
    idle = ground.RigRange(9, 4300.0, "alert", 4500.0, 3500.0, 4200.0, farthest_last="2026-07-06T14:06:00Z")
    sheet_tip = present.here_banner({"candidate": candidate}, live, RULES, rigs=idle)["rigs"]["tip"]  # type: ignore[index]
    assert "La plus lointaine n'a pas été récoltée depuis" in sheet_tip and "à 14:06 UTC" in sheet_tip
    assert near is not None and (near["text"], near["short"], near["tone"]) == (
        "Foreuse la plus lointaine, si encore posée : 1,2 km",
        "foreuse supposée à 1,2 km",
        "muted",
    )
    assert "(2 foreuses)" in near["tip"] and "Au-delà de 4,5 km du Rhino" in near["tip"]
    sheet = window.here
    sheet._show_rigs(banner["rigs"])
    assert not sheet.verdict_rigs.isHidden() and sheet.verdict_rigs.text() == banner["rigs"]["text"]
    assert theme.color("danger") in sheet.verdict_rigs.styleSheet() and sheet._rigs_timer.isActive()
    window.engine.rig_range = lambda status=None: None
    sheet._show_rigs(present.rig_range_line(sheet._rig_range()))
    assert sheet.verdict_rigs.isHidden() and not sheet._rigs_timer.isActive()


def test_the_facet_works_from_the_keyboard(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Lot C, S-02 : « Au sol » sans souris. → déplie un emplacement, ← le replie et, depuis un gisement, revient à
    lui ; Espace plie ou déplie ; Entrée met la ligne dans la saisie, le focus sur son premier champ ; Suppr supprime
    après confirmation ; le menu de la ligne montre chaque geste, sa touche à côté, et la touche Menu l'ouvre ; les
    touches ne valent que dans le tableau."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMenu, QMessageBox

    _survey(window)
    panel = _open(window, None)
    window.show()
    window.activateWindow()
    assert all(shortcut.context() == Qt.ShortcutContext.WidgetWithChildrenShortcut for shortcut in panel.keys)

    def press(key: Any, modifiers: Any = Qt.KeyboardModifier.NoModifier) -> None:
        panel.table.setFocus()
        for _ in range(3):
            QApplication.processEvents()
        assert window.isActiveWindow() and panel.table.hasFocus()
        QTest.keyClick(panel.table, key, modifiers)
        QApplication.processEvents()

    seventeen = _location_row(panel, 17)
    assert _column(panel, NUMBER)[:2] == ["5", "▸ 17"]
    panel.table.selectRow(seventeen)
    press(Qt.Key.Key_Right)
    assert _column(panel, NUMBER)[:2] == ["5", "▾ 17"] and panel.table.currentRow() == seventeen
    press(Qt.Key.Key_Right)  # déjà dépliée : rien ne bouge
    assert _column(panel, NUMBER)[1] == "▾ 17"
    panel.table.selectRow(_row(panel, "· B : "))
    press(Qt.Key.Key_Left)  # depuis un gisement : son emplacement, sans le replier
    assert panel.table.currentRow() == seventeen and _column(panel, NUMBER)[1] == "▾ 17"
    press(Qt.Key.Key_Left)
    assert _column(panel, NUMBER)[1] == "▸ 17" and panel.table.currentRow() == seventeen
    press(Qt.Key.Key_Space)
    assert _column(panel, NUMBER)[1] == "▾ 17"
    panel.table.selectRow(_row(panel, "· A : "))
    press(Qt.Key.Key_Space)  # depuis un gisement : son emplacement se replie, choisi
    assert _column(panel, NUMBER)[1] == "▸ 17" and panel.table.currentRow() == seventeen
    # le menu de la ligne : chaque geste, sa touche à côté ; la touche Menu l'ouvre sous la ligne choisie
    texts = [action.text() for action in panel.row_menu(seventeen).actions() if action.text()]
    assert texts[-4:] == [
        "Modifier l'emplacement…\tEntrée",
        "Déplier\tEspace",
        "+ Gisement…",
        "Supprimer l'emplacement…\tSuppr",
    ]
    shown: list[list[str]] = []

    class Menu(QMenu):
        """Le menu sans sa boucle modale : PySide6 ne voit pas `exec` remplacé sur `QMenu` même, une sous-classe oui."""

        def exec(self, *_args: Any) -> None:
            shown.append([action.text() for action in self.actions()])

    monkeypatch.setattr(ground_qt, "QMenu", Menu)
    press(Qt.Key.Key_Menu)
    press(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
    assert len(shown) == 2 and all(actions[-1] == "Supprimer l'emplacement…\tSuppr" for actions in shown)
    # Entrée : la ligne dans la saisie, le focus sur son numéro
    press(Qt.Key.Key_Return)
    assert panel.editing is not None and panel.editing.number == 17 and panel.number.value() == 17
    assert panel.number.hasFocus()
    press(Qt.Key.Key_Enter)
    assert panel.editing.number == 17 and panel.number.hasFocus()
    # Suppr : l'emplacement 5, après confirmation ; refusée, rien ne part ; un gisement de tes récoltes, que le jeu a
    # écrit, ne se supprime pas
    asked: list[str] = []

    def answer(reply: Any) -> Any:
        return lambda *args, **_kwargs: asked.append(args[2]) or reply

    monkeypatch.setattr(QMessageBox, "question", answer(QMessageBox.StandardButton.No))
    panel.table.selectRow(_location_row(panel, 5))
    press(Qt.Key.Key_Delete)
    assert asked == [
        "Supprimer l'emplacement 5 de Cedar Reach 3 ? Tes récoltes restent ; elles redeviennent à numéroter."
    ]
    press(Qt.Key.Key_Right)
    panel.table.selectRow(seventeen)
    press(Qt.Key.Key_Right)
    panel.table.selectRow(_row(panel, "· A : "))
    press(Qt.Key.Key_Delete)
    assert len(asked) == 1
    monkeypatch.setattr(QMessageBox, "question", answer(QMessageBox.StandardButton.Yes))
    panel.table.selectRow(_location_row(panel, 5))
    press(Qt.Key.Key_Delete)
    _written(window)
    assert "5" not in _column(panel, NUMBER) and len(asked) == 2


def test_the_facet_fits_its_width_and_folds_an_empty_route(window: Any) -> None:  # noqa: F811
    """Lot C, S-03 : l'itinéraire vide, sa colonne reste repliée (« ▸ Itinéraire (0) ») et le tableau prend sa place ;
    une première étape l'ouvre d'elle-même ; repliée par le joueur, elle le reste à l'étape suivante. Un emplacement de
    cinq minerais et une longue note, à la largeur de la facette dans une fenêtre de 1 536 px : rien ne sort de la vue,
    « Minerais » et « Note » se coupent par « … », les chiffres, l'âge et l'état gardent leur largeur."""
    from PySide6.QtWidgets import QApplication

    _survey(window)
    ores = ["alexandrite", "monazite", "grandidierite", "thortveitite", "serendibite"]
    note = "à revoir avec six foreuses, le gisement B semble plus riche que le A, attention au relief côté nord " * 2
    conn = db.connect(window.engine.settings.db_path)
    try:
        repo.save_ground_spot(
            conn, None, SYSTEM, BODY, 9, *_offset(CENTER, 0.0, -3000.0), ground.deposits_json(
                [ground.Deposit(ore) for ore in ores]
            ), None, note, "2026-07-06T15:00:00Z",
        )  # fmt: skip
        conn.commit()
    finally:
        conn.close()
    window.resize(1536, 900)
    window.show()
    panel = _open(window, None)
    for _ in range(5):
        QApplication.processEvents()
    assert panel.route_editor is not None and panel.route_editor.isHidden()
    assert panel.route_toggle.text() == "▸ Itinéraire (0)" and window.engine.ui_state("ground_route") is None
    table = panel.table
    nine = _location_row(panel, 9)
    assert table.item(nine, DEPOSITS).text().count(" · ") == 4
    natural = {c: table.sizeHintForColumn(c) for c in range(table.columnCount())}
    shown = sum(table.columnWidth(c) for c in range(table.columnCount()))
    assert table.horizontalScrollBar().maximum() == 0 and shown <= table.viewport().width()
    assert (
        table.columnWidth(DEPOSITS) <= natural[DEPOSITS]
        and table.columnWidth(ground_qt.NOTE_COLUMN) < natural[ground_qt.NOTE_COLUMN]
    )
    for column in (ground_qt.COORDINATES_COLUMN, DISTANCE, HARVESTS, ground_qt.LAST_COLUMN, ground_qt.STATE_COLUMN):
        if not table.isColumnHidden(column):
            assert table.columnWidth(column) >= natural[column]
    # une première étape : la colonne s'ouvre d'elle-même
    panel._cell_clicked(nine, ground_qt.ADD_COLUMN)
    assert not panel.route_editor.isHidden() and panel.route_toggle.text() == "▾ Itinéraire (1)"
    # repliée par le joueur : elle le reste, son choix gardé
    panel.route_toggle.click()
    assert panel.route_editor.isHidden() and window.engine.ui_state("ground_route") == "0"
    panel._cell_clicked(_location_row(panel, 5), ground_qt.ADD_COLUMN)
    assert panel.route_editor.isHidden() and panel.route_toggle.text() == "▸ Itinéraire (2)"
    window.guide.close_mini()


def test_each_rig_range_level_says_itself_in_words() -> None:
    """Lot C, S-01 : chaque niveau de la portée de tes foreuses a ses mots, la couleur ne fait que les doubler (principe
    8) ; « ⚠ » dès l'avertissement, la consigne « reviens » à l'alerte, après le constat ; en français et en anglais."""
    from emerit import i18n

    levels = [
        ground.RigRange(3, 3100.0, None, 4500.0, 3500.0, 4200.0),
        ground.RigRange(3, 3800.0, "warn", 4500.0, 3500.0, 4200.0),
        ground.RigRange(3, 4300.0, "alert", 4500.0, 3500.0, 4200.0),
    ]
    french = [present.rig_range_line(rigs) for rigs in levels]
    assert [(line["text"], line["short"], line["tone"]) for line in french if line is not None] == [
        ("Foreuse la plus lointaine, si encore posée : 3,1 km", "foreuse supposée à 3,1 km", "muted"),
        (
            "⚠ Si elle est encore posée : foreuse à 3,8 km, autodestruction au-delà de 4,5 km",
            "⚠ si posée : 3,8 km (4,5 km max)",
            "warn",
        ),
        (
            "⚠ Si elle est encore posée, reviens vers la foreuse à 4,3 km : autodestruction au-delà de 4,5 km",
            "⚠ si posée, reviens (4,3 km)",
            "danger",
        ),
    ]
    i18n.install("en")
    try:
        english = [present.rig_range_line(rigs) for rigs in levels]
    finally:
        i18n.install("fr")
    assert [(line["text"], line["short"]) for line in english if line is not None] == [
        ("Farthest rig, if still deployed: 3.1 km", "rig assumed at 3.1 km"),
        ("⚠ If still deployed: rig at 3.8 km, self-destructs beyond 4.5 km", "⚠ if deployed: 3.8 km (4.5 km max)"),
        (
            "⚠ If still deployed, head back towards the rig at 4.3 km: it self-destructs beyond 4.5 km",
            "⚠ if deployed, head back (4.3 km)",
        ),
    ]


def test_the_facet_speaks_english(window: Any) -> None:  # noqa: F811
    """L'interface en anglais, les termes du client anglais : l'en-tête du corps, les lignes des gisements et des
    captures, la portée des foreuses, la saisie d'un gisement et la mise à jour proposée, sans un mot de français."""
    from emerit import i18n, terms

    _survey(window)
    _sortie(window)
    i18n.install("en")
    terms.install("en")
    try:
        panel = _open(window, _status(_offset(CENTER, -1600.0, 0.0)))
        panel._cell_clicked(_location_row(panel, 17), NUMBER)
        texts = [re.sub(r"<[^>]+>", "", panel.summary.text()), panel.summary.toolTip()]
        texts += [re.sub(r"<[^>]+>", "", panel.live.text()), panel.live.toolTip()]
        for r in range(panel.table.rowCount()):
            for c in range(panel.table.columnCount()):
                item = panel.table.item(r, c)
                texts += [item.text(), item.toolTip()]
        assert "If still deployed: rig at 3.6 km, self-destructs beyond 4.5 km" not in texts[2]
        assert "your heading 90°" in texts[2]
        assert any(text.startswith("· C: Iridium · entered") for text in texts)
        assert "· A: Iridium · 6 rigs" in texts and "· B: Iridium · 2 rigs" in texts
        assert any(text.endswith("all the Rhino's rigs.") for text in texts)
        panel._cell_clicked(_row(panel, "F10 screenshot · 60 m from C"), DEPOSITS)
        # (les libellés posés à la création de la facette suivent la langue au redémarrage, comme toute la fenêtre)
        texts += [panel.title.text(), panel.proposal_label.text(), panel.proposal_apply.text()]
        assert panel.title.text() == "F10 screenshot to identify, location 17"
        assert (
            panel.proposal_label.text() == "60 m from deposit C (Iridium, noted): move it to the screenshot's position?"
        )
        texts += [a.text() for a in panel.row_menu(_location_row(panel, 17)).actions()]
        english = i18n.lang("en")
        texts += [english.tr(words) for words in (ground_qt.APART_BUTTON_WORDS, ground_qt.NEW_DEPOSIT_BUTTON_WORDS)]
        texts += [english.tr(ground_qt.NOTE_HERE_WORDS), english.tr(ground_qt.APART_TIP)]
        found = []
        for text in texts:
            text = text.replace("Cedar Reach", "")
            found += [m.group(0) for p in (ACCENTED, FRENCH_WORDS, DECIMAL_COMMA) for m in p.finditer(text)]
        assert found == [], (found, [t for t in texts if t])
    finally:
        i18n.install("fr")
        terms.install("fr")


# --- la saisie préremplie (décision 25, D236) et le gisement ajouté qui se voit (décision 26, D237) ------------------


def _market(
    conn: Any, market_id: int, name: str, commodity_: str, price: int, at: str, *, carrier: bool = False
) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO stations (market_id, system_address, star_system, station_name, is_carrier, first_seen_at,"
        " last_seen_at, last_source) VALUES (?, ?, ?, ?, ?, ?, ?, 'journal')",
        (market_id, SYSTEM, SYSTEM_NAME, name, int(carrier), at, at),
    )
    conn.execute(
        "INSERT INTO market_observations (market_id, commodity, sell_price, buy_price, demand, supply, observed_at,"
        " last_confirmed_at, source, is_latest, change_kind) VALUES (?, ?, ?, 0, 500, 0, ?, ?, 'journal', 1, 'new')",
        (market_id, commodity_, price, at, at),
    )


def test_the_best_price_in_the_system_comes_first(window: Any) -> None:  # noqa: F811
    """Rank the header by usable local prices, keep entry choices alphabetical and preserve their identities."""
    _survey(window)
    now = _at(14, 30)
    fresh, old = _stamp(now - timedelta(hours=1)), _stamp(now - timedelta(days=60))
    conn = db.connect(window.engine.settings.db_path)
    _market(conn, 900001, "Rainport", "monazite", 300000, fresh)
    _market(conn, 900002, "X7Z-12A", "alexandrite", 900000, fresh, carrier=True)  # un porte-vaisseaux : il bouge
    _market(conn, 900003, "Vieille Station", "alexandrite", 800000, old)  # trop ancien
    conn.commit()
    conn.close()
    panel = _open(window, None)
    assert "possibles (rocheux) : Monazite (300 k cr ici), Alexandrite (≈\xa0205 k cr), " in panel.summary.text()
    assert "n'achète : Monazite (300 k cr, Rainport), Alexandrite (≈ 205 k cr)" in panel.summary.toolTip()
    items = [panel.commodity.itemText(i) for i in range(panel.commodity.count())]
    rocky = items[2 : items.index("", 2)]
    monazite = "Monazite — 300 k cr/t, Rainport"
    assert rocky[0].startswith("Alexandrite — ≈ 205 k cr/t") and monazite in rocky
    panel.commodity.setCurrentIndex(panel.commodity.findText(monazite))
    assert panel._commodity() == "monazite"
    panel.commodity.setEditText("Alexandrite")  # tapé : le nom suffit
    assert panel._commodity() == "alexandrite"
    # le prix de la facette « Marchés » (D241) : une station qui achète, ouverte, au relevé frais
    assert window.engine.ground_view(SYSTEM)["system_prices"] == {"monazite": {"price": 300000, "station": "Rainport"}}
    # Rainport écarté dans « Marchés » (D243) : son prix ne range plus les minerais, et l'en-tête le dit, visible
    window.engine.set_markets_excluded(SYSTEM, {900001})
    _written(window)
    panel.show_system(SYSTEM, SYSTEM_NAME)
    _written(window)
    assert "Monazite (300 k cr ici)" not in panel.summary.text()
    assert "prix sans Rainport, écarté dans « Marchés »" in panel.summary.text()
    assert panel.summary.toolTip().endswith(
        "Le meilleur prix dans le système ne compte pas les marchés que tu as écartés dans la facette « Marchés » :"
        " Rainport"
    )


@pytest.mark.parametrize("interface_language", ["fr", "en"])
def test_the_location_term_follows_the_game_language_without_rebuilding(window: Any, interface_language: str) -> None:  # noqa: F811
    """Changing game terms updates the empty state and position help independently of interface language."""
    from emerit import i18n, terms

    panel = window.consulted.ground_panel
    i18n.install(interface_language)
    try:
        for language, word, other in (
            ("fr", "Emplacement d’extraction planétaire", "Planetary Mining Location"),
            ("en", "Planetary Mining Location", "Emplacement d’extraction planétaire"),
        ):
            terms.install(language)
            panel.show_system(None, None)
            assert panel.empty.text().startswith(("Aucun " if interface_language == "fr" else "No known ") + word)
            assert word in panel.here.toolTip() and other in panel.empty.toolTip()
    finally:
        i18n.install("fr")
        terms.install("fr")


def test_every_landable_body_of_the_system_is_offered(window: Any) -> None:  # noqa: F811
    _survey(window)
    conn = db.connect(window.engine.settings.db_path)
    repo.upsert_body(
        conn, SYSTEM, SYSTEM_NAME, 30, "Cedar Reach 4", "Icy body", "icy", True, 900.0, 0.1, "2026-07-06T12:40:00Z",
        "journal",
    )  # fmt: skip
    repo.upsert_body(
        conn, SYSTEM, SYSTEM_NAME, 31, "Cedar Reach 5", "Gas giant", None, False, 950.0, 2.0, "2026-07-06T12:40:00Z",
        "journal",
    )  # fmt: skip
    conn.close()
    panel = _open(window, None)
    assert [panel.bodies.tabText(i) for i in range(panel.bodies.count())] == ["Cedar Reach 3 · 2 notés · 19 annoncés"]
    assert not panel.other_bodies.isHidden()
    assert [action.text() for action in panel.other_bodies.menu().actions()] == ["Cedar Reach 4 · glacé · 900 ls"]
    panel.open_body("Cedar Reach 4")
    assert panel.body == "Cedar Reach 4" and panel.bodies.tabText(panel.bodies.currentIndex()) == "Cedar Reach 4"
    assert "possibles (glacé)" in panel.summary.text() and panel.other_bodies.isHidden()
    # posé sur un corps sans emplacement connu : son onglet d'emblée, choisi
    window.consulted.ground_panel.address = None  # un autre affichage : la facette se refait
    window.consulted.ground_panel.data = None
    here = SurfaceStatus("2026-07-06T14:30:00Z", "Cedar Reach 4", 10.0, 20.0, 0.0, 90.0, 1_000_000.0, "srv")
    panel = _open(window, here)
    assert panel.body == "Cedar Reach 4"
    assert [panel.bodies.tabText(i) for i in range(panel.bodies.count())] == [
        "Cedar Reach 3 · 2 notés · 19 annoncés",
        "Cedar Reach 4",
    ]


def test_a_location_row_adds_up_its_deposits_and_shows_a_new_one(window: Any) -> None:  # noqa: F811
    _survey(window)
    conn = db.connect(window.engine.settings.db_path)
    five = conn.execute("SELECT id FROM ground_spots WHERE number = 5").fetchone()[0]
    repo.save_ground_deposit(
        conn, None, SYSTEM, BODY, five, *_offset(FIVE, 0.0, 20.0), "iridium", None, None, "2026-07-06T14:10:00Z"
    )
    repo.save_ground_deposit(
        conn, None, SYSTEM, BODY, five, *_offset(FIVE, 0.0, 1030.0), "iridium", None, None, "2026-07-06T14:12:00Z"
    )
    conn.commit()
    conn.close()
    panel = _open(window, None)
    row = _location_row(panel, 5)
    assert panel.table.item(row, DEPOSITS).text() == "Iridium · 2 gisements"  # sans « ×n » (décision 52)
    entry = next(e for e in panel.rows if e.get("number") == 5)
    panel.new_deposit(entry, _offset(FIVE, 300.0, 20.0), "iridium")
    panel.save()
    assert "gisement ajouté à l'emplacement 5, à 300 m du gisement A" in panel.message.text()
    _written(window)
    assert "▾ 5" in _column(panel, NUMBER)
    chosen = panel.table.currentRow()
    assert chosen >= 0 and panel.table.item(chosen, DEPOSITS).text().endswith(": Iridium · saisi")
    assert panel.table.item(_location_row(panel, 5), DEPOSITS).text() == "Iridium · 3 gisements"
