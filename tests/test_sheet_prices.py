# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Direct mineral bids and estimates from comparable markets across the ranking and system sheet."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import timedelta

from emerit import candidates as engine
from emerit import sheet
from emerit.app import views
from emerit.config import Settings
from emerit.records import MarketItem
from emerit.storage import repo
from tests.conftest import commodity
from tests.test_candidates import NOW, RULES, _ago, _ring, _station, _system

SYSTEM = 3100
FRESH_BUYER, LOW_BRACKET, OLD_BUYER, SECOND_BUYER, ARCHIVE_BUYER = (31001, 31002, 31003, 31004, 31005)


def _price(
    conn: sqlite3.Connection, market_id: int, price: int, demand: int, bracket: int | None, hours: float, source: str
) -> None:
    repo.record_market_observations(
        conn, market_id, _ago(hours), None, source, [MarketItem("platinum", price, 0, demand, 0, bracket)], None
    )


def _world(conn: sqlite3.Connection, *, regime_hours: int = 96) -> None:
    """Un système où Survey Union tient cinq stations, en Expansion depuis quatre jours : des relevés du jour (dont un
    prix vu il y a cinq jours et relu il y a deux heures), un de 24 jours, un de 3 jours, un Spansh de 602 jours."""
    _system(conn, SYSTEM, "Vale", "Li Yong-Rui", "Fortified")
    _ring(conn, SYSTEM, "Vale", 5, "Vale 5", [("Vale 5 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, SYSTEM, "Vale", 6, "Vale 5 A Ring", {"platinum": 1}, _ago(3), "eddn")
    for market_id, name in (
        (FRESH_BUYER, "Birch"),
        (LOW_BRACKET, "Aspen"),
        (OLD_BUYER, "Hazel"),
        (SECOND_BUYER, "Elm"),
        (ARCHIVE_BUYER, "Rowan"),
    ):
        _station(conn, market_id, SYSTEM, name, "L")
    conn.execute(
        "UPDATE stations SET controlling_faction = 'Survey Union', faction_state = 'Expansion', faction_state_at = ?"
        " WHERE system_address = ?",
        (_ago(regime_hours), SYSTEM),
    )
    repo.set_system_factions(
        conn,
        SYSTEM,
        [{"name": "Survey Union", "state": "Expansion", "active": ["Expansion"]}],
        _ago(regime_hours),
        "journal",
    )
    _price(conn, FRESH_BUYER, 152_800, 1, 3, 120, "journal")  # vu il y a cinq jours…
    _price(conn, FRESH_BUYER, 152_800, 1, 3, 2, "journal")  # … et relu tel quel il y a deux heures
    _price(conn, LOW_BRACKET, 152_800, 2, 1, 1, "journal")  # au même prix, mais au palier 1 : pas une acheteuse
    _price(conn, OLD_BUYER, 164_000, 6, 3, 24 * 24, "eddn")
    _price(conn, SECOND_BUYER, 116_000, 9, 2, 3 * 24, "eddn")
    _price(conn, ARCHIVE_BUYER, 184_500, 6, 3, 602 * 24, "spansh")


def test_a_stale_station_takes_the_price_its_sibling_read_since(conn: sqlite3.Connection, settings: Settings) -> None:
    """Hazel (24 jours) et Elm (3 jours) prennent le prix que Birch, sœur qui achète, a relu il y a deux heures ;
    Aspen, au palier 1, ne sert pas de sœur ; Rowan conserve sa cote directe de 602 jours."""
    _world(conn)
    c = engine.evaluate_one(conn, SYSTEM, "Vale", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    options = {o["station"]: o for o in c.alternatives + c.evidence.get("rejected", []) if o["commodity"] == "platinum"}
    for name, seen in (("Hazel", 164_000), ("Elm", 116_000), ("Rowan", 184_500)):
        option = options[name]
        assert option["sell_price"] == 152_800 and option["usable"]
        assert option["sibling_price"]["station"] == "Birch" and option["sibling_price"]["seen_price"] == seen
    assert options["Birch"]["sibling_price"] is None and options["Aspen"]["sibling_price"] is None
    # la date de ton dernier relevé du prix, pas celle de sa première apparition
    assert options["Birch"]["confirmed_at"] == _ago(2) and options["Birch"]["observed_at"] == _ago(120)
    assert c.best_station == "Birch" and c.best_price_observed_at == _ago(2)


def test_sheet_keeps_old_quotes_and_identifies_their_direct_and_comparison_dates(conn, settings):
    _world(conn)
    c = engine.evaluate_one(conn, SYSTEM, "Vale", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    data = sheet.build(conn, c, NOW, settings=settings, rules=RULES)
    buyers = [b for b in data["buyers"] if b["commodity"] == "platinum"]
    stale = {b["station"]: b["stale"] for b in buyers}
    assert stale == {"Birch": False, "Aspen": False, "Hazel": False, "Elm": False, "Rowan": True}
    (group,) = [g for g in sheet.buyer_groups(buyers, 214) if g["commodity"] == "platinum"]
    assert all(b["sell_price"] == 152800 for b in group["buyers"])
    doc = sheet.document(data, settings, RULES, NOW)
    selling = next(s for s in doc.sections if s.title.startswith("Où vendre"))
    table = next(payload for kind, payload in selling.blocks if kind == "table")
    row = next(r for r in table.rows if sheet.plain(r[0]) == commodity("platinum"))
    best, others = sheet.plain(row[4]), sheet.plain(row[5])
    assert "il y a 602 j" not in best and "184" not in best
    assert best.startswith("Birch") and "il y a 2 h" in best  # relu il y a deux heures, vu il y a cinq jours
    assert f"≈ {sheet._num(152800)} cr/t d'après Birch" in best + others
    assert f"+2 autres (max {sheet._num(152800)} cr/t)" in others
    old = next(b for b in buyers if b["station"] == "Rowan")
    assert old["direct_price"] == 184500 and old["sibling_price"]["station"] == "Birch"
    text = sheet._buyer_text(old, NOW)
    coloured = sheet._html_table(sheet.Table(("Buyer",), [[text]]), sheet.HTML_COLORS)
    assert f'<span style="color:{sheet.HTML_COLORS["danger"]}">il y a 602 j</span>' in coloured
    assert "il y a 602 j" in sheet.plain(text) and "\x11" not in sheet.plain(text)
    assert "prix ancien à confirmer" in text and sheet._num(184500) in text
    assert sheet.quote_stamp(old["seen_at"], sheet.i18n.lang("fr")) in text
    assert sheet.quote_stamp(old["sibling_price"]["seen_at"], sheet.i18n.lang("fr")) in text
    sibling = next(b for b in buyers if b["station"] == "Hazel")
    text = sheet._buyer_text(sibling, NOW)
    assert f"≈ {sheet._num(152800)} cr/t d'après Birch, relevé il y a 2 h ({sheet._num(164000)} relevés ici)" in text


def test_alternative_mining_ship_can_land_at_an_old_buyer_the_winner_cannot_reach(conn, settings):
    _world(conn)
    conn.execute("UPDATE stations SET max_pad='M' WHERE market_id=?", (ARCHIVE_BUYER,))
    candidate = engine.evaluate_one(conn, SYSTEM, "Vale", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    large = {"name": "Longbow", "pad": "L", "capacity": 270, "methods": ["laser"], "fingerprint": "large"}
    medium = {"name": "Copper", "pad": "M", "capacity": 240, "methods": ["laser"], "fingerprint": "medium"}
    candidate.evidence["activity_ships"] = {"sell_mined_resources": large}
    candidate.evidence["mining_ship_options"] = [large, medium]
    data = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)
    listing = next(b for b in data["buyers"] if b["station"] == "Rowan" and b["commodity"] == "platinum")
    assert data["mining_pads"] == ["M", "L"] and listing["pad_ok"]
    assert "Copper" in sheet._buyer_text(listing, NOW)
    candidate.evidence["mining_ship_options"] = [large]
    selected = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)
    assert not any(b["station"] == "Rowan" for b in selected["buyers"])


def test_onboard_sale_plan_uses_the_landing_pad_of_the_ship_carrying_the_cargo(conn, settings):
    _world(conn)
    conn.execute("UPDATE stations SET max_pad='M' WHERE system_address=?", (SYSTEM,))
    settings = replace(settings, required_pad="L")

    def plan(ship):
        return views.guide_view(
            conn,
            settings,
            RULES,
            SYSTEM,
            "Vale",
            NOW,
            hold={"platinum": 12},
            local_context={"power": settings.power, "current": {"ship": ship, "system_address": SYSTEM}},
        )["sale_plan"]

    assert plan("LakonMiner")["stations"]
    assert plan("anacondamkii")["unavailable"] == "pad"


def test_a_sibling_must_buy_share_the_state_and_be_read_under_it() -> None:
    """Pas de prix de sœur d'une autre faction, d'un autre état, d'une station qui n'achète pas, ni d'un relevé fait
    avant l'état d'aujourd'hui ; un relevé du jour garde son prix tandis qu'un ancien peut être corroboré."""
    now = NOW
    state = {
        "faction": "Survey Union",
        "states": ["Expansion"],
        "complete": True,
        "at": engine.iso_utc(now - timedelta(hours=96)),
    }

    def row(market_id: int, price: int, bracket: int | None, hours: float) -> dict:
        stamp = engine.iso_utc(now - timedelta(hours=hours))
        return {"market_id": market_id, "commodity": "platinum", "sell_price": price, "demand": 5,
                "demand_bracket": bracket, "observed_at": stamp, "last_confirmed_at": stamp}  # fmt: skip

    def run(rows: list[dict], current: dict, max_age: float | None = 720.0) -> list[dict]:
        names = {r["market_id"]: f"S{r['market_id']}" for r in rows}
        engine.apply_sibling_prices(rows, current, names, RULES, now, max_age_hours=max_age)
        return rows

    fresh, stale = row(1, 152_800, 3, 2), row(2, 116_000, 3, 72)
    out = run([fresh, stale], {1: state, 2: state})
    assert out[1]["sell_price"] == 152_800 and out[1]["sibling_price"]["station"] == "S1"
    assert "sibling_price" not in out[0]  # un relevé du jour garde le sien
    other = {**state, "faction": "Autre Faction"}
    assert "sibling_price" not in run([row(1, 152_800, 3, 2), row(2, 116_000, 3, 72)], {1: other, 2: state})[1]
    boom = {**state, "states": ["Boom"]}
    assert "sibling_price" not in run([row(1, 152_800, 3, 2), row(2, 116_000, 3, 72)], {1: boom, 2: state})[1]
    assert "sibling_price" not in run([row(1, 152_800, 0, 2), row(2, 116_000, 3, 72)], {1: state, 2: state})[1]
    assert "sibling_price" not in run([row(1, 152_800, 3, 2), row(2, 116_000, 0, 72)], {1: state, 2: state})[1]
    before = {**state, "at": engine.iso_utc(now - timedelta(hours=1))}  # l'état a changé après le relevé de la sœur
    assert "sibling_price" not in run([row(1, 152_800, 3, 2), row(2, 116_000, 3, 72)], {1: before, 2: before})[1]
    near = run([row(1, 152_800, 3, 50), row(2, 116_000, 3, 72)], {1: state, 2: state})[1]
    assert "sibling_price" not in near  # la sœur n'est pas plus récente d'au moins un jour
    old = run([row(1, 152_800, 3, 2), row(2, 184_500, 3, 602 * 24)], {1: state, 2: state})[1]
    assert old["sibling_price"]["seen_price"] == 184_500 and old["sell_price"] == 152_800
    assert RULES.state_prices.sibling_min_bracket == 2


def test_sibling_price_uses_only_admitted_sources_and_rechecks_them() -> None:
    state = {"faction": "Synthetic faction", "states": ["Expansion"], "complete": True, "at": _ago(96)}
    current = {1: state, 2: state}
    names = {1: "Source", 2: "Buyer"}
    source = {
        "market_id": 1,
        "commodity": "platinum",
        "sell_price": 152_800,
        "demand": 5,
        "demand_bracket": 3,
        "observed_at": _ago(2),
        "last_confirmed_at": _ago(2),
    }
    target = {**source, "market_id": 2, "sell_price": 116_000, "observed_at": _ago(72), "last_confirmed_at": _ago(72)}

    engine.apply_sibling_prices([target], current, names, RULES, NOW, sources=[])
    assert target["sell_price"] == 116_000 and "sibling_price" not in target

    engine.apply_sibling_prices([target], current, names, RULES, NOW, sources=[source])
    assert target["sell_price"] == 152_800
    assert target["sibling_price"]["station"] == "Source"
    assert target["sibling_price"]["seen_at"] == _ago(2)
