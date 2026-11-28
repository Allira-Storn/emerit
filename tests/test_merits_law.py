# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Mining merit rules, sale matching, session summaries and plans for synthetic cargo loads."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import candidates as engine
from emerit import score, sheet, trials
from emerit.app import present
from emerit.config import Settings
from emerit.journal.cargo import parse_cargo, read_cargo
from emerit.observations import ops_from_journal_event
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests import conftest
from tests.conftest import write_journal
from tests.test_candidates import NOW, RULES, _ago, _market, _res, _ring, _site, _station, _system
from tests.test_trials import _ev, run_backfill

# Independent expected awards for a penalized, vulnerable power with the standard activity bonus.
SALES = (
    ("platinum", 52, 246_831, 12_835_212),
    ("palladium", 7, 48_000, 336_000),
    ("gold", 31, 62_647, 1_942_057),
    ("praseodymium", 8, 10_423, 83_384),
    ("silver", 6, 55_879, 335_274),
    ("bertrandite", 2, 13_520, 27_040),
)
MERITS = {"platinum": 7492, "palladium": 196, "gold": 1133, "praseodymium": 48, "silver": 195, "bertrandite": 15}


def test_mining_law_applies_power_penalties_and_rounds_each_award() -> None:
    raw = dataclasses.replace(RULES.score, merits_rounding=0)
    vulnerability = RULES.vulnerability("Zemina Torval")
    assert vulnerability == 1.5
    assert RULES.score.merits_coefficient == 0.6768 and RULES.score.merits_coefficient_penalties == "standard:standard"
    half = RULES.score.merits_coefficient * RULES.score.penalties["bfp"]["very_high"]
    assert half == 0.3384
    for commodity, tons, price, total in SALES:
        assert tons * price == total
        assert int(score.merits_of_sale(raw, half, total) * 1.15 * vulnerability) == MERITS[commodity]
    assert int(half * 1.15 * 201_337 * 143 / 1000) == 11_204
    plain = int(RULES.score.merits_coefficient * 1.15 * 51_317 * 121 / 1000)
    assert plain == 4832 and int(plain * 1.10 + 1e-9) == 5315
    assert score.merits_of_sale(RULES.score, 0.5076, 12_835_212) == 6515
    for tonnage in (2, 52):
        assert score.merits_per_ton(raw, 0.5076, 246_831, tonnage) == pytest.approx(125.2914156, abs=1e-12)


def _row(event_id: int, stamp: str, event: str, payload: dict) -> dict:
    return {
        "event_id": event_id,
        "timestamp": stamp,
        "event": event,
        "system_address": 51001,
        "star_system": "Example Valley",
        "payload": json.dumps({"timestamp": stamp, "event": event, **payload}),
    }


def test_merits_pair_by_amount_and_ignore_duplicates(settings: Settings) -> None:
    deriver = trials.Deriver(settings, RULES)
    events = [
        _row(
            1,
            "2026-07-14T14:00:00Z",
            "Location",
            {
                "StarSystem": "Example Valley",
                "SystemAddress": 51001,
                "StarPos": [8.0, -5.0, 21.0],
                "ControllingPower": "Zemina Torval",
                "PowerplayState": "Exploited",
                "Docked": False,
            },
        ),
        # le minerai vendu sort de la raffinerie avant l'amarrage : une vente n'est minée qu'ainsi
        *(
            _row(100 + index, "2026-07-14T14:02:00Z", "MiningRefined", {"Type": f"${commodity}_name;"})
            for index, (commodity, _tons, _price, _total) in enumerate(SALES)
        ),
        _row(
            2,
            "2026-07-14T14:04:30Z",
            "Docked",
            {"StationName": "Example Landing", "StationType": "Outpost", "MarketID": 81003},
        ),
    ]
    sequence = [
        ("MarketSell", "2026-07-14T14:05:10Z", "platinum"),
        ("PowerplayMerits", "2026-07-14T14:05:13Z", 7492),
        ("MarketSell", "2026-07-14T14:05:19Z", "palladium"),
        ("MarketSell", "2026-07-14T14:05:22Z", "gold"),
        ("PowerplayMerits", "2026-07-14T14:05:23Z", 1133),
        ("PowerplayMerits", "2026-07-14T14:05:23Z", 196),
        ("PowerplayMerits", "2026-07-14T14:05:24Z", 196),
        ("MarketSell", "2026-07-14T14:05:29Z", "praseodymium"),
        ("PowerplayMerits", "2026-07-14T14:05:32Z", 48),
        ("MarketSell", "2026-07-14T14:05:40Z", "silver"),
        ("MarketSell", "2026-07-14T14:05:41Z", "bertrandite"),
        ("PowerplayMerits", "2026-07-14T14:05:44Z", 195),
        ("PowerplayMerits", "2026-07-14T14:05:45Z", 15),
        ("PowerplayMerits", "2026-07-14T14:05:46Z", 15),
    ]
    by_name = {commodity: (tons, price, total) for commodity, tons, price, total in SALES}
    for index, (event, stamp, value) in enumerate(sequence, start=3):
        if event == "MarketSell":
            tons, price, total = by_name[value]
            payload = {
                "Type": value,
                "Count": tons,
                "SellPrice": price,
                "TotalSale": total,
                "AvgPricePaid": 0,
                "MarketID": 81003,
            }
        else:
            payload = {"Power": "Arissa Lavigny-Duval", "MeritsGained": value, "TotalMerits": 0}
        events.append(_row(index, stamp, event, payload))
    for row in events:
        deriver.feed(row)
    paired = {sale.commodity: sale.merits for sale in deriver.sales}
    assert paired == MERITS  # l'or est crédité avant le palladium, les doublons sont ignorés
    assert all(sale.mined and sale.pp_activity == "undermining" for sale in deriver.sales)


def test_loops_group_the_sales_of_one_session(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (1, 5, 'Loop', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 1, 1)",
        (_ago(3), _ago(2)),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name, res_class,"
        " threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, prospectors,"
        " collectors, tons_per_hour) VALUES (1, 1, 5, 'Loop', 1, 'Loop 1 A Ring', 'res_high', 2, ?, ?, 'supercroisière',"
        " 900, 97, '{\"platinum\": 52, \"gold\": 31}', 8, '{}', 8, 0, 388)",
        (_ago(2.9), _ago(2.6)),
    )
    for sale_id, (commodity, tons, price, total, merits, loop_s) in enumerate(
        (
            ("platinum", 52, 246_831, 12_835_212, 7492, 1210),
            ("gold", 31, 62_647, 1_942_057, 1133, 1224),
            ("praseodymium", 8, 10_423, 83_384, 48, 1286),
            ("silver", 6, 55_879, 335_274, 195, 1310),
        ),
        start=1,
    ):
        conn.execute(
            "INSERT INTO sales (sale_id, event_id, session_id, visit_id, sold_at, market_id, station_name, station_type,"
            " system_address, star_system, controlling_power, powerplay_state, pp_activity, commodity, tons, sell_price,"
            " total_sale, avg_price_paid, mined, merits, merits_per_ton, loop_s, merits_per_hour)"
            " VALUES (?, ?, 1, 1, ?, 42, 'Loop Port', 'Outpost', 5, 'Loop', 'Zemina Torval', 'Exploited', 'undermining',"
            " ?, ?, ?, ?, 0, 1, ?, ?, ?, ?)",
            (
                sale_id,
                100 + sale_id,
                _ago(2.5),
                commodity,
                tons,
                price,
                total,
                merits,
                merits / tons,
                loop_s,
                merits * 3600 / loop_s,
            ),
        )
    summary = trials.summarize(conn, 5)
    assert summary.paired_sales == 4 and summary.merits == 8868 and summary.loops == 1
    assert summary.loop_seconds == 1310 and abs(summary.merits_per_hour - 8868 * 3600 / 1310) < 0.2
    assert summary.merits_per_ton == round(8868 / 97, 2)


def test_the_whole_hold_sells_whatever_the_displayed_demand(conn: sqlite3.Connection, settings: Settings) -> None:
    """The default market policy sells the whole hold. An explicit demand limit constrains it."""
    from tests.test_audit_review import _hotspot_sessions

    _hotspot_sessions(conn)
    loadout = {
        "timestamp": "2026-07-14T15:07:05Z",
        "event": "Loadout",
        "Ship": "lakonminer",
        "ShipID": 23,
        "CargoCapacity": 192,
    }
    for fn, args in ops_from_journal_event(
        loadout, source="journal", gateway_at=None, settings=settings, enforce_scope=False
    ):
        fn(conn, *args)
    assert repo.cargo_capacity(conn) == 192 and repo.get_meta(conn, repo.SHIP_META_KEY) == "lakonminer"
    _system(conn, 1900, "Hold", "Zemina Torval", "Exploited")
    _res(conn, 1900, "res_high", "eddn", 2)
    _ring(conn, 1900, "Hold", 5, "Hold 2", [("Hold 2 A Ring", "eRingClass_Metalic")])
    _site(conn, 1900, "Hold", "2 A Ring", "High")
    _station(conn, 19001, 1900, "Hold Port", "L")
    _market(
        conn, 19001, "platinum", 246_831, 279, 2
    )  # sous EMERIT_MIN_DEMAND (500), au-dessus de la moitié de la soute
    _market(conn, 19001, "gold", 62_647, 4920, 2)
    hold = engine.evaluate_one(conn, 1900, "Hold", settings, RULES, now=NOW)
    assert hold.best_commodity == "platinum" and hold.evidence["cargo_capacity"] == 192
    best = hold.alternatives[0]
    assert best["usable"] and best["demand_share"] == 1.0
    _market(conn, 19001, "platinum", 246_831, 1, 1)  # une tonne de demande : toute la soute se vend quand même
    tiny = engine.evaluate_one(conn, 1900, "Hold", settings, RULES, now=NOW)
    option = next(o for o in tiny.alternatives if o["commodity"] == "platinum")
    assert option["usable"] and option["demand_share"] == 1.0 and tiny.best_commodity == "platinum"
    # l'ancienne lecture, si le fichier de règles la rétablissait : part au prorata, ordre écarté sous la demi-soute
    old = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=True))
    _market(conn, 19001, "platinum", 246_831, 150, 1)  # demande 150 t pour 192 t de soute : 78 % de la boucle
    partial = engine.evaluate_one(conn, 1900, "Hold", settings, old, now=NOW)
    option = next(o for o in partial.alternatives if o["commodity"] == "platinum")
    assert option["usable"] and abs(option["demand_share"] - 150 / 192) < 1e-6
    assert partial.merits_per_hour_est is not None
    assert hold.merits_per_hour_est is not None
    assert partial.merits_per_hour_est == round(hold.merits_per_hour_est * (150 / 192), 1)
    assert partial.merit_score["demand_share"] == round(150 / 192, 3)
    assert partial.evidence["mining_basket_receipt"]["notes_guard"] == {
        "sale_claim_absent": True,
        "count": len(partial.merit_score.get("notes") or []),
    }
    from emerit import i18n, sheet
    from emerit.app import present

    row = partial.as_row()
    for language in ("fr", "en"):
        lang = i18n.lang(language)
        shown = sheet._score_section(row["merit_score"], activities=row["activity_scores"], candidate=row, lang=lang)
        text = sheet.plain(sheet.render_text(sheet.Document("Synthetic", "", [], [shown])))
        tooltip = present.destination_score_help(row, lang=lang, terms_code=language)
        assert "le reste se vendrait moins cher" not in text + tooltip
        assert "sells here at the displayed price" not in text + tooltip
    _market(conn, 19001, "platinum", 246_831, 50, 0.5)  # sous la moitié de la soute : inutilisable
    weak = engine.evaluate_one(conn, 1900, "Hold", settings, old, now=NOW)
    assert not next(o for o in weak.alternatives if o["commodity"] == "platinum")["usable"]
    assert weak.best_commodity == "gold"
    large = {**loadout, "timestamp": "2026-07-14T15:08:05Z", "CargoCapacity": 10_000}
    for fn, args in ops_from_journal_event(
        large, source="journal", gateway_at=None, settings=settings, enforce_scope=False
    ):
        fn(conn, *args)
    _market(conn, 19001, "platinum", 246_831, 9999, 0.25)
    almost = engine.evaluate_one(conn, 1900, "Hold", settings, old, now=NOW)
    raw_share = next(o for o in almost.alternatives if o["commodity"] == "platinum")["demand_share"]
    assert raw_share == 0.9999 and almost.merit_score["demand_share"] == 1.0
    assert almost.merits_per_hour_est is not None
    assert almost.evidence["mining_basket_receipt"]["notes_guard"]["sale_claim_absent"] is True
    assert "le reste se vendrait moins cher" not in str(almost.merit_score.get("notes"))


def test_read_cargo_ignores_limpets_and_stolen_goods(tmp_path: Path) -> None:
    data = {
        "timestamp": "2026-07-14T15:20:00Z",
        "event": "Cargo",
        "Vessel": "Ship",
        "Count": 236,
        "Inventory": [
            {"Name": "drones", "Name_Localised": "Drone", "Count": 150, "Stolen": 0},
            {"Name": "platinum", "Count": 52, "Stolen": 0},
            {"Name": "gold", "Count": 31, "Stolen": 0},
            {"Name": "gold", "Count": 3, "Stolen": 3},
        ],
    }
    assert parse_cargo(data) == {"platinum": 52, "gold": 31}
    assert parse_cargo({**data, "Vessel": "SRV"}) is None
    path = tmp_path / "Cargo.json"
    path.write_text("﻿" + json.dumps(data), encoding="utf-8")
    assert read_cargo(path) == {"platinum": 52, "gold": 31}
    assert read_cargo(tmp_path / "absent.json") is None
    path.write_text("{ tronqué", encoding="utf-8")
    assert read_cargo(path) is None


def test_sale_plan_picks_the_best_station_per_commodity(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 1901, "Split", "Zemina Torval", "Exploited")
    _station(conn, 19011, 1901, "Split Outpost", "M")
    _station(conn, 19012, 1901, "Split Hub", "L")
    _market(conn, 19011, "platinum", 246_831, 279, 2)
    _market(conn, 19011, "gold", 51_300, 1, 2)
    _market(conn, 19012, "platinum", 195_900, 0, 2)
    _market(conn, 19012, "gold", 62_647, 4920, 2)
    candidate = engine.evaluate_one(conn, 1901, "Split", settings, RULES, now=NOW)
    plan = engine.sale_plan(conn, 1901, {"platinum": 52, "gold": 31, "indite": 29}, settings, RULES, candidate, NOW)
    items = {item["commodity"]: item for item in plan["items"]}
    assert items["platinum"]["best"]["station"] == "Split Outpost" and items["platinum"]["best"]["sellable"] == 52
    assert items["platinum"]["best"]["merits"] == int(
        0.5076 * 246_831 * 52 / 1000 * 1.15
    )  # 10 841 avec la loi des règles
    assert items["gold"]["best"]["station"] == "Split Hub" and items["gold"]["leftover"] == 0
    assert items["indite"]["best"] is None and items["indite"]["leftover"] == 29
    assert plan["stations"] == ["Split Hub", "Split Outpost"] and plan["total_tons"] == 112
    assert plan["total_merits"] == items["platinum"]["best"]["merits"] + items["gold"]["best"]["merits"]
    # le plan de vente, ligne par ligne : l'infobulle de « Vendre : … » dans le bandeau de l'écran Ici
    sale = present.sale_summary(plan)
    assert sale is not None
    labels = sale["tip"].splitlines()
    assert labels[0].startswith(f"{conftest.commodity('platinum')} 52 t → Split Outpost (M, 38 sl)")
    assert "aucun acheteur accessible" in labels[2] and labels[-1].startswith("total ≈")
    assert "2 stations" in labels[-1]

    # A later quoted bid still covers the load when the source did not report demand.
    repo.record_market_observations(
        conn, 19012, _ago(1), None, "ardent", [MarketItem("gold", 62_647, 0, None, 0)], None
    )
    updated = engine.sale_plan(conn, 1901, {"gold": 31}, settings, RULES, candidate, NOW)
    offer = updated["items"][0]["best"]
    assert offer["station"] == "Split Hub" and offer["demand"] is None
    assert offer["sellable"] == 31 and offer["merits"] == items["gold"]["best"]["merits"]


def test_control_points_floor_each_contribution_before_accumulating() -> None:
    assert RULES.merits_per_control_point == 4.6
    assert RULES.control_points(12_367) == 2688
    assert RULES.control_points(17_634) == 3833
    assert RULES.control_points(12_367) + RULES.control_points(17_634) == 6521
    assert RULES.control_points(11_408) == 2480
    assert RULES.control_points(0) is None and RULES.control_points(None) is None
    assert round(350_000 * RULES.merits_per_control_point / 1e6, 2) == 1.61


def test_focused_system_bonus_is_recorded_and_removed_from_the_law(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Un système ciblé paie le bonus « Focused Undermining » : le score le compte, le calibrage le retire.

    Sans cela, une vente faite dans un système ciblé gonflerait la loi apprise et tous les autres systèmes
    paraîtraient décevants.
    """
    from emerit.powerplay import parse_timestamp

    _system(conn, 2400, "Ciblé", "Zemina Torval", "Exploited", 30.0)
    _ring(conn, 2400, "Ciblé", 5, "Ciblé 2", [("Ciblé 2 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 2400, "Ciblé", 6, "Ciblé 2 A Ring", {"platinum": 1}, _ago(3), "eddn")
    _station(conn, 24001, 2400, "Ciblé Port", "L")
    _market(conn, 24001, "platinum", 200000, 3000, 2)
    plain = engine.evaluate_one(conn, 2400, "Ciblé", settings, RULES, now=NOW)
    assert plain.focused is None and plain.bonus == 0.15  # ciblage non relevé : seul le bonus général
    # relevé du panneau : système ciblé aujourd'hui (le jour du jeu, D185)
    day = RULES.focus.day(NOW)
    repo.set_system_focus(conn, 2400, "Ciblé", day, True, _ago(0.1))
    focused = engine.evaluate_one(conn, 2400, "Ciblé", settings, RULES, now=NOW)
    assert focused.focused is True and abs(focused.bonus - 0.40) < 1e-9
    assert focused.as_row()["focused"] is True
    # la fiche le dit dans son fait « Activité »
    doc = sheet.document(sheet.build(conn, focused, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    assert "⌖ cible Powerplay de ta puissance aujourd'hui, relevée par toi" in dict(doc.facts)["Effet"]
    # et le calibrage retire ce bonus de ce qu'il observe : 3 ventes conformes à la loi, bonus ciblé compris
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at,"
        " arrival_event, cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (80, 2400, 'Ciblé', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 80, 80)",
        (_ago(3), _ago(2)),
    )
    sold_at = NOW.isoformat().replace("+00:00", "Z")
    assert RULES.focus.day(parse_timestamp(sold_at)) == day
    for sale_id, total in enumerate((10_000_000, 20_000_000, 30_000_000), start=80):
        conn.execute(
            "INSERT INTO sales (sale_id, event_id, visit_id, sold_at, station_type, station_name, commodity, tons,"
            " sell_price, total_sale, mined, merits, system_address, star_system, controlling_power,"
            " powerplay_state, pp_activity, rule_expects) VALUES (?, ?, 80, ?, 'Coriolis', 'Ciblé Port',"
            " 'platinum', 100, ?, ?, 1, ?, 2400, 'Ciblé', 'Zemina Torval', 'Exploited', 'undermining', 1)",
            (sale_id, sale_id, sold_at, total // 100, total, int(0.5076 * total / 1000 * 1.40)),
        )
    calibration = score.calibrate(conn, RULES, power=settings.power)
    # le bonus ciblé (+40 % au total) est retiré, et la vulnérabilité de Zemina Torval (×1,5) aussi : ce que le
    # système paie est celui d'une puissance non vulnérable, 0,5076 / 1,5 = 0,3384, la moitié de la loi du niveau sans
    # pénalité. Sans vente sous un relevé Standard/Standard, la loi reste celle du fichier de règles : ces ventes ne
    # donnent que le rendement du système, rapporté à elle
    assert calibration.merits_coefficient is None and calibration.system_samples == {2400: 3}
    assert abs(calibration.system_ratios[2400] - 0.5) < 0.002
    repo.set_system_focus(conn, 2400, "Ciblé", day, None, _ago(0.1))
    blind = score.calibrate(conn, RULES, power=settings.power)
    assert abs(blind.system_ratios[2400] - 0.5 * 1.40 / 1.15) < 0.002  # sans le relevé, le rendement est gonflé


def test_ore_taken_back_from_a_carrier_pays_nothing(settings: Settings) -> None:
    """Track a transferred batch separately from ore sold directly in its extraction system."""
    events = [
        _ev("22:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev(
            "22:00:10",
            "Location",
            Docked=False,
            StarSystem="Riche",
            SystemAddress=1010,
            StarPos=[5.0, 0.0, 0.0],
            ControllingPower="Nakato Kaine",
            Powers=["Nakato Kaine"],
            PowerplayState="Fortified",
        ),
        _ev("22:05:00", "MiningRefined", Type="platinum"),
        _ev("22:06:00", "MiningRefined", Type="platinum"),
        # dépôt sur le carrier, puis reprise : c'est la reprise qui compte
        _ev("22:10:00", "CargoTransfer", Transfers=[{"Type": "platinum", "Count": 73, "Direction": "tocarrier"}]),
        _ev("22:12:00", "CargoTransfer", Transfers=[{"Type": "platinum", "Count": 73, "Direction": "toship"}]),
        _ev(
            "22:15:00",
            "Docked",
            StationName="Sample Hub",
            StationType="Coriolis",
            MarketID=900,
            StarSystem="Riche",
            SystemAddress=1010,
        ),
        _ev(
            "22:15:30",
            "MarketSell",
            MarketID=900,
            Type="platinum",
            Count=73,
            SellPrice=252_250,
            TotalSale=18_414_250,
            AvgPricePaid=0,
        ),
        _ev("22:30:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-17T220000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        row = dict(conn.execute("SELECT * FROM sales WHERE tons = 73").fetchone())
        assert row["from_carrier"] == 1 and row["rule_expects"] == 0 and row["mined_here"] == 1
        assert sheet.sale_control(row) == "repris du porte-vaisseaux, aucun mérite attendu"
        # si le jeu payait quand même, la ligne le dirait au lieu de se taire
        assert sheet.sale_control({**row, "merits": 7600}) == "repris du porte-vaisseaux, règle infirmée"
    finally:
        conn.close()
    assert RULES.mining_rules.carrier_transfer_keeps_merits is False


def test_ore_refined_at_the_station_pays_nothing(settings: Settings) -> None:
    """Exclude dockside refinery output while allowing a later, independently mined load."""
    ring = {"BodyType": "PlanetaryRing", "Body": "Demo Vale 8 A Ring", "BodyID": 12, "StarSystem": "Demo Vale"}
    station = {
        "StationName": "Sample Platform",
        "StationType": "Coriolis",
        "MarketID": 950,
        "StarSystem": "Demo Vale",
        "SystemAddress": 1020,
    }

    def sell(stamp: str, commodity: str, count: int, price: int) -> dict:
        return _ev(
            stamp,
            "MarketSell",
            MarketID=950,
            Type=commodity,
            Count=count,
            SellPrice=price,
            TotalSale=count * price,
            AvgPricePaid=0,
        )

    running = [0]

    def merits(stamp: str, gained: int) -> dict:
        running[0] += gained  # le jeu écrit un total qui court, pas le gain répété
        return _ev(stamp, "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=gained, TotalMerits=running[0])

    events = [
        _ev("20:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev(
            "20:00:10",
            "Location",
            Docked=False,
            StarSystem="Demo Vale",
            SystemAddress=1020,
            StarPos=[3.0, 0.0, 0.0],
            ControllingPower="Nakato Kaine",
            Powers=["Nakato Kaine"],
            PowerplayState="Fortified",
        ),
        _ev("20:04:00", "SupercruiseExit", **ring),
        _ev("20:05:00", "MiningRefined", Type="$platinum_name;"),
        _ev("20:06:00", "MiningRefined", Type="$osmium_name;"),
        _ev("20:10:00", "SupercruiseEntry", StarSystem="Demo Vale"),
        _ev("20:20:00", "Docked", **station),
        sell("20:20:10", "osmium", 3, 200_000),
        # la vente d'osmium fait de la place : trois bacs pleins de platine se vident à quai
        _ev("20:20:11", "MiningRefined", Type="$platinum_name;"),
        _ev("20:20:11", "MiningRefined", Type="$platinum_name;"),
        _ev("20:20:11", "MiningRefined", Type="$platinum_name;"),
        merits("20:20:12", 330),
        sell("20:20:20", "platinum", 120, 250_000),  # dont les trois tonnes sorties à quai
        _ev("20:20:21", "MiningRefined", Type="$platinum_name;"),
        _ev("20:20:21", "MiningRefined", Type="$platinum_name;"),
        _ev("20:20:21", "MiningRefined", Type="$platinum_name;"),
        _ev("20:20:21", "MiningRefined", Type="$platinum_name;"),
        _ev("20:20:21", "MiningRefined", Type="$platinum_name;"),
        merits("20:20:22", 16_700),
        sell("20:20:30", "platinum", 5, 250_000),  # le reliquat, vendu seul : rien
        _ev("20:21:00", "Undocked", **station),
        _ev("20:21:30", "SupercruiseEntry", StarSystem="Demo Vale"),
        _ev("20:24:00", "SupercruiseExit", **ring),
        _ev("20:25:00", "MiningRefined", Type="$platinum_name;"),
        _ev("20:35:00", "SupercruiseEntry", StarSystem="Demo Vale"),
        _ev("20:40:00", "Docked", **station),
        # la cale suivante, vingt minutes après la vente payée : elle paie
        sell("20:40:10", "platinum", 120, 250_000),
        merits("20:40:11", 16_200),
        _ev("20:40:12", "MiningRefined", Type="$platinum_name;"),
        _ev("20:40:12", "MiningRefined", Type="$platinum_name;"),
        _ev("20:40:12", "MiningRefined", Type="$platinum_name;"),
        _ev("20:40:12", "MiningRefined", Type="$platinum_name;"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-17T200000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        osmium, mixed, leftover, next_load = [dict(r) for r in conn.execute("SELECT * FROM sales ORDER BY sold_at")]
        assert osmium["merits"] == 330 and osmium["quay_tons"] == 0
        # Only the 117 tons refined in space are eligible at the median of three synthetic sales.
        law = RULES.score.merits_coefficient * 30_000 * 1.15
        assert mixed["quay_tons"] == 3 and mixed["merits"] == 16_700 and mixed["rule_expects"] == 1
        fit = score.fit_law(conn, RULES, power=settings.power)
        assert fit.state_ratios[(1020, "Fortified")] == (pytest.approx(330 / 600 / 1.15 / 0.6768, abs=1e-5), 3)
        assert abs(mixed["expected_merits"] - 330 / 600_000 * 250_000 * 117) < 2.0
        assert mixed["expected_merits"] < law * 117 / 120 * 0.75
        assert sheet.sale_control(mixed) == "+4% vs attendu, 3 t sorties à quai"
        # le reliquat seul : aucun mérite attendu, et la ligne le dirait si le jeu en payait quand même
        assert leftover["quay_tons"] == 5 and leftover["rule_expects"] == 0 and leftover["merits"] is None
        assert sheet.sale_control(leftover) == "sorti de la raffinerie à quai, aucun mérite attendu"
        assert sheet.sale_control({**leftover, "merits": 700}) == "sorti de la raffinerie à quai, règle infirmée"
        assert present.sale_check(leftover)[1] == "reliquat sorti de la raffinerie à quai, aucun mérite attendu"
        # vingt minutes après la vente payée, la cale suivante paie : pas de délai de revente
        assert next_load["quay_tons"] == 0 and next_load["rule_expects"] == 1 and next_load["merits"] == 16_200
        # le reliquat de la dernière vente est encore en soute : le guide le dit, à hauteur de ce que tu portes
        assert trials.quay_cargo(conn) == {"platinum": 4}
        fact = present.quay_fact(trials.quay_cargo(conn), {"platinum": 4, "drones": 12})
        assert fact.startswith(f"{conftest.commodity('platinum')} : 4 t sorties de la raffinerie à quai, sans mérite.")
        assert "2 t sorties" in present.quay_fact({"platinum": 4}, {"platinum": 2})
        assert present.quay_fact({"platinum": 4}, {"osmium": 5}) is None  # rien de ce qui est en soute
    finally:
        conn.close()
    assert RULES.mining_rules.station_refined_keeps_merits is False


def test_ore_refined_while_the_hold_is_full_pays_nothing(settings: Settings) -> None:
    """Identify ore released from a full refinery when a limpet frees space in the hold."""
    ring = {"BodyType": "PlanetaryRing", "Body": "Demo Vale 8 A Ring", "BodyID": 12, "StarSystem": "Demo Vale"}
    station = {
        "StationName": "Sample Platform",
        "StationType": "Coriolis",
        "MarketID": 950,
        "StarSystem": "Demo Vale",
        "SystemAddress": 1020,
    }
    refined = {"Type": "$platinum_name;"}
    events = [
        _ev("20:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev("20:00:05", "Loadout", Ship="lakonminer", CargoCapacity=10, Modules=[]),
        _ev(
            "20:00:10",
            "Location",
            Docked=False,
            StarSystem="Demo Vale",
            SystemAddress=1020,
            StarPos=[3.0, 0.0, 0.0],
            ControllingPower="Nakato Kaine",
            Powers=["Nakato Kaine"],
            PowerplayState="Fortified",
        ),
        _ev("20:00:20", "Cargo", Vessel="Ship", Count=6),  # six drones
        _ev("20:04:00", "SupercruiseExit", **ring),
        _ev("20:05:00", "MiningRefined", **refined),
        _ev("20:05:10", "MiningRefined", **refined),
        _ev("20:05:20", "MiningRefined", **refined),
        _ev("20:05:30", "MiningRefined", **refined),  # soute pleine : 6 drones et 4 t de platine
        _ev("20:05:31", "Cargo", Vessel="Ship", Count=10),
        # un collecteur lancé soute pleine : la raffinerie rend aussitôt une tonne traitée en attendant
        _ev("20:06:00", "LaunchDrone", Type="Collection"),
        _ev("20:06:00", "MiningRefined", **refined),
        # trois drones largués soute pleine : deux tonnes en attente sortent dans la seconde
        _ev("20:07:00", "EjectCargo", Type="drones", Count=3, Abandoned=False),
        _ev("20:07:01", "MiningRefined", **refined),
        _ev("20:07:01", "MiningRefined", **refined),
        _ev("20:07:30", "MiningRefined", **refined),  # une tonne fraîche, bien après : payée
        _ev("20:08:00", "SupercruiseEntry", StarSystem="Demo Vale"),
        _ev("20:10:00", "Docked", **station),
        _ev(
            "20:10:10",
            "MarketSell",
            MarketID=950,
            Type="platinum",
            Count=8,
            SellPrice=250_000,
            TotalSale=2_000_000,
            AvgPricePaid=0,
        ),
        _ev("20:10:11", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=486, TotalMerits=486),
        _ev("20:10:12", "Cargo", Vessel="Ship", Count=2),
        # boucle suivante, pas encore vendue : ce qui sort après soute pleine reste en soute, le guide le dit
        _ev("20:20:00", "Undocked", **station),
        _ev("20:21:00", "SupercruiseExit", **ring),
        *[_ev(f"20:22:{second:02d}", "MiningRefined", **refined) for second in range(8)],
        _ev("20:22:10", "Cargo", Vessel="Ship", Count=10),
        _ev("20:23:00", "LaunchDrone", Type="Prospector"),
        _ev("20:23:00", "MiningRefined", **refined),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-17T200000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        sale = dict(conn.execute("SELECT * FROM sales").fetchone())
        # trois des huit tonnes sont sorties de l'attente de la raffinerie : seules les cinq autres paient. Nakato
        # Kaine : loi de base, sans vulnérabilité, au niveau sans pénalité ; ce système en paie la moitié, et c'est sur
        # les cinq tonnes payées que ce rendement se mesure (sur les huit, il tomberait à 0,31)
        law = RULES.score.merits_coefficient * 2_000 * 1.15
        assert sale["backlog_tons"] == 3 and sale["quay_tons"] == 0 and sale["rule_expects"] == 1
        fit = score.fit_law(conn, RULES, power=settings.power)
        assert fit.state_ratios[(1020, "Fortified")] == (pytest.approx(486 / (law * 5 / 8), abs=1e-5), 1)
        # les mérites attendus portent ce rendement : la vente qui le mesure s'attend elle-même, au mérite près
        assert abs(sale["expected_merits"] - 486) <= 1.0 and sale["merits"] == 486
        assert sheet.sale_control(sale) == "+0% vs attendu, ≈ 3 t rendues après soute pleine"
        summary = trials.summarize(conn, 1020).as_dict()
        assert summary["backlog_tons"] == 3 and abs(summary["control_ratio"] - 1.0) < 0.01
        assert ["Sans mérite", "≈ 3 t rendues par la raffinerie après soute pleine"] in sheet._trials_rows(
            summary, RULES
        )
        # la tonne rendue au lancement du prospecteur est encore en soute
        assert trials.backlog_cargo(conn) == {"platinum": 1}
    finally:
        conn.close()
    assert RULES.mining_rules.full_hold_refined_keeps_merits is False
    assert RULES.verification.refinery_backlog_seconds == 1.0
