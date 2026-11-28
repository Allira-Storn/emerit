# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Prix des minerais selon l'état BGS de la faction qui tient la station ; soute de minage réglable.

19/09/2026 : amarré à Clifford Point et Bell Beacon (14 G. Antlia), le platine y valait 5 982 cr/t quand Emerit
annonçait 239 292 (Spansh, 23/08) ; une troisième station restait à 231 583 (25/08). La faction qui tient ces
stations, Croft Republic Auxiliary Fleet, était en Boom fin août et en Infrastructure Failure le 19/09 : chaque
station suit l'état de SA faction, et un seul saut dans le système dit l'état de toutes.
"""

from __future__ import annotations

import gzip
import json
import sqlite3
from pathlib import Path

import pytest

from emerit import candidates as engine
from emerit import i18n, markets, observations, sheet, terms
from emerit.app import markets_view, present
from emerit.bgs import bgs_state, state_label
from emerit.config import Settings
from emerit.records import MarketItem, StationSighting
from emerit.sources import spansh
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _ago, _market, _ring, _system

MEAN = 55_505  # prix moyen galactique du platine, Market.json du 19/09/2026
IF_RATIO = RULES.state_prices.ratios["platinum"]["InfrastructureFailure"]
NEUTRAL = RULES.state_prices.ratios["platinum"]["None"]


def _owned_station(conn: sqlite3.Connection, market_id: int, address: int, name: str, faction: str | None) -> None:
    repo.upsert_station(
        conn,
        StationSighting(
            market_id,
            address,
            None,
            name,
            "Outpost",
            None,
            2360.0,
            None,
            None,
            False,
            False,
            _ago(1000),
            "spansh",
            max_pad="M",
            controlling_faction=faction,
        ),
    )


def _mean(conn: sqlite3.Connection, commodity: str = "platinum", price: int = MEAN) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO commodity_means (commodity, mean_price, observed_at) VALUES (?, ?, ?)",
        (commodity, price, _ago(2)),
    )


def _antlia(conn: sqlite3.Connection) -> None:
    _system(conn, 4800, "Antlia", "Zemina Torval", "Fortified")
    _ring(conn, 4800, "Antlia", 2, "Antlia 2", [("Antlia 2 A Ring", "eRingClass_Metalic")])
    _mean(conn)


def test_rules_say_which_state_makes_the_price() -> None:
    table = RULES.state_prices
    # une Infrastructure Failure effondre les minerais, quels que soient les autres états
    assert table.expected("platinum", ["Boom", "InfrastructureFailure"], complete=True)[1] == "InfrastructureFailure"
    assert table.expected("platinum", ["Infrastructure Failure"], complete=False)[0] < 0.2
    # la liste complète dit aussi le Boom et son absence ; un seul état affiché ne dit que l'effondrement
    assert table.expected("platinum", ["Boom", "Election"], complete=True)[1] == "Boom"
    assert table.expected("platinum", ["Election"], complete=False) is None
    assert table.expected("platinum", ["Election"], complete=True) == (NEUTRAL, "None")
    assert table.expected("platinum", [], complete=True) == (NEUTRAL, "None")
    assert table.expected("platinum", [], complete=False) is None
    assert table.expected("platinum", ["Unmeasured"], complete=True) is None
    assert table.expected("platinum", ["Boom", "Unmeasured"], complete=True) is None
    assert (
        table.expected("platinum", ["Unmeasured", "InfrastructureFailure"], complete=True)[1] == "InfrastructureFailure"
    )
    # le tritium (chimique) ne s'effondre pas
    assert table.expected("tritium", ["InfrastructureFailure"], complete=True)[1] == "None"
    assert bgs_state("Infrastructure Failure") == "InfrastructureFailure"
    assert state_label("InfrastructureFailure", "en") == "Infrastructure Failure"


def test_a_jump_records_every_faction_and_a_docking_the_station_owner(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    jump = {
        "timestamp": "2026-09-19T19:59:26Z",
        "event": "FSDJump",
        "StarSystem": "Antlia",
        "SystemAddress": 4800,
        "StarPos": [1.0, 2.0, 3.0],
        "SystemFaction": {"Name": "Croft", "FactionState": "InfrastructureFailure"},
        "Factions": [
            {
                "Name": "Croft",
                "FactionState": "InfrastructureFailure",
                "Influence": 0.658,
                "ActiveStates": [{"State": "InfrastructureFailure"}],
            },
            {
                "Name": "Veles",
                "FactionState": "War",
                "Influence": 0.171,
                "ActiveStates": [{"State": "War"}],
                "PendingStates": [{"State": "Expansion", "Trend": 0}],
            },
        ],
    }
    docked = {
        "timestamp": "2026-09-19T20:02:06Z",
        "event": "Docked",
        "StarSystem": "Antlia",
        "SystemAddress": 4800,
        "MarketID": 48001,
        "StationName": "Clifford Point",
        "StationType": "Outpost",
        "StationFaction": {"Name": "Croft", "FactionState": "InfrastructureFailure"},
        "LandingPads": {"Small": 3, "Medium": 1, "Large": 0},
    }
    for event in (jump, docked):
        ops = observations.ops_from_journal_event(
            event, source="journal", gateway_at=None, settings=settings, enforce_scope=False
        )
        repo.apply_many(conn, ops)
    rows = {
        row["faction"]: (row["state"], json.loads(row["active_states"]), json.loads(row["pending_states"]))
        for row in conn.execute("SELECT * FROM system_factions WHERE system_address = 4800")
    }
    assert rows == {
        "Croft": ("InfrastructureFailure", ["InfrastructureFailure"], []),
        "Veles": ("War", ["War"], ["Expansion"]),
    }
    owner = conn.execute("SELECT controlling_faction, faction_state FROM stations WHERE market_id = 48001").fetchone()
    assert tuple(owner) == ("Croft", "InfrastructureFailure")
    # une faction absente d'un saut plus récent a quitté le système
    later = dict(jump, timestamp="2026-09-20T10:00:00Z", Factions=jump["Factions"][:1])
    repo.apply_many(
        conn,
        observations.ops_from_journal_event(
            later, source="eddn", gateway_at=None, settings=settings, enforce_scope=False
        ),
    )
    assert [r[0] for r in conn.execute("SELECT faction FROM system_factions WHERE system_address = 4800")] == ["Croft"]


def test_the_spansh_dump_gives_station_owners_and_faction_states(conn: sqlite3.Connection, settings: Settings) -> None:
    system = {
        "id64": 4800,
        "name": "Antlia",
        "coords": {"x": 1.0, "y": 2.0, "z": 3.0},
        "date": "2026-09-18T14:33:52Z",
        "timestamps": {"factions": "2026-09-18T14:33:52Z"},
        "controllingFaction": {
            "name": "Croft",
            "state": "Infrastructure Failure",
            "activeStates": [{"state": "Infrastructure Failure"}],
        },
        "factions": [
            {
                "name": "Croft",
                "influence": 0.66,
                "state": "Infrastructure Failure",
                "activeStates": [{"state": "Infrastructure Failure"}],
            },
            {"name": "Veles", "influence": 0.17, "state": "War", "activeStates": [{"state": "War"}]},
        ],
        "stations": [
            {
                "id": 48002,
                "name": "More Enterprise",
                "type": "Outpost",
                "controllingFaction": "Croft",
                "controllingFactionState": "Boom",
                "updateTime": "2026-08-25T13:54:15Z",
                "landingPads": {"small": 3, "medium": 1, "large": 0},
            },
        ],
    }
    repo.apply_many(conn, spansh.dump_ops(system, settings))
    station = conn.execute("SELECT controlling_faction, faction_state FROM stations WHERE market_id = 48002").fetchone()
    assert tuple(station) == ("Croft", "Boom")
    state = conn.execute(
        "SELECT state, active_states FROM system_factions WHERE system_address = 4800 AND faction = 'Croft'"
    ).fetchone()
    assert state[0] == "InfrastructureFailure" and json.loads(state[1]) == ["InfrastructureFailure"]


def test_a_boom_price_seen_before_an_infrastructure_failure_counts_at_the_expected_price(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    _market(conn, 48002, "platinum", 231_583, 539, 25 * 24)
    repo.set_station_faction(conn, 48002, "Boom", None, _ago(25 * 24))
    # le saut du 19/09 : Croft en Infrastructure Failure, relevé après le prix
    repo.set_system_factions(
        conn,
        4800,
        [{"name": "Croft", "state": "InfrastructureFailure", "active": ["InfrastructureFailure"]}],
        _ago(3),
        "journal",
    )
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    expected = int(round(MEAN * IF_RATIO))
    assert c.best_commodity == "platinum" and c.best_sell_price == expected
    info = c.alternatives[0]["state_price"]
    assert info["seen_price"] == 231_583 and info["state"] == "InfrastructureFailure" and info["faction"] == "Croft"
    assert any("Infrastructure Failure" in r and "231" in r for r in c.reasons)
    assert c.station_state == "InfrastructureFailure"  # l'état d'aujourd'hui, pas le Boom du relevé de la station
    row = c.as_row()
    assert present.bgs_text(row) == "Infrastructure Failure"
    assert present.candidate_row(row, NOW)[present.COLUMN_KEYS.index("price")].startswith("~")


def test_another_faction_keeps_its_own_price(conn: sqlite3.Connection, settings: Settings) -> None:
    """Deux factions, deux régimes de prix dans un même système : chaque station suit la sienne."""
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    _market(conn, 48002, "platinum", 231_583, 539, 25 * 24)
    _owned_station(conn, 48003, 4800, "Foden City", "Veles")
    _market(conn, 48003, "platinum", 60_000, 900, 10 * 24)
    repo.set_system_factions(
        conn,
        4800,
        [
            {"name": "Croft", "state": "InfrastructureFailure", "active": ["InfrastructureFailure"]},
            {"name": "Veles", "state": "War", "active": ["War"]},
        ],
        _ago(3),
        "journal",
    )
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert (c.best_station, c.best_sell_price) == ("Foden City", 60_000)
    assert not c.alternatives[0].get("state_price")


def test_a_price_newer_than_the_state_is_kept(conn: sqlite3.Connection, settings: Settings) -> None:
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    repo.set_system_factions(conn, 4800, [{"name": "Croft", "state": "None", "active": []}], _ago(48), "journal")
    _market(conn, 48002, "platinum", 231_583, 539, 24)  # relevé après le saut : il dit déjà l'état du jour
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_sell_price == 231_583


def test_the_end_of_a_boom_brings_the_price_back_to_the_level_without_state(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    _market(conn, 48002, "platinum", 231_583, 539, 25 * 24)
    repo.set_system_factions(conn, 4800, [{"name": "Croft", "state": "None", "active": []}], _ago(3), "eddn")
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_sell_price == int(round(MEAN * NEUTRAL))
    # The observed bid already fits the latest supported regime.
    repo.set_system_factions(
        conn, 4800, [{"name": "Croft", "state": "Election", "active": ["Boom", "Election"]}], _ago(2), "eddn"
    )
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_sell_price == 231_583
    assert not c.alternatives[0].get("price_decay")


def test_a_single_docked_state_only_says_a_collapse(conn: sqlite3.Connection, settings: Settings) -> None:
    """Sans faction connue, l'état affiché au dernier amarrage : il peut en cacher d'autres (un Boom derrière une
    élection), il ne sert qu'à dire l'effondrement."""
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", None)
    _market(conn, 48002, "platinum", 231_583, 539, 25 * 24)
    repo.set_station_faction(conn, 48002, "Election", None, _ago(3))
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    # An election alone gives no price for this ore.
    assert c.best_sell_price == 231_583
    repo.set_station_faction(conn, 48002, "Infrastructure Failure", None, _ago(2))
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_sell_price == int(round(MEAN * IF_RATIO))


def test_galactic_means_follow_the_markets(conn: sqlite3.Connection) -> None:
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    item = MarketItem("platinum", 5_982, 0, 449, 0, 3, 0, MEAN)
    repo.record_market_observations(conn, 48002, _ago(2), None, "journal", [item], None)
    older = MarketItem("platinum", 5_982, 0, 449, 0, 3, 0, 50_000)
    repo.record_market_observations(conn, 48002, _ago(20), None, "eddn", [older], None)
    assert repo.commodity_means(conn) == {"platinum": MEAN}
    assert engine.price_means(conn, RULES)["platinum"] == MEAN


def test_the_sheet_and_the_sale_plan_show_the_expected_price(conn: sqlite3.Connection, settings: Settings) -> None:
    from emerit import sheet

    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    _market(conn, 48002, "platinum", 231_583, 539, 25 * 24)
    repo.set_system_factions(
        conn,
        4800,
        [{"name": "Croft", "state": "InfrastructureFailure", "active": ["InfrastructureFailure"]}],
        _ago(3),
        "journal",
    )
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    data = sheet.build(conn, c, NOW, settings=settings, rules=RULES)
    text = sheet.render_text(sheet.document(data, settings, RULES, NOW))
    assert "si l’état observé persiste (Croft · Infrastructure Failure)" in text
    assert "Prix de vente estimés et relevés utilisés" in text
    assert "Si cet état persiste" in text
    plan = engine.sale_plan(conn, 4800, {"platinum": 100}, settings, RULES, c, NOW)
    best = plan["items"][0]["best"]
    assert best["sell_price"] == int(round(MEAN * IF_RATIO)) and best["state_price"]["seen_price"] == 231_583
    sale_text = present._sale_plan_rows(plan)[0][2]
    assert "More Enterprise" in sale_text and sheet.quote_stamp(best["confirmed_at"], i18n.lang("fr")) in sale_text
    historical = {
        "best_station": best["station"],
        "best_commodity": "platinum",
        "best_price_observed_at": best["confirmed_at"],
        "evidence": {
            "mining_quote": {"station": best["station"], "commodity": "platinum", "state_price": best["state_price"]}
        },
    }
    assert present.best_state_price(historical)["confirmed_at"] == best["confirmed_at"]


def test_the_dump_fills_station_owners_once(conn: sqlite3.Connection, settings: Settings, tmp_path: Path) -> None:
    _system(conn, 4800, "Antlia", "Zemina Torval", "Fortified")
    _owned_station(conn, 48002, 4800, "More Enterprise", None)
    _owned_station(conn, 48003, 4800, "Foden City", "Veles")  # déjà connue par un amarrage : gardée
    lines = [
        {
            "id64": 4800,
            "name": "Antlia",
            "date": "2026-09-15T06:00:00Z",
            "timestamps": {"factions": "2026-09-15T06:00:00Z"},
            "factions": [{"name": "Croft", "state": "Boom", "activeStates": [{"state": "Boom"}]}],
            "stations": [
                {"id": 48002, "name": "More Enterprise", "type": "Outpost", "controllingFaction": "Croft"},
                {"id": 48003, "name": "Foden City", "type": "Outpost", "controllingFaction": "Croft"},
            ],
        },
        {"id64": 9999, "name": "Ailleurs", "factions": [{"name": "Nobody", "state": "None"}], "stations": []},
    ]
    path = tmp_path / "galaxy_populated.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write("[\n" + ",\n".join(json.dumps(line) for line in lines) + "\n]\n")
    report = spansh.import_dump_factions(conn, path)
    assert report.seen == 2 and report.kept == 1
    owners = dict(conn.execute("SELECT market_id, controlling_faction FROM stations WHERE system_address = 4800"))
    assert owners == {48002: "Croft", 48003: "Veles"}
    assert conn.execute("SELECT count(*) FROM system_factions WHERE system_address = 9999").fetchone()[0] == 0
    assert repo.get_meta(conn, spansh.FACTIONS_IMPORT_META_KEY)


def test_the_mining_hold_setting_judges_the_demand(conn: sqlite3.Connection, settings: Settings) -> None:
    """Use the selected mining hold size to estimate the value of a sale."""
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "Wamsteker's Leisure", "Grabil")
    _market(conn, 48002, "platinum", 210_699, 87, 24)
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "38")
    assert repo.mining_capacity(conn) == (38, "vaisseau")
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.alternatives[0]["demand_share"] == 1.0
    repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, "192")
    assert repo.mining_capacity(conn) == (192, "réglage")
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    # la soute de minage réglée est bien celle qui compte ; la demande ne la borne plus (D177, mesuré le 27/09/2026)
    assert c.alternatives[0]["demand_share"] == 1.0
    assert c.evidence["cargo_capacity"] == 38 and c.evidence["mining_capacity"] == 192


def _session(conn: sqlite3.Connection, session_id: int, tons: int) -> None:
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name,"
        " res_class, threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected,"
        " prospect_summary, prospectors, collectors, tons_per_hour, ship, tools) VALUES (?, 1, 3200, 'Rates', 6,"
        " 'Rates 5 A Ring', NULL, NULL, ?, ?, 'amarrage', 3600, ?, ?, 0, '{}', 0, 0, NULL, 'lakonminer', 'laser_medium')",
        (session_id, _ago(30 - session_id), _ago(29 - session_id), tons, json.dumps({"platinum": tons})),
    )


def test_a_priori_targets_follow_their_frequency(conn: sqlite3.Connection, settings: Settings) -> None:
    """Compare both laser targets at their own measured frequency and retain the higher hourly yield."""
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (1, 3200, 'Rates', ?, ?, 'FSDJump', 1, '[]', 0, '[]', NULL, '[]', 1, 1)",
        (_ago(40), _ago(1)),
    )
    repo.upsert_ring_signals(conn, 3200, "Rates", 5, "Rates 5", {"platinum": 2}, _ago(3), "spansh")
    for index in range(3):
        _session(conn, 1 + index, 480)
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "Appreciation Station", "Grabil")
    _market(conn, 48002, "osmium", 187_577, 18_982, 1)
    _market(conn, 48002, "platinum", 219_592, 1_425, 1)
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    platinum, osmium = c.alternatives[0], c.alternatives[1]
    assert (platinum["commodity"], osmium["commodity"]) == ("platinum", "osmium")
    assert platinum["merits_per_hour"] is not None and platinum["merits_per_hour"] >= osmium["merits_per_hour"]
    assert platinum["merits_per_ton"] > osmium["merits_per_ton"]
    rate = platinum["merits_per_hour"] / platinum["merits_per_ton"]
    relative_presence = min(1.0, osmium["prior"] / platinum["prior"])
    assert osmium["merits_per_hour"] / osmium["merits_per_ton"] == pytest.approx(rate * relative_presence, rel=5e-3)


def test_an_old_boosted_bid_keeps_its_observed_price_and_its_age_warning(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """20/09/2026 : « le prix n'est peut-être plus le bon, donc pondérer l'incertitude ». Mesuré sur les
    fenêtres où le prix est confirmé : un prix dopé tient trois jours, puis la moitié de ces prix ont perdu
    37 % ou plus au bout d'une semaine. Un prix ordinaire, lui, ne bouge pas."""
    table = RULES.price_decay
    assert table.factor(231_583, MEAN, 12)[0] == 1.0  # frais : rien à retirer
    assert table.factor(231_583, MEAN, 24 * 7)[0] < 0.7  # une semaine : la moitié ont chuté
    assert table.factor(60_000, MEAN, 24 * 7)[0] == 1.0  # prix ordinaire : stable
    assert table.factor(231_583, None, 24) is None  # sans prix moyen galactique, aucune pondération
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    _market(conn, 48002, "platinum", 231_583, 539, 25 * 24)
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_sell_price == 231_583
    assert not c.alternatives[0].get("price_decay")
    assert any("plus revu depuis 25 j" in item for item in c.checklist)
    # un relevé frais garde son prix
    _market(conn, 48002, "platinum", 231_583, 539, 2)
    c = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_sell_price == 231_583 and not c.alternatives[0].get("price_decay")


def test_an_old_mining_order_keeps_its_own_quote_and_uses_a_smaller_fixed_sister_for_landing_and_cargo(conn, settings):
    from dataclasses import replace

    from emerit import rank_prose
    from tests.test_market_selection import _choose
    from tests.test_sheet_prices import FRESH_BUYER, OLD_BUYER, SYSTEM, _world

    _world(conn)
    settings = replace(settings, required_pad="L")
    conn.execute("UPDATE stations SET max_pad='M' WHERE market_id=?", (FRESH_BUYER,))
    conn.execute("""UPDATE stations SET max_pad=NULL, landing_pads='{"Large":1}' WHERE market_id=?""", (OLD_BUYER,))
    # The rank must value only the named target's positive buy order. Her sister
    # is available to corroborate it even though the current hull cannot dock.
    conn.execute("UPDATE market_observations SET sell_price=0 WHERE market_id NOT IN (?,?)", (FRESH_BUYER, OLD_BUYER))
    conn.execute(
        "UPDATE market_observations SET observed_at=?,last_confirmed_at=? WHERE market_id=?",
        (_ago(1000), _ago(1000), OLD_BUYER),
    )
    chosen = engine.evaluate_one(conn, SYSTEM, "Vale", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    proof = chosen.evidence["mining_quote"]
    assert (chosen.best_station, proof["direct_price"], proof["sell_price"], proof["confirmed_at"]) == (
        "Hazel",
        164000,
        152800,
        _ago(1000),
    )
    ports, listings, _ = markets.system_markets(conn, SYSTEM, "Vale")
    rows = markets.board(ports, listings, now=NOW, max_age_hours=settings.market_max_age_hours, required_pad="L")
    platinum = next(line for line in rows if line.commodity == "platinum")
    estimates = markets.sale_estimates(conn, SYSTEM, listings, (), RULES, {}, NOW, settings.market_max_age_hours)
    cell = markets_view._estimate_cell(platinum, estimates, NOW)
    assert platinum.sell.market.market_id == OLD_BUYER and platinum.sell.price == proof["direct_price"]
    assert cell[1] == proof["sell_price"] and "Birch" in cell[2]
    corrected = replace(platinum, sell=replace(platinum.sell, price=platinum.sell.price + 1))
    assert markets_view._estimate_cell(corrected, estimates, NOW)[:2] == ["-", None]
    excluded = markets.sale_estimates(
        conn, SYSTEM, listings, {FRESH_BUYER}, RULES, {}, NOW, settings.market_max_age_hours
    )
    assert not (excluded.get((OLD_BUYER, "platinum")) or {}).get("sibling_price")
    sister = proof["sibling_price"]
    assert (sister["market_id"], sister["source"], sister["seen_at"], sister["direct_at"]) == (
        FRESH_BUYER,
        "journal",
        _ago(2),
        _ago(1000),
    )
    assert chosen.evidence["quote_age_limits"]["old_hours"] == settings.market_max_age_hours
    published = engine.ranking_candidate_row(chosen, rank_prose.canonical("fr"))["evidence"]
    assert published["mining_quote"] == proof and published["quote_age_limits"] == chosen.evidence["quote_age_limits"]
    cargo = engine.sale_plan(conn, SYSTEM, {"platinum": 10}, settings, RULES, chosen, NOW)
    buyer = cargo["items"][0]["best"]
    assert (buyer["market_id"], buyer["direct_price"], buyer["sell_price"], buyer["sibling_price"]) == (
        OLD_BUYER,
        proof["direct_price"],
        proof["sell_price"],
        sister,
    )
    listed = engine.generate(conn, settings, RULES, methods=frozenset({"laser"}), now=NOW)
    assert next(c for c in listed if c.system_address == SYSTEM).best_station == "Hazel"
    # Legacy sources can identify a carrier by type or name even when its flags are unset.
    conn.execute(
        "UPDATE stations SET station_type='FleetCarrier', station_name='ABC-123', is_carrier=0 WHERE market_id=?",
        (FRESH_BUYER,),
    )
    inferred = markets.sale_estimates(conn, SYSTEM, listings, (), RULES, {}, NOW, settings.market_max_age_hours)
    assert not (inferred.get((OLD_BUYER, "platinum")) or {}).get("sibling_price")
    no_carrier = engine.evaluate_one(conn, SYSTEM, "Vale", settings, RULES, now=NOW)
    assert no_carrier.evidence["mining_quote"]["sibling_price"] is None
    conn.execute("UPDATE stations SET station_type='Outpost', station_name='Birch' WHERE market_id=?", (FRESH_BUYER,))
    conn.execute("UPDATE stations SET status='Damaged' WHERE market_id=?", (FRESH_BUYER,))
    blocked = engine.evaluate_one(conn, SYSTEM, "Vale", settings, RULES, now=NOW)
    assert blocked.evidence["mining_quote"]["sibling_price"] is None
    conn.execute("UPDATE stations SET status=NULL WHERE market_id=?", (FRESH_BUYER,))
    blocked = engine.evaluate_one(
        conn, SYSTEM, "Vale", settings, RULES, now=NOW, selection=_choose(conn, SYSTEM, {FRESH_BUYER})
    )
    assert blocked.evidence["mining_quote"]["sibling_price"] is None
    # Unusable dates retain the direct figure at C. A later explicit zero does not.
    conn.execute("UPDATE market_observations SET observed_at='', last_confirmed_at='' WHERE market_id=?", (OLD_BUYER,))
    picked = engine.evaluate_one(conn, SYSTEM, "Vale", settings, RULES, now=NOW)
    assert picked.best_station == "Hazel" and picked.evidence["mining_quote"]["confirmed_at"] is None
    assert picked.evidence["mining_quote"]["sell_price"] == 164000
    conn.execute("UPDATE market_observations SET sell_price=0 WHERE market_id=?", (OLD_BUYER,))
    stopped = engine.evaluate_one(conn, SYSTEM, "Vale", settings, RULES, now=NOW)
    assert stopped.best_station is None
    cargo = engine.sale_plan(conn, SYSTEM, {"platinum": 10}, settings, RULES, stopped, NOW)
    assert cargo["items"][0]["best"] is None


def test_sister_prices_cannot_cascade_cross_systems_or_borrow_an_old_source():
    def price(identity, hours, amount):
        return dict(
            market_id=identity,
            commodity="platinum",
            observed_at=_ago(hours),
            sell_price=amount,
            demand_bracket=3,
            source="journal",
        )

    rows = [price(1, 4000, 500), price(2, 800, 1000), price(3, 48, 1800), price(4, 1, 2000)]
    states = {
        i: {"system_address": 10, "faction": "Faction", "at": _ago(5000), "states": ["Boom"], "complete": True}
        for i in (1, 2, 3, 4)
    }
    names = {i: f"Port {i}" for i in states}
    # A supplied donor that already carries a derived price is never a reference.
    rows[3]["sibling_price"] = {"price": 2000}
    engine.apply_sibling_prices(rows, states, names, RULES, NOW, max_age_hours=720)
    assert [(q["sibling_price"]["market_id"], q["sell_price"]) for q in rows[:2]] == [(3, 1800), (3, 1800)]
    direct = price(6, 20, 3000)
    states[6] = {**states[3], "system_address": 11}
    target = price(1, 5000, 500)
    engine.apply_sibling_prices(
        [target], states, names, RULES, NOW, sources=[*rows[:2], direct, price(2, 1000, 900)], max_age_hours=720
    )
    assert target["sell_price"] == 500 and "sibling_price" not in target


def test_a_bgs_uplift_requires_the_confirmed_quote_in_a_measured_previous_regime(conn):
    faction = "Measuring faction"
    for age, states in [(100, []), (80, []), (48, ["Boom"]), (2, ["Boom"])]:
        repo.record_faction_history(
            conn,
            218,
            [{"name": faction, "active": states, "state": states[0] if states else "None"}],
            faction,
            [],
            _ago(age),
            "journal",
            zone_checked=True,
        )
    current = {72: {"state": "Boom", "states": ["Boom"], "faction": faction, "at": _ago(2), "complete": True}}
    engine.state_starts(conn, current, {72: {"system_address": 218}})
    state = current[72]
    assert state["since"] == _ago(48) and state["previous"]["last"] == _ago(80)
    row = {
        "sell_price": round(MEAN * NEUTRAL),
        "commodity": "platinum",
        "observed_at": _ago(180),
        "last_confirmed_at": _ago(90),
        "demand_bracket": 3,
    }
    means = {"platinum": MEAN}
    raised = engine.state_price(row, state, RULES, means, NOW)
    assert raised["price"] == round(MEAN * RULES.state_prices.ratios["platinum"]["Boom"])
    assert raised["previous"] == {"states": [], "first": _ago(100), "last": _ago(80)}
    for changed in (dict(state, previous=None), dict(state, complete=False), dict(state, states=["UnknownRegime"])):
        assert engine.state_price(row, changed, RULES, means, NOW) is None
    for fields in (
        {"last_confirmed_at": _ago(60)},
        {"last_confirmed_at": _ago(30)},
        {"demand_bracket": 1},
        {"sell_price": 20},
    ):
        assert engine.state_price(row | fields, state, RULES, means, NOW) is None
    # A high direct price confirmed after the state began is not reset to its median.
    assert (
        engine.state_price(row | {"last_confirmed_at": _ago(36), "sell_price": 350000}, state, RULES, means, NOW)
        is None
    )
    conn.execute("UPDATE faction_history SET state='War' WHERE system_address=218 AND active_states='[]'")
    assert repo.state_periods(conn, 218, faction, ["Boom"]) == (_ago(48), None)
    partial = engine.station_now(
        {
            "controlling_faction": faction,
            "faction_display": "War",
            "faction_active": "[]",
            "faction_observed_at": _ago(2),
        }
    )
    assert partial["states"] == ["War"] and not partial["complete"]


@pytest.mark.parametrize(
    "previous,current,stored,price_will_rise",
    [
        ({}, {"FactionState": "Boom", "ActiveStates": [{"State": "Boom"}]}, "new", False),
        ({"FactionState": "None"}, {"FactionState": "Boom", "ActiveStates": [{"State": "Boom"}]}, "new", True),
        ({"ActiveStates": []}, {"ActiveStates": [{"State": "Boom"}]}, "new", True),
        ({"FactionState": "None"}, {"FactionState": "Boom"}, "new", False),
        ({"FactionState": "None"}, {"FactionState": "Boom", "ActiveStates": [{"State": "Boom"}]}, "old", False),
        ({"FactionState": "None"}, {"FactionState": "Boom", "ActiveStates": [{"State": "Boom"}]}, "journal", True),
        ({}, {"FactionState": "Boom", "ActiveStates": [{"State": "Boom"}]}, "journal", False),
    ],
)
def test_faction_pricing_requires_an_observed_regime_at_ingestion_and_on_historical_read(
    conn, settings, previous, current, stored, price_will_rise
):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Synthetic Port", "Faction")
    conn.execute("INSERT INTO tracked_zone VALUES (?, 4800, 0)", (settings.power,))
    file = repo.ensure_journal_file(conn, "synthetic")
    for line, (hours, states) in enumerate(((100, previous), (80, previous), (48, current), (2, current)), 1):
        event = {"event": "FSDJump", "Factions": [{"Name": "Faction", **states}], "SystemAddress": 4800}
        repo.apply_many(conn, observations.faction_ops(event, 4800, _ago(hours), "eddn"))
        if stored == "journal":
            conn.execute(
                "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,system_address,payload,ingested_at)"
                " VALUES (?,?,0,?,'FSDJump',4800,?,?)",
                (file, line, _ago(hours), json.dumps(event), _ago(hours)),
            )
    if stored != "new":
        conn.execute("UPDATE faction_history SET active_states_observed=NULL")
        conn.execute("UPDATE system_factions SET active_states_observed=NULL")
    direct = round(MEAN * NEUTRAL)
    repo.record_market_observations(
        conn, 48001, _ago(90), None, "eddn", [MarketItem("platinum", direct, 0, 500, 0, 3)], None
    )
    result = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    quote = result.evidence["mining_quote"]
    assert quote["direct_price"] == direct
    assert (quote["state_price"] is not None) is price_will_rise
    assert quote["sell_price"] == (
        round(MEAN * RULES.state_prices.ratios["platinum"]["Boom"]) if price_will_rise else direct
    )
    data = sheet.build(conn, result, NOW, settings=settings, rules=RULES)
    buyer = next(row for row in data["buyers"] if row["station"] == "Synthetic Port" and row["commodity"] == "platinum")
    cargo = engine.sale_plan(conn, 4800, {"platinum": 5}, settings, RULES, result, NOW)["items"][0]["best"]
    assert buyer["sell_price"] == cargo["sell_price"] == quote["sell_price"]
    assert buyer["state_price"] == cargo["state_price"] == quote["state_price"]
    ports, listings, _ = markets.system_markets(conn, 4800, "Antlia")
    estimates = markets.sale_estimates(conn, 4800, listings, (), RULES, {}, NOW, settings.market_max_age_hours)
    line = next(
        line
        for line in markets.board(ports, listings, now=NOW, max_age_hours=720, required_pad="M")
        if line.commodity == "platinum"
    )
    assert line.sell.price == direct
    cell = markets_view._estimate_cell(line, estimates, NOW)
    if price_will_rise:
        assert cell[1] == quote["sell_price"] and "Synthetic Port" in cell[2]
        assert cell[0].startswith("≈")
        assert sheet.quote_stamp(quote["confirmed_at"], i18n.lang("fr")) in cell[2]
        assert sheet.quote_stamp(quote["state_price"]["state_at"], i18n.lang("fr")) in cell[2]
        assert markets_view._estimate_cell(line, {}, NOW)[:2] == ["-", None]
    else:
        assert cell[:2] == ["-", None]


def test_absent_market_faction_states_cannot_force_a_neutral_or_a_sister_price(conn):
    _antlia(conn)
    for market in (48001, 48002):
        _owned_station(conn, market, 4800, f"Port {market}", "Faction")
        repo.apply_many(
            conn, observations.station_faction_ops({"StationFaction": {"Name": "Faction"}}, market, _ago(48))
        )
    sources = spansh.factions_list({"factions": [{"name": "Faction"}]})
    repo.set_system_factions(conn, 4800, sources, _ago(50), "spansh")
    stations = {s["market_id"]: s for s in engine._stations(conn, 4800)}
    rows = [
        {
            "market_id": market,
            "commodity": "platinum",
            "sell_price": price,
            "observed_at": _ago(age),
            "demand_bracket": 3,
        }
        for market, price, age in ((48001, 230000, 400), (48002, 290000, 2))
    ]
    engine._apply_state_prices(rows, stations, RULES, {"platinum": MEAN}, NOW, 720, conn)
    assert not rows[0].get("state_price") and not rows[0].get("sibling_price")
    assert rows[0]["sell_price"] == 230000 and not rows[0].get("price_decay")
    # An explicitly neutral docking, following the incomplete read, is positive direct state evidence.
    repo.apply_many(
        conn,
        observations.station_faction_ops(
            {"StationFaction": {"Name": "Faction", "FactionState": "None"}}, 48001, _ago(46)
        ),
    )
    now = engine.station_now(next(s for s in engine._stations(conn, 4800) if s["market_id"] == 48001))
    assert now["complete"] and now["state"] == "None" and now["source"] == "amarrage"


def test_a_system_without_local_journal_events_checks_its_legacy_state_witness_only_once(conn):
    lookup = repo.local_faction_state_witness(conn, 4800)
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        for age in range(20):
            assert not lookup(_ago(age), "Synthetic faction", ["Boom"])
    finally:
        conn.set_trace_callback(None)
    assert len([sql for sql in statements if "journal_events" in sql]) == 1


@pytest.mark.parametrize("rich_first", [False, True])
def test_a_repeated_partial_jump_keeps_the_dated_platinum_regime_across_rank_sheet_and_hold(conn, settings, rich_first):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Synthetic Port", "Faction")
    conn.execute("INSERT INTO tracked_zone VALUES (?,4800,0)", (settings.power,))

    def receive(hours, states, source):
        event = {"Factions": [{"Name": "Faction", "Influence": 0.4, **states}]}
        repo.apply_many(conn, observations.faction_ops(event, 4800, _ago(hours), source))

    complete = {"FactionState": "Boom", "ActiveStates": [{"State": "Boom"}, {"State": "Expansion"}]}
    for age in (120, 90):
        receive(age, {"FactionState": "None"}, "eddn")
    receive(72, complete, "eddn")
    receive(70, complete, "eddn")
    receive(72, {"FactionState": "Boom"}, "archive")
    last = [(complete, "archive"), ({"FactionState": "Boom"}, "journal")]
    for data, source in last if rich_first else reversed(last):
        receive(48, data, source)
    # The selected row can come from a partial jump even when an archive saw the whole set.
    direct = round(MEAN * NEUTRAL)
    repo.record_market_observations(
        conn, 48001, _ago(100), None, "eddn", [MarketItem("platinum", direct, 0, 500, 0, 3)], None
    )
    chosen = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    quote = chosen.evidence["mining_quote"]
    assert quote["direct_price"] == direct
    assert quote["sell_price"] == round(MEAN * RULES.state_prices.ratios["platinum"]["Boom"])
    proof = quote["state_price"]
    assert proof["states"] == ["Boom", "Expansion"] and proof["state_at"] == _ago(48)
    assert proof["previous"] == {"states": [], "first": _ago(120), "last": _ago(90)}
    assert repo.state_periods(conn, 4800, "Faction", proof["states"]) == (_ago(72), proof["previous"])
    buyer = next(
        row
        for row in sheet.build(conn, chosen, NOW, settings=settings, rules=RULES)["buyers"]
        if row["station"] == "Synthetic Port" and row["commodity"] == "platinum"
    )
    cargo = engine.sale_plan(conn, 4800, {"platinum": 12}, settings, RULES, chosen, NOW)["items"][0]["best"]
    assert buyer["state_price"] == cargo["state_price"] == proof


@pytest.mark.parametrize("first,second", [("Boom", "InfrastructureFailure"), ("InfrastructureFailure", "Boom")])
def test_disagreeing_complete_states_never_set_a_price_or_lend_a_sister_quote(conn, first, second):
    at = _ago(48)
    for name in (first, second):
        member = {"name": "Owner", "state": name, "active": [name]}
        repo.record_faction_history(conn, 5, [member], "Owner", [], at, "eddn", True)
    assert repo.state_periods(conn, 5, "Owner", [first]) == (None, None)
    station = {
        "system_address": 5,
        "controlling_faction": "Owner",
        "faction_observed_at": at,
        "faction_active": json.dumps([second]),
        "faction_display": second,
        "faction_active_observed": 1,
    }
    state = engine.station_now(station)
    engine.state_starts(conn, {1: state}, {1: station})
    assert state["state_conflict"] and state["at"] == at
    other = dict(system_address=5, faction="Owner", states=[second], complete=True, at=at)
    # Explicit rejection still applies when a caller retains the contested state's displayed words.
    disputed = state | {"states": [second]}
    for receiver, donor in ((disputed, other), (other, disputed)):
        observed = dict(market_id=1, commodity="platinum", sell_price=231583, observed_at=_ago(200), demand_bracket=3)
        fresh = observed | {"market_id": 2, "sell_price": 299900, "observed_at": _ago(2)}
        assert engine.state_price(observed, disputed, RULES, {"platinum": MEAN}, NOW) is None
        engine.apply_sibling_prices([observed], {1: receiver, 2: donor}, {}, RULES, NOW, sources=[fresh])
        assert observed["sell_price"] == 231583 and not observed.get("sibling_price")


def test_a_docking_state_can_only_be_corroborated_at_its_own_market_faction_system_and_timestamp(conn):
    at = _ago(40)
    file = repo.ensure_journal_file(conn, "synthetic")
    for line, (address, market, faction, when) in enumerate(
        [(9, 2, "Owner", at), (8, 1, "Owner", at), (9, 1, "Other", at), (9, 1, "Owner", _ago(41))], 1
    ):
        payload = {"StationFaction": {"Name": faction, "FactionState": "Boom", "ActiveStates": [{"State": "Boom"}]}}
        conn.execute(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,system_address,market_id,payload,"
            "ingested_at) VALUES (?,?,0,?,'Docked',?,?,?,?)",
            (file, line, when, address, market, json.dumps(payload), when),
        )
    # A jump at the same instant supplies no evidence about which station produced the docking.
    repo.record_faction_history(
        conn, 9, [{"name": "Owner", "active": ["Boom"], "state": "Boom"}], "Owner", [], at, "eddn", True
    )
    station = {"system_address": 9, "controlling_faction": "Owner", "faction_state": "Boom", "faction_state_at": at}
    current = {market: engine.station_now(station) for market in (1, 2)}
    engine.state_starts(conn, current, dict.fromkeys(current, station))
    assert not current[1]["complete"] and current[2]["complete"]
    assert current[2]["source"] == "amarrage" and current[2]["at"] == at


@pytest.mark.parametrize("order", [("Boom", "InfrastructureFailure"), ("InfrastructureFailure", "Boom")])
def test_an_untracked_current_faction_keeps_a_same_second_dispute_until_a_new_observation(conn, settings, order):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Synthetic Port", "Faction")
    _market(conn, 48001, "platinum", 231583, 500, 200)

    def receive(name, age, source):
        data = {"Factions": [{"Name": "Faction", "FactionState": name, "ActiveStates": [{"State": name}]}]}
        repo.apply_many(conn, observations.faction_ops(data, 4800, _ago(age), source))

    for state, source in zip((*order, order[1]), ("eddn", "spansh", "archive"), strict=True):
        receive(state, 48, source)
    assert not conn.execute("SELECT 1 FROM faction_history").fetchone()
    assert conn.execute("SELECT COUNT(*) FROM current_faction_state_evidence").fetchone()[0] == 1
    chosen = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    quote = chosen.evidence["mining_quote"]
    assert quote["direct_price"] == 231583 and quote["state_conflict_at"] == _ago(48) and not quote["state_price"]
    buyer = next(
        x
        for x in sheet.build(conn, chosen, NOW, settings=settings, rules=RULES)["buyers"]
        if x["commodity"] == "platinum"
    )
    assert buyer["state_conflict_at"] == _ago(48) and not buyer["station_state"]
    assert "contradictoires" in sheet._buyer_text(buyer, NOW)
    from emerit import i18n, rank_prose
    from emerit.app import views

    english = i18n.lang("en")
    guide = views.guide_view(
        conn,
        settings,
        RULES,
        4800,
        "Antlia",
        now=NOW,
        methods=frozenset({"laser"}),
        prose=rank_prose.RankProseContext(english, "fr"),
        document_lang=english,
        document_terms_code="fr",
    )
    assert english.tr(engine.BGS_STATE_CONFLICT) in guide["text"] and engine.BGS_STATE_CONFLICT not in guide["text"]
    receive("InfrastructureFailure", 47, "eddn")
    assert not conn.execute("SELECT 1 FROM current_faction_state_evidence").fetchone()
    chosen = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert chosen.evidence["mining_quote"]["state_price"]["price"] == round(MEAN * IF_RATIO)


def test_a_local_jump_can_dispute_the_historical_price_but_an_unlocated_docking_cannot(conn):
    file = repo.ensure_journal_file(conn, "synthetic")
    for age, states in [(120, []), (90, []), (72, ["Boom"]), (48, ["Boom"])]:
        member = {"name": "Faction", "active": states, "state": states[0] if states else "None"}
        repo.record_faction_history(conn, 4800, [member], None, [], _ago(age), "archive", True)
    owner = {
        "Name": "Faction",
        "FactionState": "InfrastructureFailure",
        "ActiveStates": [{"State": "InfrastructureFailure"}],
    }

    def raw(line, event, payload):
        conn.execute(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,system_address,market_id,payload,"
            "ingested_at) VALUES (?,?,0,?,?,4800,NULL,?,?)",
            (file, line, _ago(120), event, json.dumps(payload), _ago(120)),
        )

    raw(1, "Docked", {"StationFaction": owner})
    assert repo.state_periods(conn, 4800, "Faction", ["Boom"])[1]["first"] == _ago(120)
    raw(2, "FSDJump", {"Factions": [owner]})
    since, previous = repo.state_periods(conn, 4800, "Faction", ["Boom"])
    assert since == _ago(72) and previous == {"states": [], "first": _ago(90), "last": _ago(90)}
    row = {"commodity": "platinum", "sell_price": round(MEAN * NEUTRAL), "observed_at": _ago(100), "demand_bracket": 3}
    state = {"at": _ago(48), "since": since, "previous": previous, "states": ["Boom"], "complete": True}
    assert engine.state_price(row, state, RULES, {"platinum": MEAN}, NOW) is None


def test_a_corroborated_docking_uses_all_states_and_expires_when_the_station_changes_hands(conn):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Port", "Faction")
    at = _ago(48)

    def dock(faction, state):
        repo.apply_many(
            conn, observations.station_faction_ops({"StationFaction": {"Name": faction, **state}}, 48001, at)
        )

    def current():
        stations = {s["market_id"]: s for s in engine._stations(conn, 4800)}
        states = {k: engine.station_now(s) for k, s in stations.items()}
        engine.state_starts(conn, states, stations)
        return states[48001]

    dock("Faction", {"ActiveStates": [{"State": "Boom"}, {"State": "InfrastructureFailure"}]})
    assert current()["states"] == ["Boom", "InfrastructureFailure"] and current()["complete"]
    dock("Faction", {"FactionState": "Boom"})
    assert current()["states"] == ["Boom", "InfrastructureFailure"]
    dock("Faction", {"FactionState": "None"})
    assert current()["state_conflict"]
    conn.execute("UPDATE stations SET controlling_faction='Other' WHERE market_id=48001")
    assert current() is None and not conn.execute("SELECT 1 FROM current_faction_state_evidence").fetchone()


def test_a_newer_docking_is_compared_with_the_jump_after_its_full_list_is_known(conn):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Port", "Faction")
    at = _ago(48)
    entry = {"name": "Faction", "state": "Boom", "active": ["Boom"]}
    repo.set_system_factions(conn, 4800, [entry], at, "eddn")
    dock = {
        "StationFaction": {
            "Name": "Faction",
            "FactionState": "Boom",
            "ActiveStates": [{"State": "Boom"}, {"State": "InfrastructureFailure"}],
        }
    }

    def selected():
        station = engine._stations(conn, 4800)[0]
        state = engine.station_now(station)
        engine.state_starts(conn, {48001: state}, {48001: station})
        return state

    repo.apply_many(conn, observations.station_faction_ops(dock, 48001, at))
    assert selected()["state_conflict"]
    repo.apply_many(conn, observations.station_faction_ops(dock, 48001, _ago(47)))
    reading = selected()
    assert (reading["at"], reading["source"], reading["states"]) == (
        _ago(47),
        "amarrage",
        ["Boom", "InfrastructureFailure"],
    )
    assert not reading.get("state_conflict")


def test_a_later_partial_docking_cannot_confirm_a_collapse_for_the_market_or_mining(conn, settings):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Port", "Faction")
    _market(conn, 48001, "platinum", 216003, 500, 250)
    entry = {"name": "Faction", "state": "Boom", "active": ["Boom", "InfrastructureFailure"]}
    repo.set_system_factions(conn, 4800, [entry], _ago(36), "eddn")

    def price():
        candidate = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
        cargo = engine.sale_plan(conn, 4800, {"platinum": 10}, settings, RULES, candidate, NOW)
        buyer = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)["buyers"][0]
        ports, quotes, _ = markets.system_markets(conn, 4800, "Antlia")
        estimates = markets.sale_estimates(conn, 4800, quotes, (), RULES, {}, NOW, 720)
        board = markets.board(ports, quotes, now=NOW, max_age_hours=720, required_pad="M")
        line = next(row for row in board if row.commodity == "platinum")
        estimate = markets_view._estimate_cell(line, estimates, NOW)[1]
        assert line.sell.price == 216003
        assert buyer["sell_price"] == cargo["items"][0]["best"]["sell_price"] == candidate.best_sell_price
        return candidate.best_sell_price, estimate

    cap = round(MEAN * IF_RATIO)
    repo.set_station_faction(conn, 48001, "Boom", None, _ago(36))
    assert price() == (cap, cap)  # Two readings at the same instant confirm the full list.
    repo.set_station_faction(conn, 48001, "Boom", None, _ago(36 - 5 / 60))
    assert price() == (216003, None)
    repo.set_station_faction(conn, 48001, "InfrastructureFailure", None, _ago(34))
    assert price() == (cap, cap)
    _market(conn, 48001, "platinum", 216003, 500, 33)
    assert price() == (216003, None)


def test_confirming_the_same_price_regime_does_not_displace_an_intervening_quote():
    station = {
        "controlling_faction": "Owner",
        "faction_observed_at": _ago(120),
        "faction_display": "Boom",
        "faction_active": '["Boom","InfrastructureFailure"]',
        "faction_active_observed": 1,
        "faction_state": "InfrastructureFailure",
        "faction_state_at": _ago(60),
    }
    quote = {"commodity": "platinum", "sell_price": 216003, "observed_at": _ago(90)}
    state = engine.station_now(station)
    assert state["at"] == _ago(60) and not state["complete"]
    assert engine.state_price(quote, state, RULES, {"platinum": MEAN}, NOW) is None
    station.update(faction_display="None", faction_active="[]", faction_state="None", faction_state_observed=1)
    state = engine.station_now(station)
    assert state["at"] == _ago(60) and state["since"] == _ago(120) and state["complete"]
    assert engine.state_price(quote, state, RULES, {"platinum": MEAN}, NOW) is None


@pytest.mark.parametrize("first_docked", [False, True])
@pytest.mark.parametrize("interrupted", [False, True])
def test_a_quote_during_a_known_collapse_survives_a_reconfirmation_unless_another_state_intervened(
    conn, settings, first_docked, interrupted
):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Port", "Faction")
    conn.execute("INSERT INTO tracked_zone VALUES (?,4800,0)", (settings.power,))

    def observe(hours, state, *, dock=False, complete=True):
        entry = {"Name": "Faction", "FactionState": state}
        if complete:
            entry["ActiveStates"] = [{"State": state}]
        operations = (
            observations.station_faction_ops({"StationFaction": entry}, 48001, _ago(hours))
            if dock
            else observations.faction_ops({"Factions": [entry]}, 4800, _ago(hours), "eddn")
        )
        repo.apply_many(conn, operations)

    observe(120, "InfrastructureFailure", dock=first_docked)
    _market(conn, 48001, "platinum", 216003, 500, 100)
    if interrupted:
        observe(80, "Boom")
    observe(48, "InfrastructureFailure", complete=first_docked)
    candidate = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert candidate.best_sell_price == (round(MEAN * IF_RATIO) if interrupted else 216003)


def test_a_docked_neutral_reading_supports_only_a_quote_confirmed_within_its_own_bounds(conn):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Port", "Faction")
    repo.apply_many(
        conn,
        observations.station_faction_ops(
            {"StationFaction": {"Name": "Faction", "FactionState": "None"}}, 48001, _ago(120)
        ),
    )
    repo.set_system_factions(conn, 4800, [{"name": "Faction", "state": "Boom", "active": ["Boom"]}], _ago(48), "eddn")
    station = engine._stations(conn, 4800)[0]
    state = engine.station_now(station)
    engine.state_starts(conn, {48001: state}, {48001: station})
    assert state["previous"] == {"states": [], "first": _ago(120), "last": _ago(120)}
    quote = {
        "commodity": "platinum",
        "sell_price": round(MEAN * NEUTRAL),
        "observed_at": _ago(120),
        "demand_bracket": 3,
    }
    assert engine.state_price(quote, state, RULES, {"platinum": MEAN}, NOW)["state"] == "Boom"
    quote["observed_at"] = _ago(119)
    assert engine.state_price(quote, state, RULES, {"platinum": MEAN}, NOW) is None


def test_simultaneous_partial_states_date_the_one_that_prices_each_mineral(conn, settings):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Port", "Faction")
    conn.execute("INSERT INTO tracked_zone VALUES (?,4800,0)", (settings.power,))
    first = {
        "Name": "Faction",
        "FactionState": "InfrastructureFailure",
        "ActiveStates": [{"State": "InfrastructureFailure"}],
    }
    repo.apply_many(
        conn,
        observations.faction_ops({"Factions": [first]}, 4800, _ago(120), "eddn"),
    )
    repo.apply_many(
        conn,
        observations.faction_ops({"Factions": [{"Name": "Faction", "FactionState": "Boom"}]}, 4800, _ago(48), "eddn"),
    )
    repo.set_station_faction(conn, 48001, "InfrastructureFailure", None, _ago(48))
    station = engine._stations(conn, 4800)[0]
    state = engine.station_now(station)
    engine.state_starts(conn, {48001: state}, {48001: station})
    assert set(state["states"]) == {"Boom", "InfrastructureFailure"} and not state["complete"]
    assert state["active_since"] == {"Boom": _ago(48), "InfrastructureFailure": _ago(120)}
    quote = {"commodity": "platinum", "sell_price": 216003, "observed_at": _ago(100)}
    assert engine.state_price(quote, state, RULES, {"platinum": MEAN}, NOW) is None


def test_a_partial_docking_cannot_extend_a_complete_regime_over_an_intervening_state(conn):
    from emerit.storage import faction_states

    for first, last, state in ((160, 80, "Boom"), (120, 120, "None")):
        conn.execute(
            "INSERT INTO faction_history(system_address,faction,influence,state,active_states,pending_states,"
            "recovering_states,controlling,first_seen_at,last_seen_at,source,active_states_observed)"
            " VALUES (4800,'Faction',0.4,?,?,'[]','[]',0,?,?,'archive',1)",
            (state, json.dumps([] if state == "None" else [state]), _ago(first), _ago(last)),
        )
    since, previous = faction_states.periods(
        conn,
        4800,
        "Faction",
        ["Boom"],
        repo.local_faction_state_witness(conn, 4800),
        observations=frozenset({(_ago(110), faction_states.StateReading(frozenset({"Boom"}), False))}),
    )
    assert since == _ago(80) and previous == {"states": [], "first": _ago(120), "last": _ago(120)}


@pytest.mark.parametrize("confirmed_first", [True, False])
def test_a_docking_without_states_keeps_the_last_regime_and_a_contradictory_docking_cannot_cap_the_price(
    conn, confirmed_first
):
    _antlia(conn)
    _owned_station(conn, 48001, 4800, "Port", "Faction")
    at = _ago(48)
    observed = {"Name": "Faction", "FactionState": "None"}
    missing = {"Name": "Faction"}

    def dock(owner, when):
        repo.apply_many(
            conn,
            observations.station_faction_ops({"StationFaction": owner, "StationEconomy": "Industrial"}, 48001, when),
        )

    def read():
        station = engine._stations(conn, 4800)[0]
        current = {48001: engine.station_now(station)}
        engine.state_starts(conn, current, {48001: station})
        return current[48001]

    for owner in (observed, missing) if confirmed_first else (missing, observed):
        dock(owner, at)
    dock(missing, _ago(47))
    state = read()
    assert state["at"] == at and state["complete"] and state["states"] == []
    row = {"commodity": "platinum", "sell_price": 231583, "observed_at": _ago(200), "demand_bracket": 3}
    assert engine.state_price(row, state, RULES, {"platinum": MEAN}, NOW)["price"] == round(MEAN * NEUTRAL)
    dock(observed | {"ActiveStates": [{"State": "Boom"}]}, _ago(46))
    state = read()
    assert state["state_conflict"] and engine.state_price(row, state, RULES, {"platinum": MEAN}, NOW) is None


@pytest.mark.parametrize(("direct", "reduced"), [(250_000, False), (310_000, True)])
def test_market_table_mining_and_loaded_hold_use_the_same_platinum_bid_after_boom(conn, settings, direct, reduced):
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    _market(conn, 48002, "platinum", direct, 539, 96)
    repo.set_system_factions(conn, 4800, [{"name": "Croft", "state": "Boom", "active": ["Boom"]}], _ago(3), "eddn")

    result = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    expected = round(MEAN * RULES.state_prices.ratios["platinum"]["Boom"]) if reduced else direct
    assert result.best_sell_price == expected
    quote = result.evidence["mining_quote"]
    buyer = sheet.build(conn, result, NOW, settings=settings, rules=RULES)["buyers"][0]
    cargo = engine.sale_plan(conn, 4800, {"platinum": 5}, settings, RULES, result, NOW)["items"][0]["best"]
    assert quote["direct_price"] == direct
    assert buyer["sell_price"] == cargo["sell_price"] == quote["sell_price"] == expected
    assert bool(quote["state_price"]) == reduced
    ports, listings, _ = markets.system_markets(conn, 4800, "Antlia")
    estimates = markets.sale_estimates(conn, 4800, listings, (), RULES, {"platinum": MEAN}, NOW, 720)
    line = next(
        item
        for item in markets.board(ports, listings, now=NOW, max_age_hours=720, required_pad="M")
        if item.commodity == "platinum"
    )
    assert line.sell.price == direct
    assert markets_view._estimate_cell(line, estimates, NOW)[1] == (expected if reduced else None)


@pytest.mark.parametrize("direct,expected", [(373615, 373615), (456229, 304216)])
def test_overlapping_price_increases_use_the_same_evidence_in_the_ranking_cargo_and_markets(
    conn, settings, direct, expected
):
    ore = "lowtemperaturediamond"
    _system(conn, 4800, "Antlia", "Zemina Torval", "Fortified")
    _ring(conn, 4800, "Antlia", 2, "Antlia 2", [("Antlia 2 A Ring", "eRingClass_Icy")])
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    repo.upsert_ring_signals(conn, 4800, "Antlia", 3, "Antlia 2 A Ring", {ore: 1}, _ago(24), "eddn", complete=True)
    repo.upsert_market(conn, 48002, "Antlia", "More Enterprise", False, _ago(96), "eddn")
    repo.record_public_market_observations(
        conn, 48002, _ago(96), None, "eddn", [MarketItem(ore, direct, 0, 0, 0)], None
    )
    repo.set_system_factions(
        conn, 4800, [{"name": "Croft", "state": "Expansion", "active": ["Expansion", "Boom"]}], _ago(3), "eddn"
    )
    candidate = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    buyer = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)["buyers"][0]
    cargo = engine.sale_plan(conn, 4800, {ore: 5}, settings, RULES, candidate, NOW)["items"][0]["best"]
    quote = candidate.evidence["mining_quote"]
    assert quote["direct_price"] == direct and quote["confirmed_at"] == _ago(96)
    assert quote["sell_price"] == buyer["sell_price"] == cargo["sell_price"] == candidate.best_sell_price == expected
    ports, listings, _ = markets.system_markets(conn, 4800, "Antlia")
    board = markets.board(ports, listings, now=NOW, max_age_hours=720, required_pad="M")
    estimates = markets.sale_estimates(conn, 4800, listings, (), RULES, {}, NOW, 720)
    line = next(item for item in board if item.commodity == ore)
    assert line.sell.price == direct
    assert markets_view._estimate_cell(line, estimates, NOW)[1] == (None if direct == expected else expected)
    if direct != expected:
        proof = quote["state_price"]
        assert proof["combined"] and set(proof["states"]) == {"Expansion", "Boom"}
        for code in ("en", "fr"):
            lang = i18n.lang(code)
            for paragraph in (
                sheet._price_text(quote, lang=lang, terms_code=code),
                engine.state_price_text(proof, ui_lang=lang, terms_code=code),
            ):
                assert all(state_label(state, code, ui_lang=lang) in paragraph for state in proof["states"])
        assert next(option for option in candidate.alternatives if option["commodity"] == ore)["state_price"] == proof


def test_newer_sister_station_bid_takes_priority_over_a_combined_state_estimate():
    ore = "lowtemperaturediamond"
    stations = {
        i: dict(
            station_name=f"Port {i}",
            system_address=4800,
            controlling_faction="Croft",
            faction_display="Expansion",
            faction_active='["Expansion","Boom"]',
            faction_active_observed=1,
            faction_observed_at=_ago(6),
        )
        for i in (1, 2)
    }
    rows = [
        dict(market_id=1, commodity=ore, observed_at=_ago(100), sell_price=456229, demand_bracket=3),
        dict(market_id=2, commodity=ore, observed_at=_ago(2), sell_price=312345, demand_bracket=3),
    ]
    engine._apply_state_prices(rows, stations, RULES, {}, NOW)
    assert rows[0]["sell_price"] == rows[1]["sell_price"] == 312345
    assert rows[0]["sibling_price"]["market_id"] == 2 and "state_price" not in rows[0]


def test_combined_price_measurement_counts_each_system_once_and_excludes_other_sources(conn):
    from tools.measure_combined_bids import samples

    ore = "monazite"
    for address, state_source in ((4800, "archive"), (4900, "journal"), (5000, "eddn")):
        _system(conn, address, "Sample", "Zemina Torval", "Fortified")
        member = {"name": "Croft", "state": "Expansion", "active": ["Expansion", "Boom"]}
        repo.set_system_factions(conn, address, [member], _ago(10), state_source)
        for distance, price in ((0.5, 683000), (0.25, 701000)):
            market = address * 10 + (1 if distance == 0.5 else 2)
            _owned_station(conn, market, address, "Port", "Croft")
            repo.record_public_market_observations(
                conn, market, _ago(10 - distance), None, "eddn", [MarketItem(ore, price, 0, 2, 0)], None
            )
        _market(conn, address * 10 + 1, ore, 880000, 3, 9.25)  # An Ardent observation.
        _market(conn, address * 10 + 1, ore, 990000, 3, 7)  # Outside the one-hour window.
    repo.record_faction_history(
        conn, 5000, [{"name": "Croft", "state": "War", "active": ["War"]}], "Croft", [], _ago(9.8), "eddn", True
    )
    repo.record_faction_history(
        conn, 5000, [{"name": "Croft", "state": "War", "active": ["War"]}], "Croft", [], _ago(9.6), "eddn", True
    )
    observed = samples(conn, ["Boom", "Expansion"], [ore], _ago(12), _ago(6))
    assert set(observed[ore]) == {4800}
    assert observed[ore][4800][-1] == 683000


@pytest.mark.parametrize("added", [True, False])
def test_a_single_boost_and_a_measured_pair_are_different_price_regimes(added):
    pair = ["Expansion", "Boom"]
    single = ["Expansion"]
    current, former = (pair, single) if added else (single, pair)
    row = {"commodity": "lowtemperaturediamond", "sell_price": 456229, "observed_at": _ago(96)}
    state = {
        "at": _ago(3),
        "complete": True,
        "states": current,
        "earlier_reading": {"at": _ago(120), "states": former, "complete": True},
        "previous": {"first": _ago(125), "last": _ago(86), "states": former},
    }
    result = engine.state_price(row, state, RULES, {}, NOW)
    assert result["price"] == (304216 if added else 169538)
    same = dict(state, earlier_reading={"at": _ago(120), "states": list(reversed(current)), "complete": True})
    assert engine.state_price(row, same, RULES, {}, NOW) is None


def test_only_a_measured_combination_can_lower_an_old_gem_bid_when_two_states_raise_it():
    from dataclasses import replace

    table = RULES.state_prices
    states = ["Boom", "Expansion"]
    row = {"commodity": "monazite", "sell_price": 658240, "observed_at": _ago(96)}
    current = {"states": states, "complete": True, "at": _ago(3)}
    assert engine.state_price(row, current, RULES, {}, NOW) is None
    # A third ordinary state is a different population; a price collapse has separate evidence.
    high = dict(row, sell_price=1200000)
    assert engine.state_price(high, dict(current, states=[*states, "War"]), RULES, {}, NOW) is None
    no_sample = replace(RULES, state_prices=replace(table, combined_bids={}))
    assert engine.state_price(high, current, no_sample, {}, NOW) is None
    crash = engine.state_price(high, dict(current, states=[*states, "InfrastructureFailure"]), no_sample, {}, NOW)
    assert crash["state"] == "InfrastructureFailure" and "combined" not in crash
    assert engine.state_price(dict(high, observed_at=_ago(5)), current, RULES, {}, NOW) is None


def test_an_ordinary_bid_needs_valid_upper_prices_for_all_states_which_stand_for_neutral():
    from dataclasses import replace

    from emerit.rules import _state_prices

    old = {"commodity": "platinum", "sell_price": 150, "observed_at": _ago(96)}
    current = {"states": ["Election", "War"], "complete": True, "at": _ago(2)}
    ratios = {
        "None": {"median": 1, "p90": 1.10},
        "War": {"median": 1.05, "p90": 1.50},
        "Election": {"median": 1.02, "p90": 1.20},
    }

    def adjusted(price, states):
        table = _state_prices({"state_price_margin": 1}, {"ratios": {"platinum": states}})
        return engine.state_price(
            {**old, "sell_price": price}, current, replace(RULES, state_prices=table), {"platinum": 100}, NOW
        )

    assert adjusted(150, ratios) is None
    assert adjusted(151, ratios)["price"] == 100
    for upper in (None, False, 1.04, -1, float("nan"), float("inf")):
        incomplete = {**ratios, "War": {"median": 1.05, "p90": upper}}
        assert adjusted(250, incomplete) is None


@pytest.mark.parametrize(("first", "confirmed", "keep"), [(130, 110, True), (150, 130, True), (150, 110, False)])
def test_a_returning_faction_state_uses_the_ports_own_dated_bid_across_views(conn, settings, first, confirmed, keep):
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    direct = 310_000
    _market(conn, 48002, "platinum", direct, 539, first)
    _market(conn, 48002, "platinum", direct, 539, confirmed)
    boom = {"name": "Croft", "state": "Boom", "active": ["Boom"]}
    for stamp, member in ((140, boom), (120, boom), (90, dict(boom, state="War", active=["War"])), (3, boom)):
        repo.record_faction_history(conn, 4800, [member], "Another faction", [], _ago(stamp), "eddn", True)
    repo.set_system_factions(conn, 4800, [boom], _ago(3), "eddn")
    expected = direct if keep else round(MEAN * RULES.state_prices.ratios["platinum"]["Boom"])
    candidate = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    quote = candidate.evidence["mining_quote"]
    assert quote["sell_price"] == candidate.best_sell_price == expected
    assert quote["observed_at"] == _ago(first) and quote["confirmed_at"] == _ago(confirmed)
    assert (quote["state_price"] is None) == keep
    buyer = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)["buyers"][0]
    cargo = engine.sale_plan(conn, 4800, {"platinum": 5}, settings, RULES, candidate, NOW)["items"][0]["best"]
    assert buyer["sell_price"] == cargo["sell_price"] == expected
    ports, listings, _ = markets.system_markets(conn, 4800, "Antlia")
    estimates = markets.sale_estimates(conn, 4800, listings, (), RULES, {"platinum": MEAN}, NOW, 720)
    board = markets.board(ports, listings, now=NOW, max_age_hours=720, required_pad="M")
    line = next(item for item in board if item.commodity == "platinum")
    assert line.sell.price == direct and line.sell.seen_at == _ago(confirmed)
    assert markets_view._estimate_cell(line, estimates, NOW)[1] == (None if keep else expected)


@pytest.mark.parametrize(
    ("evidence", "keep"),
    [
        ("same-regime", True),
        ("other-port", True),
        ("other-system", True),
        ("partial", False),
        ("different-combination", False),
        ("overlap", False),
        ("disputed-jump", False),
        ("other-owner", False),
        ("absent-from-system", False),
        ("incomplete-roster", True),
        ("duplicate-member", True),
        ("later-owner", False),
        ("future-owner", True),
        ("future-end", False),
        ("two-separate-points", False),
    ],
)
def test_only_a_compatible_observed_interval_supports_a_previous_local_price(conn, evidence, keep):
    from emerit.storage import faction_states

    address, market = 41, 51
    wanted = frozenset({"Boom", "Expansion"})
    active = ["Boom"] if evidence == "different-combination" else sorted(wanted)
    member = {"name": "Owner", "state": "Boom", "active": active, "active_observed": evidence != "partial"}
    upper = 1 if evidence == "future-end" else 90
    for age in (110, upper):
        # An influence change forces two separate rows even though their state lists agree.
        if evidence == "two-separate-points":
            member["influence"] = age / 1000
        repo.record_faction_history(conn, address, [member], None, [], _ago(age), "archive", True)
    if evidence == "overlap":
        # Legacy archive rows can overlap even if today's writer would isolate the new reading.
        conn.execute(
            "INSERT INTO faction_history(system_address,faction,state,active_states,active_states_observed,"
            "first_seen_at,last_seen_at,source) VALUES (?,'Owner','War','[\"War\"]',1,?,?,'archive')",
            (address, _ago(97), _ago(97)),
        )
    if evidence in {
        "disputed-jump",
        "absent-from-system",
        "incomplete-roster",
        "duplicate-member",
        "other-owner",
        "later-owner",
        "future-owner",
        "other-port",
        "other-system",
    }:
        file = repo.ensure_journal_file(conn, "synthetic")
        other_port = market + (evidence == "other-port")
        system = address + (evidence == "other-system")
        kind = (
            "FSDJump"
            if evidence in {"disputed-jump", "absent-from-system", "incomplete-roster", "duplicate-member"}
            else "Docked"
        )
        raw = {"Factions": [{"Name": "Owner", "FactionState": "War", "ActiveStates": [{"State": "War"}]}]}
        if evidence == "absent-from-system":
            raw = {"Factions": [{"Name": "Other faction"}]}
        if evidence == "incomplete-roster":
            raw = {"SystemFaction": {"Name": "Owner"}, "Factions": [{"Name": "Other faction"}]}
        if evidence == "duplicate-member":
            raw = {"Factions": [{"Name": "Other faction"}, {"Name": "Other Faction"}]}
        if kind == "Docked":
            raw = {"MarketID": other_port, "StationFaction": {"Name": "Other owner"}}
        at = _ago({"later-owner": 5, "future-owner": -5}.get(evidence, 95))
        conn.execute(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,system_address,market_id,payload,"
            "ingested_at) VALUES (?,1,0,?,?,?,?,?,?)",
            (file, at, kind, system, other_port, json.dumps(raw), at),
        )
    system = faction_states.SystemReadings(conn, address, repo.local_faction_state_witness(conn, address), {})
    assert system.quoted_under(market, "Owner", wanted, _ago(100), _ago(10), _ago(0)) == keep


def test_a_station_transfer_reported_only_by_community_sources_is_dated(conn):
    from dataclasses import replace

    from emerit.storage import faction_states

    port = StationSighting(
        51,
        41,
        None,
        "Port",
        "Outpost",
        None,
        None,
        None,
        None,
        False,
        False,
        _ago(110),
        "eddn",
        controlling_faction="Owner",
    )
    repo.upsert_station(conn, port)
    boom = {"name": "Owner", "state": "Boom", "active": ["Boom"]}
    for age in (110, 90):
        repo.record_faction_history(conn, 41, [boom], None, [], _ago(age), "archive", True)
    for age, owner in ((7, "Other owner"), (7, "Third owner"), (5, "Owner"), (2, "Owner")):
        repo.upsert_station(conn, replace(port, seen_at=_ago(age), source="spansh", controlling_faction=owner))
    records = conn.execute("SELECT observed_at FROM station_owner_changes WHERE market_id=51 ORDER BY observed_at")
    assert [r[0] for r in records] == [_ago(7), _ago(5)]
    system = faction_states.SystemReadings(conn, 41, repo.local_faction_state_witness(conn, 41), {})
    assert system.quoted_under(51, "Owner", frozenset({"Boom"}), _ago(100), _ago(10), _ago(8))
    assert not system.quoted_under(51, "Owner", frozenset({"Boom"}), _ago(100), _ago(10), _ago(1))


@pytest.mark.parametrize(("changed", "keep"), [("buy_price", True), ("sell_price", False), ("demand", False)])
def test_only_an_uninterrupted_bid_can_use_an_older_market_line(conn, changed, keep):
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "Port", "Owner")
    boom = {"name": "Owner", "state": "Boom", "active": ["Boom"]}
    for age, member in ((150, boom), (130, boom), (90, dict(boom, state="War", active=["War"])), (4, boom)):
        repo.record_faction_history(conn, 4800, [member], None, [], _ago(age), "archive", True)
    repo.set_system_factions(conn, 4800, [boom], _ago(4), "eddn")
    for age in (140, 110, 75):
        price = 200_000 if age == 110 and changed == "sell_price" else 310_000
        demand = 32 if age == 110 and changed == "demand" else 539
        repo.record_market_observations(
            conn, 48002, _ago(age), None, "eddn", [MarketItem("platinum", price, age, demand, 0)], None
        )
    _, quotes, _ = markets.system_markets(conn, 4800, "Antlia")
    estimates = markets.sale_estimates(conn, 4800, quotes, (), RULES, {"platinum": MEAN}, NOW, 720)
    assert ((48002, "platinum") not in estimates) == keep


@pytest.mark.parametrize("separate_line", [False, True])
def test_a_late_price_between_two_confirmations_interrupts_the_previous_local_bid(conn, separate_line):
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "Port", "Owner")
    boom = {"name": "Owner", "state": "Boom", "active": ["Boom"]}
    for age, member in ((150, boom), (135, boom), (110, dict(boom, state="War", active=["War"])), (4, boom)):
        repo.record_faction_history(conn, 4800, [member], None, [], _ago(age), "archive", True)
    repo.set_system_factions(conn, 4800, [boom], _ago(4), "eddn")
    for age, price, cost in (
        (140, 310_000, 1),
        (105, 310_000, 2 if separate_line else 1),
        (75, 310_000, 2 if separate_line else 1),
        (85, 200_000, 1),
    ):
        repo.record_market_observations(
            conn, 48002, _ago(age), None, "eddn", [MarketItem("platinum", price, cost, 539, 0)], None
        )
    _, quotes, _ = markets.system_markets(conn, 4800, "Antlia")
    quote = next(item for item in quotes if item.commodity == "platinum")
    assert quote.seen_at == _ago(75) and quote.sell_price == 310_000
    estimates = markets.sale_estimates(conn, 4800, quotes, (), RULES, {"platinum": MEAN}, NOW, 720)
    assert estimates[48002, "platinum"]["sell_price"] < quote.sell_price


def test_a_second_active_state_can_explain_a_high_bid_even_when_another_state_sets_the_median():
    quote = {"commodity": "painite", "sell_price": 130_000, "observed_at": _ago(80)}
    active = {"states": ["Investment", "PublicHoliday"], "complete": True, "at": _ago(2)}
    assert engine.state_price(quote, active, RULES, RULES.state_prices.means, NOW) is None
    estimate = engine.state_price(quote, {**active, "states": ["Investment"]}, RULES, RULES.state_prices.means, NOW)
    assert estimate["state"] == "Investment" and estimate["price"] < quote["sell_price"]


@pytest.mark.parametrize("rising,transfer", [(True, False), (False, False), (True, True), (False, True)])
def test_a_confirmed_transition_can_reprice_a_recent_bid_until_the_market_is_seen_again(
    conn, settings, rising, transfer
):
    _antlia(conn)
    market = 48002
    _owned_station(conn, market, 4800, "More Enterprise", "Croft")
    before, after = ([], ["Boom"]) if rising else (["Boom"], [])
    ratios = RULES.state_prices.ratios["platinum"]
    direct = round(MEAN * ratios[before[0] if before else "None"])
    predicted = round(MEAN * ratios[after[0] if after else "None"])

    def bid(hours, price):
        repo.record_market_observations(
            conn,
            market,
            _ago(hours),
            None,
            "eddn",
            [MarketItem("platinum", price, 0, 300, 0, demand_bracket=3)],
            None,
        )

    bid(14, direct)
    for hours, states in [(21, before), (11, before), (4, after)]:
        member = {"name": "Croft", "state": states[0] if states else "None", "active": states, "active_observed": True}
        repo.record_faction_history(conn, 4800, [member], "Croft", [], _ago(hours), "eddn", True)
    repo.set_system_factions(conn, 4800, [member], _ago(4), "eddn")
    if transfer:
        conn.execute("INSERT INTO station_owner_changes VALUES (?, ?)", (market, _ago(7)))

    def read():
        candidate = engine.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
        quote = candidate.evidence["mining_quote"]
        buyer = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)["buyers"][0]
        cargo = engine.sale_plan(conn, 4800, {"platinum": 5}, settings, RULES, candidate, NOW)["items"][0]["best"]
        ports, listings, _ = markets.system_markets(conn, 4800, "Antlia")
        estimates = markets.sale_estimates(conn, 4800, listings, (), RULES, {"platinum": MEAN}, NOW, 720)
        line = next(
            row
            for row in markets.board(ports, listings, now=NOW, max_age_hours=720, required_pad="M")
            if row.commodity == "platinum"
        )
        assert quote["sell_price"] == candidate.best_sell_price == buyer["sell_price"] == cargo["sell_price"]
        return quote, line.sell.price, markets_view._estimate_cell(line, estimates, NOW)

    quote, recorded, cell = read()
    assert recorded == direct and quote["confirmed_at"] == _ago(14)
    if transfer:
        assert quote["sell_price"] == direct and cell[1] is None
    else:
        assert quote["sell_price"] == cell[1] == predicted and quote["state_price"]["previous_states"] == before
        assert (
            engine.state_price_text(
                engine.sale_price_adjustment(quote), ui_lang=i18n.interface(), terms_code=terms.current()
            )
            in cell[2]
        )
    bid(2, direct)
    quote, recorded, cell = read()
    assert quote["sell_price"] == recorded == direct and quote["confirmed_at"] == _ago(2) and cell[1] is None


def test_a_recent_bid_requires_a_change_that_is_measured_for_that_commodity():
    row = {"market_id": 42, "commodity": "platinum", "observed_at": _ago(12), "sell_price": 310000, "demand_bracket": 3}
    previous = {"first": _ago(22), "last": _ago(10), "states": ["Boom"]}
    state = {"at": _ago(3), "since": _ago(4), "states": [], "complete": True, "previous": previous}
    for change in [
        {"previous": None},
        {"complete": False},
        {"state_conflict": True},
        {"since": _ago(11)},
        {"previous": {**previous, "first": _ago(11)}},
        {"previous": {**previous, "states": ["Unknown"]}},
        {"previous": {**previous, "states": ["None"]}},
        {"previous": {**previous, "last": _ago(2)}},
        {"states": ["Unknown"]},
    ]:
        assert (
            engine.state_price(row, state | change, RULES, {"platinum": MEAN}, NOW, witnessed=lambda *_: True) is None
        )
    assert engine.state_price(row, state, RULES, {"platinum": MEAN}, NOW) is None


def test_time_alone_cannot_change_the_price_of_a_documented_transition():
    from datetime import timedelta

    ore = "lowtemperaturediamond"
    table = RULES.state_prices
    mean = table.means[ore]
    pair = ["Boom", "Expansion"]
    amount = round(mean * table.downward_price(ore, pair, table.expected(ore, pair, complete=True)[1], mean).ratio)
    state = {
        "states": pair,
        "complete": True,
        "at": _ago(3),
        "since": _ago(4),
        "previous": {"first": _ago(30), "last": _ago(20), "states": ["Expansion"]},
    }
    row = {
        "market_id": 42,
        "commodity": ore,
        "sell_price": round(mean * table.ratios[ore]["Expansion"]),
        "observed_at": _ago(24),
        "demand_bracket": 3,
    }
    results = [
        engine.state_price(row, state, RULES, {}, NOW + timedelta(minutes=m), witnessed=lambda *_: True)
        for m in (-1, 0, 1)
    ]
    assert results[0] == results[1] == results[2]
    assert results[0]["price"] == amount and results[0]["combined"] and results[0]["previous_states"] == ["Expansion"]

    # The station can return to a regime it has already visited. The full current
    # state list still matters when only one of those states sets the price.
    state.update(states=["Expansion", "War"], previous={**state["previous"], "states": pair})
    quote = engine.state_price(dict(row, sell_price=amount), state, RULES, {}, NOW, witnessed=lambda *_: True)
    assert quote is not None and quote["previous_states"] == pair
    from emerit import rank_prose

    with rank_prose.structured():
        message = engine.state_price_text(quote)
    for code in ("fr", "en"):
        language = i18n.lang(code)
        for prose in (
            engine.state_price_text(quote, ui_lang=language, terms_code=code),
            rank_prose.render(message, rank_prose.RankProseContext(language, code)),
        ):
            for active in ("Expansion", "Boom", "War"):
                assert state_label(active, code) in prose
