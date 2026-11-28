# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Game terms: the word each game client,
French and English, shows for a key the game writes in its journals and Emerit stores in its database (states,
institutions, commodities, ring and body classes, sites, mining tools, effects, activities, squadron advantages). One
source, `data/game_terms.toml` (sourced and dated like the rules file), one reader, this module, without Qt.

- `canonical(family, raw)` brings a raw spelling (« $government_Corporate; », « Prison Colony », « Terrorism ») back
  to its key; `term(family, key, lang)` gives the word; `other` the other client's word; `tip` the tooltip that says
  it, and says when a word is Emerit's own (status `emerit`, never shown as the client's) or missing.
- The display terms language is set once by the window (`install(resolve(stored, i18n.current()))`) and by the
  command line (the stored setting, French otherwise); `lang=None` reads it. A computation that stores prose (the
  ranking of the Destinations) composes it in the terms active when it starts, on its own thread: `using(code)` pins
  them for that thread alone, whatever the window installs meanwhile.
- `match(family, text)` is the bilingual search: both clients, the short forms and the aliases, accents and case
  folded, whatever the setting.
- Rule: the layers that compose a message (share, alerts, strategy, tracking, contribution) always pass `lang`
  explicitly (a test walks their syntax tree). Otherwise the personal setting would leak into Discord, and the Discord
  job, which runs on its own thread, would read the window's state.

A key unknown to the file is written in its spaced English form (the rule of the former `bgs.state_label`) and logged
once; a word missing in one language takes the other's, and the tooltip says so.
"""

from __future__ import annotations

import logging
import re
import threading
import tomllib
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from typing import Any

from emerit import i18n
from emerit.i18n import N_

log = logging.getLogger(__name__)

LANGS = ("fr", "en")
STATUSES = ("client", "panel", "source", "emerit", "missing")
PROVEN = frozenset({"client", "panel", "source"})  # un terme de ces statuts porte sa source et sa date
SETTING_KEY = "game_terms"  # méta `ui:game_terms` : « fr », « en », absente = la langue de l'interface
FILE = "data/game_terms.toml"
_ENTRY_FIELDS = frozenset(
    {"fr", "en", "fr_short", "en_short", "fr_status", "en_status", "source", "read_on", "aliases", "note"}
)
_FAMILY_FIELDS = frozenset({"source", "read_on", "note"})
_WORDS = re.compile(r"(?<=[a-z])(?=[A-Z])")
_SEPARATORS = re.compile(r"[\s_\-'’.]+")
_COMMODITY_SUFFIX = re.compile(r"_name$", re.IGNORECASE)  # « $tea_name; », l'écriture d'une marchandise du jeu

# infobulles, dans la langue de l'interface (`translate`) : ce que vaut le terme affiché, puis celui de l'autre client
SHOWN_WORDS = {
    ("fr", "client"): N_("terme du client français"),
    ("en", "client"): N_("terme du client anglais"),
    ("fr", "panel"): N_("terme du client français, relevé sur un panneau du jeu"),
    ("en", "panel"): N_("terme du client anglais, relevé sur un panneau du jeu"),
    ("fr", "source"): N_("terme du client français, d'après une source citée"),
    ("en", "source"): N_("terme du client anglais, d'après une source citée"),
    ("fr", "emerit"): N_("libellé d'Emerit ; terme du client français à confirmer"),
    ("en", "emerit"): N_("libellé d'Emerit ; terme du client anglais à confirmer"),
    ("fr", "missing"): N_("terme du client français pas encore relevé : celui du client anglais"),
    ("en", "missing"): N_("terme du client anglais pas encore relevé : celui du client français"),
}
OTHER_WORDS = {"fr": N_("client français : {0}"), "en": N_("client anglais : {0}")}
# le mot d'Emerit de l'autre langue n'est jamais donné pour celui de son client
OTHER_EMERIT_WORDS = {
    "fr": N_("en français, Emerit dit {0} (terme du client à confirmer)"),
    "en": N_("en anglais, Emerit dit {0} (terme du client à confirmer)"),
}
OTHER_MISSING_WORDS = {"fr": N_("client français : pas encore relevé"), "en": N_("client anglais : pas encore relevé")}
# le réglage « Termes du jeu » (écran Réglages) : None suit l'interface
CHOICES: tuple[tuple[str | None, str], ...] = (
    (None, N_("comme l'interface ({0})")),
    ("fr", N_("client français")),
    ("en", N_("client anglais")),
)
LANGUAGE_WORDS = {"fr": N_("français"), "en": N_("anglais")}

_lock = threading.Lock()
_display = i18n.SOURCE_LANGUAGE
_logged: set[tuple[str, str]] = set()
_pinned = threading.local()  # `using` : la langue des termes d'un calcul, pour son fil seulement


@dataclass(frozen=True, slots=True)
class Entry:
    """Une clé d'une famille : le terme de chaque client, ses formes courtes, ses statuts, sa preuve."""

    family: str
    key: str
    words: Mapping[str, str]
    statuses: Mapping[str, str]
    shorts: Mapping[str, str] = field(default_factory=dict)
    source: str = ""
    read_on: str = ""
    aliases: tuple[str, ...] = ()

    def word(self, lang: str) -> str:
        """Le terme de ce client, celui de l'autre s'il manque."""
        return self.words.get(lang) or self.words.get(_other_lang(lang)) or self.key

    def missing(self, lang: str) -> bool:
        return not self.words.get(lang)


@dataclass(frozen=True, slots=True)
class Lexicon:
    entries: Mapping[str, Mapping[str, Entry]]  # famille -> clé -> entrée, dans l'ordre du fichier
    index: Mapping[str, Mapping[str, str]]  # famille -> écriture normalisée -> clé
    reference_date: str = ""


def _other_lang(lang: str) -> str:
    return "en" if lang == "fr" else "fr"


def fold(text: Any) -> str:
    """Normalize a search string for matching across accents, case, apostrophe variants and repeated whitespace."""
    if not text:
        return ""
    plain = str(text)
    if not plain.isascii():  # presque tous les noms de la galaxie sont en ASCII : la décomposition sert aux autres
        decomposed = unicodedata.normalize("NFKD", plain)
        plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).replace("’", "'")
    return " ".join(plain.replace("`", "'").casefold().split())


def _norm(text: str) -> str:
    """Une écriture ramenée à ses lettres : « Prison Colony », « PrisonColony » et « prison_colony » se valent."""
    return _SEPARATORS.sub("", fold(text))


def parse(text: str) -> Lexicon:
    """Le fichier des termes, contrôlé : une famille est une table d'entrées (et ses `source`, `read_on`)."""
    data = tomllib.loads(text)
    entries: dict[str, dict[str, Entry]] = {}
    index: dict[str, dict[str, str]] = {}
    for family, table in data.items():
        if not isinstance(table, dict):
            continue  # schema_version, reference_date
        defaults = {name: value for name, value in table.items() if not isinstance(value, dict)}
        unknown = set(defaults) - _FAMILY_FIELDS
        if unknown:
            raise ValueError(f"termes du jeu : champ inconnu dans [{family}] : {sorted(unknown)}")
        found: dict[str, Entry] = {}
        names: dict[str, str] = {}
        for key, raw in table.items():
            if not isinstance(raw, dict):
                continue
            extra = set(raw) - _ENTRY_FIELDS
            if extra:
                raise ValueError(f"termes du jeu : champ inconnu dans [{family}.{key}] : {sorted(extra)}")
            statuses = {lang: str(raw.get(f"{lang}_status") or "") for lang in LANGS}
            for lang, status in statuses.items():
                if not status:
                    raise ValueError(f"termes du jeu : [{family}.{key}] sans statut pour {lang}")
                if status not in STATUSES:
                    raise ValueError(f"termes du jeu : statut inconnu {status!r} pour [{family}.{key}] ({lang})")
                if (status == "missing") != (not raw.get(lang)):
                    raise ValueError(f"termes du jeu : [{family}.{key}] {lang} : « missing » si et seulement si vide")
            entry = Entry(
                family=family,
                key=str(key),
                words={lang: str(raw[lang]) for lang in LANGS if raw.get(lang)},
                statuses=statuses,
                shorts={lang: str(raw[f"{lang}_short"]) for lang in LANGS if raw.get(f"{lang}_short")},
                source=str(raw.get("source") or defaults.get("source") or ""),
                read_on=str(raw.get("read_on") or defaults.get("read_on") or ""),
                aliases=tuple(str(alias) for alias in raw.get("aliases") or ()),
            )
            found[entry.key] = entry
            spellings = [entry.key, *entry.words.values(), *entry.shorts.values(), *entry.aliases]
            for spelling in spellings:
                name = _norm(spelling)
                if name and names.setdefault(name, entry.key) != entry.key:
                    raise ValueError(f"termes du jeu : « {spelling} » désigne deux clés de [{family}]")
        entries[family] = found
        index[family] = names
    return Lexicon(entries=entries, index=index, reference_date=str(data.get("reference_date") or ""))


@lru_cache(maxsize=1)
def lexicon() -> Lexicon:
    """Le fichier livré, lu une fois."""
    return parse(resources.files("emerit").joinpath(FILE).read_text(encoding="utf-8"))


def families() -> tuple[str, ...]:
    return tuple(lexicon().entries)


def keys(family: str) -> tuple[str, ...]:
    """Les clés d'une famille, dans l'ordre du fichier."""
    return tuple(lexicon().entries.get(family, {}))


def entry(family: str, raw: Any) -> Entry | None:
    key = canonical(family, raw)
    return lexicon().entries[family][key] if key is not None else None


def _symbol(text: str) -> str | None:
    """L'intérieur d'une écriture symbolique du jeu, « $prefixe_Mot; », avec ou sans son point-virgule : la base
    garde « $GAlAXY_MAP_INFO_state_anarchy » sans lui (`observations.symbolic_name` ne retire que le préfixe qu'il
    connaît, puis le « ; »). None pour une écriture lisible."""
    if not text.startswith("$"):
        return None
    return text[1:].rstrip(";") or None


def _candidates(text: str) -> Iterable[str]:
    """Les écritures à essayer : le texte, puis l'intérieur de « $prefixe_Mot; » (point-virgule facultatif) par la
    gauche et par la droite, puis son premier mot (« $platinum_name; », le symbole d'une marchandise)."""
    yield text
    inner = _symbol(text)
    if inner is not None:
        yield inner
        yield inner.split("_", 1)[-1]
        yield inner.rsplit("_", 1)[-1]
        yield inner.split("_", 1)[0]


def canonical(family: str, raw: Any) -> str | None:
    """La clé d'une écriture brute (« $government_Corporate; » -> « Corporate », « Terrorism » -> « TerroristAttack »,
    « Very High » -> « very_high ») ; None si vide ou inconnue de la famille."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    return _canonical(family, text)


@lru_cache(maxsize=8192)
def _canonical(family: str, text: str) -> str | None:
    # une table des Destinations relit les mêmes quelques dizaines d'écritures des milliers de fois
    names = lexicon().index.get(family)
    if names is None:
        raise KeyError(f"famille de termes inconnue : {family}")
    for candidate in _candidates(text):
        key = names.get(_norm(candidate))
        if key is not None:
            return key
    return None


def _unknown(family: str, raw: Any) -> str:
    """Une clé inconnue : sa forme anglaise espacée (« InfrastructureFailure » -> « Infrastructure Failure »), le
    symbole d'une marchandise que le fichier ne nomme pas avec sa capitale (« tea » -> « Tea », comme le nommait
    l'ancien catalogue), journalisée une seule fois."""
    text = str(raw).strip()
    inner = _symbol(text)
    if inner is not None and family == "commodity":
        # « $tea_name; » : le symbole d'une marchandise est avant son suffixe, jamais le suffixe « name »
        text = _COMMODITY_SUFFIX.sub("", inner)
    elif inner is not None:  # « $GAlAXY_MAP_INFO_state_X » : son dernier mot, jamais « GAl AXY_MAP… »
        text = inner.rsplit("_", 1)[-1]
    with _lock:
        first = (family, text) not in _logged
        _logged.add((family, text))
    if first:
        log.info("terme du jeu inconnu de game_terms.toml : %s.%s", family, text)
    if family == "commodity" and text.isalnum() and text.islower():
        return text.capitalize()
    return _WORDS.sub(" ", text)


def language(lang: str | None = None) -> str:
    """La langue des termes : `lang` s'il est donné (« fr », « en »), sinon celle que `using` a posée pour ce fil,
    sinon celle des termes d'affichage."""
    if lang is None:
        return getattr(_pinned, "code", None) or _display
    code = i18n.normalize(lang)
    if code not in LANGS:
        raise ValueError(f"langue des termes inconnue : {lang}")
    return code


@contextmanager
def using(code: str | None) -> Iterator[str]:
    """Pose, pour le fil qui l'appelle seulement, la langue des termes de `lang=None` : un calcul qui range de la prose
    (le classement des Destinations, sur le fil des tâches) la compose tout entière dans les termes actifs à son
    début, même si la fenêtre change de réglage pendant qu'il tourne. Rend la langue posée."""
    previous = getattr(_pinned, "code", None)
    _pinned.code = resolve(code, None) if code else language()
    try:
        yield _pinned.code
    finally:
        _pinned.code = previous


def term(family: str, key: Any, lang: str | None = None, *, short: bool = False) -> str:
    """Le terme d'une clé (ou d'une écriture brute) dans la langue d'un client ; « ? » sans clé ; `short` : la forme
    courte d'Emerit, s'il y en a une. `lang=None` : la langue des termes d'affichage."""
    code = language(lang)
    if key is None or not str(key).strip():
        return "?"
    found = entry(family, key)
    if found is None:
        return _unknown(family, key)
    if short:
        if found.shorts.get(code):
            return found.shorts[code]
        if found.missing(code) and found.shorts.get(_other_lang(code)):
            return found.shorts[_other_lang(code)]
    return found.word(code)


def inline(family: str, key: Any, lang: str | None = None, *, short: bool = False) -> str:
    """Le terme au milieu d'une phrase : un libellé d'Emerit (statut `emerit`) y prend une minuscule à son initiale
    (« sauf tuer des agents hostiles ») ; le terme d'un client garde sa forme, noms propres et sigles compris (« Chasse
    aux primes », « Bounty Hunting », « Cercle des Pilotes »)."""
    word = term(family, key, lang, short=short)
    if status(family, key, lang) == "emerit":
        return word[:1].lower() + word[1:]
    return word


def status(family: str, key: Any, lang: str | None = None) -> str | None:
    """Le statut du terme d'une clé dans une langue ; None pour une clé inconnue."""
    found = entry(family, key)
    return found.statuses[language(lang)] if found is not None else None


def other(family: str, key: Any, lang: str | None = None) -> str | None:
    """Le terme de l'autre client, ou None quand c'est le même (à la casse près), qu'il manque, ou que la clé est
    inconnue."""
    code = language(lang)
    found = entry(family, key)
    if found is None:
        return None
    second = _other_lang(code)
    if found.missing(second):
        return None
    word = found.words[second]
    return None if _same(word, found.word(code)) else word


def _same(first: str | None, second: str | None) -> bool:
    """Deux termes qui ne diffèrent que par la casse (« standard », « Standard ») se valent."""
    return bool(first) and bool(second) and str(first).casefold() == str(second).casefold()


def tip(
    family: str,
    key: Any,
    lang: str | None = None,
    translate: Callable[[str], str] | None = None,
    *,
    short: bool = False,
) -> str:
    """L'infobulle d'un terme affiché, dans la langue de l'interface (`translate`, `i18n.tr` par défaut) : ce qu'il vaut
    (« terme du client français », « libellé d'Emerit ; terme du client français à confirmer ») puis ce que dit l'autre
    langue (« client anglais : Stronghold », « en français, Emerit dit Inoffensif (terme du client à confirmer) »,
    « client français : pas encore relevé »). Vide pour un terme relevé que l'autre client écrit de même, à la casse
    près, ou pour une clé inconnue : un libellé d'Emerit le dit toujours. `short` : le terme est montré sous sa forme
    courte (une colonne étroite) ; l'infobulle commence alors par son nom entier."""
    translate = translate or i18n.tr
    code = language(lang)
    found = entry(family, key)
    if found is None:
        return ""
    second = _other_lang(code)
    shown, status_shown = found.word(code), found.statuses[code]
    word = found.words.get(second)
    lines = [shown] if short and term(family, found.key, code, short=True) != shown else []
    if status_shown in PROVEN and _same(word, shown):
        return "\n".join(lines)
    lines.append(translate(SHOWN_WORDS[(code, status_shown)]))
    if status_shown == "missing":
        pass  # le mot affiché est déjà celui de l'autre client : la ligne de statut le dit
    elif not word:
        lines.append(translate(OTHER_MISSING_WORDS[second]))
    elif not _same(word, shown):
        words = OTHER_EMERIT_WORDS if found.statuses[second] == "emerit" else OTHER_WORDS
        lines.append(translate(words[second]).format(word))
    return "\n".join(lines)


def spellings(family: str, key: Any) -> frozenset[str]:
    """Les écritures d'une clé telles qu'une base peut les ranger : la clé, les termes des deux clients, les alias, et
    chacun sans ses espaces (« Civil Liberty » et « CivilLiberty », « Terrorism ») ; la clé seule si elle est
    inconnue."""
    found = entry(family, key)
    if found is None:
        return frozenset({str(key)}) if key is not None and str(key).strip() else frozenset()
    names = {found.key, *found.words.values(), *found.aliases}
    return frozenset(form for name in names for form in (name, name.replace(" ", "")))


def match(family: str, text: Any) -> set[str]:
    """Les clés dont la clé, un terme (des deux clients), une forme courte ou un alias contient le texte, plié (sans
    accents ni casse)."""
    needle = fold(text)
    if not needle:
        return set()
    out: set[str] = set()
    for key, found in lexicon().entries.get(family, {}).items():
        spellings = [key, *found.words.values(), *found.shorts.values(), *found.aliases]
        if any(needle in fold(spelling) for spelling in spellings):
            out.add(key)
    return out


def resolve(stored: str | None, interface: str | None) -> str:
    """La langue des termes d'affichage : le réglage mémorisé (« fr », « en »), sinon la langue de l'interface, sinon
    le français."""
    for value in (stored, interface):
        code = i18n.normalize(value)
        if code in LANGS:
            return code
    return i18n.SOURCE_LANGUAGE


def parse_choice(value: Any) -> str | None:
    """Le réglage mémorisé : « fr », « en », ou None (suivre l'interface) pour tout le reste."""
    code = i18n.normalize(value) if isinstance(value, str) else None
    return code if code in LANGS else None


def install(code: str | None) -> str:
    """Pose la langue des termes d'affichage (`lang=None`) ; rend celle qui est active."""
    global _display
    _display = resolve(code, None)
    return _display


def current() -> str:
    """La langue des termes d'affichage active (celle de `using` sur un fil qui en a posé une)."""
    return language()


def choice_label(choice: str | None, interface: str, translate: Callable[[str], str] | None = None) -> str:
    """Le libellé d'un choix du réglage : « comme l'interface (français) », « client français », « client anglais »."""
    translate = translate or i18n.tr
    for value, label in CHOICES:
        if value == choice:
            if value is None:
                return translate(label).format(translate(LANGUAGE_WORDS.get(interface, LANGUAGE_WORDS["fr"])))
            return translate(label)
    raise ValueError(f"choix des termes inconnu : {choice}")
