# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Interface languages (decision D167): French is the source language of every string in the code, English is a
gettext catalogue shipped in `locale/en/LC_MESSAGES/emerit.mo`. A string without a translation falls back to the
French text, so a partial catalogue never breaks the window.

`tr()` translates at call time; `N_()` marks a string for extraction without translating it (module constants,
translated later with `tr()` where they are displayed); `ntr()` handles plurals. The active language comes from
`install()`, chosen once at start-up: the setting stored by the window (`ui:language`), else the language picked in
the installer (`install.ini` next to the executable), else the Windows display language (French stays French,
anything else gets English).

A message composed for someone else (a Discord channel, the personal report) takes its language explicitly: a `Lang`
(`lang(code)`), passed from end to end, never by switching the global one, since the Discord task runs on a thread
while the window draws. `interface()` is the window's own.
"""

from __future__ import annotations

import configparser
import gettext
import locale
import logging
import sys
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from pathlib import Path

log = logging.getLogger(__name__)
SOURCE_LANGUAGE = "fr"
LANGUAGES = {"fr": "Français", "en": "English"}
LANGUAGE_KEY = "language"  # meta `ui:language`
DOMAIN = "emerit"
_active: gettext.NullTranslations = gettext.NullTranslations()
_language = SOURCE_LANGUAGE


@dataclass(frozen=True, slots=True)
class InterfaceState:
    """The exact active catalogue and code held by one pre-engine welcome."""

    code: str
    catalogue: gettext.NullTranslations


def capture_interface() -> InterfaceState:
    """Retain the active translations in RAM without reopening their resource."""
    return InterfaceState(_language, _active)


def restore_interface(state: InterfaceState) -> None:
    """Restore a captured pair without installation, fallback or a preference write."""
    global _active, _language
    if (
        type(state) is not InterfaceState
        or type(state.code) is not str
        or state.code not in LANGUAGES
        or not isinstance(state.catalogue, gettext.NullTranslations)
    ):
        raise ValueError("Invalid interface state")
    _active, _language = state.catalogue, state.code


def preview(code: str) -> bool:
    """Admit a welcome preview without disturbing the active pair on refusal."""
    global _active, _language
    if type(code) is not str or code not in LANGUAGES:
        return False
    if code == _language:
        return True
    found = gettext.NullTranslations() if code == SOURCE_LANGUAGE else _catalogue(code)
    if found is None:
        return False
    _active, _language = found, code
    return True


def tr(text: str) -> str:
    """The translation of a French string in the active language; the string itself when there is none."""
    return _active.gettext(text)


def ntr(singular: str, plural: str, count: int) -> str:
    return _active.ngettext(singular, plural, count)


def N_(text: str) -> str:  # noqa: N802 - gettext convention for a marked, untranslated string
    return text


def Nn_(singular: str, plural: str) -> tuple[str, str]:  # noqa: N802 - the plural form of `N_`
    """A singular and its plural, marked together for `ntr` / `Lang.ntr`, translated where they are shown."""
    return singular, plural


class Refusal(ValueError):
    """A refusal whose reason the window shows in its language: `template` is a French string marked `N_`, `values`
    its arguments. `str()` stays French, for the command line and the logs."""

    def __init__(self, template: str, *values: object) -> None:
        super().__init__(template.format(*values))
        self.template = template
        self.values = values


def reason(exc: BaseException) -> str:
    """The reason of an error in the active language: translated for a `Refusal` and any error that carries its
    `template` and `values` the same way (`share.ShareError`), as written otherwise."""
    template = getattr(exc, "template", None)
    if isinstance(template, str):
        values = getattr(exc, "values", ())
        return tr(template).format(*values) if values else tr(template)
    return str(exc)


def current() -> str:
    return _language


def normalize(value: str | None) -> str | None:
    """`"fr"`, `"french"`, `"fr_FR"`, `"French"` -> `"fr"`; unknown -> None."""
    if not value:
        return None
    text = value.strip().lower().replace("-", "_")
    names = {"fr": ("fr", "français", "francais", "french"), "en": ("en", "english", "anglais")}
    for code, aliases in names.items():
        if text == code or text.startswith(code + "_") or text in aliases:
            return code
    return None


def game_language(header: str | None) -> str | None:
    """The game client's language as a journal header writes it (`Fileheader`, "French/FR", "English/UK") -> `"fr"`,
    `"en"`; another language of the game, or nothing: None (D226)."""
    if not header:
        return None
    return normalize(str(header).split("/", 1)[0])


def installer_language(executable: Path | None = None) -> str | None:
    """The language chosen in the installer, written in `install.ini` next to the executable (frozen builds)."""
    if executable is None:
        if not getattr(sys, "frozen", False):
            return None
        executable = Path(sys.executable)
    path = executable.parent / "install.ini"
    if not path.is_file():
        return None
    parser = configparser.ConfigParser()
    try:
        parser.read(path, encoding="utf-8")
    except (OSError, configparser.Error):
        return None
    return normalize(parser.get("install", "language", fallback=None))


def system_language() -> str:
    """French when Windows displays French, English otherwise."""
    try:
        if sys.platform == "win32":
            import ctypes

            code = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())  # type: ignore[attr-defined]
            return "fr" if code & 0x3FF == 0x0C else "en"
    except (OSError, AttributeError, ValueError):
        pass
    name = locale.getlocale()[0] or ""
    return "fr" if name.lower().startswith("fr") else "en"


def choose(stored: str | None, executable: Path | None = None) -> str:
    """The language to install: the stored setting, else the installer's choice, else the system's."""
    return normalize(stored) or installer_language(executable) or system_language()


def _catalogue(code: str) -> gettext.NullTranslations | None:
    """The compiled catalogue of a language, or None when it is missing."""
    try:
        entry = resources.files("emerit").joinpath(f"locale/{code}/LC_MESSAGES/{DOMAIN}.mo")
        with entry.open("rb") as handle:
            return gettext.GNUTranslations(handle)
    except (OSError, TypeError, ValueError):
        return None


def install(language: str | None) -> str:
    """Activate a language for `tr()`; returns the language actually active."""
    global _active, _language
    code = normalize(language) or SOURCE_LANGUAGE
    if code == SOURCE_LANGUAGE:
        _active, _language = gettext.NullTranslations(), code
        return code
    found = _catalogue(code)
    if found is not None:
        _active, _language = found, code
    else:
        log.warning("catalogue de langue introuvable : %s ; le français reste", code)
        _active, _language = gettext.NullTranslations(), SOURCE_LANGUAGE
    return _language


# --- a language passed explicitly ------------------------------------------------------------------------------------

VOWELS = frozenset("aeiouyàâäéèêëîïôöùûüœæ")
# months in English from a fixed table: `strftime("%b")` follows the locale
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
THIN_SPACE = "\u202f"  # between thousands in French
MINUS = "\u2212"  # the sign of a negative change, in both languages
# what `names` says, translated like any other string
NAMES_LAST = N_("{0} et {1}")
NAMES_REST = Nn_("{0} et {1} autre", "{0} et {1} autres")


def french_of(name: str) -> str:
    """« de Li Yong-Rui », « d'Arissa Lavigny-Duval » : the French elision before a vowel (never before a Y)."""
    first = name[:1].casefold()
    return f"d'{name}" if first and first in VOWELS and not name.startswith(("Y", "y")) else f"de {name}"


class Lang:
    """A language of its own: its catalogue (read-only, shared between threads) and its ways of writing numbers,
    dates, lists and possessives. French is the source: its text is the msgid itself, its plural takes the singular for
    n <= 1. `strict` (tests): a missing translation shows as « ⟦msgid⟧ » instead of falling back silently to French."""

    __slots__ = ("_catalogue", "code", "strict")

    def __init__(self, code: str, catalogue: gettext.NullTranslations | None, strict: bool = False) -> None:
        self.code = code
        self._catalogue = catalogue or gettext.NullTranslations()
        self.strict = strict

    def __repr__(self) -> str:
        return f"Lang({self.code!r}{', strict' if self.strict else ''})"

    @property
    def source(self) -> bool:
        return self.code == SOURCE_LANGUAGE

    def _known(self, key: object) -> bool:
        return key in getattr(self._catalogue, "_catalog", {})

    def __call__(self, text: str) -> str:
        """A `Lang` reads like `tr`: passed as the `translate` of a text function, it also writes the numbers."""
        return self.tr(text)

    def tr(self, text: str) -> str:
        if self.source or not text:
            return text
        if self.strict and not self._known(text):
            return f"⟦{text}⟧"
        return self._catalogue.gettext(text)

    def ntr(self, singular: str, plural: str, count: int) -> str:
        """The form for `count`; in French the singular for 0 and 1, in English for 1 only."""
        if self.source:
            return singular if abs(count) <= 1 else plural
        if self.strict and not self._known((singular, 0)):
            return f"⟦{singular}⟧"
        return self._catalogue.ngettext(singular, plural, count)

    def pgettext(self, context: str, text: str) -> str:
        """A homonym told apart by its context (« Bilan » the screen, « Bilan » the webhook…)."""
        if self.source:
            return text
        if self.strict and not self._known(f"{context}\x04{text}"):
            return f"⟦{text}⟧"
        return self._catalogue.pgettext(context, text)

    def supplied(self, context: str, text: str) -> str:
        """Translate a bundled field in its own context, preserving custom wording verbatim."""
        if self.source or not self._known(f"{context}\x04{text}"):
            return text
        return self._catalogue.pgettext(context, text)

    # --- numbers ----------------------------------------------------------------------------------------------------

    def num(self, value: float | int | None) -> str:
        """An integer: « 1 234 » (thin space) in French, « 1,234 » in English ; « ? » unknown."""
        if value is None:
            return "?"
        text = f"{int(round(float(value))):,}"
        return text.replace(",", THIN_SPACE) if self.source else text

    def quantity(self, value: int | float | None) -> str:
        """Group an exact integer quantity, with the usual rounding for measured values."""
        if type(value) is not int:
            return self.num(value)
        text = f"{value:,}"
        return text.replace(",", THIN_SPACE) if self.source else text

    def grouped_decimal(self, value: float, digits: int) -> str:
        """Group the integer part and retain the requested number of decimal places."""
        text = f"{value:,.{digits}f}"
        return text.replace(",", THIN_SPACE).replace(".", ",") if self.source else text

    def significant(self, value: float | int) -> str:
        """Display a measured factor at its usual six significant digits, keeping exact integer inputs."""
        if type(value) is int:
            return self.quantity(value)
        text = f"{value:,g}"
        return text.replace(",", THIN_SPACE).replace(".", ",") if self.source else text

    def decimal(self, value: float, digits: int = 1, *, signed: bool = False) -> str:
        """« 46,2 » in French, « 46.2 » in English ; `signed` : « +3,1 » (a negative keeps the hyphen-minus, as the
        messages always wrote it)."""
        text = f"{value:+.{digits}f}" if signed else f"{value:.{digits}f}"
        return text.replace(".", ",") if self.source else text

    def pct(self, value: float | None, *, digits: int = 1, signed: bool = False) -> str:
        """A share: « 46,2 % » in French, « 46.2% » in English ; « ? » unknown."""
        if value is None:
            return "?"
        return self.decimal(value * 100, digits, signed=signed) + (" %" if self.source else "%")

    def pts(self, value: float | None, signed: bool = False) -> str:
        """Influence points: 0,031 -> « 3,1 pt infl. » or « 3.1 inf. pts »."""
        if value is None:
            return "?"
        text = self.decimal(abs(value) * 100) + " " + self.tr(N_("pt infl."))
        if not signed or abs(value) < 0.0005:
            return text
        return ("+" if value > 0 else MINUS) + text

    def credits(self, value: float | int | None) -> str:
        """Credits in short: « 12,4 M cr », « 850 k cr », « 6 000 cr » (« 12.4 M cr », « 6,000 cr »)."""
        amount = float(value or 0)
        if amount >= 1_000_000:
            return self.decimal(amount / 1_000_000) + " M cr"
        if amount >= 10_000:
            return f"{amount / 1000:.0f} k cr"
        return f"{self.num(amount)} cr"

    # --- dates, lists, possessives -------------------------------------------------------------------------------

    def day_month(self, moment: datetime) -> str:
        """« 24/09 » in French, « 24 Sep » in English, from a fixed table (never `strftime("%b")`)."""
        return f"{moment:%d/%m}" if self.source else f"{moment.day} {MONTHS[moment.month - 1]}"

    def date(self, moment: datetime) -> str:
        """« 24/09/2026 » in French, « 24 Sep 2026 » in English: a day with its year."""
        return f"{moment:%d/%m/%Y}" if self.source else f"{self.day_month(moment)} {moment.year}"

    def date_time(self, moment: datetime, *, year: bool = False, seconds: bool = False) -> str:
        """Format the supplied date and 24-hour clock at the caller's precision and time zone."""
        day = self.date(moment) if year else self.day_month(moment)
        clock = moment.strftime("%H:%M:%S" if seconds else "%H:%M")
        return f"{day} {clock}"

    def names(self, names: Sequence[str], limit: int = 4) -> str:
        """« A, B et C », or « A, B, C, D et 3 autres » (« A, B and C », « A, B, C, D and 3 others »)."""
        shown = list(names[:limit])
        rest = len(names) - len(shown)
        if rest > 0:
            return self.ntr(*NAMES_REST, rest).format(", ".join(shown), rest)
        if len(shown) > 1:
            return self.tr(NAMES_LAST).format(", ".join(shown[:-1]), shown[-1])
        return "".join(shown)

    def ordinal(self, number: int) -> str:
        """« 2e » in French, « 2nd » in English."""
        if self.source:
            return f"{number}e"
        tail = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
        return f"{number}{tail}"

    def of(self, name: str) -> str:
        """The possessive before a name: « d'Arissa Lavigny-Duval », « de Li Yong-Rui » ; « of Li Yong-Rui »."""
        return french_of(name) if self.source else f"of {name}"

    def quote(self, text: str) -> str:
        """« … » in French, “…” in English."""
        return f"« {text} »" if self.source else f"\u201c{text}\u201d"


_LANGS: dict[tuple[str, bool], Lang] = {}
_LANGS_LOCK = threading.Lock()


def lang(code: str | None, *, strict: bool = False) -> Lang:
    """The `Lang` of a language (French when unknown or without catalogue), one per language, kept for the session."""
    wanted = normalize(code) or SOURCE_LANGUAGE
    with _LANGS_LOCK:
        found = _LANGS.get((wanted, strict))
        if found is None:
            catalogue = None if wanted == SOURCE_LANGUAGE else _catalogue(wanted)
            if catalogue is None and wanted != SOURCE_LANGUAGE:
                log.warning("catalogue de langue introuvable : %s ; le français reste", wanted)
                found = Lang(SOURCE_LANGUAGE, None, strict)
            else:
                found = Lang(wanted, catalogue, strict)
            _LANGS[(wanted, strict)] = found
        return found


def interface() -> Lang:
    """The window's language, the one `tr()` speaks."""
    return lang(_language)
