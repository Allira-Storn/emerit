# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Filter values and exact activity medians for one set of ranked rows."""

from __future__ import annotations

import hashlib
import json
import math
from array import array
from collections import Counter, defaultdict
from statistics import median
from typing import Any

PARAMETER = "ranking_filter_values"
FACETS = ("power", "state", "method", "activity", "bgs", "bgs", "doing")
# An unusual dataset can always use the ordinary row reader. The optional
# publication summary collects at most one million numeric samples.
_MAX_SAMPLES = 1024 * 1024
_MAX_LABELS = 512
_MAX_LABEL_LENGTH = 256
_MAX_TEXT = 64 * 1024
_CODES = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


class FilterValues:
    """Collect the same raw keys for the stored summary and the SQL fallback."""

    def __init__(self) -> None:
        self.found: dict[str, set[str]] = {name: set() for name in FACETS}
        self.values: defaultdict[str, array] = defaultdict(lambda: array("d"))
        self.lead: Counter[str] = Counter()
        self.rows: Counter[str] = Counter()
        self.samples = 0
        self._leaders: list[str] | None = []

    def add(self, status, labels, scores, *, bounded: bool = False) -> bool:
        for name, value in zip(FACETS, labels, strict=True):
            if bounded and value is not None and (type(value) is not str or len(value) > _MAX_LABEL_LENGTH):
                return False
            if value:
                self.found[name].add(str(value))
        kept = status != "exclu"
        doing = labels[-1]
        if doing:
            self.rows[str(doing)] += 1
            if kept:
                self.lead[str(doing)] += 1
        if kept:
            for item in scores.values() if isinstance(scores, dict) else scores if isinstance(scores, list) else ():
                merits = item.get("merits_per_hour") if isinstance(item, dict) else None
                if merits is None:
                    continue
                key = item.get("key")
                if bounded and (type(key) is not str or len(key) > _MAX_LABEL_LENGTH):
                    return False
                rate = float(merits)
                if bounded and (not math.isfinite(rate) or self.samples >= _MAX_SAMPLES):
                    return False
                self.values[str(key)].append(rate)
                self.samples += 1
                if bounded and len(self.values) > _MAX_LABELS:
                    return False
        return not bounded or sum(map(len, self.found.values())) <= _MAX_LABELS

    def add_captured(self, row: tuple[Any, ...], evidence: dict[str, Any]) -> bool:
        """Decline the optional summary if SQL would coerce an unusual JSON value."""
        labels = (
            row[5],
            row[6],
            evidence.get("best_method"),
            evidence.get("pp_activity"),
            evidence.get("faction_state"),
            evidence.get("station_state"),
            evidence.get("best_activity"),
        )
        scores = evidence.get("activity_scores")
        if scores is not None and not isinstance(scores, (list, dict)):
            return False
        # Capture supplies contiguous ranks. Keep the optional lookup bounded
        # independently of the filter menus, which are useful even on larger runs.
        if self._leaders is not None:
            if len(self._leaders) >= _MAX_TEXT or row[0] != len(self._leaders) + 1:
                self._leaders = None
            else:
                self._leaders.append(labels[-1] or "")
        try:
            return self.add(row[3], labels, scores, bounded=True)
        except (ValueError, OverflowError, TypeError):
            return False

    def result(self) -> dict[str, Any]:
        stats = {
            key: {"median": median(values), "count": len(values), "lead": self.lead[key], "rows": self.rows[key]}
            for key, values in self.values.items()
        }
        for key, count in self.rows.items():
            stats.setdefault(key, {"median": None, "count": 0, "lead": self.lead[key], "rows": count})
        return {**{key: sorted(value) for key, value in self.found.items()}, "lead": stats}

    def encode(self) -> str | None:
        try:
            values = self.result()
            text = json.dumps(values, separators=(",", ":"), allow_nan=False)
        except ValueError:  # A median of finite limits can still overflow.
            return None
        if self._leaders and len(values["doing"]) <= len(_CODES):
            codes = dict(zip(values["doing"], _CODES, strict=False))
            leaders = "".join(codes.get(key, "-") for key in self._leaders)
            indexed = json.dumps({**values, "leaders": leaders}, separators=(",", ":"), allow_nan=False)
            if len(indexed) <= _MAX_TEXT:
                return indexed
        return text if len(text) <= _MAX_TEXT else None


def _digest(text: str, payload_digest: str) -> str:
    return hashlib.sha256(
        b"emerit-ranking-filters-v1\x00" + payload_digest.encode("ascii") + text.encode("ascii")
    ).hexdigest()


def pack(text: str, payload_digest: str) -> dict[str, Any]:
    return {"version": 1, "values": text, "digest": _digest(text, payload_digest)}


def _valid_stat(value: Any, row_count: int) -> bool:
    if not isinstance(value, dict) or set(value) != {"median", "count", "lead", "rows"}:
        return False
    if not all(type(value[name]) is int for name in ("count", "lead", "rows")):
        return False
    if not (0 <= value["lead"] <= value["rows"] <= row_count and 0 <= value["count"] <= _MAX_SAMPLES):
        return False
    mid = value["median"]
    if value["count"] == 0:
        return mid is None
    return type(mid) is float and math.isfinite(mid)


def unpack(packet: Any, payload_digest: str, row_count: int, *, include_leaders: bool = False) -> dict[str, Any] | None:
    if not isinstance(packet, dict) or type(packet.get("version")) is not int or packet["version"] != 1:
        return None
    text = packet.get("values")
    if (
        type(text) is not str
        or len(text) > _MAX_TEXT
        or not text.isascii()
        or packet.get("digest") != _digest(text, payload_digest)
    ):
        return None
    try:
        values = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(values, dict):
        return None
    leaders = values.pop("leaders", None)
    if set(values) != {*FACETS, "lead"} or not isinstance(values["lead"], dict):
        return None
    for name in set(FACETS):
        labels = values[name]
        if not isinstance(labels, list) or len(labels) > _MAX_LABELS:
            return None
        if any(type(label) is not str or not 0 < len(label) <= _MAX_LABEL_LENGTH for label in labels):
            return None
        if sorted(set(labels)) != labels:
            return None
    if sum(len(values[name]) for name in set(FACETS)) > _MAX_LABELS:
        return None
    stats = values["lead"]
    if len(stats) > 2 * _MAX_LABELS or any(
        len(key) > _MAX_LABEL_LENGTH or not _valid_stat(value, row_count) for key, value in stats.items()
    ):
        return None
    if {key for key, value in stats.items() if value["rows"]} != set(values["doing"]):
        return None
    if sum(value["rows"] for value in stats.values()) > row_count:
        return None
    if sum(value["count"] for value in stats.values()) > _MAX_SAMPLES:
        return None
    if (
        include_leaders
        and isinstance(leaders, str)
        and len(leaders) == row_count
        and len(values["doing"]) <= len(_CODES)
    ):
        expected = {_CODES[i]: stats[key]["rows"] for i, key in enumerate(values["doing"])}
        expected["-"] = row_count - sum(expected.values())
        if Counter(leaders) == Counter(expected):
            values["leaders"] = leaders
    return values


def leading_activity_mask(packet: Any, payload_digest: str, row_count: int, selected: frozenset[str]) -> bytes | None:
    """Return one flag per rank, or let the reader filter the original rows."""
    values = unpack(packet, payload_digest, row_count, include_leaders=True)
    if values is None:
        return None
    if selected.isdisjoint(values["doing"]):
        return bytes(row_count)
    if "leaders" not in values:
        return None
    flags = bytearray(256)
    for index, key in enumerate(values["doing"]):
        flags[ord(_CODES[index])] = int(key in selected)
    return values["leaders"].encode("ascii").translate(bytes(flags))
