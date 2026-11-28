# SPDX-License-Identifier: GPL-3.0-or-later
"""A session configuration is one immutable canonical RAM observation."""

from __future__ import annotations

from collections import UserDict
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime

import pytest

from emerit.app import views
from emerit.app.engine import AppEngine
from emerit.app.session_configuration import receive

NOW = datetime(2026, 10, 26, 19, tzinfo=UTC)


@pytest.fixture
def engine(settings, conn):
    value = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        yield value
    finally:
        value.stop()


def test_snapshot_keeps_the_entire_canonical_mapping_and_its_exact_settings_owner(settings):
    canonical = views.settings_view(settings)
    snapshot = receive(settings, canonical)
    assert snapshot.settings is settings
    assert snapshot.rows == tuple(canonical.items())
    assert dict(snapshot.rows) == canonical
    canonical["power"] = "Synthetic later mutation"
    assert dict(snapshot.rows)["power"] == settings.power
    with pytest.raises(FrozenInstanceError):
        snapshot.rows = ()


def test_mapping_values_may_be_empty_and_the_mapping_is_copied_in_its_received_order(settings):
    values = UserDict({"power": "", "reference_system": "", "seed_url": ""})
    snapshot = receive(settings, values)
    assert snapshot.rows == tuple(values.items())
    values["power"] = "Synthetic changed choice"
    assert dict(snapshot.rows) == {"power": "", "reference_system": "", "seed_url": ""}


@pytest.mark.parametrize(
    "values",
    [None, [], [("power", "")], {}, {"": "value"}, {1: "value"}, {"power": None}, {"power": 1}],
)
def test_unreceived_or_malformed_mapping_is_not_an_empty_configuration(settings, values):
    with pytest.raises(ValueError):
        receive(settings, values)


def test_real_getter_preserves_default_and_explicit_canonical_views_without_a_reader(engine, settings, monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Configuration projection attempted acquisition or persistence")

    monkeypatch.setattr(engine, "_read", forbidden)
    monkeypatch.setattr(engine, "_write", forbidden)
    monkeypatch.setattr(engine, "ui_state", forbidden)
    monkeypatch.setattr(engine, "set_ui_state", forbidden)
    assert engine.settings_view() == views.settings_view(settings)
    assert engine.settings_view(expected_settings=settings) == views.settings_view(settings)
    current = replace(settings, power="Synthetic current power", required_pad="L")
    engine.settings = current
    assert engine.settings_view() == views.settings_view(current)
    assert engine.settings_view(expected_settings=current) == views.settings_view(current)
    assert settings.required_pad == "M"


@pytest.mark.parametrize("change", ["distinct", "replaced", "stopped"])
def test_real_getter_refuses_an_unowned_or_stopped_explicit_settings_capture(engine, settings, change):
    expected = settings
    if change == "distinct":
        expected = replace(settings)
    elif change == "replaced":
        engine.settings = replace(settings, required_pad="L")
    else:
        engine.stop_event.set()
    with pytest.raises(ValueError):
        engine.settings_view(expected_settings=expected)
