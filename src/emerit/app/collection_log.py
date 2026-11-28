# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Read one bounded technical-log excerpt and project its received facts without Qt."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from emerit.i18n import N_, Lang

TITLE = N_("Journal technique")
FILTER = N_("Erreurs seulement")
FOLDER = N_("Ouvrir le dossier")
COUNTER = N_("Lignes de l’extrait (affichées / reçues) : {0} / {1}")
EMPTY = N_("Extrait vide.")
NO_ERRORS = N_("Aucune ligne d’erreur reconnue dans cet extrait.")
NOT_RECEIVED = N_("Extrait non reçu.")
MISSING = N_("Journal technique introuvable.")
UNREADABLE = N_("Lecture du journal technique impossible.")
UNKNOWN = N_("État de lecture inconnu.")
TRUNCATED = N_("Le début du journal n’est pas inclus dans cet extrait.")
ORPHAN = N_("Les lignes initiales sans en-tête reconnu sont exclues du filtre d’erreurs.")
PREVIOUS = N_("Le dernier extrait reçu reste affiché.")
RECEIVED_AT = N_("Extrait reçu le {0}.")
NOT_READ = N_("Nouvel extrait non reçu.")

_HEADER = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} (?P<level>\S+) \S+: ")


@dataclass(frozen=True)
class LogFragment:
    """A detached excerpt and the outcome of its one captured-path read."""

    text: str
    state: str
    truncated: bool
    path: Path | None


@dataclass(frozen=True)
class LogRecord:
    """A header and its continuations, or an unattributed leading block."""

    level: str | None
    lines: tuple[str, ...]


def _join_lines(lines: list[str]) -> str:
    """Keep a final received blank line without inventing a virtual final line."""
    return "\n".join(lines) + ("\n" if lines and lines[-1] == "" else "")


def read_fragment(path: Path | str, lines: int = 200, bytes_limit: int = 64000) -> LogFragment:
    """Read only the bounded tail of the supplied path, without exposing errors."""
    if type(lines) is not int or lines <= 0 or type(bytes_limit) is not int or bytes_limit <= 0:
        raise ValueError("Excerpt limits must be positive integers")
    captured = Path(path)
    try:
        with captured.open("rb") as stream:
            stream.seek(0, 2)
            offset = max(0, stream.tell() - bytes_limit)
            stream.seek(offset)
            raw = stream.read(bytes_limit)
    except FileNotFoundError:
        return LogFragment("", "missing", False, captured)
    except OSError:
        return LogFragment("", "unreadable", False, captured)
    received = raw.decode("utf-8", errors="replace").splitlines()
    return LogFragment(_join_lines(received[-lines:]), "ok", offset > 0 or len(received) > lines, captured)


def parse_records(text: str) -> tuple[LogRecord, ...]:
    """Recognise canonical headers; an unknown level still starts a new record."""
    records: list[LogRecord] = []
    level: str | None = None
    block: list[str] = []
    for line in text.splitlines():
        header = _HEADER.match(line)
        if header:
            if block:
                records.append(LogRecord(level, tuple(block)))
            level, block = header.group("level"), [line]
        else:
            block.append(line)
    if block:
        records.append(LogRecord(level, tuple(block)))
    return tuple(records)


def _received_date(value: datetime | None, lang: Lang) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return "?"
    try:
        if value.utcoffset() is None:
            return "?"
        moment = value.astimezone(UTC)
        return f"{lang.date(moment)} {moment:%H:%M} UTC"
    except (ValueError, OverflowError):
        return "?"


def log_view(
    fragment: LogFragment | None,
    *,
    errors_only: bool,
    lang: Lang,
    legacy_text: str | None = None,
    read_state: str | None = None,
    previous: bool = False,
    received_at: datetime | None = None,
) -> dict[str, Any]:
    """Project the owned excerpt separately from the latest read attempt's state."""
    text = ""
    visible: int | None = None
    total: int | None = None
    notes: list[str] = []
    state = fragment.state if fragment is not None else "not_received"
    if fragment is None and isinstance(legacy_text, str):
        state = "legacyunknown"
    status = ""
    if state == "ok" and fragment is not None:
        total = len(fragment.text.splitlines())
        text = fragment.text
        if errors_only:
            records = parse_records(text)
            selected = [line for record in records if record.level in {"ERROR", "CRITICAL"} for line in record.lines]
            text = _join_lines(selected)
            visible = len(selected)
            if records and records[0].level is None:
                notes.append(lang.tr(ORPHAN))
        else:
            visible = total
        if total == 0:
            status = lang.tr(EMPTY)
        elif errors_only and visible == 0:
            status = lang.tr(NO_ERRORS)
        if fragment.truncated:
            notes.insert(0, lang.tr(TRUNCATED))
    elif state == "legacyunknown":
        text = "" if errors_only else (fragment.text if fragment is not None else legacy_text or "")

    current = read_state if read_state is not None else state
    causes = {"not_received": NOT_RECEIVED, "missing": MISSING, "unreadable": UNREADABLE, "not_read": NOT_READ}
    if current != "ok":
        status = lang.tr(causes.get(current, UNKNOWN))
    if previous and state == "ok":
        status = "\n".join(
            item
            for item in (status, lang.tr(PREVIOUS), lang.tr(RECEIVED_AT).format(_received_date(received_at, lang)))
            if item
        )
    return {
        "title": lang.tr(TITLE),
        "filter_label": lang.tr(FILTER),
        "folder_label": lang.tr(FOLDER),
        "counter": lang.tr(COUNTER).format(
            "?" if visible is None else lang.num(visible), "?" if total is None else lang.num(total)
        ),
        "status": status,
        "text": text,
        "note": "\n".join(notes),
        "visible_lines": visible,
        "total_lines": total,
    }


COPY_ALL = N_("Extrait reçu : toutes les lignes.")
COPY_ERRORS = N_("Extrait reçu : erreurs seulement.")
COPY_NOTICE = N_(
    "Les chemins absolus reconnus sont masqués. D’autres informations personnelles peuvent rester. "
    "Vérifie l’aperçu avant de copier."
)
COPY_LOCAL = N_("La copie utilise uniquement le presse-papiers. Rien n’est envoyé.")
COPY_MARKER = N_("[chemin masqué]")
_PATH_BOUNDARY = " \t=([{,:;<>\"'"
_COMPONENT_END = "/\\ \t\"'"
_LINE_END = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"


def _ascii_letter(value: str) -> bool:
    return "a" <= value <= "z" or "A" <= value <= "Z"


def _drive_path_at(text: str, start: int) -> bool:
    return start + 2 < len(text) and _ascii_letter(text[start]) and text[start + 1] == ":" and text[start + 2] in "/\\"


def _share_path_at(text: str, start: int, separator: str) -> bool:
    """Require a nonempty server and share without interpreting their contents."""
    end = start
    while end < len(text) and text[end] not in _COMPONENT_END:
        end += 1
    share = end + len(separator)
    return end > start and text.startswith(separator, end) and share < len(text) and text[share] not in _COMPONENT_END


def _absolute_path_at(text: str, start: int) -> bool:
    if _drive_path_at(text, start) or text[start] == "/":
        return True
    if text[start] != "\\":
        return False
    end = start
    while end < len(text) and end < start + 5 and text[end] == "\\":
        end += 1
    count = end - start
    if count not in {2, 4}:
        return False
    separator = "\\" * (count // 2)
    if text.startswith("?" + separator, end):
        body = end + 1 + len(separator)
        return _drive_path_at(text, body) or (
            text[body : body + 3].upper() == "UNC"
            and text.startswith(separator, body + 3)
            and _share_path_at(text, body + 3 + len(separator), separator)
        )
    return _share_path_at(text, end, separator)


def _scheme_at(text: str, start: int) -> tuple[str, int] | None:
    if not _ascii_letter(text[start]):
        return None
    end = start + 1
    while end < len(text):
        char = text[end]
        if not (_ascii_letter(char) or "0" <= char <= "9" or char in "+.-"):
            break
        end += 1
    if text.startswith("://", end):
        return text[start:end], end + 3
    return None


def _mask_path_line(text: str, marker: str) -> str:
    """Consume each token or quoted span monotonically; never retry its suffixes."""
    pieces: list[str] = []
    copied = index = 0
    size = len(text)
    while index < size:
        if index and text[index - 1] not in _PATH_BOUNDARY:
            index += 1
            continue
        scheme = None if _drive_path_at(text, index) else _scheme_at(text, index)
        if scheme is not None:
            name, body = scheme
            absolute = name.lower() == "file" and (
                body < size and (text[body] == "/" or _share_path_at(text, body, "/"))
            )
            if not absolute:
                index = body
                while index < size and not text[index].isspace() and text[index] not in "\"'":
                    index += 1
                continue
        elif not _absolute_path_at(text, index):
            index += 1
            continue
        quote = text[index - 1] if index and text[index - 1] in "\"'" else None
        escaped_wrapper = quote is not None and index > 1 and text[index - 2] == "\\"
        if quote is not None and not escaped_wrapper:
            end, backslashes = index, 0
            while end < size:
                char = text[end]
                if char == quote and backslashes % 2 == 0:
                    break
                backslashes = backslashes + 1 if char == "\\" else 0
                end += 1
            if end < size:
                pieces.extend((text[copied:index], marker))
                copied, index = end, end + 1
                continue
        # A raw, unclosed or escaped wrapper cannot establish a safe path end.
        start = index - (2 if escaped_wrapper else 1 if quote is not None else 0)
        pieces.extend((text[copied:start], marker))
        return "".join(pieces)
    pieces.append(text[copied:])
    return "".join(pieces)


def mask_absolute_paths(text: str, *, marker: str) -> str:
    """Mask whole recognised absolute paths, preserving physical line endings.

    Normal paths and one printed backslash-escaping layer are lexical inputs.
    No decoding, filesystem lookup or general anonymisation is performed.
    """
    if type(text) is not str or type(marker) is not str:
        raise TypeError("Text and marker must be strings")
    if not marker or any(char in _LINE_END for char in marker):
        raise ValueError("The path marker must occupy one nonempty line")
    result: list[str] = []
    for physical in text.splitlines(keepends=True):
        ending = "\r\n" if physical.endswith("\r\n") else physical[-1] if physical[-1] in _LINE_END else ""
        body = physical[: -len(ending)] if ending else physical
        result.append(_mask_path_line(body, marker) + ending)
    return "".join(result)


def log_copy_text(
    fragment: LogFragment,
    *,
    errors_only: bool,
    lang: Lang,
    read_state: str | None = None,
    previous: bool = False,
    received_at: datetime | None = None,
) -> str | None:
    """Compose one immutable local-copy payload from an admitted readable excerpt."""
    if (
        not isinstance(fragment, LogFragment)
        or type(fragment.state) is not str
        or fragment.state != "ok"
        or type(fragment.text) is not str
        or type(fragment.truncated) is not bool
        or type(errors_only) is not bool
        or type(previous) is not bool
        or not isinstance(lang, Lang)
        or (read_state is not None and type(read_state) is not str)
    ):
        return None
    if previous:
        if read_state not in {"missing", "unreadable", "not_read"}:
            return None
    elif read_state not in {None, "ok"}:
        return None
    view = log_view(
        fragment,
        errors_only=errors_only,
        lang=lang,
        read_state=read_state,
        previous=previous,
        received_at=received_at,
    )
    metadata = [
        lang.tr(COPY_ERRORS if errors_only else COPY_ALL),
        view["counter"],
        view["status"],
    ]
    if not previous:
        metadata.append(lang.tr(RECEIVED_AT).format(_received_date(received_at, lang)))
    metadata.extend((view["note"], lang.tr(COPY_NOTICE), lang.tr(COPY_LOCAL)))
    body = mask_absolute_paths(view["text"], marker=lang.tr(COPY_MARKER))
    return "\n".join(item for item in metadata if item) + "\n\n" + body
