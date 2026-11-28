# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Detached, cooperatively frozen GameRules for one owner's lifetime.

Ordinary container mutations are refused before callbacks or partial changes.
Explicit superclass calls, private writes and Python introspection can bypass
this contract; these containers are not a security sandbox. No runtime rule
editing, file access or persistence is provided here. Generic pickle/asdict
compatibility of frozen containers is not promised; use the plain snapshot.

Sealing and plain snapshots cost O(graph size), with bounded accepted input
structure. They do not bound memory already owned by callers or all execution
latency. A successful seal precedes token issuance. A token covers this rule
graph only, never separate configuration, role or market owners.
"""

from __future__ import annotations

import math
import threading
from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass
from typing import Any
from uuid import uuid4

from emerit import rules as rules_module
from emerit.rank_prose import RuleSource
from emerit.rules import GameRules


class RulesSnapshotError(ValueError):
    """The graph, provenance or owner lifetime cannot be received."""


@dataclass(frozen=True, slots=True)
class RulesLimits:
    max_nodes: int = 200_000
    max_depth: int = 64
    max_string_bytes: int = 4 * 1024 * 1024
    max_int_bits: int = 4096

    def __post_init__(self):
        if any(type(getattr(self, field.name)) is not int or getattr(self, field.name) <= 0 for field in fields(self)):
            raise RulesSnapshotError("Rule snapshot limits must be positive integers")


_DEFAULT_LIMITS = RulesLimits()


def _refuse_mutation(*_args, **_kwargs):
    raise TypeError("Received rule containers cannot be mutated")


class FrozenDict(dict):
    """A sealed dict; shallow results may share only sealed nested children."""

    __slots__ = ()
    __init__ = __setitem__ = __delitem__ = __ior__ = _refuse_mutation
    clear = pop = popitem = setdefault = update = _refuse_mutation
    fromkeys = classmethod(_refuse_mutation)

    def __copy__(self):
        return dict(self)

    def __deepcopy__(self, memo):
        result = {}
        memo[id(self)] = result
        for key, value in self.items():
            result[deepcopy(key, memo)] = deepcopy(value, memo)
        return result


class FrozenList(list):
    """A sealed list retaining list equality; deepcopy returns an ordinary list."""

    __slots__ = ()
    __init__ = __setitem__ = __delitem__ = __iadd__ = __imul__ = _refuse_mutation
    append = extend = insert = pop = remove = clear = reverse = sort = _refuse_mutation

    def __copy__(self):
        return list(self)

    def __deepcopy__(self, memo):
        result = []
        memo[id(self)] = result
        result.extend(deepcopy(value, memo) for value in self)
        return result


_RULE_TYPES = frozenset(
    item
    for item in vars(rules_module).values()
    if isinstance(item, type)
    and item.__module__ == rules_module.__name__
    and is_dataclass(item)
    and item.__dataclass_params__.frozen
) | {RuleSource}


def _seal(value: Any, limits: RulesLimits):
    memo, active = {}, set()
    nodes = string_bytes = 0

    def visit(item, depth=0):
        nonlocal nodes, string_bytes
        nodes += 1
        if nodes > limits.max_nodes or depth > limits.max_depth:
            raise RulesSnapshotError("Rule graph exceeds its structural limits")
        kind = type(item)
        if kind in (type(None), bool, int, float, str):
            if kind is int and item.bit_length() > limits.max_int_bits:
                raise RulesSnapshotError("Rule integer exceeds its bit limit")
            if kind is float and not math.isfinite(item):
                raise RulesSnapshotError("Rule graph contains a non-finite number")
            if kind is str:
                if len(item) > limits.max_string_bytes - string_bytes:
                    raise RulesSnapshotError("Rule graph exceeds its string byte limit")
                for char in item:
                    ordinal = ord(char)
                    if 0xD800 <= ordinal <= 0xDFFF:
                        raise RulesSnapshotError("Rule graph contains invalid Unicode")
                    string_bytes += 1 if ordinal < 128 else 2 if ordinal < 2048 else 3 if ordinal < 65536 else 4
                    if string_bytes > limits.max_string_bytes:
                        raise RulesSnapshotError("Rule graph exceeds its string byte limit")
            return item
        identity = id(item)
        if identity in active:
            raise RulesSnapshotError("Rule graph contains a cycle")
        if identity in memo:
            return memo[identity]
        active.add(identity)
        try:
            if kind is dict:
                result = dict.__new__(FrozenDict)
                for key, child in item.items():
                    if type(key) is not str:
                        raise RulesSnapshotError("Rule mappings require exact string keys")
                    dict.__setitem__(result, visit(key, depth + 1), visit(child, depth + 1))
            elif kind is list:
                result = list.__new__(FrozenList)
                for child in item:
                    list.append(result, visit(child, depth + 1))
            elif kind is tuple:
                result = tuple(visit(child, depth + 1) for child in item)
            elif kind is frozenset:
                result = frozenset(visit(child, depth + 1) for child in item)
            elif kind in _RULE_TYPES:
                result = object.__new__(kind)
                for field in fields(item):
                    object.__setattr__(result, field.name, visit(getattr(item, field.name), depth + 1))
            else:
                raise RulesSnapshotError("Rule graph contains an unsupported value type")
            memo[identity] = result
            return result
        finally:
            active.remove(identity)

    return visit(value)


class RulesOwner:
    """Receive already-parsed rules before exposure; prohibit root replacement.

    Loading/parsing must be exclusively owned until this constructor returns:
    sealing does not synchronize a concurrently changing original input graph.
    An absent source may be frozen/read but cannot acquire a continuity token.
    The caller must bind its actual Engine rules/source identities on every
    stamp check and keep separate owners' generations independently covered.
    """

    __slots__ = ("_rules", "_source", "_lock", "_token", "_active")

    def __init__(self, rules: GameRules, source: RuleSource | None, *, limits: RulesLimits = _DEFAULT_LIMITS):
        if hasattr(self, "_lock"):
            raise RulesSnapshotError("Rule owners cannot be reinitialized")
        if type(rules) is not GameRules or type(limits) is not RulesLimits:
            raise RulesSnapshotError("Unknown rule root or limits")
        if source is not None and (
            type(source) is not RuleSource or source.rules is not rules or type(source.bundled) is not bool
        ):
            raise RulesSnapshotError("Rule source does not name the loaded rule graph")
        self._rules, self._source = _seal((rules, source), limits)
        self._lock = threading.RLock()
        self._token = uuid4().hex
        self._active = True

    @property
    def rules(self) -> GameRules:
        return self._rules

    @property
    def source(self) -> RuleSource | None:
        return self._source

    def stamp(self, expected_rules: GameRules, expected_source: RuleSource | None) -> str:
        """Return a fresh-lifetime UUID only for this exact received pair."""
        with self._lock:
            if (
                not self._active
                or expected_rules is not self._rules
                or expected_source is not self._source
                or self._source is None
                or self._source.rules is not self._rules
            ):
                raise RulesSnapshotError("Rule ownership or loader source is unavailable")
            return self._token

    def plain(self) -> tuple[GameRules, RuleSource | None]:
        """Copy the complete pair with one memo; return ordinary dict/list data.

        Digest and fingerprint the identical returned rules photo. The generic
        ranking canonicalizer deliberately rejects FrozenList subclasses; this
        method does not alter that canonicalizer or infer integration coverage.
        """
        with self._lock:
            if not self._active:
                raise RulesSnapshotError("Rule owner is retired")
            return deepcopy((self._rules, self._source))

    def close(self) -> None:
        """Permanently retire authority; existing frozen aliases stay immutable."""
        with self._lock:
            self._active = False

    def __copy__(self):
        raise RulesSnapshotError("Rule ownership cannot be copied")

    def __deepcopy__(self, _memo):
        raise RulesSnapshotError("Rule ownership cannot be copied")
