# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Messages rendered where they are shown.

A `Msg` keeps a French template (a catalogue msgid with numbered placeholders, a whole sentence) and its typed
arguments; `render(lang, terms)` writes it in a language (`i18n.Lang`) with the game terms of a client ("fr", "en").
The Strategy cards are computed once, on the job thread, and each reader renders them: the window in its own language
and display terms, a Discord message in its channel's. `str()` gives the French, with the French client's terms: the
terminal, `cli strategy --json`, the alert memory and the tests read that.

The arguments say what they are, never how a language writes them: `Num`, `Signed`, `Pct`, `Pts` (influence points),
`Dur`, `Ago`, `Day`, `Date` (a day and its year), `DayTime`, `Of` (the possessive and its elision), `Names`, `Join`,
`Bound` (« au plus », « au moins »), `Term` (a game term, `game_terms.toml`), `States`, `Ordinal`, `Cap`, `Sentence`,
`Quote`, `Rule` (a sentence of the rules file, translated through the catalogue), or a nested `Msg`. A plain string is
a name (system, faction, power) and stays as it is. Never a global language switch to compose: a `Msg` renders the
same on any thread.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from emerit import i18n, terms
from emerit.i18n import MINUS, N_, THIN_SPACE, Lang, Nn_

log = logging.getLogger(__name__)
FRENCH = i18n.lang(i18n.SOURCE_LANGUAGE)
# the words of a duration and of an age, the same msgids as the window's (`track_view`)
MINUTES = N_("{0} min")
HOURS = N_("{0} h")
DAYS = N_("{0} j")
DAYS_HOURS = N_("{0} j {1} h")
HOURS_MINUTES = N_("{0} h {1}")  # « 1 h 43 » : l'âge d'un relevé récent, à la minute
AGO = N_("il y a {0}")
DAY_TIME = N_("{0} à {1}")  # « 24/09 à 14:20 »
NAMES_MORE = Nn_("{0} et {1} autre(s)", "{0} et {1} autre(s)")
SEMICOLON = N_(" ; ")  # the separator of a list of sentences: « ; » in English, with no space before it
BOUNDS = {"most": N_("au plus {0}"), "least": N_("au moins {0}")}
NO_STATE = N_("aucun état")


def say(value: Any, lang: Lang | None = None, code: str | None = None) -> str:
    """A text in a language: a `Msg` or an argument rendered (`code` : the client of the game terms, the one of `lang`
    by default), anything else as it is ; « » for None."""
    if value is None:
        return ""
    if isinstance(value, Msg | Arg):
        lang = lang or FRENCH
        return value.render(lang, code or lang.code)
    return str(value)


def _value(arg: Any, lang: Lang, code: str) -> Any:
    """An argument ready for `str.format`: typed ones rendered, the others left to the template (its format spec)."""
    if isinstance(arg, Msg | Arg):
        return arg.render(lang, code)
    return arg


class Msg:
    """A sentence to write in some language: its French template (a msgid, numbered placeholders) and its arguments
    (named ones too, for a template that has them, « {faction} »). Immutable once made: copying one gives itself
    (`Card.as_dict` goes through `dataclasses.asdict`)."""

    __slots__ = ("args", "named", "template")

    def __init__(self, template: str, *args: Any, **named: Any) -> None:
        self.template = template
        self.args = args
        self.named = tuple(sorted(named.items()))

    def _template(self, lang: Lang) -> str:
        return lang.tr(self.template)

    def render(self, lang: Lang | None = None, code: str | None = None) -> str:
        """The sentence in `lang` (French by default), its game terms in those of the client `code` (the client of
        `lang` by default). A translation that lost a placeholder gives the French sentence, never an error."""
        lang = lang or FRENCH
        code = code or lang.code
        template = self._template(lang)
        if not self.args and not self.named:
            return template
        values = [_value(arg, lang, code) for arg in self.args]
        named = {key: _value(arg, lang, code) for key, arg in self.named}
        try:
            return template.format(*values, **named)
        except (IndexError, KeyError, ValueError):
            log.warning("traduction sans ses emplacements : %r", self.template)
            return self.template.format(*values, **named)

    def _key(self) -> tuple[Any, ...]:
        return (self.template, self.args, self.named)

    def __str__(self) -> str:
        return self.render(FRENCH, i18n.SOURCE_LANGUAGE)

    def __format__(self, spec: str) -> str:
        return format(str(self), spec)

    def __repr__(self) -> str:
        args = "".join(f", {arg!r}" for arg in self.args) + "".join(f", {k}={v!r}" for k, v in self.named)
        return f"{type(self).__name__}({self.template!r}{args})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Msg):
            return NotImplemented
        return type(self) is type(other) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash((type(self).__name__, self._key()))

    def __copy__(self) -> Msg:
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> Msg:
        return self


class Plural(Msg):
    """A sentence whose form follows a count: the French singular for 0 and 1, the English for 1 only (`Lang.ntr`).
    The count is not an argument by itself: a template that writes it passes it among `args`."""

    __slots__ = ("count", "plural")

    def __init__(self, singular: str, plural: str, count: int, *args: Any, **named: Any) -> None:
        super().__init__(singular, *args, **named)
        self.plural = plural
        self.count = int(count)

    def _template(self, lang: Lang) -> str:
        return lang.ntr(self.template, self.plural, self.count)

    def _key(self) -> tuple[Any, ...]:
        return (self.template, self.plural, self.count, self.args, self.named)


class Ctx(Msg):
    """A homonym told apart by its context (`Lang.pgettext`) : « en cours » of a conflict is not that of a task."""

    __slots__ = ("context",)

    def __init__(self, context: str, template: str, *args: Any, **named: Any) -> None:
        super().__init__(template, *args, **named)
        self.context = context

    def _template(self, lang: Lang) -> str:
        return lang.pgettext(self.context, self.template)

    def _key(self) -> tuple[Any, ...]:
        return (self.context, self.template, self.args, self.named)


# --- the typed arguments -----------------------------------------------------------------------------------------


class Arg:
    """A value written in the language of the message it goes into."""

    __slots__: tuple[str, ...] = ()

    def render(self, lang: Lang, code: str) -> str:
        raise NotImplementedError

    def _key(self) -> tuple[Any, ...]:
        return tuple(getattr(self, name) for name in self.__slots__)

    def __str__(self) -> str:
        return self.render(FRENCH, i18n.SOURCE_LANGUAGE)

    def __repr__(self) -> str:
        return f"{type(self).__name__}{self._key()!r}"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Arg):
            return NotImplemented
        return type(self) is type(other) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash((type(self).__name__, self._key()))

    def __copy__(self) -> Arg:
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> Arg:
        return self


class Num(Arg):
    """An integer: « 1 234 » (thin space) in French, « 1,234 » in English ; « ? » unknown."""

    __slots__ = ("value",)

    def __init__(self, value: float | int | None) -> None:
        self.value = value

    def render(self, lang: Lang, code: str) -> str:
        return lang.num(self.value)


class Signed(Arg):
    """A signed integer: « +1 234 », « −1 234 » (U+2212 in both languages), « 0 »."""

    __slots__ = ("value",)

    def __init__(self, value: float) -> None:
        self.value = float(value)

    def render(self, lang: Lang, code: str) -> str:
        sign = "+" if self.value > 0 else MINUS if self.value < 0 else ""
        return sign + lang.num(abs(self.value))


class Pct(Arg):
    """A share: « 46,2 % » (thin space) in French, « 46.2% » in English ; a negative one keeps U+2212 (« −100,0 % de
    la bande ») ; « ? » unknown."""

    __slots__ = ("digits", "value")

    def __init__(self, value: float | None, digits: int = 1) -> None:
        self.value = value
        self.digits = digits

    def render(self, lang: Lang, code: str) -> str:
        if self.value is None:
            return "?"
        text = lang.decimal(abs(self.value) * 100, self.digits) + (f"{THIN_SPACE}%" if lang.source else "%")
        return (MINUS if round(self.value * 100, self.digits) < 0 else "") + text


class Pts(Arg):
    """Influence points: 0,031 -> « +3,1 pt infl. ».

    Any non-zero signed value keeps its sign, even if rounded to zero.
    """

    __slots__ = ("signed", "value")

    def __init__(self, value: float | None, signed: bool = True) -> None:
        self.value = value
        self.signed = signed

    def render(self, lang: Lang, code: str) -> str:
        if self.value is None:
            return "?"
        sign = ("+" if self.value > 0 else MINUS if self.value < 0 else "") if self.signed else ""
        return sign + lang.decimal(abs(self.value) * 100) + " " + lang.tr(N_("pt infl."))


def duration(hours: float, lang: Lang) -> str:
    """« 45 min », « 6 h », « 2 j 14 h » (« 2 d 14 h ») ; the rounding comes before the split and carries to the unit
    above: « 1 h » and « 4 j », never « 60 min » nor « 3 j 24 h »."""
    minutes = round(max(hours, 0.0) * 60)
    if minutes < 60:
        return lang.tr(MINUTES).format(minutes)
    whole = round(hours)
    if whole < 48:
        return lang.tr(HOURS).format(whole)
    days, rest = divmod(whole, 24)
    return lang.tr(DAYS_HOURS).format(days, rest) if rest else lang.tr(DAYS).format(days)


class Dur(Arg):
    """A duration in hours, written short (`duration`)."""

    __slots__ = ("hours",)

    def __init__(self, hours: float) -> None:
        self.hours = float(hours)

    def render(self, lang: Lang, code: str) -> str:
        return duration(self.hours, lang)


class Ago(Arg):
    """« il y a 45 min », « il y a 6 h », « il y a 3 j » (« 3 h ago ») ; `fine` : to the minute under
    `tracking.FINE_AGE_HOURS` (« il y a 1 h 43 »), like the system sheet ; « ? » unknown."""

    __slots__ = ("fine", "hours")

    def __init__(self, hours: float | None, fine: bool = False) -> None:
        self.hours = None if hours is None else float(hours)
        self.fine = fine

    def render(self, lang: Lang, code: str) -> str:
        if self.hours is None:
            return "?"
        from emerit.tracking import fine_age  # late: tracking -> rules -> bgs, which builds on this module

        parts = fine_age(self.hours) if self.fine else None
        if parts is not None:
            whole, rest = parts
            text = lang.tr(HOURS_MINUTES).format(whole, f"{rest:02d}") if rest else lang.tr(HOURS).format(whole)
        else:
            minutes = round(max(self.hours, 0.0) * 60)
            if minutes < 60:
                text = lang.tr(MINUTES).format(minutes)
            elif round(self.hours) < 48:
                text = lang.tr(HOURS).format(round(self.hours))
            else:
                text = lang.tr(DAYS).format(round(self.hours / 24))
        return lang.tr(AGO).format(text)


class Day(Arg):
    """« 24/09 » (« 24 Sep »)."""

    __slots__ = ("moment",)

    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def render(self, lang: Lang, code: str) -> str:
        return lang.day_month(self.moment)


class Date(Arg):
    """« 24/09/2026 » (« 24 Sep 2026 »): a day with its year, at the local time of who shows it (the Targets page's
    « Ciblé le »); « ? » unknown."""

    __slots__ = ("local", "moment")

    def __init__(self, moment: datetime | None, *, local: bool = True) -> None:
        self.moment = moment
        self.local = local

    def render(self, lang: Lang, code: str) -> str:
        if self.moment is None:
            return "?"
        return lang.date(self.moment.astimezone() if self.local else self.moment)


class DayTime(Arg):
    """« 24/09 à 14:20 » (« 24 Sep at 14:20 »), in UTC as given."""

    __slots__ = ("moment",)

    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def render(self, lang: Lang, code: str) -> str:
        return lang.tr(DAY_TIME).format(lang.day_month(self.moment), f"{self.moment:%H:%M}")


class Of(Arg):
    """The possessive before a name: « d'Arissa Lavigny-Duval », « de Li Yong-Rui » ; « of Li Yong-Rui »."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = str(name)

    def render(self, lang: Lang, code: str) -> str:
        return lang.of(self.name)


class Names(Arg):
    """« A, B, C et 2 autre(s) » : the first `limit` names, then how many more (« A, B, C and 2 others »)."""

    __slots__ = ("limit", "names")

    def __init__(self, names: Iterable[str], limit: int = 3) -> None:
        self.names = tuple(str(name) for name in names)
        self.limit = limit

    def render(self, lang: Lang, code: str) -> str:
        shown = ", ".join(self.names[: self.limit])
        rest = len(self.names) - self.limit
        if rest <= 0:
            return shown
        return lang.ntr(*NAMES_MORE, rest).format(shown, rest)


class Join(Arg):
    """Items rendered and joined: « , » by default ; `SEMICOLON` (« ; ») is translated (« ; » in English)."""

    __slots__ = ("items", "separator")

    def __init__(self, items: Iterable[Any], separator: str = ", ") -> None:
        self.items = tuple(items)
        self.separator = separator

    def render(self, lang: Lang, code: str) -> str:
        separator = lang.tr(self.separator) if self.separator == SEMICOLON else self.separator
        return separator.join(say(item, lang, code) for item in self.items)


class Bound(Arg):
    """A value that is a bound: « au plus −5 000 » (`kind` « most »), « au moins 12 000 » (« least ») ; the value
    alone when `active` is false."""

    __slots__ = ("active", "kind", "value")

    def __init__(self, value: Any, kind: str, active: bool) -> None:
        self.value = value
        self.kind = kind
        self.active = bool(active)

    def render(self, lang: Lang, code: str) -> str:
        text = say(self.value, lang, code)
        return lang.tr(BOUNDS[self.kind]).format(text) if self.active else text


class Term(Arg):
    """A game term in the words of the client `code` (`terms.term`) ; `inline` : the middle of a sentence (an Emerit
    label takes a small initial) ; `short` : Emerit's short form."""

    __slots__ = ("family", "inline", "key", "short")

    def __init__(self, family: str, key: Any, *, short: bool = False, inline: bool = False) -> None:
        self.family = family
        self.key = key
        self.short = short
        self.inline = inline

    def render(self, lang: Lang, code: str) -> str:
        if self.inline:
            return terms.inline(self.family, self.key, code, short=self.short)
        return terms.term(self.family, self.key, code, short=self.short)


class States(Arg):
    """BGS states, in the client's words, separated by commas ; « aucun état » (Emerit's words) when there is none."""

    __slots__ = ("values",)

    def __init__(self, values: Iterable[Any] | None) -> None:
        self.values = tuple(values or ())

    def render(self, lang: Lang, code: str) -> str:
        from emerit.bgs import bgs_states  # bgs builds on this module

        states = [state for state in bgs_states(self.values) if state != "None"]
        if not states:
            return lang.tr(NO_STATE)
        return ", ".join(terms.term("bgs_state", state, code) for state in states)


class Ordinal(Arg):
    """« 2e » ; « 2nd »."""

    __slots__ = ("number",)

    def __init__(self, number: int) -> None:
        self.number = int(number)

    def render(self, lang: Lang, code: str) -> str:
        return lang.ordinal(self.number)


class Cap(Arg):
    """A piece that opens a sentence: its first letter in capital (« Guerre en cours contre … »)."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def render(self, lang: Lang, code: str) -> str:
        text = say(self.value, lang, code)
        return text[:1].upper() + text[1:]


class Sentence(Arg):
    """A sentence fragment with exactly one terminal full stop, including after an abbreviated name."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def render(self, lang: Lang, code: str) -> str:
        text = say(self.value, lang, code)
        return text if text.endswith(".") else text + "."


class Quote(Arg):
    """« … » in French, “…” in English."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def render(self, lang: Lang, code: str) -> str:
        return lang.quote(say(self.value, lang, code))


class Rule(Arg):
    """A sentence of the rules file (`game_rules.toml`, written in French), translated through the catalogue like any
    other (`tools/messages.py` extracts these fields) ; « {faction} » takes the followed faction's name."""

    __slots__ = ("faction", "text")

    def __init__(self, text: str, faction: str = "") -> None:
        self.text = str(text)
        self.faction = str(faction)

    def render(self, lang: Lang, code: str) -> str:
        return lang.tr(self.text).replace("{faction}", self.faction)
