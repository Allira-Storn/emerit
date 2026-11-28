# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Explicit candidate checks, independent of their displayed language."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from emerit import rank_prose as prose

SIGNATURE = 1
PARAMETER = "check_points_version"


def _point_text(value: Any) -> Any:
    """Preserve an explicitly composed leaf at the native string conversion."""
    return value if prose.is_structured() and prose.is_owned(value) else str(value)


@dataclass(frozen=True, slots=True)
class Point:
    """One check with separate terminal prose, interface parts and operational keys."""

    text: str
    label: str
    detail: str = ""
    kind: str = ""
    automatic: bool = False
    commands: tuple[str, ...] = ()
    mining: bool = False

    @property
    def display(self) -> str:
        """Full interface prose, retaining manual punctuation and omitting terminal commands."""
        return self.label if self.commands else self.text

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Point:
        return cls(
            text=_point_text(data.get("text") or ""),
            label=_point_text(data.get("label") or data.get("text") or ""),
            detail=_point_text(data.get("detail") or ""),
            kind=str(data.get("kind") or ""),
            automatic=bool(data.get("automatic")),
            commands=tuple(str(command) for command in data.get("commands") or ()),
            mining=bool(data.get("mining")),
        )


def points(candidate: Mapping[str, Any], *, verified: bool = False) -> list[Point]:
    """Read structured checks; old rows remain visible without inferring any action."""
    evidence = candidate.get("evidence") or {}
    stored = evidence.get("verified_points" if verified else "check_points")
    if isinstance(stored, list):
        return [Point.from_dict(item) for item in stored if isinstance(item, Mapping)]
    legacy = evidence.get("verified") if verified else candidate.get("checklist")
    return [Point(str(item), str(item)) for item in legacy or []]


def reasons(
    candidate: Mapping[str, Any],
    *,
    exclude: frozenset[str] = frozenset(),
    context: prose.RankProseContext | None = None,
) -> list[str]:
    """Select reasons by explicit keys; legacy text remains readable without classification."""
    stored = (candidate.get("evidence") or {}).get("reason_points")
    if isinstance(stored, list):
        return [
            prose.render(item["text"], context)
            if context is not None and prose.is_owned(item["text"])
            else str(item["text"])
            for item in stored
            if item.get("kind") not in exclude
        ]
    return [
        prose.render(item, context) if context is not None and prose.is_owned(item) else str(item)
        for item in candidate.get("reasons") or []
    ]
