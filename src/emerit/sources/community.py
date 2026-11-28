# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Listes communautaires de sites de minage (RES, hotspots, overlaps) : EDPM et EliteMining.

Les fichiers sont lus à la demande depuis leurs dépôts publics et stockés avec leur source, leur URL
et la date de lecture. Aucune donnée tierce n'est redistribuée dans le projet. La base d'installation
d'EliteMining (SQLite) n'est lue que pour ses anneaux étiquetés d'un RES : ses hotspots, Spansh les couvre.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

from emerit.catalog import commodity_symbol_from_display
from emerit.config import Settings
from emerit.net import HttpClient
from emerit.powerplay import now_iso
from emerit.rules import GameRules
from emerit.sources import ardent
from emerit.storage import db, repo


@dataclass(slots=True)
class SiteRecord:
    system_name: str
    ring_name: str
    material: str
    res_level: str
    overlap: str
    note: str


def _clean(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def parse_elitemining_res(text: str, rules: GameRules) -> list[SiteRecord]:
    records = []
    for row in csv.DictReader(io.StringIO(text)):
        system = _clean(row.get("System"))
        if not system:
            continue
        records.append(
            SiteRecord(
                system_name=system,
                ring_name=_clean(row.get("Body")),
                material=commodity_symbol_from_display(_clean(row.get("Material")))
                if _clean(row.get("Material"))
                else "",
                res_level=rules.res_class(_clean(row.get("RES"))),
                overlap="",
                note=_clean(row.get("RES")),
            )
        )
    return records


def parse_elitemining_overlaps(text: str, rules: GameRules) -> list[SiteRecord]:
    records = []
    for row in csv.DictReader(io.StringIO(text)):
        system = _clean(row.get("System"))
        if not system:
            continue
        records.append(
            SiteRecord(
                system_name=system,
                ring_name=_clean(row.get("Body")),
                material=commodity_symbol_from_display(_clean(row.get("Material")))
                if _clean(row.get("Material"))
                else "",
                res_level="",
                overlap=_clean(row.get("Overlap")),
                note=f"overlap {_clean(row.get('Overlap'))}",
            )
        )
    return records


def parse_edpm_res(text: str, rules: GameRules) -> list[SiteRecord]:
    records = []
    for row in csv.DictReader(io.StringIO(text)):
        system = _clean(row.get("System"))
        ring = _clean(row.get("Ring"))
        if not system or not ring:
            continue
        res_note = _clean(row.get("RES/Pt HS?"))
        level = rules.res_class("Haz") if res_note.lower().startswith("haz") else ""
        parts = [res_note]
        if _clean(row.get("HS")):
            parts.append(f"hotspots {_clean(row.get('HS'))}")
        if _clean(row.get("ls")):
            parts.append(f"{_clean(row.get('ls'))} sl")
        if _clean(row.get("Pt %")):
            parts.append(f"Pt {_clean(row.get('Pt %'))} %")
        records.append(SiteRecord(system, ring, "platinum", level, "", "; ".join(p for p in parts if p)))
    return records


def parse_elitemining_db(data: bytes, rules: GameRules) -> list[SiteRecord]:
    """Base d'installation d'EliteMining (`user_data.db`) : les hotspots dont l'anneau porte une étiquette de
    RES (`res_tag`, niveaux séparés par des virgules), un enregistrement par niveau, avec la date du relevé
    et le recouvrement éventuel."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(data)
        rows = conn.execute(
            "SELECT system_name, body_name, material_name, hotspot_count, res_tag, overlap_tag, scan_date"
            " FROM hotspot_data WHERE res_tag IS NOT NULL AND TRIM(res_tag) != '' ORDER BY system_name, body_name"
        ).fetchall()
    finally:
        conn.close()
    records: list[SiteRecord] = []
    for system, body, material, count, res_tag, overlap, scanned in rows:
        system, body = _clean(system), _clean(body)
        if not system or not body:
            continue
        symbol = commodity_symbol_from_display(_clean(material)) if _clean(material) else ""
        labels = [part.strip() for part in str(res_tag).split(",") if part.strip()]
        for label in dict.fromkeys(labels):
            level = rules.res_class(label)
            if not level:
                continue
            records.append(
                SiteRecord(
                    system_name=system,
                    ring_name=body,
                    material=symbol,
                    res_level=level,
                    overlap=_clean(overlap),
                    note=f"{int(count or 1)} hotspot(s), relevé {_clean(scanned)[:10]}".rstrip(),
                )
            )
    return records


def parse_edpm_high_yield(text: str, rules: GameRules) -> list[SiteRecord]:
    records = []
    for row in csv.DictReader(io.StringIO(text)):
        system = _clean(row.get("Name"))
        ring = _clean(row.get("Ring"))
        if not system or not ring:
            continue
        note = f"haut rendement {_clean(row.get('Percentage'))} %"
        if _clean(row.get("Comment")):
            note += f" ({_clean(row.get('Comment'))})"
        records.append(SiteRecord(system, ring, "platinum", "", "", note))
    return records


Parser = Callable[[str, GameRules], list[SiteRecord]]

SOURCES: tuple[tuple[str, str, Parser], ...] = (
    (
        "elitemining_res",
        "https://raw.githubusercontent.com/Viper-Dude/EliteMining/main/app/data/res_sites.csv",
        parse_elitemining_res,
    ),
    (
        "elitemining_overlaps",
        "https://raw.githubusercontent.com/Viper-Dude/EliteMining/main/app/data/overlaps.csv",
        parse_elitemining_overlaps,
    ),
    ("edpm_res", "https://raw.githubusercontent.com/dj3520/EDPM/main/data/plat-hs-and-res-maps.csv", parse_edpm_res),
    (
        "edpm_high_yield",
        "https://raw.githubusercontent.com/dj3520/EDPM/main/data/plat-high-yield-hotspots.csv",
        parse_edpm_high_yield,
    ),
)
BinaryParser = Callable[[bytes, GameRules], list[SiteRecord]]
BINARY_SOURCES: tuple[tuple[str, str, BinaryParser], ...] = (
    (
        "elitemining_db",
        "https://raw.githubusercontent.com/Viper-Dude/EliteMining/main/app/data/UserDb%20for%20install/user_data.db",
        parse_elitemining_db,
    ),
)


def sources_signature() -> str:
    """Noms des sources lues, pour relancer l'import quand la liste change."""
    return ",".join([*(name for name, _url, _parser in SOURCES), *(name for name, _url, _parser in BINARY_SOURCES)])


def import_sites(
    conn: sqlite3.Connection,
    client: HttpClient,
    settings: Settings,
    rules: GameRules,
    *,
    resolve: bool = True,
    max_lookups: int = 200,
    write_lock: AbstractContextManager | None = None,
) -> dict[str, int]:
    """Télécharge et enregistre les listes ; résout les adresses de systèmes (base locale puis Ardent)."""
    counts: dict[str, int] = {}
    fetched_at = now_iso()
    batches: list[tuple[str, str, list[SiteRecord]]] = []
    for source, url, parser in SOURCES:
        batches.append((source, url, parser(client.get_text(url), rules)))
    for source, url, binary_parser in BINARY_SOURCES:
        batches.append((source, url, binary_parser(client.get_bytes(url), rules)))
    for source, url, records in batches:
        with db.write_transaction(conn, write_lock):
            for record in records:
                repo.upsert_site(
                    conn,
                    source=source,
                    system_name=record.system_name,
                    ring_name=record.ring_name,
                    material=record.material,
                    res_level=record.res_level,
                    overlap=record.overlap,
                    note=record.note,
                    source_url=url,
                    fetched_at=fetched_at,
                )
        counts[source] = len(records)
    with db.write_transaction(conn, write_lock):
        resolved = repo.resolve_site_addresses(conn)
    lookups = 0
    if resolve:
        for name in repo.unresolved_site_systems(conn):
            if lookups >= max_lookups:
                break
            lookups += 1
            if ardent.resolve_system(conn, client, name, write_lock=write_lock) is not None:
                with db.write_transaction(conn, write_lock):
                    resolved += repo.resolve_site_addresses(conn)
    counts["resolved"] = resolved
    counts["lookups"] = lookups
    counts["unresolved"] = len(repo.unresolved_site_systems(conn))
    return counts
