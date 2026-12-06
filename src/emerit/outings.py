# SPDX-License-Identifier: GPL-3.0-or-later
"""Private plans selected by a player and comparisons with subsequently recorded flights."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from typing import Any

from emerit import fleet, mining_attribution
from emerit.i18n import N_, Refusal
from emerit.powerplay import parse_timestamp
from emerit.rules import MINING_ACTIVITY
from emerit.storage import repo

PREFIX = "ui:tracked_outing:"


def owner(conn: sqlite3.Connection) -> str | None:
    dataset = fleet.dataset_id(repo.get_meta(conn, fleet.DATASET_KEY))
    if not dataset:
        return None
    starts = conn.execute(
        "WITH kinds(event) AS (VALUES ('LoadGame'),('NewCommander'),('ClearSavedGame')),"
        " latest(stamp) AS (SELECT MAX((SELECT MAX(j.timestamp) FROM journal_events j WHERE j.event=k.event))"
        " FROM kinds k)"
        " SELECT commander_scope,file_id FROM journal_events WHERE timestamp=(SELECT stamp FROM latest)"
        " AND event IN (SELECT event FROM kinds) ORDER BY file_id DESC,line_no DESC,event_id DESC"
    ).fetchall()
    if not starts or not starts[0][0]:
        return None
    if any(row[1] != starts[0][1] for row in starts):
        return None
    return f"{dataset}:{starts[0][0]}"


def capture(row: Mapping[str, Any], generated: str, selected: str, summary: tuple[str, ...]) -> dict | None:
    """Keep the displayed estimate and only the mining receipt tied to its winning rate."""
    if (
        not summary
        or not row.get("system_address")
        or not generated
        or parse_timestamp(generated) > parse_timestamp(selected)
    ):
        return None
    evidence = row.get("evidence") or {}
    activity = row["best_activity"]
    ship = (evidence.get("activity_ships") or {}).get(activity) or {}
    basket = evidence.get("mining_basket_receipt") or {}
    sale = {}
    if (
        activity == MINING_ACTIVITY
        and basket.get("state") in {"complete", "not_historical"}
        and basket.get("score_merits_per_hour") == row["merits_per_hour_est"]
        and type(basket.get("source_address")) is int
        and basket["source_address"] > 0
    ):
        sale = basket.get("selected") or {}
    market_plan = {sale["commodity"]: sale["market_id"]} if sale.get("commodity") and sale.get("market_id") else {}
    if basket.get("branch") == "historical":
        market_plan = (
            {
                item["commodity"]: item["option"]["market_id"]
                for item in basket.get("rows", ())
                if item.get("option") and item["option"].get("market_id")
            }
            if sale
            else {}
        )
    return {
        "address": row["system_address"],
        "name": row["system_name"],
        "activity": activity,
        "generated": generated,
        "selected": selected,
        "summary": list(summary),
        "rate": row["merits_per_hour_est"],
        "confidence": row.get("score_confidence"),
        "ship": ship.get("model"),
        "ship_key": list(ship["ship_key"]) if ship.get("ship_key") else None,
        "station": sale.get("station"),
        "market": sale.get("market_id"),
        "commodity": sale.get("commodity"),
        "site": sale.get("site") or row.get("site_label"),
        "price": sale.get("sell_price"),
        "price_at": sale.get("confirmed_at") or sale.get("observed_at"),
        "markets": market_plan,
        "method": sale.get("method"),
        "extraction_address": basket["source_address"] if sale else row["system_address"],
    }


def select(conn: sqlite3.Connection, identity: str, plan: dict | None, at: str) -> dict | None:
    """Replace the active plan inside the window writer's transaction. Keep closed plans for the recap."""
    key = PREFIX + identity
    active = repo.get_meta(conn, key)
    if active:
        previous = json.loads(active)
        if plan is not None and previous == {**plan, "selected": previous["selected"]}:
            return previous
        if parse_timestamp(at) < parse_timestamp(previous["selected"]):
            raise Refusal(N_("Une sortie plus récente est déjà suivie."))
        previous["until"] = at
        repo.set_meta(conn, f"{key}:{previous['extraction_address']}:{previous['selected']}", json.dumps(previous))
        repo.delete_meta(conn, key)
    if plan is not None:
        repo.set_meta(conn, key, json.dumps(plan))
        repo.set_meta(conn, PREFIX + "exists", "1")
    return plan


def current(conn: sqlite3.Connection, address: int | None = None, identity: str | None = None) -> dict | None:
    if not repo.get_meta(conn, PREFIX + "exists") or not (identity := identity or owner(conn)):
        return None
    raw = repo.get_meta(conn, PREFIX + identity)
    plan = json.loads(raw) if raw else None
    return plan if plan and (address is None or address in {plan["address"], plan["extraction_address"]}) else None


def match(conn: sqlite3.Connection, row: sqlite3.Row, identity: str, origins, rules) -> dict:
    """Match only the first subsequent session at the destination and its native, paid sale."""
    key = PREFIX + identity
    address, started = row["system_address"], row["started_at"]
    prefix = f"{key}:{address}:"
    records = conn.execute(
        "SELECT value FROM meta WHERE key BETWEEN ? AND ? ORDER BY key DESC LIMIT 1", (prefix, prefix + started)
    ).fetchall()
    active = repo.get_meta(conn, key)
    plans = [json.loads(value) for value in ([active] if active else []) + [r[0] for r in records]]
    for plan in plans:
        if plan["extraction_address"] != address or plan["activity"] != MINING_ACTIVITY:
            continue
        chosen = parse_timestamp(plan["selected"])
        if chosen >= parse_timestamp(started) or (
            plan.get("until") and parse_timestamp(started) >= parse_timestamp(plan["until"])
        ):
            continue
        earliest = conn.execute(
            "SELECT started_at FROM mining_sessions WHERE system_address=? AND started_at>?"
            " ORDER BY started_at LIMIT 2",
            (address, plan["selected"]),
        ).fetchall()
        if not earliest or earliest[0][0] != started or len(earliest) == 2 and earliest[1][0] == started:
            continue
        scope = identity.split(":", 1)[1]
        extraction = conn.execute(
            "SELECT DISTINCT commander_scope FROM journal_events WHERE event='MiningRefined'"
            " AND timestamp BETWEEN ? AND ?",
            (started, row["ended_at"]),
        ).fetchall()
        if [r[0] for r in extraction] != [scope]:
            continue
        sales = conn.execute(
            "SELECT v.*, e.commander_scope AS seller, m.commander_scope AS recipient, m.timestamp AS paid_at"
            " FROM sales v LEFT JOIN journal_events e ON e.event_id=v.event_id AND e.event='MarketSell'"
            " LEFT JOIN journal_events m ON m.event_id=v.merits_event_id AND m.event='PowerplayMerits'"
            " WHERE v.session_id=?",
            (row["session_id"],),
        ).fetchall()
        if (
            not sales
            or sum(s["tons"] for s in sales) != row["tons"]
            or any(
                s["seller"] != scope
                or s["recipient"] != scope
                or not s["mined"]
                or not s["merits"]
                or s["from_carrier"]
                or origins().get(s["sale_id"], (None,))[0] != row["session_id"]
                or s["loop_s"] is None
                or s["loop_s"] < 60
                or s["sold_at"] < row["ended_at"]
                or plan.get("until")
                and parse_timestamp(s["paid_at"]) >= parse_timestamp(plan["until"])
                for s in sales
            )
        ):
            continue
        if not plan["ship"] or not row["ship"] or not plan["market"] or not plan["commodity"]:
            continue
        actual_method = mining_attribution.method_of(
            row,
            rules,
            [
                r[0]
                for r in conn.execute(
                    "SELECT timestamp FROM journal_events WHERE event='AsteroidCracked' AND timestamp BETWEEN ? AND ?",
                    (started, row["ended_at"]),
                )
            ],
        )
        site = plan.get("site")
        if not isinstance(site, str) or not row["body_name"] or not plan["method"] or not actual_method:
            continue
        different_hull = False
        if hull := plan["ship_key"]:
            previous = conn.execute(
                "SELECT event,json_extract(payload,'$.ShipID') AS ship_id,commander_scope FROM journal_events"
                " WHERE event IN ('Loadout','LoadGame','Shutdown','ShipyardNew','ShipyardSwap','Died','ClearSavedGame')"
                " AND timestamp<? ORDER BY timestamp DESC,file_id DESC,line_no DESC LIMIT 1",
                (started,),
            ).fetchone()
            if (
                not previous
                or previous["event"] not in ("Loadout", "LoadGame")
                or type(previous["ship_id"]) is not int
                or previous["commander_scope"] != scope
            ):
                continue
            if conn.execute(
                "SELECT 1 FROM journal_events WHERE timestamp>=? AND timestamp<=? AND commander_scope=?"
                " AND event IN ('ShipyardSell','SellShipOnRebuy','ShipyardBuy','ShipyardNew','ClearSavedGame') LIMIT 1",
                (plan["selected"], row["ended_at"], scope),
            ).fetchone():
                continue
            different_hull = previous["ship_id"] != hull[2]
        same = (
            not different_hull
            and row["ship"].casefold() == plan["ship"].casefold()
            and site.casefold() == row["body_name"].casefold()
            and actual_method == plan["method"]
            and {s["commodity"]: s["market_id"] for s in sales} == plan["markets"]
            and all(plan["markets"].get(s["commodity"]) == s["market_id"] for s in sales)
        )
        return {
            "prediction_status": "tracked_outing" if same else "changed_outing",
            "predicted_at": plan["selected"],
            "predicted_per_hour": plan["rate"],
            "predicted_confidence": plan["confidence"],
            "planned_ship": plan["ship"],
            "actual_ship": row["ship"],
            "planned_station": plan.get("station"),
            "actual_station": ", ".join(sorted({s["station_name"] or "?" for s in sales})),
            "planned_site": site,
            "actual_site": row["body_name"],
            "planned_method": plan["method"],
            "actual_method": actual_method,
            "different_hull": different_hull,
        }
    return {}
