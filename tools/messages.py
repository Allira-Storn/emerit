# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Message catalogues without Babel: extract the strings marked for translation (`tr("…")`, `N_("…")`,
`ntr("…", "…", n)` for a plural, `pgettext("context", "…")` for a homonym, the same as methods, `lang.tr("…")`, and the
messages rendered where they are shown, `Msg("…", …)` and `Plural("…", "…", n, …)`) from `src/emerit`, with the
sentences of the rules file a card quotes (`RULE_FIELDS` of `game_rules.toml`), merge them into
`src/emerit/locale/<lang>/LC_MESSAGES/emerit.po` (existing translations are kept, obsolete entries dropped), and
compile every `.po` into its `.mo`.

Usage:
    python tools/messages.py extract      # refresh the .po files (default language list: en)
    python tools/messages.py compile      # write the .mo files
    python tools/messages.py check        # exit 1 when a string has no English translation
    python tools/messages.py lint         # reject new French literals anywhere in src/emerit
    python tools/messages.py lint --details          # list the remaining debt
    python tools/messages.py lint --accept-decreases # record reductions, never increases
    python tools/messages.py review --output review.html [--path src/emerit/app/frame.py] [--screen frame.png]
"""

from __future__ import annotations

import argparse
import ast
import html
import json
import os
import re
import stat
import struct
import sys
import tomllib
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "emerit"
LOCALE = SRC / "locale"
LANGUAGES = ("en",)
# how many leading arguments of each marker are text: `tr`, `N_`, `Msg` one msgid ; `ntr`, `Nn_` (a pair kept for later)
# and `Plural` a singular and a plural ; `pgettext` and `Ctx` a context and a msgid
MARKERS = {"tr": 1, "N_": 1, "Msg": 1, "ntr": 2, "Nn_": 2, "Plural": 2, "pgettext": 2, "Ctx": 2}
CONTEXTS = frozenset({"pgettext", "Ctx"})
PLURALS = frozenset({"ntr", "Nn_", "Plural"})
# the sentences of the rules file that the Strategy cards quote (`msg.Rule`) : translated like the code's
RULES_FILE = SRC / "data" / "game_rules.toml"
# (a key, or « table.key » for a key that means something else elsewhere)
RULE_FIELDS = (
    "powerplay.activity_targets_source",
    "mining.sale_checks_source",
    "followed_faction_reason",
    "followed_faction_source",
    "followed_faction.provisional",
    "power_kills.source",
    "reboot_missions.detail",
    "sale_notes.volume_source",
    "sale_notes.resale_influence",
    "sale_notes.mining_influence",
    "sale_notes.influence_source",
    "sale_notes.sibling_source",
    "sale_notes.combined_bid_source",
)
PLURAL_FORMS = {"en": "nplurals=2; plural=(n != 1);"}
LINT_REGISTRY = ROOT / "tools" / "message_lint_registry.json"


def _private_component(name: str) -> bool:
    folded = name.casefold()
    return folded == ".env" or folded.startswith(".env.")


def _ordinary_path(path: Path) -> bool:
    if path.is_symlink() or path.is_junction():
        raise ValueError("Redirected message source path")
    attributes = getattr(path.lstat(), "st_file_attributes", 0)
    if attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise ValueError("Redirected message source path")
    return True


def _walk_error(error: OSError) -> None:
    raise error


def source_files() -> tuple[str, ...]:
    """Discover Python modules while pruning private and redirected paths before traversal."""
    found: list[Path] = []
    relative = SRC.relative_to(ROOT)
    current = ROOT
    _ordinary_path(current)
    for component in relative.parts:
        if _private_component(component):
            raise ValueError("Private message source root")
        current /= component
        _ordinary_path(current)
    for directory, children, files in os.walk(SRC, topdown=True, followlinks=False, onerror=_walk_error):
        parent = Path(directory)
        children[:] = [name for name in children if not _private_component(name) and _ordinary_path(parent / name)]
        found.extend(
            parent / name
            for name in files
            if not _private_component(name) and name.lower().endswith(".py") and _ordinary_path(parent / name)
        )
    return tuple(path.relative_to(ROOT).as_posix() for path in sorted(found))


@dataclass
class Entry:
    """A string to translate: its msgid, the plural for `ntr`, the context for `pgettext`, where it is used."""

    msgid: str
    plural: str | None = None
    context: str | None = None
    refs: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        """How the catalogue knows it: the msgid, after its context and an EOT for `pgettext`."""
        return f"{self.context}\x04{self.msgid}" if self.context else self.msgid


@dataclass
class Translation:
    """A catalogue line: the forms of its translation (one, or one per plural form)."""

    msgid: str
    plural: str | None = None
    context: str | None = None
    forms: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.context}\x04{self.msgid}" if self.context else self.msgid

    @property
    def text(self) -> str:
        """The translation of a singular entry, the first form of a plural one."""
        return self.forms[0] if self.forms else ""

    @property
    def complete(self) -> bool:
        return bool(self.forms) and all(self.forms)


def _marker(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _text(arg: ast.expr) -> str | None:
    return arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value else None


def extract() -> OrderedDict[str, Entry]:
    """Every marked string, by catalogue key, in first-seen order, with its `file:line` references."""
    found: OrderedDict[str, Entry] = OrderedDict()
    for name in source_files():
        path = ROOT / name
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _marker(node)
            if name not in MARKERS or len(node.args) < MARKERS[name]:
                continue
            where = f"{path.relative_to(ROOT).as_posix()}:{node.lineno}"
            if name in PLURALS:
                singular, plural = _text(node.args[0]), _text(node.args[1])
                entries = [Entry(singular, plural=plural)] if singular and plural else []
            elif name in CONTEXTS:
                context, msgid = _text(node.args[0]), _text(node.args[1])
                entries = [Entry(msgid, context=context)] if context and msgid else []
            else:
                msgid = _text(node.args[0])
                entries = [Entry(msgid)] if msgid else []
            for entry in entries:
                known = found.setdefault(entry.key, entry)
                if known.plural is None and entry.plural is not None:
                    known.plural = entry.plural
                known.refs.append(where)
    for text, where in _rule_texts():
        found.setdefault(text, Entry(text)).refs.append(where)
    for entry in _contextual_rule_entries():
        found[entry.key] = entry
    return found


def _contextual_rule_entries() -> list[Entry]:
    """Extract configurable descriptions, conditions and source notes with field-specific catalogue keys."""
    if not RULES_FILE.is_file():
        return []
    raw = RULES_FILE.read_text(encoding="utf-8")
    rules = tomllib.loads(raw)
    activities = rules.get("powerplay", {}).get("activities", {})
    path = RULES_FILE.relative_to(ROOT).as_posix()
    headers = {line.strip(): number for number, line in enumerate(raw.splitlines(), 1) if line.lstrip().startswith("[")}
    entries = []
    for key, activity in activities.items():
        if not isinstance(activity, dict):
            continue
        number = headers.get(f"[powerplay.activities.{key}]")
        reference = f"{path}:{number}" if number else path
        for field_name in ("detail", "note"):
            value = activity.get(field_name)
            if isinstance(value, str) and value:
                entries.append(Entry(value, context=f"rules.activity.{key}.{field_name}", refs=[reference]))
    for path_parts, context in (
        (("score", "acquisition", "source"), "rules.score.acquisition.source"),
        (("mining", "drones", "source"), "rules.mining.drones.source"),
        (("powerplay", "loops", "transport", "unit_source"), "rules.loops.transport.unit_source"),
        (("powerplay", "loops", "transport", "quota", "source"), "rules.loops.transport.quota.source"),
    ):
        value = rules
        for part in path_parts:
            value = value.get(part, {}) if isinstance(value, dict) else None
        if isinstance(value, str) and value:
            number = headers.get("[" + ".".join(path_parts[:-1]) + "]")
            reference = f"{path}:{number}" if number else path
            entries.append(Entry(value, context=context, refs=[reference]))
    return entries


def _rule_texts() -> list[tuple[str, str]]:
    """The `RULE_FIELDS` sentences of the rules file, with where they are (`game_rules.toml:line`)."""
    if not RULES_FILE.is_file():
        return []
    lines = RULES_FILE.read_text(encoding="utf-8").splitlines()
    out: list[tuple[str, str]] = []

    def walk(node: object, parent: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if (key in RULE_FIELDS or f"{parent}.{key}" in RULE_FIELDS) and isinstance(value, str) and value:
                    number = next(
                        (i for i, line in enumerate(lines, 1) if line.startswith(f"{key} =") and value[:40] in line), 0
                    )
                    out.append((value, f"{RULES_FILE.relative_to(ROOT).as_posix()}:{number}"))
                else:
                    walk(value, key)
        elif isinstance(node, list):
            for item in node:
                walk(item, parent)

    walk(tomllib.loads(RULES_FILE.read_text(encoding="utf-8")), "")
    return out


def _quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _unquote(text: str) -> str:
    text = text.strip()
    if not (text.startswith('"') and text.endswith('"')):
        return text
    out = []
    i = 1
    while i < len(text) - 1:
        char = text[i]
        if char == "\\" and i + 1 < len(text) - 1:
            nxt = text[i + 1]
            out.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\"}.get(nxt, nxt))
            i += 2
            continue
        out.append(char)
        i += 1
    return "".join(out)


_FORM = re.compile(r"^msgstr\[(\d+)\]\s+(.*)$")


def read_po(path: Path) -> OrderedDict[str, Translation]:
    """The catalogue's translations by key (multi-line strings joined); the header (empty msgid) is skipped."""
    entries: OrderedDict[str, Translation] = OrderedDict()
    if not path.is_file():
        return entries
    block: dict[str, object] | None = None
    target: list[str] | None = None  # the string continued by the next quoted lines

    def fresh() -> dict[str, object]:
        return {"context": None, "msgid": None, "plural": None, "forms": {}}

    def flush() -> None:
        if block is None or block["msgid"] is None:
            return
        msgid = "".join(block["msgid"])  # type: ignore[arg-type]
        if not msgid:
            return
        forms: dict[int, list[str]] = block["forms"]  # type: ignore[assignment]
        plural, context = block["plural"], block["context"]
        item = Translation(
            msgid,
            plural="".join(plural) if plural is not None else None,  # type: ignore[arg-type]
            context="".join(context) if context is not None else None,  # type: ignore[arg-type]
            forms=["".join(forms[index]) for index in sorted(forms)],
        )
        entries[item.key] = item

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("msgctxt "):
            flush()
            block = fresh()
            target = [_unquote(line[8:])]
            block["context"] = target
        elif line.startswith("msgid_plural ") and block is not None:
            target = [_unquote(line[13:])]
            block["plural"] = target
        elif line.startswith("msgid "):
            if block is None or block["msgid"] is not None:
                flush()
                block = fresh()
            target = [_unquote(line[6:])]
            block["msgid"] = target
        elif (match := _FORM.match(line)) and block is not None:
            target = [_unquote(match.group(2))]
            block["forms"][int(match.group(1))] = target  # type: ignore[index]
        elif line.startswith("msgstr ") and block is not None:
            target = [_unquote(line[7:])]
            block["forms"][0] = target  # type: ignore[index]
        elif line.startswith('"') and target is not None:
            target.append(_unquote(line))
    flush()
    return entries


def write_po(
    path: Path, language: str, messages: OrderedDict[str, Entry], translations: OrderedDict[str, Translation]
) -> int:
    """Write the catalogue; returns the number of entries not entirely translated."""
    lines = [
        "# Emerit interface catalogue: French is the source language, this file holds the translations.",
        "# Generated by tools/messages.py extract; edit the msgstr lines, then run tools/messages.py compile.",
        'msgid ""',
        'msgstr ""',
        '"Project-Id-Version: Emerit\\n"',
        '"MIME-Version: 1.0\\n"',
        '"Content-Type: text/plain; charset=UTF-8\\n"',
        '"Content-Transfer-Encoding: 8bit\\n"',
        f'"Language: {language}\\n"',
    ]
    if language in PLURAL_FORMS:
        lines.append(f'"Plural-Forms: {PLURAL_FORMS[language]}\\n"')
    lines.append("")
    missing = 0
    for key, entry in messages.items():
        known = translations.get(key)
        lines.append("#: " + " ".join(entry.refs[:4]))
        if entry.context:
            lines.append(f"msgctxt {_quote(entry.context)}")
        lines.append(f"msgid {_quote(entry.msgid)}")
        if entry.plural is not None:
            forms = list(known.forms) if known is not None and known.plural is not None else []
            forms += [""] * (2 - len(forms))
            if not all(forms):
                missing += 1
            lines.append(f"msgid_plural {_quote(entry.plural)}")
            lines.extend(f"msgstr[{index}] {_quote(form)}" for index, form in enumerate(forms))
        else:
            text = known.text if known is not None and known.plural is None else ""
            if not text:
                missing += 1
            lines.append(f"msgstr {_quote(text)}")
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return missing


def write_mo(path: Path, translations: OrderedDict[str, Translation], language: str = "en") -> None:
    """GNU .mo (little-endian), entries entirely translated only: a plural's key is its singular and its plural, its
    value its forms, each separated by a NUL ; a context comes before its msgid, followed by an EOT."""
    pairs: list[tuple[bytes, bytes]] = []
    for item in translations.values():
        if not item.complete:
            continue
        key = item.key.encode("utf-8")
        if item.plural is not None:
            key += b"\0" + item.plural.encode("utf-8")
        pairs.append((key, b"\0".join(form.encode("utf-8") for form in item.forms)))
    pairs.sort()
    header = "Content-Type: text/plain; charset=UTF-8\n"
    if language in PLURAL_FORMS:
        header += f"Plural-Forms: {PLURAL_FORMS[language]}\n"
    pairs.insert(0, (b"", header.encode("utf-8")))
    count = len(pairs)
    keys = b""
    values = b""
    key_index = []
    value_index = []
    keys_start = 7 * 4 + 16 * count
    for key, _value in pairs:
        key_index.append((len(key), keys_start + len(keys)))
        keys += key + b"\0"
    values_start = keys_start + len(keys)
    for _key, value in pairs:
        value_index.append((len(value), values_start + len(values)))
        values += value + b"\0"
    out = struct.pack("<7I", 0x950412DE, 0, count, 7 * 4, 7 * 4 + 8 * count, 0, 0)
    for length, offset in key_index:
        out += struct.pack("<2I", length, offset)
    for length, offset in value_index:
        out += struct.pack("<2I", length, offset)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out + keys + values)


# --- lint : French literals outside the markers -------------------------------------------------------------------

# Compatibility for the original message tests. The registry now protects every source file, including zero debt.
CLEAN = ("src/emerit/share.py",)
# literals that stay, by file: the keys of a severity or a horizon, which are not shown as such
KEYS = frozenset({"critique", "élevée", "moyenne", "opportunité", "avant le tick", "moyen terme"})
EXCEPTIONS: dict[str, frozenset[str]] = {
    # "Sans" is part of a font family name, not the French word for "without".
    "src/emerit/share.py": KEYS
    | frozenset(
        {
            "margin:2px 0; font-family:Consolas,'DejaVu Sans Mono','Liberation Mono',Menlo,'Courier New',monospace; "
            "font-size:100%"
        }
    ),
    "src/emerit/strategy.py": KEYS,
    # This is a persisted column identifier, not a translated label.
    "src/emerit/app/tables_view.py": frozenset({"Écart (pts)"}),
    # Bound SQL placeholders look like French spaced question marks. These
    # exact fragments are executable syntax, never display text or prose.
    "src/emerit/seed_preservation.py": frozenset(
        {
            "((typeof(key) = 'text' AND substr(key, 1, ?) = ? COLLATE BINARY)"
            " OR (typeof(key) = 'blob' AND substr(key, 1, ?) = ?))",
            "(typeof(key) != 'text' OR {})",
        }
    ),
    "src/emerit/trials.py": frozenset(
        {
            "CASE WHEN length(CAST(prospect_event_summary AS BLOB)) <= ? THEN prospect_event_summary END",
            "body_name = ? COLLATE NOCASE",
        }
    ),
    # The final 'le' is part of a Python codec name, not a French article.
    "src/emerit/storage/usage.py": frozenset({"utf-16-le"}),
}
# Decision 35: the terminal is French. Only terminal-exclusive surfaces are exempt; shared document builders and
# their helpers remain visible debt even when the terminal also calls them. See tools/message_lint_registry.md.
FRENCH_FILES_BY_DESIGN = {"src/emerit/cli.py": "French command-line interface, decision 35"}
FRENCH_BY_DESIGN: dict[str, frozenset[str]] = {
    "src/emerit/strategy.py": frozenset({"text_report"}),
}
_SQL = re.compile(r"^\s*(?:SELECT|INSERT|UPDATE|DELETE|WITH|CREATE)\b|\bFROM\b|\bWHERE\b|^\s*(?:AND|OR)\b")
_ACCENTED = re.compile(r"[àâäçéèêëîïôöùûüÿœæÀÂÄÇÉÈÊËÎÏÔÖÙÛÜŸŒÆ]")
_WORDS = re.compile(
    r"(?<![\w'])(?:de|du|des|la|le|les|un|une|et|ou|à|au|aux|pour|par|sur|dans|avec|sans|est|sont|ne|pas|plus|ce|"
    r"cette|ces|son|sa|ses|ton|ta|tes|qui|que|en|entre|vers|depuis|chez|rien|aucun|aucune|puis|sinon)(?=[\s,.;:!?]|$)"
    r"|(?<![\w'])(?:d|l|qu|j|n|s|t)'(?=\w)",
    re.IGNORECASE,
)
_PUNCTUATION = re.compile(r"\s[:;!?»]|«")
_LOGGERS = frozenset({"debug", "info", "warning", "error", "exception", "critical"})


def french(text: str) -> bool:
    """Does a literal read as French? Accented letters, a French function word, French spaced punctuation."""
    return bool(_ACCENTED.search(text) or _WORDS.search(text) or _PUNCTUATION.search(text))


def _skipped(tree: ast.AST) -> set[int]:
    """The ids of the string nodes the lint never reads: docstrings, marked strings, dictionary keys, comparisons,
    subscripts and logging calls."""
    out: set[int] = set()

    def strings(node: ast.AST) -> None:
        for inner in ast.walk(node):
            if isinstance(inner, (ast.Constant, ast.JoinedStr)):
                out.add(id(inner))

    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                out.add(id(body[0].value))
        elif isinstance(node, ast.Call):
            name = _marker(node)
            if name in MARKERS:
                for arg in node.args[: MARKERS[name]]:
                    strings(arg)
            elif isinstance(node.func, ast.Attribute) and node.func.attr in (*_LOGGERS, "startswith", "endswith"):
                for arg in node.args:
                    strings(arg)  # un journal, ou une comparaison de texte
        elif isinstance(node, ast.Dict):
            for key in node.keys:
                if key is not None:
                    strings(key)
        elif isinstance(node, ast.Compare):
            strings(node)
        elif isinstance(node, ast.Subscript):
            strings(node.slice)
    return out


def lint(paths: tuple[str, ...] | None = None) -> list[tuple[str, int, str]]:
    """The French literals outside the markers: (file, line, text), the exceptions of `EXCEPTIONS`, the SQL and the
    functions French by design (`FRENCH_BY_DESIGN`) left out."""
    found: list[tuple[str, int, str]] = []
    for name in source_files() if paths is None else paths:
        path = ROOT / name
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if name in FRENCH_FILES_BY_DESIGN:
            continue
        skipped = _skipped(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in FRENCH_BY_DESIGN.get(name, ()):
                skipped.update(id(inner) for inner in ast.walk(node))
        allowed = EXCEPTIONS.get(name, frozenset())
        inside: set[int] = set()  # the constant parts of an f-string, read with it
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                inside.update(id(part) for part in node.values)
        for node in ast.walk(tree):
            if id(node) in skipped or id(node) in inside:
                continue
            if isinstance(node, ast.JoinedStr):
                text = "".join(
                    part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else "{}"
                    for part in node.values
                )
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            else:
                continue
            if text in allowed or _SQL.search(text) or not french(text):
                continue
            found.append((name, getattr(node, "lineno", 0), text))
    return found


def lint_snapshot(paths: tuple[str, ...] | None = None) -> dict[str, dict[str, int]]:
    """Literal multiplicities per file, including clean modules, independent of changing line numbers."""
    names = source_files() if paths is None else paths
    counts: dict[str, Counter[str]] = {name: Counter() for name in names}
    for name, _line, value in lint(names):
        counts[name][value] += 1
    return {name: dict(sorted(values.items())) for name, values in counts.items()}


def read_registry(path: Path = LINT_REGISTRY) -> dict[str, dict[str, int]]:
    """Read a reviewable baseline; missing or malformed registries fail closed."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1 or not isinstance(data.get("files"), dict):
        raise ValueError("Unsupported message lint registry")
    files = data["files"]
    for name, values in files.items():
        if not isinstance(name, str) or not isinstance(values, dict):
            raise ValueError("Invalid message lint file entry")
        if any(not isinstance(text, str) or type(count) is not int or count < 1 for text, count in values.items()):
            raise ValueError(f"Invalid message lint literal entry: {name}")
    return files


def registry_violations(
    current: dict[str, dict[str, int]], previous: dict[str, dict[str, int]], *, register_clean: bool = False
) -> list[str]:
    """New files need explicit registration; new literals and extra occurrences always fail, even at equal totals."""
    errors = []
    for name, values in current.items():
        if name not in previous and not (register_clean and not values):
            errors.append(f"{name}: unregistered source file (register only when clean)")
        for value, count in values.items():
            allowed = previous.get(name, {}).get(value, 0)
            if count > allowed:
                errors.append(f"{name}: {count - allowed} new French literal occurrence(s): {value[:100]!r}")
    return errors


def accept_decreases(current: dict[str, dict[str, int]], path: Path = LINT_REGISTRY) -> None:
    """Persist only a subset of registered debt; retain retired paths at zero so reintroduction cannot reset them."""
    previous = read_registry(path)
    errors = registry_violations(current, previous, register_clean=True)
    if errors:
        raise ValueError("\n".join(errors))
    lowered = {name: current.get(name, {}) for name in sorted(previous.keys() | current.keys())}
    path.write_text(json.dumps({"version": 1, "files": lowered}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def review_rows(paths: tuple[str, ...] = (), *, shared_short: bool = False) -> list[dict[str, object]]:
    """Portable FR/EN review records with exact gettext context and source references, never user data."""
    catalogue = read_po(LOCALE / "en" / "LC_MESSAGES" / "emerit.po")
    rows = []
    for key, entry in extract().items():
        if paths and not any(ref.rsplit(":", 1)[0] in paths for ref in entry.refs):
            continue
        if shared_short and not entry.context:
            files = {ref.rsplit(":", 1)[0] for ref in entry.refs}
            if len(entry.msgid) > 40 or len(files) < 2:
                continue
        translation = catalogue.get(key)
        rows.append(
            {
                "french": entry.msgid,
                "plural": entry.plural,
                "english": translation.forms if translation else [],
                "context": entry.context,
                "references": entry.refs,
            }
        )
    return rows


def write_review(
    path: Path, paths: tuple[str, ...] = (), screens: tuple[Path, ...] = (), *, shared_short: bool = False
) -> int:
    """Export a self-contained HTML review packet, with optional locally rendered PNG screenshots."""
    import base64

    rows = review_rows(paths, shared_short=shared_short)
    table = []
    for row in rows:
        fr = str(row["french"]) + ("\nPlural: " + str(row["plural"]) if row["plural"] else "")
        en = "\n".join(row["english"]) or "[MISSING TRANSLATION]"
        context = str(row["context"] or "(shared, no gettext context)")
        references = "\n".join(row["references"])
        cells = "".join(f"<td>{html.escape(value)}</td>" for value in (fr, en, context, references))
        table.append("<tr>" + cells + "</tr>")
    pictures = []
    for screen in screens:
        if screen.suffix.lower() != ".png" or any(p == ".env" or p.startswith(".env.") for p in screen.parts):
            raise ValueError("Review screenshots must be local PNG files, never private configuration")
        raw = screen.read_bytes()
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError(f"Not a PNG screenshot: {screen.name}")
        encoded = base64.b64encode(raw).decode("ascii")
        pictures.append(
            f"<figure><figcaption>{html.escape(screen.name)}</figcaption>"
            f'<img src="data:image/png;base64,{encoded}"></figure>'
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Emerit translation review</title>'
        "<style>body{font:15px system-ui;margin:24px}table{border-collapse:collapse;width:100%}"
        "td,th{border:1px solid #888;padding:8px;text-align:left;vertical-align:top;white-space:pre-wrap}"
        "img{max-width:100%}td{overflow-wrap:anywhere}</style><h1>Emerit translation review</h1>"
        f"<p>{len(rows)} source strings. Scope: {html.escape(', '.join(paths) or 'all marked source strings')}. "
        "British English; exact client terms from game_terms.toml. Screenshots use synthetic fixtures.</p>"
        + "".join(pictures)
        + "<table><thead><tr><th>French</th><th>English</th><th>Context</th>"
        "<th>Source references</th></tr></thead><tbody>" + "".join(table) + "</tbody></table></html>\n",
        encoding="utf-8",
    )
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # the console of Windows is not UTF-8
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else "extract"
    if command == "lint":
        parser = argparse.ArgumentParser(description="Check the monotone French literal registry")
        parser.add_argument("--details", action="store_true")
        parser.add_argument("--accept-decreases", action="store_true")
        options = parser.parse_args(args[1:])
        findings = lint()
        current = lint_snapshot()
        try:
            if options.accept_decreases:
                accept_decreases(current)
            previous = read_registry()
        except (OSError, ValueError) as exc:
            print(f"Lint registry refused: {exc}")
            return 1
        errors = registry_violations(current, previous)
        if options.details:
            for name, line, value in findings:
                print(f"{name}:{line}: {value[:160]}")
        for error in errors:
            print(error)
        total = sum(sum(values.values()) for values in previous.values())
        print(
            f"{len(current)} source files, {len(findings)} remaining French literals, "
            f"{total} registered; {len(errors)} regression(s)"
        )
        print("French terminal exceptions: cli.py, strategy.text_report (decision 35)")
        if not errors and len(findings) < total:
            print("Debt decreased: run lint --accept-decreases to lock the reduction")
        return 1 if errors else 0
    if command == "review":
        parser = argparse.ArgumentParser(description="Export a portable FR/EN review packet")
        parser.add_argument("--output", required=True, type=Path)
        parser.add_argument("--path", action="append", default=[])
        parser.add_argument("--screen", action="append", type=Path, default=[])
        parser.add_argument(
            "--shared-short", action="store_true", help="short shared strings and existing gettext contexts"
        )
        options = parser.parse_args(args[1:])
        count = write_review(
            options.output, tuple(options.path), tuple(options.screen), shared_short=options.shared_short
        )
        print(f"{count} FR/EN strings -> {options.output}")
        return 0
    messages = extract()
    status = 0
    for language in LANGUAGES:
        po = LOCALE / language / "LC_MESSAGES" / "emerit.po"
        existing = read_po(po)
        if command == "extract":
            missing = write_po(po, language, messages, existing)
            print(f"{language}: {len(messages)} strings, {missing} without translation -> {po.relative_to(ROOT)}")
        elif command == "compile":
            write_mo(po.with_suffix(".mo"), existing, language)
            done = sum(1 for item in existing.values() if item.complete)
            print(f"{language}: {done} translations -> {po.with_suffix('.mo').name}")
        elif command == "check":
            missing = [key for key in messages if not (existing.get(key) and existing[key].complete)]
            stale = [key for key in existing if key not in messages]
            print(f"{language}: {len(messages)} strings, {len(missing)} missing, {len(stale)} stale")
            for key in missing[:20]:
                print("  missing:", key[:100])
            if missing:
                status = 1
        else:
            print(__doc__)
            return 2
    return status


if __name__ == "__main__":
    raise SystemExit(main())
