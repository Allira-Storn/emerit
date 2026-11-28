# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate the mineral availability table from the attributed revision of the Elite Dangerous Wiki.

Download the MediaWiki action=parse result for oldid=167592 with prop=wikitext and format=json.
Run tools/import_mining_sheet.py --wiki-json FILE to regenerate the packaged TOML offline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from emerit.catalog import MINEABLE_COMMODITIES, commodity_symbol_from_display  # noqa: E402

REVISION = 167592
SOURCE = f"https://elite-dangerous.fandom.com/wiki/Miner?oldid={REVISION}"
OUTPUT = ROOT / "src" / "emerit" / "data" / "asteroid_mining.toml"
RINGS = ("rocky", "metal_rich", "metallic", "icy")
TABLE_HASH = "81a504aebf6d60536d77ff777a230056b2f0f7947071c1757d760424ae2ed89e"
HEADER = '! rowspan="2" |Commodity'
MARK = re.compile(r"\|'''<big>([✔✘])</big>'''")


def parse(payload: dict) -> dict:
    page = payload.get("parse") or {}
    if page.get("title") != "Miner" or page.get("revid") != REVISION:
        raise ValueError("The attributed Miner revision is required")
    wiki = page["wikitext"]["*"].replace("\r\n", "\n")
    if wiki.count(HEADER) != 1:
        raise ValueError("Missing or ambiguous mineral availability table")
    table = HEADER + wiki.split(HEADER, 1)[1].split("|}", 1)[0].rstrip()
    if hashlib.sha256(table.encode()).hexdigest() != TABLE_HASH:
        raise ValueError("The availability table differs from the pinned revision")
    result = {}
    for row in table.split("|-")[2:]:
        name, *cells = row.strip().splitlines()
        symbol = commodity_symbol_from_display(name.removeprefix("|"))
        marks = [MARK.fullmatch(cell.strip()) for cell in cells]
        if symbol not in MINEABLE_COMMODITIES or symbol in result or len(marks) != 9 or not all(marks):
            raise ValueError("Invalid mineral or extraction columns")
        flags = [mark[1] == "✔" for mark in marks]
        result[symbol] = (
            flags[0],
            [r for r, yes in zip(RINGS, flags[1::2], strict=True) if yes],
            [r for r, yes in zip(RINGS, flags[2::2], strict=True) if yes],
        )
    return result


def render(rows: dict) -> str:
    lines = [
        "# SPDX-License-Identifier: CC-BY-SA-3.0",
        "# Adapted from Miner by Elite Dangerous Wiki contributors (revision 167592).",
        "# The generated rows record the wiki's hotspot, core and grouped non-core columns.",
        "# Attribution, page history and licence: DATA_SOURCES.md and licenses/CC-BY-SA-3.0.txt.",
        "# Regenerate with tools/import_mining_sheet.py.",
        f'source = "{SOURCE}"',
        f"revision = {REVISION}",
        "",
    ]
    for symbol, (hotspot, cores, deposits) in sorted(rows.items()):
        lines.extend([f"[commodities.{symbol}]", f"hotspot = {str(hotspot).lower()}"])
        if cores:
            lines.append("core_rings = " + json.dumps(cores))
        if deposits:
            lines.append("surface_or_subsurface_rings = " + json.dumps(deposits))
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wiki-json", type=Path, required=True, help="Local MediaWiki parse result")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    rows = parse(json.loads(args.wiki_json.read_bytes()))
    args.output.write_text(render(rows), encoding="utf-8", newline="\n")
    print(f"{len(rows)} minerals from revision {REVISION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
