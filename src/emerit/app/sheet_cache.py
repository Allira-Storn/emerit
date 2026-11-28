# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Bounded RAM values received by the window's system sheets.

The cache owns no worker admission, clock, widget, connection or command. Its
callers retain those responsibilities and only put values after native admission.
"""

from __future__ import annotations

import math
import sys
from collections import OrderedDict
from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
from itertools import count
from threading import Event
from types import MappingProxyType, MemberDescriptorType
from typing import Any

from emerit import markets, msg, sheet

_VALUE_MODULES = frozenset(
    {
        "emerit.acquisition_advice",
        "emerit.activity_scenarios",
        "emerit.applied_rules",
        "emerit.app.present",
        "emerit.app.track_view",
        "emerit.bgs_goals",
        "emerit.candidates",
        "emerit.combat",
        "emerit.ground",
        "emerit.guide",
        "emerit.journal.status",
        "emerit.loops",
        "emerit.markets",
        "emerit.mining_loops",
        "emerit.mixed_hold",
        "emerit.rank_prose",
        "emerit.sheet",
        "emerit.strategy",
        "emerit.trials",
    }
)
_EXCLUDED_TYPES = frozenset({"RequestContext", "GoalContext", "GoalWriteReceipt", "RulesCapture", "LoopContext"})
_SOURCE_DOMAINS = (
    "guide",
    "powerplay",
    "combat",
    "recap",
    "here_gauge",
    "here_focus",
    "markets:here",
    "markets:around",
    "ground:survey",
    "other",
)
_cache_identities = count(1)


def _source_domain(section: str) -> str:
    """Keep an arbitrary section name out of the bounded source-fence book."""
    if type(section) is not str or not section:
        raise ValueError("A source revision needs a named section")
    if section in _SOURCE_DOMAINS:
        return section
    if section == "guide:mining":
        return "guide"
    if section.startswith(("markets:around:", "markets-around:")):
        return "markets:around"
    if section == "markets-here":
        return "markets:here"
    if section in ("ground", "ground:error"):
        return "ground:survey"
    return "other"


@dataclass(frozen=True, slots=True)
class _ValueType:
    names: tuple[str, ...]
    immutable: bool
    named_tuple: bool = False
    init_names: tuple[str, ...] | None = None
    constants: tuple[tuple[str, Any], ...] = ()


_value_types: dict[type, _ValueType] = {}


@dataclass(frozen=True, slots=True)
class _MessageType:
    names: tuple[str, ...]
    slots: tuple[MemberDescriptorType, ...]


def _message_type(cls: type, *owners: tuple[type, tuple[str, ...]]) -> _MessageType:
    """Capture only the literal native slot declarations named below."""
    if cls.__module__ != msg.__name__ or vars(msg).get(cls.__name__) is not cls:
        raise TypeError("A sheet-cache message needs its exact native class")
    names, slots = [], []
    for owner, fields_ in owners:
        for name in fields_:
            descriptor = vars(owner).get(name)
            if type(descriptor) is not MemberDescriptorType:
                raise TypeError("A sheet-cache message needs its declared native slots")
            names.append(name)
            slots.append(descriptor)
    return _MessageType(tuple(names), tuple(slots))


_MESSAGE_BASE = (msg.Msg, ("args", "named", "template"))
_message_types = {
    msg.Msg: _message_type(msg.Msg, _MESSAGE_BASE),
    msg.Plural: _message_type(msg.Plural, _MESSAGE_BASE, (msg.Plural, ("count", "plural"))),
    msg.Ctx: _message_type(msg.Ctx, _MESSAGE_BASE, (msg.Ctx, ("context",))),
    msg.Num: _message_type(msg.Num, (msg.Num, ("value",))),
    msg.Signed: _message_type(msg.Signed, (msg.Signed, ("value",))),
    msg.Pct: _message_type(msg.Pct, (msg.Pct, ("digits", "value"))),
    msg.Pts: _message_type(msg.Pts, (msg.Pts, ("signed", "value"))),
    msg.Dur: _message_type(msg.Dur, (msg.Dur, ("hours",))),
    msg.Ago: _message_type(msg.Ago, (msg.Ago, ("fine", "hours"))),
    msg.Day: _message_type(msg.Day, (msg.Day, ("moment",))),
    msg.Date: _message_type(msg.Date, (msg.Date, ("local", "moment"))),
    msg.DayTime: _message_type(msg.DayTime, (msg.DayTime, ("moment",))),
    msg.Of: _message_type(msg.Of, (msg.Of, ("name",))),
    msg.Names: _message_type(msg.Names, (msg.Names, ("limit", "names"))),
    msg.Join: _message_type(msg.Join, (msg.Join, ("items", "separator"))),
    msg.Bound: _message_type(msg.Bound, (msg.Bound, ("active", "kind", "value"))),
    msg.Term: _message_type(msg.Term, (msg.Term, ("family", "inline", "key", "short"))),
    msg.States: _message_type(msg.States, (msg.States, ("values",))),
    msg.Ordinal: _message_type(msg.Ordinal, (msg.Ordinal, ("number",))),
    msg.Cap: _message_type(msg.Cap, (msg.Cap, ("value",))),
    msg.Sentence: _message_type(msg.Sentence, (msg.Sentence, ("value",))),
    msg.Quote: _message_type(msg.Quote, (msg.Quote, ("value",))),
    msg.Rule: _message_type(msg.Rule, (msg.Rule, ("faction", "text"))),
}


def _message_shape(cls: type, spec: _MessageType, values: tuple[Any, ...]) -> bool:
    """Refuse malformed storage without rendering, coercing or calling a value."""
    fields_ = dict(zip(spec.names, values, strict=True))
    if cls in (msg.Msg, msg.Plural, msg.Ctx):
        if type(fields_["template"]) is not str or type(fields_["args"]) is not tuple:
            return False
        named = fields_["named"]
        if type(named) is not tuple or any(
            type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str for pair in named
        ):
            return False
        names = tuple(pair[0] for pair in named)
        if names != tuple(sorted(names)) or len(names) != len(set(names)):
            return False
        if cls is msg.Plural:
            return type(fields_["count"]) is int and type(fields_["plural"]) is str
        return cls is not msg.Ctx or type(fields_["context"]) is str
    if cls is msg.Num:
        return type(fields_["value"]) in (type(None), bool, int, float)
    if cls is msg.Signed:
        return type(fields_["value"]) is float
    if cls is msg.Pct:
        return type(fields_["digits"]) is int and type(fields_["value"]) in (type(None), int, float)
    if cls is msg.Pts:
        return type(fields_["signed"]) is bool and type(fields_["value"]) in (type(None), int, float)
    if cls is msg.Dur:
        return type(fields_["hours"]) is float
    if cls is msg.Ago:
        return type(fields_["fine"]) is bool and type(fields_["hours"]) in (type(None), float)
    if cls in (msg.Day, msg.DayTime):
        return type(fields_["moment"]) is datetime
    if cls is msg.Date:
        return type(fields_["moment"]) in (type(None), datetime) and type(fields_["local"]) is bool
    if cls is msg.Of:
        return type(fields_["name"]) is str
    if cls is msg.Names:
        return (
            type(fields_["limit"]) is int
            and type(fields_["names"]) is tuple
            and all(type(name) is str for name in fields_["names"])
        )
    if cls is msg.Join:
        return type(fields_["items"]) is tuple and type(fields_["separator"]) is str
    if cls is msg.Bound:
        return type(fields_["active"]) is bool and type(fields_["kind"]) is str
    if cls is msg.Term:
        return all(type(fields_[name]) is bool for name in ("inline", "short")) and type(fields_["family"]) is str
    if cls is msg.States:
        return type(fields_["values"]) is tuple
    if cls is msg.Ordinal:
        return type(fields_["number"]) is int
    if cls is msg.Rule:
        return type(fields_["faction"]) is str and type(fields_["text"]) is str
    return cls in (msg.Cap, msg.Sentence, msg.Quote)


def register_types(*classes: type) -> None:
    """Explicitly admit native value classes, never arbitrary dataclasses.

    Owners name their pure classes at their import site. Their fields are recorded
    once here; unsupported children still make the whole put non-retainable.
    Worker contexts and operational objects have no cache representation.
    """
    pending: dict[type, _ValueType] = {}
    for cls in classes:
        if not isinstance(cls, type) or cls.__module__ not in _VALUE_MODULES or cls.__name__ in _EXCLUDED_TYPES:
            raise TypeError("Unsupported sheet-cache value class")
        module = sys.modules.get(cls.__module__)
        if module is None or vars(module).get(cls.__name__) is not cls:
            raise TypeError("Sheet-cache value class is not its native module's class")
        if is_dataclass(cls):
            declared = fields(cls)
            constants = tuple(value for value in declared if not value.init)
            if any(value.default is MISSING or value.default_factory is not MISSING for value in constants):
                raise TypeError("Sheet-cache non-constructor fields must be declared constants")
            if any(type(value.default) not in (type(None), bool, int, float, str) for value in constants):
                raise TypeError("Sheet-cache constants must be plain immutable values")
            pending[cls] = _ValueType(
                tuple(value.name for value in declared),
                bool(cls.__dataclass_params__.frozen),
                init_names=tuple(value.name for value in declared if value.init),
                constants=tuple((value.name, value.default) for value in constants),
            )
        elif issubclass(cls, tuple) and isinstance(getattr(cls, "_fields", None), tuple):
            pending[cls] = _ValueType(cls._fields, True, True)
        else:
            raise TypeError("Sheet-cache values must be declared native records")
    _value_types.update(pending)


register_types(
    sheet.Table,
    sheet.Section,
    sheet.Fact,
    sheet.Document,
    sheet.FacetReference,
    sheet.MiningQuoteDetail,
    markets.Market,
    markets.Listing,
    markets.Quote,
    markets.Line,
    markets.Offer,
    markets.Around,
)


def _immutable_key(value: Any, *, depth: int = 0) -> bool:
    """Keys use only immutable values; do not invoke an arbitrary hash method."""
    if depth > 128:
        return False
    cls = type(value)
    if cls in (type(None), bool, int, str, bytes):
        return True
    if cls is float:
        return math.isfinite(value)
    if cls in (tuple, frozenset):
        return all(_immutable_key(item, depth=depth + 1) for item in value)
    spec = _value_types.get(cls)
    return bool(
        spec and spec.immutable and all(_immutable_key(getattr(value, name), depth=depth + 1) for name in spec.names)
    )


@dataclass(frozen=True, slots=True)
class ProjectionKey:
    """A caller-owned RAM fingerprint, with no shared unknown-address sentinel."""

    address: int
    owner: str
    context: tuple[Any, ...] = ()
    source: tuple[Any, ...] = ()
    language: str = ""
    terms_language: str = ""
    prose: str = ""

    def __post_init__(self) -> None:
        if type(self.address) is not int or self.address <= 0 or type(self.owner) is not str or not self.owner:
            raise ValueError("A sheet projection needs a known address and owner")
        if type(self.context) is not tuple or type(self.source) is not tuple:
            raise TypeError("Sheet projection fingerprints must be tuples")
        if not all(type(value) is str for value in (self.language, self.terms_language, self.prose)):
            raise TypeError("Sheet projection languages must be plain strings")
        if not _immutable_key(self.context) or not _immutable_key(self.source):
            raise TypeError("Sheet projection fingerprints contain unsupported or mutable values")


@dataclass(frozen=True, slots=True)
class ReadingState:
    """Reading positions and identities, never pointers to presentation objects."""

    outer_scroll: int = 0
    inner_scroll: tuple[tuple[str, int], ...] = ()
    text_selection: tuple[tuple[str, int, int], ...] = ()
    row_key: tuple[Any, ...] = ()
    column_key: str | int | None = None
    collapsed: tuple[str, ...] = ()
    focus_role: str | None = None
    body: str | None = None
    anchor: str | None = None
    offset: int = 0
    extra: tuple[tuple[str, Any], ...] = ()


_value_types[ProjectionKey] = _ValueType(tuple(value.name for value in fields(ProjectionKey)), True)
_value_types[ReadingState] = _ValueType(tuple(value.name for value in fields(ReadingState)), True)


@dataclass(frozen=True, slots=True)
class CacheBudget:
    nodes: int = 0
    chars: int = 0

    def __add__(self, other: CacheBudget) -> CacheBudget:
        return CacheBudget(self.nodes + other.nodes, self.chars + other.chars)

    def __sub__(self, other: CacheBudget) -> CacheBudget:
        return CacheBudget(self.nodes - other.nodes, self.chars - other.chars)


class _NotRetainable(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Frozen:
    kind: str
    values: tuple[Any, ...]
    cls: type | None = None


class _Encoder:
    def __init__(self, max_nodes: int, max_chars: int) -> None:
        self.max_nodes, self.max_chars = max_nodes, max_chars
        self.nodes = self.chars = 0
        self.active: set[int] = set()

    @property
    def budget(self) -> CacheBudget:
        return CacheBudget(self.nodes, self.chars)

    def encode(self, value: Any, *, depth: int = 0) -> Any:
        if depth > 128:
            raise _NotRetainable
        self.nodes += 1
        cls = type(value)
        # Bytes are pure, but also consume the logical text allowance. An opaque
        # byte string must not bypass the bounded storage of strings.
        if cls in (str, bytes, sheet.BlockText, sheet.Gap):
            self.chars += len(value)
        if self.nodes > self.max_nodes or self.chars > self.max_chars:
            raise _NotRetainable
        if cls in (type(None), bool, int, str, bytes):
            return value
        if cls is float:
            if not math.isfinite(value):
                raise _NotRetainable
            return value
        if cls is datetime:
            if value.tzinfo is not None and type(value.tzinfo) is not timezone:
                raise _NotRetainable
            return value.replace()
        identity = id(value)
        if identity in self.active:
            raise _NotRetainable
        self.active.add(identity)
        try:
            if cls in (sheet.BlockText, sheet.Gap):
                return _Frozen(
                    "text",
                    (
                        str(value),
                        self.encode(value.key, depth=depth + 1),
                        self.encode(value.annotations, depth=depth + 1),
                    ),
                    cls,
                )
            if cls in (set, frozenset):
                return _Frozen(cls.__name__, (frozenset(self.encode(item, depth=depth + 1) for item in value),))
            if cls in (list, tuple):
                return _Frozen(cls.__name__, tuple(self.encode(item, depth=depth + 1) for item in value))
            if cls in (dict, MappingProxyType):
                return _Frozen(
                    "dict",
                    tuple(
                        (self.encode(key, depth=depth + 1), self.encode(item, depth=depth + 1))
                        for key, item in value.items()
                    ),
                )
            message = _message_types.get(cls)
            if message is not None:
                if vars(msg).get(cls.__name__) is not cls:
                    raise _NotRetainable
                try:
                    values = tuple(slot.__get__(value, cls) for slot in message.slots)
                except AttributeError:
                    raise _NotRetainable from None
                if not _message_shape(cls, message, values):
                    raise _NotRetainable
                return _Frozen("message", tuple(self.encode(item, depth=depth + 1) for item in values), cls)
            spec = _value_types.get(cls)
            if spec is not None:
                if any(
                    type(getattr(value, name)) is not type(default) or getattr(value, name) != default
                    for name, default in spec.constants
                ):
                    raise _NotRetainable
                return _Frozen(
                    "record", tuple(self.encode(getattr(value, name), depth=depth + 1) for name in spec.names), cls
                )
            raise _NotRetainable
        finally:
            self.active.remove(identity)


def _projection_graph(root: Any, *, omitted_from: Any = None, omitted: Any = None) -> set[int] | None:
    """Inspect supported containers without copying; refuse cycles or unknown shapes."""
    pending = [(root, False, 0)]
    active: set[int] = set()
    seen: set[int] = set()
    mutable: set[int] = set()
    visits = 0
    while pending:
        value, leaving, depth = pending.pop()
        cls = type(value)
        if leaving:
            active.remove(id(value))
            continue
        visits += 1
        if visits > 2_000_000 or depth > 128:
            return None
        if cls is float and not math.isfinite(value):
            return None
        if cls is datetime and value.tzinfo is not None and type(value.tzinfo) is not timezone:
            return None
        if cls in (type(None), bool, int, float, str, bytes, datetime):
            continue
        identity = id(value)
        if identity in active:
            return None
        if identity in seen:
            continue
        seen.add(identity)
        if len(seen) > 500_000:
            return None
        if cls in (dict, MappingProxyType):
            if len(value) > 25_000:
                return None
            children = []
            for name, item in value.items():
                children.append(name)
                if not (value is omitted_from and type(name) is str and name == "passages" and item is omitted):
                    children.append(item)
        elif cls in (list, tuple, set, frozenset):
            if len(value) > 50_000:
                return None
            children = value
        elif cls in (sheet.BlockText, sheet.Gap):
            children = (value.key, value.annotations)
        elif cls in _message_types:
            try:
                children = tuple(slot.__get__(value, cls) for slot in _message_types[cls].slots)
            except AttributeError:
                return None
            if vars(msg).get(cls.__name__) is not cls or not _message_shape(cls, _message_types[cls], children):
                return None
        elif cls in _value_types:
            try:
                children = tuple(getattr(value, name) for name in _value_types[cls].names)
            except AttributeError:
                return None
            if any(
                type(getattr(value, name)) is not type(default) or getattr(value, name) != default
                for name, default in _value_types[cls].constants
            ):
                return None
        else:
            return None
        if cls in (dict, list, set, MappingProxyType):
            mutable.add(identity)
        active.add(identity)
        pending.append((value, True, depth))
        pending.extend((child, False, depth + 1) for child in children)
    return mutable


def compact_guide_passages(value: Any) -> Any:
    """Omit unused combat details from a private guide copy, never its source."""
    from emerit.combat import CACHE_OMITTED_PASSAGES

    if type(value) is not dict or len(value) > 256 or any(type(name) is not str for name in value):
        return value
    if type(value.get("local_activities")) is not list:
        return value
    activities = value["local_activities"]
    if len(activities) > 16 or any(
        type(item) is not dict or len(item) > 256 or any(type(name) is not str for name in item) for item in activities
    ):
        return value
    if any(type(item.get("activity_key")) is not str for item in activities):
        return value
    matches = [index for index, item in enumerate(activities) if item.get("activity_key") == "powerplay_cz"]
    if len(matches) != 1:
        return value
    index = matches[0]
    activity = activities[index]
    detail = activity.get("detail_data")
    if type(detail) is not dict or len(detail) > 256 or any(type(name) is not str for name in detail):
        return value
    if CACHE_OMITTED_PASSAGES in detail:
        return value
    passages = detail.get("passages")
    if type(passages) is not list or not passages or len(passages) > 50_000:
        return value
    if any(type(item) is not dict for item in passages):
        return value
    omitted_ids = _projection_graph(passages)
    if omitted_ids is None:
        return value
    kept_ids = _projection_graph(value, omitted_from=detail, omitted=passages)
    if kept_ids is None:
        return value
    # Native combat groups may share small nested context lists with passages.
    # The encoder already restores each occurrence independently. A cross-link
    # to a whole passage or its list, however, is not the recognised shape.
    protected_ids = {id(passages), *(id(item) for item in passages)}
    if protected_ids.intersection(kept_ids):
        return value
    compact_detail = dict(detail)
    del compact_detail["passages"]
    compact_detail[CACHE_OMITTED_PASSAGES] = True
    profiles = detail.get("profiles")
    if (
        type(profiles) is dict
        and len(profiles) <= 256
        and all(type(name) is str for name in profiles)
        and type(profiles.get("history")) is list
    ):
        compact_detail["profiles"] = {name: item for name, item in profiles.items() if name != "history"}
    compact_activity = {**activity, "detail_data": compact_detail}
    compact_activities = list(activities)
    compact_activities[index] = compact_activity
    return {**value, "local_activities": compact_activities}


def _restore(value: Any) -> Any:
    if type(value) is not _Frozen:
        return value
    if value.kind == "text":
        return value.cls(value.values[0], _restore(value.values[1]), _restore(value.values[2]))
    if value.kind == "message":
        message = object.__new__(value.cls)
        spec = _message_types[value.cls]
        for slot, item in zip(spec.slots, value.values, strict=True):
            slot.__set__(message, _restore(item))
        return message
    if value.kind == "record":
        spec = _value_types[value.cls]
        restored = tuple(_restore(item) for item in value.values)
        if spec.named_tuple:
            return value.cls(*restored)
        values = dict(zip(spec.names, restored, strict=True))
        names = spec.names if spec.init_names is None else spec.init_names
        return value.cls(**{name: values[name] for name in names})
    if value.kind == "dict":
        return {_restore(key): _restore(item) for key, item in value.values}
    values = value.values[0] if value.kind in ("set", "frozenset") else value.values
    restored = (_restore(item) for item in values)
    return {"list": list, "tuple": tuple, "set": set, "frozenset": frozenset}[value.kind](restored)


@dataclass(frozen=True, slots=True)
class CachedValue:
    value: Any
    admission: tuple[Any, ...]
    received_at: float | None
    dirty: bool
    revision: int
    presented: bool = False
    superseded_by_mining: bool = False


@dataclass(frozen=True, slots=True)
class MarketHereMetadata:
    """Small immutable eligibility fields, without restoring market listings."""

    address: int
    selection_address: int
    selection_revision: int
    selection_signature: str
    selection_stamp: str
    selection_ids: tuple[int, ...]
    source_revision: tuple[int, ...]
    received_at: float
    dirty: bool


def _frozen_field(value: Any, name: str) -> Any:
    """Read a named frozen-dictionary field without restoring its siblings."""
    if type(value) is not _Frozen or value.kind != "dict" or len(value.values) > 256:
        return None
    return next((item for key, item in value.values if type(key) is str and key == name), None)


@dataclass(slots=True)
class _Stored:
    value: Any
    admission: Any
    received_at: float | None
    budget: CacheBudget
    revision: int
    dirty: bool = False
    presented: bool = False
    superseded_by_mining: bool = False


@dataclass(slots=True)
class _Entry:
    key_budget: CacheBudget
    sections: dict[str, _Stored]
    readings: dict[tuple[str, str, str | None], _Stored]
    budget: CacheBudget


@dataclass(slots=True)
class _SourceFence:
    birth: int
    wide: int = 0
    domains: dict[str, int] = field(default_factory=dict)
    guide_changed: Event | None = None

    def retire_guide(self) -> None:
        if self.guide_changed is not None:
            self.guide_changed.set()
            self.guide_changed = None


class SheetCache:
    """One LRU of complete target/context ensembles for one window."""

    def __init__(
        self,
        *,
        max_entries: int = 12,
        max_nodes: int = 1_000_000,
        max_chars: int = 16_000_000,
        max_source_addresses: int = 32,
    ) -> None:
        if any(
            type(value) is not int or value <= 0 for value in (max_entries, max_nodes, max_chars, max_source_addresses)
        ):
            raise ValueError("Sheet-cache bounds must be positive integers")
        self.max_entries, self.max_nodes, self.max_chars = max_entries, max_nodes, max_chars
        self.max_source_addresses = max_source_addresses
        self._entries: OrderedDict[ProjectionKey, _Entry] = OrderedDict()
        self._budget = CacheBudget()
        self._revision = 0
        self._invalidation_revision = 0
        self._source_identity = next(_cache_identities)
        self._source_global_wide = 0
        self._source_birth = 0
        self._source_global_domains = {domain: 0 for domain in _SOURCE_DOMAINS}
        self._source_addresses: OrderedDict[int, _SourceFence] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    def has_section(self, address: int, sections: tuple[str, ...]) -> bool:
        """Check whether an address has retained data without restoring or promoting any entry."""
        return any(
            key.address == address and any(name in entry.sections for name in sections)
            for key, entry in self._entries.items()
        )

    @property
    def budget(self) -> CacheBudget:
        return self._budget

    @property
    def invalidation_revision(self) -> int:
        """An observation counter, not a scoped worker-admission fence."""
        return self._invalidation_revision

    @property
    def source_scope_count(self) -> int:
        return len(self._source_addresses)

    def _source_address(self, address: int) -> _SourceFence:
        fence = self._source_addresses.get(address)
        if fence is None:
            if len(self._source_addresses) >= self.max_source_addresses:
                forgotten, previous = self._source_addresses.popitem(last=False)
                previous.retire_guide()
                # A forgotten scope cannot qualify retained data as fresh. No
                # history of forgotten addresses is kept; a new birth closes ABA.
                self._dirty_values(forgotten)
            self._source_birth += 1
            fence = _SourceFence(self._source_birth)
            self._source_addresses[address] = fence
        self._source_addresses.move_to_end(address)
        return fence

    def source_revision(self, address: int | None, section: str) -> tuple[int, int, int, int, int, int] | None:
        """Capture a RAM-only fence for this address and projection domain.

        Owners capture it before submission and compare the same scope when
        admitting a reply or executing a command. Forgotten scopes fail closed
        through a new birth, rather than reusing an initial zero-valued revision.
        """
        domain = _source_domain(section)
        if address is None:
            return None
        if type(address) is not int or address <= 0:
            raise ValueError("Invalid sheet-cache source address")
        fence = self._source_address(address)
        return (
            self._source_identity,
            self._source_global_wide,
            fence.birth,
            fence.wide,
            self._source_global_domains[domain],
            fence.domains.get(domain, 0),
        )

    def capture_guide_source(self, address: int | None) -> tuple[tuple[int, ...] | None, Event | None]:
        """Give in-flight guides a signal when their captured source revision expires."""
        revision = self.source_revision(address, "guide")
        if address is None:
            return revision, None
        fence = self._source_addresses[address]
        if fence.guide_changed is None:
            fence.guide_changed = Event()
        return revision, fence.guide_changed

    def keys(self) -> tuple[ProjectionKey, ...]:
        return tuple(self._entries)

    def addresses(self) -> frozenset[int]:
        return frozenset(key.address for key in self._entries)

    def sections(self, key: ProjectionKey) -> tuple[str, ...]:
        if type(key) is not ProjectionKey:
            return ()
        entry = self._entries.get(key)
        return tuple(entry.sections) if entry is not None else ()

    def _fits(self, budget: CacheBudget) -> bool:
        return budget.nodes <= self.max_nodes and budget.chars <= self.max_chars

    def _put(
        self,
        key: ProjectionKey,
        name: str | tuple[str, str, str | None],
        value: Any,
        admission: tuple[Any, ...],
        received_at: float | None,
        *,
        reading: bool,
    ) -> bool:
        if type(key) is not ProjectionKey or type(admission) is not tuple or not _immutable_key(admission):
            return False
        if received_at is not None and (type(received_at) not in (int, float) or not math.isfinite(received_at)):
            return False
        entry = self._entries.get(key)
        encoder = _Encoder(self.max_nodes, self.max_chars)
        try:
            # Encode once on reception, including names and admission metadata.
            encoded = encoder.encode((name, value, admission, received_at))
            record_budget = encoder.budget
            if entry is None:
                key_encoder = _Encoder(self.max_nodes, self.max_chars)
                key_encoder.encode(key)
                key_budget = key_encoder.budget
            else:
                key_budget = entry.key_budget
        except _NotRetainable:
            self._remove_value(key, name, reading=reading)
            return False
        target = (entry.readings if reading else entry.sections) if entry is not None else {}
        previous = target.get(name)
        old_budget = previous.budget if previous is not None else CacheBudget()
        ensemble_budget = (entry.budget if entry is not None else key_budget) - old_budget + record_budget
        if not self._fits(ensemble_budget):
            self._remove_value(key, name, reading=reading)
            return False
        prospective = self._budget - old_budget + record_budget + (key_budget if entry is None else CacheBudget())
        while (len(self._entries) + (entry is None) > self.max_entries) or not self._fits(prospective):
            victim = next(candidate for candidate in self._entries if candidate != key)
            prospective -= self._entries[victim].budget
            self.discard(victim)
        if entry is None:
            entry = _Entry(key_budget, {}, {}, key_budget)
            self._entries[key] = entry
            self._budget += key_budget
        self._entries.move_to_end(key)
        encoded_value, encoded_admission = encoded.values[1:3]
        if previous is not None and previous.value == encoded_value:
            revision = previous.revision
        else:
            self._revision += 1
            revision = self._revision
        target = entry.readings if reading else entry.sections
        target[name] = _Stored(encoded_value, encoded_admission, received_at, record_budget, revision)
        entry.budget = ensemble_budget
        self._budget = self._budget - old_budget + record_budget
        return True

    def _remove_value(self, key: ProjectionKey, name: Any, *, reading: bool) -> None:
        entry = self._entries.get(key)
        if entry is None:
            return
        target = entry.readings if reading else entry.sections
        previous = target.pop(name, None)
        if previous is not None:
            entry.budget -= previous.budget
            self._budget -= previous.budget
        if not entry.sections and not entry.readings:
            self.discard(key)

    def put(
        self,
        key: ProjectionKey,
        section: str,
        value: Any,
        *,
        admission: tuple[Any, ...] = (),
        received_at: float | None = None,
    ) -> bool:
        if type(section) is not str or not section:
            return False
        return self._put(key, section, value, admission, received_at, reading=False)

    def combat_passages_exceed_budget(self, data: dict[str, Any]) -> bool:
        """Stop before encoding a native combat report that cannot fit even its passage fields."""
        passages = data.get("passages")
        if type(passages) is not list:
            return False
        nodes = len(passages)
        for passage in passages:
            if type(passage) is not dict:
                return False
            # Each dictionary key and value costs at least one node, even before its nested values.
            nodes += 2 * len(passage)
            if nodes > self.max_nodes:
                return True
        return False

    def has_complete_guide(self, key: ProjectionKey) -> bool:
        stored = self._stored_section(key, "guide", allow_dirty=True)
        return stored is not None and _frozen_field(stored.value, "activity_history_deferred") is False

    def latest_guide_section(self, key: ProjectionKey) -> str:
        return "guide:mining" if "guide:mining" in self.sections(key) else "guide"

    def retains_complete_guide(self, key: ProjectionKey, admission: tuple[Any, ...], revision: int) -> bool:
        """Check the historical receipt without restoring the full activity document."""
        stored = self._stored_section(key, "guide", allow_dirty=True)
        return stored is not None and stored.revision == revision and _restore(stored.admission) == admission

    def put_guide(
        self, key: ProjectionKey, value: dict[str, Any], *, admission: tuple[Any, ...], received_at: float
    ) -> bool:
        """A mining refresh can supersede a receipt without erasing its dated activity history."""
        section = "guide"
        full = self._stored_section(key, "guide", allow_dirty=True)
        if (
            value.get("activity_history_deferred")
            and full is not None
            and _frozen_field(full.value, "activity_history_deferred") is False
        ):
            full.superseded_by_mining = True
            section = "guide:mining"
        else:
            self._remove_value(key, "guide:mining", reading=False)
        return self.put(key, section, value, admission=admission, received_at=received_at)

    def _stored_section(self, key: ProjectionKey, section: str, *, allow_dirty: bool) -> _Stored | None:
        if type(key) is not ProjectionKey or type(section) is not str:
            return None
        entry = self._entries.get(key)
        stored = entry.sections.get(section) if entry is not None else None
        if stored is None or (stored.dirty and not allow_dirty):
            return None
        self._entries.move_to_end(key)
        return stored

    def section_dirty(self, key: ProjectionKey, section: str) -> bool:
        """Check whether a retained section was invalidated without copying its contents."""
        stored = self._stored_section(key, section, allow_dirty=True)
        return stored is not None and stored.dirty

    def get(self, key: ProjectionKey, section: str, *, allow_dirty: bool = False) -> CachedValue | None:
        stored = self._stored_section(key, section, allow_dirty=allow_dirty)
        if stored is None:
            return None
        return CachedValue(
            _restore(stored.value),
            _restore(stored.admission),
            stored.received_at,
            stored.dirty,
            stored.revision,
            stored.presented,
            stored.superseded_by_mining,
        )

    def mark_presented(self, key: ProjectionKey, section: str, admission: tuple[Any, ...] | None) -> None:
        """Mark only the retained native receipt that actually reached the selected facet."""
        entry = self._entries.get(key)
        stored = entry.sections.get(section) if entry is not None else None
        if stored is not None and not stored.dirty and _restore(stored.admission) == admission:
            stored.presented = True

    def market_here_metadata(self, key: ProjectionKey) -> MarketHereMetadata | None:
        """Peek bounded immutable choice metadata; never restore the listings."""
        if type(key) is not ProjectionKey:
            return None
        entry = self._entries.get(key)
        stored = entry.sections.get("markets:here") if entry is not None else None
        if stored is None or type(stored.received_at) not in (int, float) or not math.isfinite(stored.received_at):
            return None
        address = _frozen_field(stored.value, "address")
        selection = _frozen_field(stored.value, "market_selection")
        selection_address = _frozen_field(selection, "system_address")
        revision = _frozen_field(selection, "revision")
        signature = _frozen_field(selection, "signature")
        stamp = _frozen_field(selection, "stamp")
        ids = _frozen_field(selection, "ids")
        admission = stored.admission
        if (
            type(address) is not int
            or type(selection_address) is not int
            or type(revision) is not int
            or type(signature) is not str
            or len(signature) > 256
            or type(stamp) is not str
            or len(stamp) > 512
            or type(ids) is not _Frozen
            or ids.kind not in ("list", "tuple")
            or len(ids.values) > 1024
            or any(type(item) is not int for item in ids.values)
            or type(admission) is not _Frozen
            or admission.kind != "tuple"
            or len(admission.values) != 3
        ):
            return None
        source = admission.values[2]
        if (
            type(source) is not _Frozen
            or source.kind != "tuple"
            or len(source.values) != 6
            or any(type(item) is not int for item in source.values)
        ):
            return None
        return MarketHereMetadata(
            address,
            selection_address,
            revision,
            signature,
            stamp,
            tuple(ids.values),
            tuple(source.values),
            float(stored.received_at),
            stored.dirty,
        )

    def set_reading(
        self,
        key: ProjectionKey,
        owner: str,
        facet: str,
        state: ReadingState,
        body: str | None = None,
    ) -> bool:
        if type(state) is not ReadingState or not all(type(value) is str and value for value in (owner, facet)):
            return False
        if body is not None and type(body) is not str:
            return False
        return self._put(key, (owner, facet, body), state, (), None, reading=True)

    def get_reading(self, key: ProjectionKey, owner: str, facet: str, body: str | None = None) -> ReadingState | None:
        if (
            type(key) is not ProjectionKey
            or type(owner) is not str
            or type(facet) is not str
            or (body is not None and type(body) is not str)
        ):
            return None
        entry = self._entries.get(key)
        stored = entry.readings.get((owner, facet, body)) if entry is not None else None
        if stored is None:
            return None
        self._entries.move_to_end(key)
        return _restore(stored.value)

    def invalidate(self, address: int | None = None, *, sections: tuple[str, ...] | None = None) -> None:
        """Keep dated facts and reading positions, but revoke their freshness."""
        if address is not None and (type(address) is not int or address <= 0):
            raise ValueError("Invalid sheet-cache invalidation address")
        if sections is not None and type(sections) is not tuple:
            raise ValueError("Sheet-cache invalidation sections must be a tuple")
        domains = frozenset(_source_domain(section) for section in sections) if sections is not None else None
        self._invalidation_revision += 1
        if address is None:
            if domains is None or "guide" in domains:
                for fence in self._source_addresses.values():
                    fence.retire_guide()
            if domains is None:
                self._source_global_wide += 1
            else:
                for domain in domains:
                    self._source_global_domains[domain] += 1
        else:
            fence = self._source_address(address)
            if domains is None or "guide" in domains:
                fence.retire_guide()
            if domains is None:
                fence.wide += 1
            else:
                for domain in domains:
                    fence.domains[domain] = fence.domains.get(domain, 0) + 1
        self._dirty_values(address, domains)

    def _dirty_values(self, address: int | None, domains: frozenset[str] | None = None) -> None:
        for key, entry in self._entries.items():
            if address is None or address == key.address:
                for name, value in entry.sections.items():
                    if domains is None or _source_domain(name) in domains:
                        value.dirty = True

    def discard(self, key: ProjectionKey) -> None:
        if type(key) is not ProjectionKey:
            return
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._budget -= entry.budget

    def clear(self) -> None:
        self._invalidation_revision += 1
        self._source_global_wide += 1
        for fence in self._source_addresses.values():
            fence.retire_guide()
        self._source_addresses.clear()
        self._entries.clear()
        self._budget = CacheBudget()
