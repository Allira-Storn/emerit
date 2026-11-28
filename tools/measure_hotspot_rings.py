# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Régénère `src/emerit/data/hotspot_rings.toml` : sur quelle classe d'anneau tombe le hotspot d'une marchandise.

Spansh relève certains hotspots au niveau du corps (« HIP 84404 A 5 »), sans dire lequel de ses anneaux le porte.
Emerit l'attribuait à l'anneau que la méthode atteint, comme si le jeu suivait la même logique : le 20/09/2026,
à HIP 84404 A 5, le platine annoncé « sur l'anneau métallique, seul anneau du corps où ta méthode l'atteint »
était en fait sur l'anneau riche en métaux, où le laser ne le prend pas — seize astéroïdes prospectés, aucun
platine. Cet outil mesure la vraie répartition sur les relevés PAR ANNEAU (scans DSS des journaux et d'EDDN),
pour pondérer cette attribution au lieu de l'affirmer.

La base est ouverte en lecture seule. Usage :
`.venv\\Scripts\\python tools\\measure_hotspot_rings.py --db %LOCALAPPDATA%\\Emerit\\emerit.sqlite3`
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from emerit.rules import RING_CLASSES, normalize_ring_class  # noqa: E402

OUTPUT = ROOT / "src" / "emerit" / "data" / "hotspot_rings.toml"


def ring_classes(conn: sqlite3.Connection) -> tuple[dict[tuple[int, str], str], dict[tuple[int, str], set[str]]]:
    """(système, anneau) -> classe, et (système, corps) -> classes de ses anneaux."""
    by_ring: dict[tuple[int, str], str] = {}
    by_body: dict[tuple[int, str], set[str]] = defaultdict(set)
    for address, body_name, rings in conn.execute("SELECT system_address, body_name, rings FROM body_rings"):
        try:
            entries = json.loads(rings or "[]")
        except ValueError:
            continue
        for ring in entries:
            name, klass = ring.get("name"), normalize_ring_class(ring.get("class"))
            if isinstance(name, str) and klass:
                by_ring[(int(address), name.lower())] = klass
                by_body[(int(address), str(body_name or "").lower())].add(klass)
    return by_ring, by_body


def counts(
    conn: sqlite3.Connection, by_ring: dict[tuple[int, str], str], by_body: dict[tuple[int, str], set[str]]
) -> tuple[dict[str, Counter[str]], dict[str, Counter[str]], int]:
    """Répartition des hotspots par classe d'anneau : partout, et sur les corps à anneaux de classes différentes."""
    everywhere: dict[str, Counter[str]] = defaultdict(Counter)
    mixed: dict[str, Counter[str]] = defaultdict(Counter)
    seen = 0
    for address, body_name, signals in conn.execute(
        "SELECT system_address, body_name, signals FROM ring_signals WHERE signals != '{}'"
    ):
        name = str(body_name or "")
        if not name.lower().endswith(" ring"):
            continue  # relevé par corps : c'est justement ce qu'on cherche à trancher
        klass = by_ring.get((int(address), name.lower()))
        if klass is None:
            continue
        try:
            entries = json.loads(signals)
        except ValueError:
            continue
        seen += 1
        body = name.lower().rsplit(" ", 2)[0]  # « hip 84404 a 5 b ring » -> « hip 84404 a 5 »
        several = len(by_body.get((int(address), body), set())) > 1
        for commodity in entries:
            everywhere[str(commodity)][klass] += 1
            if several:
                mixed[str(commodity)][klass] += 1
    return everywhere, mixed, seen


def render(everywhere: dict[str, Counter[str]], mixed: dict[str, Counter[str]], rings: int, minimum: int) -> str:
    lines = [
        "# Fichier généré par tools/measure_hotspot_rings.py : ne pas éditer à la main, relancer l'outil.",
        "# Sur quelle classe d'anneau le jeu place le hotspot d'une marchandise, mesuré sur les relevés PAR ANNEAU",
        "# (scans DSS de tes journaux et d'EDDN) croisés avec la classe de chaque anneau. Sert à pondérer un",
        "# hotspot que Spansh ne relève qu'au niveau du corps : le platine tombe plus souvent sur l'anneau riche en",
        "# métaux, où le laser ne le prend pas, que sur le métallique, où il le prend.",
        "# `anywhere` : tous les relevés. `mixed` : les corps dont les anneaux n'ont pas tous la même classe, seul",
        f"# cas où la question se pose ; c'est celui que le moteur utilise. Au moins {minimum} relevés par",
        "# marchandise, sinon la marchandise est absente et l'attribution reste sans pondération.",
        "",
        f'measured = "{dt.date.today().isoformat()}"',
        f"rings = {rings}",
        f"min_samples = {minimum}",
    ]
    for label, table in (("anywhere", everywhere), ("mixed", mixed)):
        for commodity in sorted(table):
            entries = table[commodity]
            if sum(entries.values()) < minimum:
                continue
            values = ", ".join(f"{klass} = {entries[klass]}" for klass in RING_CLASSES if entries.get(klass))
            lines.extend(["", f"[{label}.{commodity}]", values.replace(", ", "\n")])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True, type=Path, help="base Emerit (ouverte en lecture seule)")
    parser.add_argument("--min-samples", type=int, default=50)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    conn = sqlite3.connect(f"file:{args.db.as_posix()}?mode=ro", uri=True)
    by_ring, by_body = ring_classes(conn)
    everywhere, mixed, rings = counts(conn, by_ring, by_body)
    args.output.write_text(render(everywhere, mixed, rings, args.min_samples), encoding="utf-8", newline="\n")
    print(f"{args.output} : {rings} anneaux relevés, {len(everywhere)} marchandises")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
