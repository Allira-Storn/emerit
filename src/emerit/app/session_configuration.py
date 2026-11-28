# SPDX-License-Identifier: GPL-3.0-or-later
"""Immutable observations of the canonical in-memory session configuration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from emerit.config import Settings
from emerit.i18n import Lang

SOURCE_KEYS = frozenset({"power", "required_pad", "journal_dir"})


@dataclass(frozen=True, slots=True)
class SourceReceipt:
    """One owner's received causes, separate from canonical configuration pairs."""

    owner: object
    settings: Settings
    generation: int
    chosen_keys: frozenset[str]


def valid_sources(settings: Settings, sources: object) -> bool:
    """Validate the optional observation's shape; its consumer checks the owner."""
    return (
        type(sources) is SourceReceipt
        and sources.owner is not None
        and sources.settings is settings
        and type(sources.generation) is int
        and sources.generation >= 0
        and type(sources.chosen_keys) is frozenset
        and all(type(key) is str for key in sources.chosen_keys)
        and sources.chosen_keys <= SOURCE_KEYS
    )


@dataclass(frozen=True, slots=True)
class TermReceipt:
    """One owner's active display term, acquired outside the row renderer."""

    owner: object
    generation: int
    installed_code: str
    lang: Lang
    word: str
    tooltip: str
    family: str = "item"
    key: str = "stronghold_carrier"


@dataclass(frozen=True, slots=True)
class Snapshot:
    settings: Settings
    rows: tuple[tuple[str, str], ...]
    sources: SourceReceipt | None = None


def receive(settings: Settings, values: Mapping[str, str], *, sources: SourceReceipt | None = None) -> Snapshot:
    """Keep every canonical pair, including legitimate empty string values."""
    if not isinstance(values, Mapping) or not values:
        raise ValueError("Session configuration mapping unavailable")
    rows = tuple(values.items())
    if any(type(key) is not str or not key or type(value) is not str for key, value in rows):
        raise ValueError("Invalid session configuration pair")
    if len({key for key, _value in rows}) != len(rows):
        raise ValueError("Duplicate session configuration key")
    return Snapshot(settings, rows, sources if valid_sources(settings, sources) else None)


def to_text(snapshot: Snapshot, *, title: str, notice: str) -> str:
    """Copy displayed prose and every received pair without display wrapping."""
    return "\n".join((title, notice, "", *(f"{key} = {value}" for key, value in snapshot.rows))) + "\n"
