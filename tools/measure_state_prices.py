# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Régénère `src/emerit/data/state_prices.toml` : prix des minerais selon l'état BGS de la station.

Le prix qu'une station paie un minerai suit l'état de la faction qui la contrôle : le 19/09/2026, Clifford Point
et Bell Beacon (14 G. Antlia) payaient le platine 239 292 cr/t en Boom (Spansh, 23/08) et 5 982 cr/t en
Infrastructure Failure. L'outil mesure cet effet sur une base Emerit (Spansh, EDDN, Ardent, journaux) : pour
chaque relevé de marché dont l'état de la station est daté à moins de `--window` heures du prix, le rapport prix
de vente / prix moyen galactique ; puis la médiane par (marchandise, état), au moins `--min-samples` relevés.

La base est ouverte en lecture seule. Usage :
`.venv\\Scripts\\python tools\\measure_state_prices.py --db %LOCALAPPDATA%\\Emerit\\emerit.sqlite3`
"""

from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from emerit.rules import load_rules  # noqa: E402

OUTPUT = ROOT / "src" / "emerit" / "data" / "state_prices.toml"


def mined_commodities() -> list[str]:
    rules = load_rules()
    return sorted(set(rules.asteroid) | set(rules.planetary))


def means(conn: sqlite3.Connection, commodities: list[str], since: str) -> dict[str, int]:
    """Dernier prix moyen galactique connu de chaque marchandise (journal `MeanPrice`, EDDN `meanPrice`)."""
    marks = ",".join("?" * len(commodities))
    out: dict[str, int] = {}
    for commodity, mean in conn.execute(
        f"SELECT commodity, mean_price FROM market_observations WHERE mean_price > 0 AND commodity IN ({marks})"
        " AND observed_at >= ? ORDER BY observed_at",
        (*commodities, since),
    ):
        out[str(commodity)] = int(mean)
    return out


def ratios(
    conn: sqlite3.Connection, commodities: list[str], mean: dict[str, int], window_hours: float
) -> dict[tuple[str, str], list[float]]:
    marks = ",".join("?" * len(commodities))
    groups: dict[tuple[str, str], list[float]] = defaultdict(list)
    for commodity, price, state in conn.execute(
        f"SELECT o.commodity, o.sell_price, s.faction_state FROM market_observations o"
        f" JOIN stations s ON s.market_id = o.market_id"
        f" WHERE o.commodity IN ({marks}) AND o.is_latest = 1 AND o.demand > 0 AND o.sell_price > 0"
        f" AND s.faction_state IS NOT NULL AND s.is_carrier = 0"
        f" AND abs(julianday(o.observed_at) - julianday(s.faction_state_at)) * 24 < ?",
        (*commodities, window_hours),
    ):
        reference = mean.get(str(commodity))
        if reference:
            groups[(str(commodity), str(state).replace(" ", ""))].append(float(price) / reference)
    return groups


def quantile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(p * len(ordered)))]


def render(
    groups: dict[tuple[str, str], list[float]], mean: dict[str, int], min_samples: int, window_hours: float
) -> str:
    today = dt.date.today().isoformat()
    total = sum(len(v) for v in groups.values())
    lines = [
        "# Fichier généré par tools/measure_state_prices.py : ne pas éditer à la main, relancer l'outil.",
        "# Prix des minerais selon l'état BGS de la faction qui contrôle la station. Source : relevés de marché",
        "# de la base Emerit (dump Spansh, EDDN, Ardent, tes journaux) dont l'état de la station est daté à moins",
        f"# de {window_hours:g} h du prix. Rapport = prix de vente / prix moyen galactique ; médiane par marchandise",
        f"# et par état, au moins {min_samples} relevés. « None » : aucun état actif. Le moteur s'en sert pour",
        "# dire qu'un prix relevé sous un autre état ne vaut plus (Boom fini, Infrastructure Failure survenue).",
        "",
        f'measured = "{today}"',
        f"window_hours = {window_hours:g}",
        f"min_samples = {min_samples}",
        f"observations = {total}",
        "",
        "# prix moyen galactique du jour de la mesure : repli quand la base n'en connaît pas de plus récent",
        "[means]",
    ]
    lines.extend(f"{commodity} = {value}" for commodity, value in sorted(mean.items()))
    by_commodity: dict[str, dict[str, list[float]]] = defaultdict(dict)
    for (commodity, state), values in groups.items():
        if len(values) >= min_samples:
            by_commodity[commodity][state] = values
    for commodity in sorted(by_commodity):
        lines.extend(["", f"[ratios.{commodity}]"])
        states = by_commodity[commodity]
        for state in sorted(states, key=lambda s: (s != "None", -len(states[s]), s)):
            values = states[state]
            median = statistics.median(values)
            lines.append(f"{state} = {{ median = {median:.3f}, p90 = {quantile(values, 0.9):.3f}, n = {len(values)} }}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True, type=Path, help="base Emerit (ouverte en lecture seule)")
    parser.add_argument("--window", type=float, default=72.0, help="écart maximal prix / état, en heures")
    parser.add_argument("--min-samples", type=int, default=30)
    parser.add_argument("--means-days", type=int, default=21, help="fenêtre des prix moyens galactiques, en jours")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    conn = sqlite3.connect(f"file:{args.db.as_posix()}?mode=ro", uri=True)
    commodities = mined_commodities()
    since = (dt.datetime.now(dt.UTC) - dt.timedelta(days=args.means_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    mean = means(conn, commodities, since)
    groups = ratios(conn, commodities, mean, args.window)
    args.output.write_text(render(groups, mean, args.min_samples, args.window), encoding="utf-8", newline="\n")
    print(f"{args.output} : {sum(len(v) for v in groups.values())} relevés, {len(mean)} prix moyens")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
