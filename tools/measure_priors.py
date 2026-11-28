# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Regenerate `src/emerit/data/measured_priors.toml` from a local Emerit database (opened read-only): measured
mining priors per commodity and ring class, with and without a hotspot, and the ring classes that carry hotspots.

Usage: `.venv\\Scripts\\python tools\\measure_priors.py --db %LOCALAPPDATA%\\Emerit\\emerit.sqlite3`
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from emerit import priors  # noqa: E402
from emerit.rules import load_rules  # noqa: E402
from emerit.storage import db  # noqa: E402

OUTPUT = ROOT / "src" / "emerit" / "data" / "measured_priors.toml"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Emerit database (opened read-only)")
    parser.add_argument("--output", default=str(OUTPUT))
    args = parser.parse_args(argv)
    conn = db.connect_readonly(Path(args.db))
    try:
        conn.execute("PRAGMA query_only=ON")
        rules = load_rules()
        result = priors.measure(conn, rules.laser)
    finally:
        conn.close()
    text = priors.render_toml(result, min_reported=rules.verification.prospect_min_asteroids)
    Path(args.output).write_text(text, encoding="utf-8", newline="\n")
    print(
        f"{result.asteroids} prospect readings in {result.sessions} sessions, "
        f"{result.rings_with_hotspots} classified rings with hotspots -> {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
