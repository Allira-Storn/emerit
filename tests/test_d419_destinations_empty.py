# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""An unadmitted ranking is not an empty or filtered ranking."""

from types import SimpleNamespace

import pytest

from emerit import i18n
from emerit.app import present
from emerit.app.qt import MainWindow


@pytest.fixture(autouse=True)
def source_language():
    previous = i18n.current()
    i18n.install("fr")
    yield
    i18n.install(previous)


def test_unavailable_ranking_has_its_own_empty_state():
    result = present.destinations_empty(
        run=None,
        filtered=0,
        total=0,
        known_systems=0,
        running=False,
        jobs=False,
        ranking_state="unavailable",
    )
    assert result["kind"] == "ranking_unavailable"
    assert result["title"] == "Classement indisponible"
    assert result["action"] is None


@pytest.mark.parametrize(
    "presence,kind",
    [("absent", "almost_empty"), ("present", "ranking_unavailable"), ("unknown", "ranking_unavailable")],
)
def test_first_ranking_is_distinct_only_when_its_absence_was_received(presence, kind):
    result = present.destinations_empty(
        run=None,
        filtered=0,
        total=0,
        known_systems=0,
        running=False,
        jobs=False,
        ranking_state="unavailable",
        ranking_head_presence=presence,
    )
    assert result["kind"] == kind


@pytest.mark.parametrize(
    "job,read_error,expected",
    [
        ({"requested": "journals"}, False, "scheduled"),
        ({"running": True}, False, "computing"),
        ({"running": True}, True, "ranking_unavailable"),
        ({"last_status": "erreur", "inputs_blocked": True}, False, "calculation_failed"),
        ({"due_at": "future periodic run"}, False, "ranking_unavailable"),
    ],
)
def test_unavailable_previous_ranking_describes_the_actual_replacement(job, read_error, expected):
    view = present.destinations_empty(
        run=None,
        filtered=0,
        total=0,
        known_systems=None,
        running=False,
        jobs=True,
        ranking_state="unavailable",
        ranking_head_presence="present",
        job_state={"available": True, **job},
        read_error=read_error,
    )
    assert view["kind"] == expected
    if expected in ("scheduled", "computing"):
        assert "automatiquement" in view["lines"][0] and view["action"] is None


@pytest.mark.parametrize(
    "error,running,job_status,notice",
    [
        ("synthetic error", False, None, "lecture impossible"),
        (None, True, None, "calcul en cours"),
        (None, False, "erreur", "dernier calcul en erreur"),
        (None, False, "requested", "recalcul demandé"),
    ],
)
def test_snapshot_label_keeps_read_failure_or_active_calculation_visible(
    monkeypatch, error, running, job_status, notice
):
    class Label:
        value = ""

        def text(self):
            return self.value

        def setText(self, value):
            self.value = value

        def setToolTip(self, value):
            self.tip = value

        def setStyleSheet(self, _value):
            pass

    engine = SimpleNamespace(
        clock=lambda: None,
        power="Synthetic",
        activities=set(),
        mining_methods=set(),
        settings=SimpleNamespace(required_pad="L", jobs_enabled=False),
        ranking_prose=lambda: None,
        ranking_job_state=lambda: {
            "last_status": job_status,
            "available": True,
            "requested": "profile" if job_status == "requested" else None,
        },
        role_snapshot=lambda: None,
    )
    monkeypatch.setattr(
        present, "ranking_freshness", lambda *_args, **_kwargs: {"text": "old", "tip": "old", "tone": "muted"}
    )
    monkeypatch.setattr(present, "role_profile", lambda _value: None)
    owner = SimpleNamespace(
        engine=engine,
        freshness=Label(),
        _last_run=None,
        _ranking_running=running,
        _table_error=error,
        _ranking_display_state="current",
        _ranking_snapshot_at="2026-10-30T12:00:00Z",
        _freshness_style="",
    )
    owner._show_local_global_status = lambda state: MainWindow._show_local_global_status(owner, state)
    MainWindow._show_freshness(owner)
    assert notice in owner.freshness.value
    assert "actualité non garantie" in owner.freshness.value
