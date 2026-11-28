# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Project already owned text to whole-origin, non-overlapping UTF-16 matches."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from emerit import terms


@dataclass(frozen=True, slots=True)
class FindProjection:
    """An immutable projection produced by project_text, independent of any reader."""

    raw_text: str
    folded_text: str
    utf16_spans: tuple[tuple[int, int], ...]
    boundaries: tuple[bool, ...]

    def __post_init__(self) -> None:
        if type(self.raw_text) is not str or type(self.folded_text) is not str:
            raise TypeError("Find projection text must be a string")
        if type(self.utf16_spans) is not tuple or type(self.boundaries) is not tuple:
            raise TypeError("Find projection maps must be tuples")
        if len(self.utf16_spans) != len(self.folded_text) or len(self.boundaries) != len(self.folded_text) + 1:
            raise ValueError("Find projection dimensions differ")
        if any(type(value) is not bool for value in self.boundaries):
            raise TypeError("Find projection boundaries must be booleans")
        if not self.boundaries[0] or not self.boundaries[-1]:
            raise ValueError("Find projection endpoints must be boundaries")
        length = sum(2 if ord(character) > 0xFFFF else 1 for character in self.raw_text)
        previous = (0, 0)
        for span in self.utf16_spans:
            if type(span) is not tuple or len(span) != 2 or any(type(value) is not int for value in span):
                raise TypeError("Find projection spans must be integer pairs")
            if not 0 <= span[0] < span[1] <= length or span[0] < previous[0] or span[1] < previous[1]:
                raise ValueError("Find projection spans are outside their ordered source")
            previous = span
        if self.folded_text != terms.fold(self.raw_text):
            raise ValueError("Find projection differs from the canonical fold")


def project_text(raw_text: str) -> FindProjection:
    """Trace the canonical fold without discarding origins inside an expansion."""
    if type(raw_text) is not str:
        raise TypeError("Raw find text must be a string")
    starts: list[int] = []
    ends: list[int] = []
    pieces: list[tuple[str, int]] = []
    position = 0
    extend_previous = False
    for character in raw_text:
        end = position + (2 if ord(character) > 0xFFFF else 1)
        decomposed = unicodedata.normalize("NFKD", character)
        kept = "".join(value for value in decomposed if not unicodedata.combining(value))
        folded = kept.replace("’", "'").replace("`", "'").casefold()
        if not folded:
            if extend_previous:
                ends[-1] = end
        else:
            origin = len(starts)
            starts.append(position)
            ends.append(end)
            pieces.extend((value, origin) for value in folded)
            extend_previous = not folded[-1].isspace() and folded[-1] not in "\ufdd0\ufdd1\ufffc"
        position = end

    # Collapse whitespace globally, retaining every origin of the one emitted space.
    tokens: list[tuple[str, tuple[int, ...]]] = []
    whitespace: list[int] = []
    for character, origin in pieces:
        if character.isspace():
            if tokens and (not whitespace or whitespace[-1] != origin):
                whitespace.append(origin)
            continue
        if whitespace:
            tokens.append((" ", tuple(whitespace)))
            whitespace.clear()
        tokens.append((character, (origin,)))

    first = [-1] * len(starts)
    last = [-1] * len(starts)
    spans: list[tuple[int, int]] = []
    for index, (_character, origins) in enumerate(tokens):
        spans.append((starts[origins[0]], ends[origins[-1]]))
        for origin in origins:
            if first[origin] < 0:
                first[origin] = index
            last[origin] = index

    # A prefix sum marks every boundary that would split one original scalar.
    changes = [0] * (len(tokens) + 2)
    for begin, finish in zip(first, last, strict=True):
        if begin >= 0:
            changes[begin + 1] += 1
            changes[finish + 1] -= 1
    active = 0
    boundaries = []
    for index in range(len(tokens) + 1):
        active += changes[index]
        boundaries.append(active == 0)
    return FindProjection(
        raw_text, "".join(character for character, _origins in tokens), tuple(spans), tuple(boundaries)
    )


def find_ranges(projection: FindProjection, query: str) -> tuple[tuple[int, int], ...]:
    """Find whole-origin ranges from left to right, never overlapping in UTF-16."""
    if type(projection) is not FindProjection or type(query) is not str:
        raise TypeError("Find requires a canonical projection and string query")
    needle = terms.fold(query)
    if not needle:
        return ()
    ranges: list[tuple[int, int]] = []
    offset = 0
    while True:
        start = projection.folded_text.find(needle, offset)
        if start < 0:
            break
        finish = start + len(needle)
        if projection.boundaries[start] and projection.boundaries[finish]:
            span = (projection.utf16_spans[start][0], projection.utf16_spans[finish - 1][1])
            if not ranges or span[0] >= ranges[-1][1]:
                ranges.append(span)
                offset = finish
                continue
        offset = start + 1
    return tuple(ranges)
