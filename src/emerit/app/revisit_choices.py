# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure transports and admissions for revisiting choices in the running engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from emerit import candidates, profile
from emerit.app.first_launch import CHOICE_KEYS, InitialChoices, MetaField, StartupContext, StartupFacts
from emerit.rules import METHODS, GameRules


@dataclass(frozen=True, slots=True)
class RevisitContext:
    engine_id: int
    owner: int
    request: int
    startup: StartupContext
    journal_choice_allowed: bool | None


@dataclass(frozen=True, slots=True)
class RevisitFacts:
    context: RevisitContext
    facts: StartupFacts
    journal_choice: str | None = None


@dataclass(frozen=True, slots=True)
class RevisitAttempt:
    context: RevisitContext
    baseline: tuple[MetaField, ...]
    choices: InitialChoices
    now: datetime


@dataclass(frozen=True, slots=True)
class RevisitReceipt:
    state: str
    attempt: RevisitAttempt
    current_fields: tuple[MetaField, ...]
    changed: tuple[str, ...] = ()
    warning_facts: tuple[str, str] | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class RevisitResult:
    state: str
    receipt: RevisitReceipt | None = None


def valid_context(context: object) -> bool:
    """Validate shape only; the engine separately admits its actually issued token."""
    return (
        type(context) is RevisitContext
        and all(type(value) is int and value > 0 for value in (context.engine_id, context.owner, context.request))
        and type(context.startup) is StartupContext
        and (context.journal_choice_allowed is None or type(context.journal_choice_allowed) is bool)
    )


def valid_fields(fields: object, *, optional: bool = False) -> bool:
    """Keep absence, empty text and unknown baselines distinct without acquiring data."""
    if optional and fields == ():
        return True
    return (
        type(fields) is tuple
        and len(fields) == len(CHOICE_KEYS)
        and all(type(field) is MetaField for field in fields)
        and tuple(field.key for field in fields) == CHOICE_KEYS
        and all(
            type(field.present) is bool
            and (
                (field.present and field.sql_type == "text" and type(field.raw) is str)
                or (not field.present and field.sql_type is None and field.raw is None)
            )
            for field in fields
        )
    )


def normalize_choices(choices: InitialChoices, *, rules: GameRules) -> InitialChoices:
    """Normalize only explicit intents with the existing power and preference keys."""
    if (
        type(choices) is not InitialChoices
        or type(choices.power) is not str
        or type(choices.faction) is not str
        or (choices.no_squadron is not None and type(choices.no_squadron) is not bool)
        or choices.language is not None
        or (choices.journal_dir is not None and (type(choices.journal_dir) is not str or not choices.journal_dir))
    ):
        raise ValueError("Invalid revisit choices")
    power = profile.normalize_power(choices.power)
    if power not in rules.headquarters:
        raise ValueError("Invalid revisit power")
    selected = None if choices.journal_dir is None else str(Path(choices.journal_dir).expanduser())
    activities, methods = choices.activities, choices.methods
    if activities is None:
        if methods is not None:
            raise ValueError("Methods require explicit activities")
    elif (
        type(activities) is not frozenset
        or not activities
        or any(type(key) is not str or key not in candidates.SCOREABLE_ACTIVITIES for key in activities)
    ):
        raise ValueError("Invalid revisit activities")
    elif "sell_mined_resources" in activities:
        if (
            type(methods) is not frozenset
            or not methods
            or any(type(key) is not str or key not in METHODS for key in methods)
        ):
            raise ValueError("Invalid revisit mining methods")
    elif methods is not None:
        raise ValueError("Inactive mining methods are not an intent")
    return InitialChoices(power, choices.faction.strip(), None, selected, activities, methods, choices.no_squadron)
