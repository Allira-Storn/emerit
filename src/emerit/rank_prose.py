# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Explicit ranking prose and opt-in composition, independent of the window.

The scope carries composition mode and exact loader provenance only. Language
is passed to the final projection; existing public functions remain canonical.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from emerit import i18n, terms
from emerit.i18n import Lang
from emerit.msg import Arg, Ctx, Msg, Term, say

PROSE_LANGUAGE_PARAMETER = "prose_language"
PROSE_VERSION_PARAMETER = "prose_version"
PROSE_VERSION = 1


@dataclass(frozen=True, slots=True)
class RankProseContext:
    """A captured interface language, game client and ranking prose version."""

    lang: Lang
    terms_code: str
    version: int = PROSE_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.lang, Lang) or self.lang.code not in terms.LANGS:
            raise ValueError("Unsupported ranking prose language")
        if self.terms_code not in terms.LANGS:
            raise ValueError("Unsupported ranking game terms language")
        if type(self.version) is not int or self.version < 1:
            raise ValueError("Invalid ranking prose version")

    @property
    def key(self) -> tuple[str, str, int]:
        return self.lang.code, self.terms_code, self.version


def canonical(terms_code: str) -> RankProseContext:
    """The public French contract with explicitly captured game terms."""
    return RankProseContext(i18n.lang("fr"), terms_code)


@dataclass(frozen=True, slots=True)
class RuleSource:
    """Loader provenance bound to the exact returned rules object."""

    rules: Any
    bundled: bool


class RulesCapture:
    """A scoped receipt of actual loads, with no shared identity registry."""

    def __init__(self) -> None:
        self._sources: list[RuleSource] = []

    def source_for(self, rules: Any) -> RuleSource | None:
        return next((source for source in reversed(self._sources) if source.rules is rules), None)


_CAPTURE: ContextVar[RulesCapture | None] = ContextVar("ranking_rules_capture", default=None)


@contextmanager
def capture_rules() -> Iterator[RulesCapture]:
    capture = RulesCapture()
    token = _CAPTURE.set(capture)
    try:
        yield capture
    finally:
        _CAPTURE.reset(token)


def record_loaded_rules(rules: Any, *, bundled: bool) -> None:
    """Called only by the actual loader, after successful native parsing."""
    capture = _CAPTURE.get()
    if capture is not None:
        capture._sources.append(RuleSource(rules, bundled))


@dataclass(frozen=True, slots=True)
class _Composition:
    rules_source: RuleSource | None


_COMPOSITION: ContextVar[_Composition | None] = ContextVar("ranking_composition", default=None)


@contextmanager
def structured(rules_source: RuleSource | None = None) -> Iterator[None]:
    token = _COMPOSITION.set(_Composition(rules_source))
    try:
        yield
    finally:
        _COMPOSITION.reset(token)


def is_structured() -> bool:
    return _COMPOSITION.get() is not None


def rules_source_for(rules: Any) -> RuleSource | None:
    current = _COMPOSITION.get()
    source = current.rules_source if current is not None else None
    return source if source is not None and source.rules is rules else None


@dataclass(frozen=True, slots=True)
class RunCompatibility:
    compatible: bool
    mismatches: tuple[str, ...]
    stored_context: RankProseContext | None


def run_compatibility(
    parameters: Mapping[str, Any] | None,
    prose: RankProseContext,
    *,
    selection_stamp: str,
    checks_signature: int,
) -> RunCompatibility:
    """Read exact stored facts without filling missing or coercing metadata."""
    data = parameters if isinstance(parameters, Mapping) else {}
    language = data.get(PROSE_LANGUAGE_PARAMETER)
    version = data.get(PROSE_VERSION_PARAMETER)
    code = data.get("terms")
    checks = data.get("check_points_version")
    stamp = data.get("market_selection")
    valid_language = type(language) is str and language in terms.LANGS
    valid_version = type(version) is int and version >= 1
    valid_terms = type(code) is str and code in terms.LANGS
    failures = []
    if not valid_language or language != prose.lang.code:
        failures.append(PROSE_LANGUAGE_PARAMETER)
    if not valid_version or version != prose.version:
        failures.append(PROSE_VERSION_PARAMETER)
    if not valid_terms or code != prose.terms_code:
        failures.append("terms")
    if type(checks) is not int or type(checks_signature) is not int or checks != checks_signature:
        failures.append("checks")
    if type(stamp) is not str or stamp != selection_stamp:
        failures.append("market_selection")
    stored = (
        RankProseContext(i18n.lang(language), code, version)
        if valid_language and valid_terms and valid_version
        else None
    )
    return RunCompatibility(not failures, tuple(failures), stored)


class _OwnedMsg(Msg):
    """A message made by the finite ranking producer factory."""

    __slots__ = ()


class _Owned(Arg):
    """An explicit producer receipt for a known internal message argument."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def render(self, lang: Lang, code: str) -> str:
        return say(self.value, lang, code)


def owned(value: Any) -> Arg:
    """Mark an internal node at its received producer boundary, without inspection."""
    return _Owned(value)


def is_owned(value: Any) -> bool:
    """Only exact nodes created by this module can bypass native formatting."""
    return type(value) in (
        _OwnedMsg,
        _Owned,
        _ClientTerm,
        Native,
        _Joined,
        _Replace,
        RankedPlural,
        RankedCounted,
    )


def text(template: str, *args: Any, **named: Any) -> str | Msg:
    """A finite producer-owned message; ordinary strings remain opaque args."""
    message = (_OwnedMsg if is_structured() else Msg)(template, *args, **named)
    return message if is_structured() else message.render(i18n.lang("fr"), terms.current())


def term_text(legacy: str, template: str, *args: Any, bindings: tuple[tuple[str, str], ...]) -> Any:
    """Bind received literal game keys only in the new structured projection."""
    if not is_structured():
        return text(legacy, *args)
    return text(template, *args, *(owned(Term(family, key)) for family, key in bindings))


class _ClientTerm(Term):
    """An explicitly fixed client, preserving a producer's public argument."""

    __slots__ = ("code",)

    def __init__(self, family: str, key: Any, code: str, *, short: bool = False) -> None:
        super().__init__(family, key, short=short)
        self.code = code

    def render(self, lang: Lang, code: str) -> str:
        return super().render(lang, self.code)

    def _key(self) -> tuple[Any, ...]:
        return self.family, self.inline, self.key, self.short, self.code


def term(family: str, key: Any, lang: str | None = None, *, short: bool = False) -> Any:
    """A received game-key call, late only under explicit composition."""
    rendered = terms.term(family, key, lang, short=short)
    if not is_structured() or type(family) is not str or type(key) is not str:
        return rendered
    if lang is not None:
        return _ClientTerm(family, key, lang, short=short)
    return owned(Term(family, key, short=short))


class Native(Arg):
    """The result of one historical format operation, with no numeric coercion."""

    __slots__ = ("formatted", "value")

    def __init__(self, formatted: str, value: Any) -> None:
        self.formatted, self.value = formatted, value

    def render(self, lang: Lang, code: str) -> str:
        return self.formatted


def converted(value: Any, conversion: int = -1) -> Any:
    """Preserve the f-string conversion point before evaluation of its spec."""
    if conversion == 115:
        if is_structured() and is_owned(value):
            return value
        return str(value)
    if conversion == 114:
        return repr(value)
    if conversion == 97:
        return ascii(value)
    if conversion != -1:
        raise ValueError("Unsupported native conversion")
    return value


def native(value: Any, spec: str = "", conversion: int = -1) -> Any:
    value = converted(value, conversion)
    if is_structured() and not spec and is_owned(value):
        return value
    formatted = format(value, spec)
    return Native(formatted, value) if is_structured() else formatted


class _Joined(Arg):
    __slots__ = ("values", "separator")

    def __init__(self, separator: Any, values: tuple[Any, ...]) -> None:
        self.separator, self.values = separator, values

    def render(self, lang: Lang, code: str) -> str:
        return say(self.separator, lang, code).join(say(value, lang, code) for value in self.values)


def join(separator: Any, values: Any) -> Any:
    """An explicitly owned join, with native type refusal outside composition."""
    if not is_structured():
        return separator.join(values)
    if type(separator) is not str and not is_owned(separator):
        return separator.join(values)
    copied = tuple(values)
    for index, value in enumerate(copied):
        if not isinstance(value, str) and not is_owned(value):
            raise TypeError(f"sequence item {index}: expected str instance, {type(value).__name__} found")
    # Native str.join uses a str subclass's Unicode contents, not its __str__.
    copied = tuple(str.__str__(value) if isinstance(value, str) else value for value in copied)
    return _Joined(separator, copied)


def add(left: Any, right: Any) -> Any:
    """Keep native addition except at an explicitly received prose assembly."""
    if is_structured() and (type(left) is str or is_owned(left)) and (type(right) is str or is_owned(right)):
        return _Joined("", (left, right))
    if is_structured():
        if is_owned(left):
            left = say(left, i18n.lang("fr"), terms.current())
        if is_owned(right):
            right = say(right, i18n.lang("fr"), terms.current())
    return left + right


def concat(*values: Any) -> Any:
    return join("", values)


class _Replace(Arg):
    __slots__ = ("value", "old", "new")

    def __init__(self, value: Any, old: str, new: str) -> None:
        self.value, self.old, self.new = value, old, new

    def render(self, lang: Lang, code: str) -> str:
        rendered = say(self.value, lang, code)
        return rendered.replace(self.old, self.new) if lang.source else rendered


def legacy_decimal_replace(value: Any, old: str = ".", new: str = ",") -> Any:
    """French keeps the entire received replacement, including opaque names."""
    return _Replace(value, old, new) if is_structured() else value.replace(old, new)


class RankedPlural(Msg):
    """English counts use exact equality, without truncating fractional values."""

    __slots__ = ("plural", "count")

    def __init__(self, singular: str, plural: str, count: Any, *args: Any) -> None:
        super().__init__(singular, *args)
        self.plural, self.count = plural, count

    def _template(self, lang: Lang) -> str:
        return self.template if lang.source else lang.ntr(self.template, self.plural, 1 if _one(self.count) else 2)

    def _key(self) -> tuple[Any, ...]:
        return self.template, self.plural, self.count, self.args


@dataclass(frozen=True, slots=True)
class CountRef:
    """A count already captured by an owned native argument, never parsed."""

    position: int


def count_ref(position: int) -> CountRef:
    return CountRef(position)


def _one(value: Any) -> bool:
    # Foreign values keep their captured native display, without new equality
    # or coercion hooks merely to choose English grammar.
    return type(value) in (int, float, bool) and value == 1


def _raw_count(count: Any, args: Sequence[Any]) -> Any:
    if isinstance(count, CountRef):
        value = args[count.position]
        while type(value) in (Native, _Replace):
            value = value.value
        return value
    return count() if callable(count) else count


def plural_text(pair: tuple[str, str], count: Any, *args: Any) -> Any:
    if not is_structured():
        return Msg(pair[0], *args).render(i18n.lang("fr"), terms.current())
    return RankedPlural(*pair, _raw_count(count, args), *args)


def plural_term_text(
    legacy: tuple[str, str],
    pair: tuple[str, str],
    count: Any,
    *args: Any,
    bindings: tuple[tuple[str, str], ...],
) -> Any:
    """Keep native count capture while adding explicitly received game terms."""
    if not is_structured():
        return plural_text(legacy, count, *args)
    return plural_text(pair, count, *args, *(owned(Term(family, key)) for family, key in bindings))


class RankedCounted(Arg):
    """A finite set of whole contextual variants; French stays canonical."""

    __slots__ = ("cases", "counts")

    def __init__(self, cases: Sequence[Ctx], counts: Sequence[Any]) -> None:
        if len(cases) != 2 ** len(counts) or not cases or not all(isinstance(case, Ctx) for case in cases):
            raise ValueError("Invalid ranked plural variants")
        self.cases, self.counts = tuple(cases), tuple(counts)

    def render(self, lang: Lang, code: str) -> str:
        mask = 0 if lang.source else sum((1 << index) for index, count in enumerate(self.counts) if _one(count))
        return self.cases[mask].render(lang, code)


def counted_text(cases: Sequence[Ctx], counts: Sequence[Any]) -> Any:
    if not is_structured():
        return cases[0].render(i18n.lang("fr"), terms.current())
    return RankedCounted(cases, tuple(_raw_count(count, cases[0].args) for count in counts))


def rig_text(value: Any, legacy_plural: bool) -> Any:
    """Keep the two historical rig reads and the independent English count."""
    if not is_structured():
        return f"{value} foreuse{'s' if legacy_plural else ''}"
    if legacy_plural:
        cases = (
            Ctx("ranking.rig-count.legacy-plural.raw-other", "{0} foreuses", value),
            Ctx("ranking.rig-count.legacy-plural.raw-one", "{0} foreuses", value),
        )
    else:
        cases = (
            Ctx("ranking.rig-count.legacy-singular.raw-other", "{0} foreuse", value),
            Ctx("ranking.rig-count.legacy-singular.raw-one", "{0} foreuse", value),
        )
    return counted_text(cases, (count_ref(0),))


def render(value: Any, prose: RankProseContext) -> str:
    return say(value, prose.lang, prose.terms_code)
