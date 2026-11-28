# SPDX-License-Identifier: GPL-3.0-or-later
"""Only a saved outcome can carry an explicit, transient opening destination."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, fields, replace

import pytest

from emerit.app import first_launch as flow


class OpeningText(str):
    """A foreign string type must not become an admitted opening action."""


def test_ready_transport_keeps_legacy_field_order_and_positional_defaults():
    assert tuple(field.name for field in fields(flow.FlowOutcome)) == (
        "kind",
        "reason",
        "seed_effect",
        "effective_settings",
        "opening",
        "journal_selection",
    )
    foreign_settings = object()
    outcome = flow.FlowOutcome("later", "legacy reason", "legacy seed effect", foreign_settings)
    assert outcome.kind == "later"
    assert outcome.reason == "legacy reason"
    assert outcome.seed_effect == "legacy seed effect"
    assert outcome.effective_settings is foreign_settings
    assert outcome.opening is None
    assert outcome.journal_selection is None
    assert flow.FlowOutcome("saved") == flow.FlowOutcome("saved", "", "none", None, None)


@pytest.mark.parametrize("kind", ["saved", "later", "close", "not_presented", "legacy_unknown", None])
def test_absent_opening_preserves_legacy_values_without_extra_validation(kind):
    foreign_reason, foreign_seed, foreign_settings = object(), object(), object()
    outcome = flow.FlowOutcome(kind, foreign_reason, foreign_seed, foreign_settings)
    assert outcome.kind is kind
    assert outcome.reason is foreign_reason
    assert outcome.seed_effect is foreign_seed
    assert outcome.effective_settings is foreign_settings
    assert outcome.opening is None


@pytest.mark.parametrize("opening", ["here", "destinations", "discord"])
def test_saved_opening_is_transient_and_preserves_the_same_effective_settings(settings, opening):
    outcome = flow.FlowOutcome("saved", "", "installed", settings, opening)
    assert outcome.opening == opening
    assert outcome.effective_settings is settings
    assert outcome.seed_effect == "installed"
    assert not settings.db_path.exists()


@pytest.mark.parametrize(
    ("kind", "opening"),
    [("later", "here"), ("close", "discord"), ("not_presented", "destinations"), ("unknown", "here"), (None, "here")],
)
def test_a_non_saved_outcome_cannot_carry_even_a_known_destination(kind, opening):
    with pytest.raises(ValueError, match="opening action"):
        flow.FlowOutcome(kind, opening=opening)


@pytest.mark.parametrize(
    "opening",
    [
        pytest.param("", id="empty"),
        pytest.param("Here", id="wrong-case"),
        pytest.param(" here", id="leading-space"),
        pytest.param("settings", id="unknown-screen"),
        pytest.param(True, id="boolean"),
        pytest.param(0, id="number"),
        pytest.param(b"here", id="bytes"),
        pytest.param(["here"], id="list"),
        pytest.param({"opening": "here"}, id="mapping"),
        pytest.param(OpeningText("here"), id="string-subclass"),
    ],
)
def test_saved_outcome_refuses_foreign_or_unknown_opening_values(opening):
    with pytest.raises(ValueError, match="opening action"):
        flow.FlowOutcome("saved", opening=opening)


def test_ready_opening_is_immutable_and_replacement_cannot_attach_it_to_later():
    outcome = flow.FlowOutcome("saved", opening="destinations")
    with pytest.raises(FrozenInstanceError):
        outcome.opening = "discord"
    with pytest.raises(ValueError, match="opening action"):
        replace(outcome, kind="later")
    assert replace(outcome, kind="later", opening=None) == flow.FlowOutcome("later")


def test_ready_transport_never_reads_or_writes_startup_data(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Constructing the outcome must not acquire or save startup data")

    monkeypatch.setattr(flow, "capture_context", forbidden)
    monkeypatch.setattr(flow, "save_initial_choices", forbidden)
    monkeypatch.setattr(flow.sqlite3, "connect", forbidden)
    monkeypatch.setattr(flow, "load_rules", forbidden)
    assert flow.OPENING_ACTIONS == frozenset({"here", "destinations", "discord"})
    assert flow.FlowOutcome("saved", opening="discord").opening == "discord"
