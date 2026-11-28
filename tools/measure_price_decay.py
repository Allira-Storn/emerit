# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Régénère `src/emerit/data/price_decay.toml` : ce que vaut un prix relevé, N jours plus tard.

Un prix dopé vient d'un état BGS qui finit : le 19/09/2026, le platine annoncé 231 583 cr/t depuis vingt-cinq
jours se payait 5 982 à l'amarrage. L'outil mesure, sur les relevés de marché de la base, le rapport entre le prix
lu à un instant et celui du même marché `lag` plus tard. Un relevé ne vaut que de `observed_at` à
`last_confirmed_at` : entre la dernière confirmation et le relevé suivant, le prix a changé à un moment inconnu, et
ces trous ne comptent pas. Sans cette règle, un marché vu deux fois en un mois paraîtrait immobile ; en ne comptant
que les changements, on exagérerait au contraire la baisse.

La base est ouverte en lecture seule. Usage :
`.venv\\Scripts\\python tools\\measure_price_decay.py --db %LOCALAPPDATA%\\Emerit\\emerit.sqlite3`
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

OUTPUT = ROOT / "src" / "emerit" / "data" / "price_decay.toml"
LAGS_HOURS = (6, 24, 72, 168, 336, 720)  # 6 h, 1 j, 3 j, 7 j, 14 j, 30 j


def _hours(text: str) -> float:
    return dt.datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.UTC).timestamp() / 3600.0


def levels(price: float, mean: float, boosted: float, collapsed: float) -> str:
    if price >= boosted * mean:
        return "boosted"
    if price < collapsed * mean:
        return "collapsed"
    return "ordinary"


def measure(
    conn: sqlite3.Connection,
    commodities: list[str],
    means: dict[str, int],
    since: str,
    boosted: float,
    collapsed: float,
) -> tuple[dict[tuple[str, int], list[float]], int, int]:
    """Rapport prix à t+lag / prix à t, en ne comptant que les instants où le prix est CONNU.

    Chaque relevé vaut de `observed_at` à `last_confirmed_at` : entre la dernière confirmation d'un relevé et
    le relevé suivant, le prix a changé à un moment inconnu, et ces trous ne comptent pas. Sans cette règle,
    un marché vu deux fois en un mois paraîtrait immobile.
    """
    marks = ",".join("?" * len(commodities))
    series: dict[tuple[int, str], list[tuple[float, float, float]]] = defaultdict(list)
    for market_id, commodity, price, observed, confirmed in conn.execute(
        f"SELECT market_id, commodity, sell_price, observed_at, last_confirmed_at FROM market_observations"
        f" WHERE commodity IN ({marks}) AND sell_price > 0 AND demand > 0 AND observed_at >= ?"
        f" ORDER BY market_id, commodity, observed_at",
        (*commodities, since),
    ):
        series[(int(market_id), str(commodity))].append(
            (_hours(str(observed)), _hours(str(confirmed or observed)), float(price))
        )
    out: dict[tuple[str, int], list[float]] = defaultdict(list)
    counted = skipped = 0
    for (_market, commodity), points in series.items():
        mean = means.get(commodity)
        if not mean or len(points) < 2:
            continue

        def value_at(target: float, points: list[tuple[float, float, float]] = points) -> float | None:
            for start, end, price in points:
                if start <= target <= end:
                    return price
                if start > target:
                    return None  # le prix a changé pendant un trou : instant inconnu
            return None

        for when, _confirmed, price in points:
            level = levels(price, float(mean), boosted, collapsed)
            for lag in LAGS_HOURS:
                later = value_at(when + lag)
                if later is None:
                    skipped += 1
                    continue
                out[(level, lag)].append(later / price)
                counted += 1
    return out, counted, skipped


def quantile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(p * len(ordered)))]


def render(
    groups: dict[tuple[str, int], list[float]], minimum: int, counted: int, boosted: float, collapsed: float
) -> str:
    lines = [
        "# Fichier généré par tools/measure_price_decay.py : ne pas éditer à la main, relancer l'outil.",
        "# Ce que vaut un prix relevé, N heures plus tard : rapport prix d'alors / prix relevé, médiane sur les",
        "# relevés de marché de la base, que le prix ait bougé ou non. Un prix « dopé » (au moins"
        f" {boosted:g} fois le prix",
        "# moyen galactique) vient d'un état BGS qui finit : il s'use. Un prix ordinaire ne bouge presque pas.",
        f"# « collapsed » : moins de {collapsed:g} fois la moyenne (Infrastructure Failure), qui finit par remonter.",
        "",
        f'measured = "{dt.date.today().isoformat()}"',
        f"observations = {counted}",
        f"min_samples = {minimum}",
        f"boosted_level = {boosted:g}",
        f"collapsed_level = {collapsed:g}",
    ]
    for level in ("boosted", "ordinary", "collapsed"):
        rows = [(lag, groups.get((level, lag)) or []) for lag in LAGS_HOURS]
        rows = [(lag, values) for lag, values in rows if len(values) >= minimum]
        if not rows:
            continue
        lines.extend(["", f"[{level}]"])
        for lag, values in rows:
            lines.append(
                f"h{lag} = {{ median = {statistics.median(values):.3f}, p10 = {quantile(values, 0.1):.3f},"
                f" n = {len(values)} }}"
            )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--since", default="2026-05-01", help="premier relevé pris en compte")
    parser.add_argument("--min-samples", type=int, default=200)
    parser.add_argument("--boosted", type=float, default=2.0, help="seuil de prix dopé, en fois la moyenne")
    parser.add_argument("--collapsed", type=float, default=0.5)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    rules = load_rules()
    commodities = sorted(set(rules.asteroid) | set(rules.planetary))
    means = dict(rules.state_prices.means)
    conn = sqlite3.connect(f"file:{args.db.as_posix()}?mode=ro", uri=True)
    groups, counted, skipped = measure(conn, commodities, means, args.since, args.boosted, args.collapsed)
    args.output.write_text(
        render(groups, args.min_samples, counted, args.boosted, args.collapsed), encoding="utf-8", newline="\n"
    )
    print(f"{args.output} : {counted} comparaisons, {skipped} écartées faute de relevé confirmé")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
