# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Separate an admitted Powerplay state from its band, estimates and future projection."""

from __future__ import annotations

import copy
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import i18n, strategy, terms
from emerit.app import track_view
from emerit.observations import pp_observation_from_event
from emerit.powerplay import POWERPLAY_STATES, cycle_id, cycle_start, iso_utc
from emerit.storage import repo
from tests.test_tracking import RULES

NOW = datetime(2026, 10, 11, 12, tzinfo=UTC)
OBSERVED = NOW - timedelta(hours=1)
ADDRESS = 901
POWER = "Edmund Mahon"


@pytest.fixture(autouse=True)
def _source_language() -> Iterator[None]:
    previous = i18n.interface().code
    i18n.install("fr")
    try:
        yield
    finally:
        i18n.install(previous)


def _data(state: str | None = "Stronghold", *, current: float = 0.258, projected: float = 0.257) -> dict[str, Any]:
    """Fixed synthetic received numbers, not a second derivation of game thresholds."""
    return {
        "address": ADDRESS,
        "name": "Synthetic defended system",
        "state": state,
        "power": POWER,
        "observed_at": iso_utc(OBSERVED),
        "generated_at": iso_utc(NOW),
        "pp_source": "eddn",
        "progress": current,
        "reinforcement": 119,
        "reading": {
            "current": True,
            "band": 1_000_000,
            "undermining": 187,
            "erosion": 2_000,
            "margin": current * 1_000_000,
            "projected": projected * 1_000_000,
            "pace": 1,
            "pace_source": "window",
        },
        "cycle": {
            "cycle": cycle_id(NOW),
            "started_at": iso_utc(cycle_start(cycle_id(NOW))),
            "tick_at": iso_utc(cycle_start(cycle_id(NOW) + 1)),
        },
        "track": {
            "state": state,
            "defender": POWER,
            "band": 1_000_000,
            "lower_state": "Fortified",
            "upper_state": None,
            "gauge": {
                "start": 0.260,
                "after_erosion": 0.258,
                "erosion": 0.002,
                "undermining": 0.000187,
                "reinforcement": 0.000119,
                "current": current,
                "projected": projected,
                "lowest_written": -0.1625,
                "bound": False,
            },
        },
    }


@pytest.mark.parametrize("state", POWERPLAY_STATES)
@pytest.mark.parametrize("lang", ("fr", "en"))
def test_the_state_rail_uses_client_order_and_received_identity(state: str, lang: str) -> None:
    data = _data(state)
    data["track"]["gauge"] = None
    context = track_view.state_context(data, lang=lang)
    assert [item["key"] for item in context["categories"]] == list(POWERPLAY_STATES)
    assert [item["label"] for item in context["categories"]] == [
        terms.term("pp_state", key, lang) for key in POWERPLAY_STATES
    ]
    assert [item["key"] for item in context["categories"] if item["selected"]] == [state]
    assert context["title"].endswith(terms.term("pp_state", state, lang))
    assert context["state_tip"] == terms.tip("pp_state", state, lang)


@pytest.mark.parametrize("projected", (-0.2, 0.0, 1.0, 2.5))
def test_a_projection_never_changes_the_admitted_state(projected: float) -> None:
    view = track_view.gauge_view(_data(projected=projected), lang="fr")
    assert view is not None
    assert view["state_context"]["key"] == "Stronghold" and view["state"] == "Défendu"
    assert view["lower"] == "Consolidé" and view["upper"] is None
    assert view["current"] == 0.258 and view["projected"] == projected


def test_the_provenance_dates_the_observation_instead_of_the_new_cache() -> None:
    old = _data()
    old["generated_at"] = iso_utc(NOW + timedelta(days=8))
    context = track_view.state_context(old, lang="fr")
    assert context["observed_at"] == iso_utc(OBSERVED)
    assert "11/10/2026 11:00 UTC" in context["provenance"]
    assert "19/10/2026" not in context["provenance"]
    assert "source : EDDN" in context["provenance"]
    old["pp_source"] = None
    old["observed_at"] = None
    context = track_view.state_context(old)
    assert context["source"] is None and context["observed_at"] is None
    assert "Date du relevé inconnue" in context["provenance"]
    assert "source non renseignée" in context["provenance"]
    old["pp_source"] = "journal"
    assert "source : journaux" in track_view.state_context(old)["provenance"]


@pytest.mark.parametrize("state", (None, "Unoccupied", "Fortified", "Stronghold", "UnsupportedState"))
def test_a_known_system_without_progress_does_not_fabricate_quantities(state: str | None) -> None:
    data = _data(state)
    data["track"]["gauge"] = None
    data["reading"] = None
    view = track_view.gauge_view(data)
    assert view is not None and not view["quantitative"]
    assert not {"current", "projected", "start", "live", "erosion_cp"}.intersection(view)
    assert track_view.gauge_markers(view) == []
    selected = [item["key"] for item in view["state_context"]["categories"] if item["selected"]]
    assert selected == ([state] if state in POWERPLAY_STATES else [])
    assert track_view.gauge_view({}) is None and track_view.state_context({}) == {}


@pytest.mark.parametrize("current", (-0.1625, 0.0, 0.258, 1.25))
def test_bounds_and_values_are_preserved_without_global_state_interpolation(current: float) -> None:
    data = _data(current=current)
    data["track"]["gauge"]["bound"] = True
    data["reading"]["bound"] = True
    before = copy.deepcopy(data)
    view = track_view.gauge_view(data, lang="fr")
    assert view is not None and view["current"] == current and view["bound"]
    assert view["state_context"]["key"] == "Stronghold"
    assert view["erosion_cp"] == 2_000 and view["undermining_cp"] == 187 and view["reinforcement_cp"] == 119
    assert "au plus" in track_view.gauge_markers(view)[0]
    assert data == before


def test_three_coincident_times_retain_distinct_visible_qualifications() -> None:
    view = track_view.gauge_view(_data(current=0.260, projected=0.260), lang="fr")
    assert view is not None
    view["live"] = {"current": 0.260}
    labels = track_view.gauge_markers(view)
    assert labels == [
        "Progression au relevé : 26,0 %",
        "Estimation depuis le relevé : 26,0 %",
        "Projection au tick : 26,0 %",
        "Début du cycle reconstitué : 26,0 %",
    ]


def test_an_old_cycle_retains_its_state_and_does_not_claim_a_current_band() -> None:
    data = _data()
    data["observed_at"] = iso_utc(cycle_start(cycle_id(NOW)) - timedelta(hours=1))
    data["reading"] = {"current": False}
    data["track"]["gauge"] = None
    view = track_view.gauge_view(data, lang="fr")
    assert view is not None and not view["quantitative"]
    assert view["state_context"]["key"] == "Stronghold"
    assert "relevé d'un cycle précédent" in view["state_context"]["provenance"]
    assert "current" not in view


def test_hq_and_an_acquisition_race_keep_their_existing_qualifications() -> None:
    headquarters = _data(projected=-0.2)
    headquarters["hq"] = True
    view = track_view.gauge_view(headquarters, lang="fr")
    assert view is not None and view["state_context"]["key"] == "Stronghold"
    assert view["outcome"] == "capitale de sa puissance : ne se renforce ni ne se déstabilise"
    race = _data("Unoccupied")
    race["track"].update(
        gauge=None,
        race_now=[{"power": POWER, "points": 500, "progress": 0.5}],
        thresholds={"conflict": 1_000, "acquisition": 1_000},
    )
    box = track_view.track_box(race)
    assert box["state_context"]["key"] == "Unoccupied"
    assert any("Course d'acquisition" in line and POWER in line for line in box["lines"])
    assert not track_view.gauge_view(race)["quantitative"]


def _observe(conn: sqlite3.Connection, state: str, source: str, at: datetime) -> str:
    event = {
        "event": "FSDJump",
        "timestamp": iso_utc(at),
        "SystemAddress": ADDRESS,
        "StarSystem": "Synthetic admitted system",
        "ControllingPower": POWER,
        "PowerplayState": state,
        "PowerplayStateControlProgress": 0.258,
        "PowerplayStateReinforcement": 119,
        "PowerplayStateUndermining": 2_187,
    }
    observation = pp_observation_from_event(event, source=source, gateway_at=None)
    assert observation is not None
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = repo.record_pp_observation(conn, observation)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return result


def test_equal_timestamp_and_late_sources_stay_attached_to_the_admitted_row(conn: sqlite3.Connection) -> None:
    _observe(conn, "Stronghold", "journal", OBSERVED)
    _observe(conn, "Stronghold", "eddn", OBSERVED)
    assert _observe(conn, "Fortified", "journal", OBSERVED - timedelta(hours=1)) == "late"
    prefs = strategy.Prefs(power=POWER, reference=(0, 0, 0), reference_name="Synthetic centre")
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        gauge = strategy.system_gauge(conn, RULES, prefs, ADDRESS, NOW)
    finally:
        conn.set_trace_callback(None)
    assert gauge is not None
    assert gauge["state"] == "Stronghold" and gauge["pp_source"] == "eddn"
    assert gauge["observed_at"] == iso_utc(OBSERVED)
    source_reads = [sql for sql in statements if "pp_source" in sql and sql.lstrip().upper().startswith("SELECT")]
    assert len(source_reads) == 1 and "FROM systems" in source_reads[0]
    detail = strategy.detail(conn, RULES, prefs, ADDRESS, NOW)
    assert detail is not None and detail["pp_source"] == gauge["pp_source"]
    assert detail["observed_at"] == gauge["observed_at"] and detail["state"] == gauge["state"]


@pytest.mark.parametrize("compact", (False, True))
def test_native_labels_retain_identity_and_all_times_when_markers_are_close(
    compact: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from emerit.app import theme
    from emerit.app.track_qt import PowerplayGauge

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    app = QApplication.instance() or QApplication([])
    previous_font = QFont(app.font())
    app.setFont(QFont("Segoe UI", 9))
    view = track_view.gauge_view(_data(), lang="fr")
    assert view is not None
    gauge = PowerplayGauge(compact=compact)
    try:
        gauge.set_view(view)
        gauge.resize(420, gauge.sizeHint().height())
        gauge.grab()
        labels = gauge.labels()
        assert "▼ État du système : Défendu" in labels
        assert "▼ Défendu" in labels and "Consolidé" in labels
        assert "△ Progression du cycle actuel — bande Défendu" in labels
        assert all(label in labels for label in track_view.gauge_markers(view))
        assert gauge.band.font().pointSize() == theme.font("body").pointSize()
        without = _data("Fortified")
        without["track"]["gauge"] = None
        gauge.set_view(track_view.gauge_view(without, lang="fr"))
        assert gauge.band.isHidden() and not gauge.placed and not gauge.raised
        assert "▼ État du système : Consolidé" in gauge.labels()
        assert not any(label.startswith("Progression au relevé") for label in gauge.labels())
        gauge.set_view(None)
        assert gauge.labels() == [] and gauge.rail.isHidden()
    finally:
        gauge.close()
        app.processEvents()
        app.setFont(previous_font)
