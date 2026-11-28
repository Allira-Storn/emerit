# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from emerit.config import Settings
from emerit.net import HttpError
from emerit.rules import load_rules
from emerit.sources import ardent, community, spansh
from emerit.storage import repo

RULES = load_rules()


class FakeClient:
    def __init__(
        self,
        texts: dict[str, str] | None = None,
        jsons: dict[str, Any] | None = None,
        blobs: dict[str, bytes] | None = None,
    ) -> None:
        self.texts = texts or {}
        self.jsons = jsons or {}
        self.blobs = blobs or {}
        self.calls: list[str] = []

    def get_bytes(self, url: str) -> bytes:
        self.calls.append(url)
        return self.blobs[url]

    def get_text(self, url: str) -> str:
        self.calls.append(url)
        return self.texts[url]

    def get_json(self, url: str) -> Any:
        self.calls.append(url)
        value = self.jsons[url]
        if isinstance(value, Exception):
            raise value
        return value


def _elitemining_db(rows: list[tuple[Any, ...]]) -> bytes:
    """Base d'installation d'EliteMining réduite à sa table de hotspots, sérialisée en octets."""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE hotspot_data (id INTEGER PRIMARY KEY, system_name TEXT, body_name TEXT, material_name TEXT,"
        " hotspot_count INTEGER, scan_date TEXT, overlap_tag TEXT, res_tag TEXT)"
    )
    conn.executemany(
        "INSERT INTO hotspot_data (system_name, body_name, material_name, hotspot_count, scan_date, overlap_tag,"
        " res_tag) VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    data = conn.serialize()
    conn.close()
    return data


ELITEMINING_DB_ROWS = [
    ("LHS 3388", "2 A Ring", "Platinum", 2, "2026-07-01T00:00:00Z", None, "Hazardous, Normal"),
    ("Latjal", "6 B Ring", "Low Temperature Diamonds", 1, "2025-10-01", "2x", "High"),
    ("Nowhere", "1 A Ring", "Tritium", 1, "2025-10-01", "3x", None),  # sans RES : ignoré
]


def test_elitemining_database_gives_res_per_ring() -> None:
    records = community.parse_elitemining_db(_elitemining_db(ELITEMINING_DB_ROWS), RULES)
    assert [(r.system_name, r.ring_name, r.material, r.res_level, r.overlap, r.note) for r in records] == [
        ("LHS 3388", "2 A Ring", "platinum", "res_hazardous", "", "2 hotspot(s), relevé 2026-07-01"),
        ("LHS 3388", "2 A Ring", "platinum", "res", "", "2 hotspot(s), relevé 2026-07-01"),
        ("Latjal", "6 B Ring", "lowtemperaturediamond", "res_high", "2x", "1 hotspot(s), relevé 2025-10-01"),
    ]
    assert community.sources_signature().endswith(",elitemining_db")


def test_community_parsers() -> None:
    res = community.parse_elitemining_res(
        "System,Body,Material,RES\nLHS 3388,2 A Ring,Platinum,Hazardous\nLatjal,6 B Ring,Low Temperature Diamonds,High\n",
        RULES,
    )
    assert [(r.system_name, r.ring_name, r.material, r.res_level) for r in res] == [
        ("LHS 3388", "2 A Ring", "platinum", "res_hazardous"),
        ("Latjal", "6 B Ring", "lowtemperaturediamond", "res_high"),
    ]
    overlaps = community.parse_elitemining_overlaps(
        "System,Body,Material,Overlap\nMiwodigi,4 A Ring,Tritium,3x\n", RULES
    )
    assert overlaps[0].overlap == "3x" and overlaps[0].material == "tritium" and overlaps[0].res_level == ""
    edpm = community.parse_edpm_res(
        "System,Ring,HS,ls,RES/Pt HS?,Pt %,Mapped?,,For edtools list,,,,For reddit table\n"
        'Macua,2 A Ring,2,"1,346",Haz @60%,20.76,zipped,,x,,,,y\nHR 6421,4 A Ring,1,"1,746",Haz x2 @50%,,,,x,,,,y\n'
        "Quelconque,1 A Ring,1,500,reg 30%,,,,x,,,,y\n",
        RULES,
    )
    assert [(r.system_name, r.res_level) for r in edpm] == [
        ("Macua", "res_hazardous"),
        ("HR 6421", "res_hazardous"),
        ("Quelconque", ""),
    ]
    assert "1,346 sl" in edpm[0].note and "Pt 20.76 %" in edpm[0].note
    high = community.parse_edpm_high_yield(
        "Dist,Name,Ring,Percentage,Comment\n44.60,HR 8514,5 A Ring,20.86,\n102.07,Omicron Capricorni B,B 1 A Ring,19.26,ovr\n",
        RULES,
    )
    assert high[1].system_name == "Omicron Capricorni B" and "ovr" in high[1].note and high[0].material == "platinum"


def test_import_sites_stores_and_resolves(conn: sqlite3.Connection, settings: Settings) -> None:
    urls = {source: url for source, url, _ in community.SOURCES}
    texts = {
        urls["elitemining_res"]: "System,Body,Material,RES\nLHS 3388,2 A Ring,Platinum,Hazardous\n",
        urls["elitemining_overlaps"]: "System,Body,Material,Overlap\n",
        urls[
            "edpm_res"
        ]: 'System,Ring,HS,ls,RES/Pt HS?,Pt %,Mapped?\nLHS 3388,2 A Ring,1,"2,319",Haz @ center,16.45,\n',
        urls["edpm_high_yield"]: "Dist,Name,Ring,Percentage,Comment\n44.60,HR 8514,5 A Ring,20.86,\n",
    }
    jsons = {
        "https://api.ardent-insight.com/v2/system/name/HR%208514": {
            "systemAddress": 123,
            "systemName": "HR 8514",
            "systemX": 1.0,
            "systemY": 2.0,
            "systemZ": 3.0,
            "updatedAt": "2023-04-29T21:58:50.000Z",
        },
    }
    repo.upsert_system(conn, 1732985787106, "LHS 3388", 0.0, 0.0, 0.0, "2026-09-14T00:00:00Z")
    blobs = {url: _elitemining_db(ELITEMINING_DB_ROWS[:1]) for _source, url, _parser in community.BINARY_SOURCES}
    client = FakeClient(texts, jsons, blobs)
    counts = community.import_sites(conn, client, settings, RULES)  # type: ignore[arg-type]
    assert counts["elitemining_res"] == 1 and counts["edpm_res"] == 1 and counts["edpm_high_yield"] == 1
    assert counts["elitemining_db"] == 2 and counts["lookups"] == 1 and counts["unresolved"] == 0
    rows = conn.execute(
        "SELECT source, system_name, system_address, res_level FROM site_catalog ORDER BY source, res_level"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("edpm_high_yield", "HR 8514", 123, ""),
        ("edpm_res", "LHS 3388", 1732985787106, "res_hazardous"),
        ("elitemining_db", "LHS 3388", 1732985787106, "res"),
        ("elitemining_db", "LHS 3388", 1732985787106, "res_hazardous"),
        ("elitemining_res", "LHS 3388", 1732985787106, "res_hazardous"),
    ]
    assert conn.execute("SELECT name FROM systems WHERE system_address = 123").fetchone()[0] == "HR 8514"
    # ré-import identique : pas de doublon
    community.import_sites(conn, FakeClient(texts, jsons, blobs), settings, RULES, resolve=False)  # type: ignore[arg-type]
    assert conn.execute("SELECT COUNT(*) FROM site_catalog").fetchone()[0] == 5


def test_invalid_site_rolls_back_its_source_batch(conn, settings, monkeypatch):
    conn.autocommit = True
    source = community.SOURCES[0]
    monkeypatch.setattr(community, "SOURCES", (source,))
    monkeypatch.setattr(community, "BINARY_SOURCES", ())
    client = FakeClient(
        texts={source[1]: "System,Body,Material,RES\nFirst,A,Platinum,Hazardous\nSecond,B,Platinum,Hazardous\n"}
    )
    store_site = repo.upsert_site

    def interrupted(writer, **values):
        if values["system_name"] == "Second":
            raise ValueError("interrupted site")
        store_site(writer, **values)

    monkeypatch.setattr(repo, "upsert_site", interrupted)
    with pytest.raises(ValueError, match="interrupted site"):
        community.import_sites(conn, client, settings, RULES)
    assert not conn.in_transaction and conn.execute("SELECT COUNT(*) FROM site_catalog").fetchone()[0] == 0


def test_ardent_rows_become_stations_markets_and_observations(conn: sqlite3.Connection, settings: Settings) -> None:
    base = {
        "systemAddress": 2282942894778,
        "systemName": "HIP 28122",
        "systemX": 10.0,
        "systemY": 20.0,
        "systemZ": 30.0,
        "distance": 30,
        "buyPrice": 0,
        "stock": 0,
        "stockBracket": 0,
        "meanPrice": 55505,
    }
    rows = [
        {
            **base,
            "marketId": 1,
            "stationName": "Henry Terminal",
            "stationType": "Outpost",
            "maxLandingPadSize": 2,
            "distanceToArrival": 38.06,
            "commodityName": "platinum",
            "sellPrice": 57520,
            "demand": 2742,
            "demandBracket": 2,
            "updatedAt": "2026-09-14T17:08:30.000Z",
        },
        {
            **base,
            "marketId": 1,
            "stationName": "Henry Terminal",
            "stationType": "Outpost",
            "maxLandingPadSize": 2,
            "distanceToArrival": 38.06,
            "commodityName": "painite",
            "sellPrice": 54143,
            "demand": 1230,
            "demandBracket": 1,
            "updatedAt": "2026-09-14T17:08:30.000Z",
        },
        {
            **base,
            "marketId": 2,
            "stationName": "Stronghold Carrier",
            "stationType": "StrongholdCarrier",
            "maxLandingPadSize": 3,
            "distanceToArrival": 405.5,
            "commodityName": "platinum",
            "sellPrice": 60789,
            "demand": 405,
            "demandBracket": 1,
            "updatedAt": "2026-09-04T19:07:35.000Z",
        },
        {
            **base,
            "marketId": 3,
            "stationName": "K7T-9XZ",
            "stationType": "FleetCarrier",
            "maxLandingPadSize": 3,
            "distanceToArrival": 0,
            "commodityName": "platinum",
            "sellPrice": 1,
            "demand": 1,
            "demandBracket": 1,
            "updatedAt": "2026-09-14T17:08:30.000Z",
        },
    ]
    repo.apply_many(conn, ardent.rows_to_ops(rows, settings))
    stations = {r["market_id"]: r for r in conn.execute("SELECT * FROM stations").fetchall()}
    assert (
        stations[1]["max_pad"] == "M"
        and stations[1]["is_stronghold_carrier"] == 0
        and stations[1]["last_source"] == "ardent"
    )
    assert stations[2]["max_pad"] == "L" and stations[2]["is_stronghold_carrier"] == 1
    assert stations[3]["is_carrier"] == 1
    observations = conn.execute(
        "SELECT market_id, commodity, sell_price, source FROM market_observations ORDER BY market_id, commodity"
    ).fetchall()
    assert [tuple(r) for r in observations] == [
        (1, "painite", 54143, "ardent"),
        (1, "platinum", 57520, "ardent"),
        (2, "platinum", 60789, "ardent"),
        (3, "platinum", 1, "ardent"),
    ]
    system = conn.execute("SELECT name, x, last_seen_at FROM systems WHERE system_address = 2282942894778").fetchone()
    assert tuple(system) == ("HIP 28122", 10.0, "2026-09-14T17:08:30Z")


def test_spansh_system_record_ops(conn: sqlite3.Connection, settings: Settings) -> None:
    record = {
        "id64": 11665802143169,
        "name": "Chnouk",
        "x": 1.0,
        "y": 2.0,
        "z": 3.0,
        "updated_at": "2026-09-14T19:34:36Z",
        "controlling_power": "Jerome Archer",
        "power": ["Yuri Grom", "Zemina Torval", "Jerome Archer"],
        "power_state": "Stronghold",
        "power_state_control_progress": 0.26,
        "power_state_reinforcement": 475,
        "power_state_undermining": 3132,
        "stations": [
            {
                "market_id": 10,
                "name": "Van Scyoc Horizons",
                "type": "Coriolis Starport",
                "small_pads": 17,
                "medium_pads": 18,
                "large_pads": 9,
                "distance_to_arrival": 477.0,
            },
            {
                "market_id": 11,
                "name": "K7T-9XZ",
                "type": "Drake-Class Carrier",
                "small_pads": 4,
                "medium_pads": 4,
                "large_pads": 8,
                "distance_to_arrival": 0.0,
            },
            {
                "market_id": 12,
                "name": "Stronghold Carrier",
                "type": "Planetary Outpost",
                "small_pads": 4,
                "medium_pads": 4,
                "large_pads": 2,
                "distance_to_arrival": 449.6,
            },
        ],
    }
    repo.apply_many(conn, spansh.system_record_ops(record, settings))
    system = conn.execute(
        "SELECT controlling_power, powerplay_state, pp_source, powers, undermining FROM systems"
    ).fetchone()
    assert tuple(system) == (
        "Jerome Archer",
        "Stronghold",
        "spansh",
        '["Jerome Archer","Yuri Grom","Zemina Torval"]',
        3132,
    )
    stations = {r["market_id"]: r for r in conn.execute("SELECT * FROM stations").fetchall()}
    assert set(stations) == {10, 12}
    assert stations[10]["max_pad"] == "L" and json.loads(stations[10]["landing_pads"]) == {
        "Small": 17,
        "Medium": 18,
        "Large": 9,
    }
    assert stations[12]["is_stronghold_carrier"] == 1
    # une fiche Spansh plus ancienne qu'une observation EDDN n'écrase pas l'état courant
    older = {**record, "updated_at": "2026-09-13T00:00:00Z", "power_state": "Fortified"}
    repo.apply_many(conn, spansh.system_record_ops(older, settings))
    assert conn.execute("SELECT powerplay_state FROM systems").fetchone()[0] == "Stronghold"
    assert conn.execute("SELECT change_kind FROM pp_observations ORDER BY obs_id DESC LIMIT 1").fetchone()[0] == "late"


def test_spansh_ring_hotspots_go_to_each_ring(conn: sqlite3.Connection, settings: Settings) -> None:
    """Les hotspots de chaque anneau vont sous le numéro de corps de l'anneau (les neuf bits hauts de son `id64`), comme
    un scan DSS ; jusqu'au 5 octobre 2026 ceux des anneaux A et B d'une planète se cumulaient au corps, et un anneau sans
    relevé héritait de ceux de son voisin. Un anneau sans identifiant se cumule encore au corps ; un cumul d'un import
    précédent disparaît quand tous les anneaux sont relevés un par un. Vérifié sur Eurybia 3 A Ring : 756606195707384522,
    corps 21 de 1458309141194."""
    assert spansh.ring_body_id(756606195707384522, 1458309141194) == 21
    assert spansh.ring_body_id(756606195707384522, 1234) is None and spansh.ring_body_id(None, 1234) is None
    address = 1458309141194
    repo.upsert_ring_signals(
        conn, address, "Eurybia", 20, "Eurybia 3", {"bromellite": 9}, "2026-09-22T01:31:27Z", "spansh"
    )

    def ring(name: str, body: int | None, signals: dict[str, int]) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": name,
            "type": "Icy",
            "signals": {"signals": signals, "updateTime": "2026-08-26T23:20:34Z"},
        }
        if body is not None:
            entry["id64"] = (body << 55) | address
        return entry

    dump = {
        "id64": address,
        "name": "Eurybia",
        "coords": {"x": 51.4, "y": -54.4, "z": -30.5},
        "date": "2026-09-14T19:00:26Z",
        "bodies": [
            {"bodyId": 20, "name": "Eurybia 3", "updateTime": "2026-09-01T00:00:00Z",
             "rings": [ring("Eurybia 3 A Ring", 21, {"Bromellite": 2, "LowTemperatureDiamond": 4}),
                       ring("Eurybia 3 B Ring", 22, {"Tritium": 1})]},
            {"bodyId": 7, "name": "Eurybia 2", "updateTime": "2026-09-01T00:00:00Z",
             "rings": [ring("Eurybia 2 A Ring", None, {"Tritium": 2})]},
        ],
    }  # fmt: skip
    repo.apply_many(conn, spansh.dump_ops(dump, settings))
    rows = {
        r["body_id"]: (r["body_name"], json.loads(r["signals"]))
        for r in conn.execute(
            "SELECT body_id, body_name, signals FROM ring_signals WHERE system_address = ?", (address,)
        )
    }
    assert rows[21] == ("Eurybia 3 A Ring", {"bromellite": 2, "lowtemperaturediamond": 4})
    assert rows[22] == ("Eurybia 3 B Ring", {"tritium": 1})
    assert 20 not in rows  # le cumul au corps de l'import précédent ne prête plus rien au voisin
    assert rows[7] == ("Eurybia 2", {"tritium": 2})  # sans identifiant d'anneau : au corps, comme avant
    from emerit.ring_hotspots import read

    _, records = read(conn, address, "Eurybia")
    assert records["3 a"]["scope"] == "ring" and records["3 a"]["coverage"] == "partial"
    assert records["2"]["scope"] == "body" and records["2"]["coverage"] == "partial"


def test_spansh_dump_ops(conn: sqlite3.Connection, settings: Settings) -> None:
    dump = {
        "id64": 2282942894778,
        "name": "HIP 28122",
        "coords": {"x": 1.0, "y": 2.0, "z": 3.0},
        "date": "2026-09-14T19:00:26Z",
        "controllingPower": "Li Yong-Rui",
        "powerState": "Stronghold",
        "powers": ["Li Yong-Rui"],
        "powerStateControlProgress": 0.56,
        "powerStateReinforcement": 3993,
        "powerStateUndermining": 81083,
        "population": 12345678,
        "bodies": [
            {
                "bodyId": 23,
                "name": "HIP 28122 ABC 1",
                "subType": "Class III gas giant",
                "reserveLevel": "Pristine",
                "distanceToArrival": 1701.65,
                "updateTime": "2026-09-01T00:00:00Z",
                "rings": [
                    {
                        "name": "HIP 28122 ABC 1 A Ring",
                        "type": "Metallic",
                        "mass": 1.0e10,
                        "innerRadius": 1.0,
                        "outerRadius": 2.0,
                        "signals": {
                            "signals": {"Platinum": 2, "Rhodplumsite": 1},
                            "updateTime": "2026-09-05T07:37:54Z",
                        },
                    },
                    {"name": "HIP 28122 ABC 1 B Ring", "type": "Rocky", "signals": None},
                ],
                "stations": [
                    {
                        "id": 22,
                        "name": "Henry Terminal",
                        "type": "Outpost",
                        "landingPads": {"large": 0, "medium": 1, "small": 2},
                        "distanceToArrival": 38.06,
                        "market": {
                            "updateTime": "2026-09-14T17:08:30Z",
                            "commodities": [
                                {
                                    "symbol": "Platinum",
                                    "name": "Platinum",
                                    "sellPrice": 57520,
                                    "buyPrice": 0,
                                    "demand": 2742,
                                    "supply": 0,
                                },
                                {
                                    "symbol": "Beer",
                                    "name": "Beer",
                                    "sellPrice": 100,
                                    "buyPrice": 120,
                                    "demand": 0,
                                    "supply": 500,
                                },
                            ],
                        },
                    },
                ],
            },
            {"bodyId": 1, "name": "HIP 28122 A", "rings": []},
            {
                "bodyId": 30,
                "name": "HIP 28122 ABC 2 a",
                "type": "Planet",
                "subType": "Rocky body",
                "isLandable": True,
                "gravity": 0.28,
                "distanceToArrival": 1750.2,
                "updateTime": "2026-09-02T00:00:00Z",
            },
        ],
        "stations": [
            {
                "id": 21,
                "name": "Kaku Ring",
                "type": "Ocellus Starport",
                "landingPads": {"large": 9, "medium": 18, "small": 17},
                "distanceToArrival": 2943.1,
                "market": {
                    "updateTime": "2026-09-05T08:23:10Z",
                    "commodities": [
                        {"symbol": "Platinum", "sellPrice": 242589, "buyPrice": 0, "demand": 840, "supply": 0}
                    ],
                },
            },
        ],
    }
    ops = spansh.dump_ops(dump, settings)
    repo.apply_many(conn, ops)
    ring = conn.execute("SELECT reserve_level, rings, source FROM body_rings WHERE body_id = 23").fetchone()
    assert (
        ring["reserve_level"] == "Pristine"
        and json.loads(ring["rings"])[0]["class"] == "Metallic"
        and ring["source"] == "spansh"
    )
    hotspots = conn.execute("SELECT signals, observed_at FROM ring_signals WHERE body_id = 23").fetchone()
    assert (
        json.loads(hotspots["signals"]) == {"platinum": 2, "rhodplumsite": 1}
        and hotspots["observed_at"] == "2026-09-05T07:37:54Z"
    )
    stations = {r["station_name"]: r for r in conn.execute("SELECT * FROM stations").fetchall()}
    assert stations["Henry Terminal"]["max_pad"] == "M" and stations["Kaku Ring"]["max_pad"] == "L"
    observations = conn.execute(
        "SELECT market_id, commodity, sell_price, observed_at FROM market_observations ORDER BY market_id"
    ).fetchall()
    assert [tuple(r) for r in observations] == [
        (21, "platinum", 242589, "2026-09-05T08:23:10Z"),
        (22, "platinum", 57520, "2026-09-14T17:08:30Z"),
    ]
    body = conn.execute("SELECT body_class, landable, gravity, source FROM bodies WHERE body_id = 30").fetchone()
    assert tuple(body) == ("rocky", 1, 0.28, "spansh")
    assert conn.execute("SELECT COUNT(*) FROM bodies").fetchone()[0] == 1  # la géante gazeuse sans type est ignorée
    system = conn.execute("SELECT controlling_power, powerplay_state, undermining, pp_source FROM systems").fetchone()
    assert tuple(system) == ("Li Yong-Rui", "Stronghold", 81083, "spansh")
    assert conn.execute("SELECT population FROM systems").fetchone()[0] == 12345678


def test_ardent_system_lookup_handles_404(settings: Settings) -> None:
    from emerit.net import HttpError

    client = FakeClient(jsons={"https://api.ardent-insight.com/v2/system/name/Nulle%20Part": HttpError(404, "absent")})
    assert ardent.system_lookup(client, "Nulle Part") is None  # type: ignore[arg-type]


@pytest.mark.parametrize("apply", [ardent._apply, spansh._apply])
@pytest.mark.parametrize("autocommit", [True, sqlite3.LEGACY_TRANSACTION_CONTROL])
def test_community_batch_preserves_the_callers_transaction_and_commits_its_own(conn, apply, autocommit):
    conn.autocommit = autocommit
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, "synthetic:before-refresh", "preserved")
    with pytest.raises(sqlite3.OperationalError):
        apply(conn, [])
    assert conn.in_transaction and repo.get_meta(conn, "synthetic:before-refresh") == "preserved"
    conn.execute("ROLLBACK")
    apply(conn, [(repo.set_meta, ("synthetic:received", "committed"))])
    assert not conn.in_transaction and repo.get_meta(conn, "synthetic:received") == "committed"

    def fail(_conn):
        raise ValueError("interrupted batch")

    with pytest.raises(ValueError, match="interrupted batch"):
        apply(conn, [(repo.set_meta, ("synthetic:received", "unfinished")), (fail, ())])
    assert not conn.in_transaction and repo.get_meta(conn, "synthetic:received") == "committed"


def test_market_commodities_follow_mining_methods() -> None:
    assert ardent.market_commodities({"laser"}) == ardent.DEFAULT_MARKET_COMMODITIES
    both = ardent.market_commodities({"laser", "planetary"})
    assert both[: len(ardent.DEFAULT_MARKET_COMMODITIES)] == ardent.DEFAULT_MARKET_COMMODITIES
    assert "bastnasite" in both and "helium3" in both and len(both) == len(set(both))


def _galaxy_system(address: int, name: str, x: float, *, station: bool = True) -> dict[str, Any]:
    system: dict[str, Any] = {
        "id64": address,
        "name": name,
        "coords": {"x": x, "y": 0.0, "z": 0.0},
        "date": "2026-09-15T06:00:00Z",
        "controllingPower": "Zemina Torval",
        "powerState": "Fortified",
        "powers": ["Zemina Torval"],
        "population": 250_000 * address,
        "primaryEconomy": "Extraction",
        "secondaryEconomy": "Refinery",
        "security": "Medium",
        "allegiance": "Federation",
        "government": "Corporate",
        "bodyCount": 7,
        "timestamps": {"powerState": "2026-09-15T05:00:00Z", "factions": "2026-09-14T00:00:00Z"},
        "controllingFaction": {
            "name": "Dump Corp",
            "state": "Boom",
            "activeStates": [{"state": "Boom"}, {"state": "Civil Liberty"}],
            "pendingStates": [{"state": "Expansion", "trend": 0.0}],
        },
        "bodies": [
            {
                "bodyId": 2,
                "name": f"{name} 2",
                "type": "Planet",
                "subType": "Rocky body",
                "isLandable": True,
                "gravity": 0.3,
                "distanceToArrival": 500.0,
                "updateTime": "2026-09-01T00:00:00Z",
                "rings": [
                    {
                        "name": f"{name} 2 A Ring",
                        "type": "Metallic",
                        "mass": 1.0e9,
                        "innerRadius": 1.0,
                        "outerRadius": 2.0,
                    }
                ],
                "reserveLevel": "Pristine",
                "signals": {
                    "signals": {"$PlanetaryMiningLocation_Name;": 5, "$SAA_SignalType_Biological;": 2},
                    "updateTime": "2026-09-03T00:00:00Z",
                },
            }
        ],
        "stations": [],
    }
    if station:
        system["stations"] = [
            {
                "id": address * 10,
                "name": f"{name} Dock",
                "type": "Coriolis Starport",
                "landingPads": {"large": 4, "medium": 8, "small": 6},
                "distanceToArrival": 100.0,
                "market": {
                    "updateTime": "2026-09-14T17:00:00Z",
                    "commodities": [
                        {"symbol": "Platinum", "sellPrice": 200000, "buyPrice": 0, "demand": 900, "supply": 0}
                    ],
                },
                "updateTime": "2026-09-14T17:00:00Z",
                "controllingFaction": "Dump Corp",
                "controllingFactionState": "Boom",
                "primaryEconomy": "Industrial",
                "state": "Construction",
            }
        ]
    return system


def test_galaxy_dump_import_keeps_systems_in_radius(
    conn: sqlite3.Connection, settings: Settings, tmp_path: Path
) -> None:
    import gzip
    from datetime import UTC, datetime

    lines = [
        "[",
        json.dumps(_galaxy_system(1, "Near", 10.0)) + ",",
        json.dumps(_galaxy_system(2, "Far", 900.0)) + ",",
        json.dumps({"id64": 3, "name": "NoCoords"}) + ",",
        "not json",
        json.dumps(_galaxy_system(4, "Edge", 100.0)),
        "]",
    ]
    path = tmp_path / "galaxy_populated.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(chr(10).join(lines) + chr(10))
    assert [s["name"] for s in spansh.iter_dump(path)] == ["Near", "Far", "NoCoords", "Edge"]
    seen: list[int] = []
    report = spansh.import_dump(
        conn,
        settings,
        path,
        reference=(0.0, 0.0, 0.0),
        radius_ly=100.0,
        progress=lambda r: seen.append(r.seen),
        batch=1,
    )
    assert (report.seen, report.kept, report.skipped_far, report.skipped_invalid) == (4, 2, 1, 1)
    assert report.ops > 0 and report.finished_at and seen == []
    assert sorted(r[0] for r in conn.execute("SELECT name FROM systems")) == ["Edge", "Near"]
    row = conn.execute("SELECT population, controlling_power FROM systems WHERE system_address = 1").fetchone()
    assert tuple(row) == (250_000, "Zemina Torval")
    faction = conn.execute(
        "SELECT controlling_faction, faction_state, faction_states, economy FROM systems WHERE system_address = 1"
    ).fetchone()
    assert tuple(faction) == ("Dump Corp", "Boom", '["Boom","CivilLiberty"]', "Extraction")
    assert tuple(conn.execute("SELECT faction_state, economy FROM stations WHERE market_id = 10").fetchone()) == (
        "Boom",
        "Industrial",
    )
    assert conn.execute("SELECT status FROM stations WHERE market_id = 10").fetchone()[0] == "Construction"
    details = conn.execute(
        "SELECT security, allegiance, government, secondary_economy, body_count, faction_pending_states,"
        " pp_observed_at, faction_state_at FROM systems WHERE system_address = 1"
    ).fetchone()
    assert tuple(details) == (
        "Medium",
        "Federation",
        "Corporate",
        "Refinery",
        7,
        '["Expansion"]',
        "2026-09-15T05:00:00Z",
        "2026-09-14T00:00:00Z",
    )
    mining = conn.execute(
        "SELECT mining_locations, observed_at FROM bodies WHERE system_address = 1 AND body_id = 2"
    ).fetchone()
    assert tuple(mining) == (5, "2026-09-03T00:00:00Z")
    assert conn.execute("SELECT COUNT(*) FROM body_rings").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM bodies WHERE landable = 1").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 2
    price = conn.execute("SELECT sell_price FROM market_observations WHERE market_id = 10 AND is_latest = 1").fetchone()
    assert price[0] == 200000
    now = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)
    assert repo.enriched_recently(conn, 1, now, 30) and not repo.enriched_recently(conn, 2, now, 30)
    assert repo.get_meta(conn, "import:galaxy_dump:systems") == "2"
    assert repo.get_meta(conn, "import:galaxy_dump:radius_ly") == "100"
    again = spansh.import_dump(conn, settings, path, reference=(0.0, 0.0, 0.0), radius_ly=100.0)  # idempotent
    assert again.kept == 2 and conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 2


def test_an_old_galaxy_catalog_keeps_ring_checks_due_preserving_a_newer_lookup(conn, settings, tmp_path, monkeypatch):
    import gzip
    import os
    from datetime import UTC, datetime

    monkeypatch.setattr(spansh, "now_iso", lambda: "2026-11-27T12:00:00Z")
    stamp = datetime(2026, 9, 15, 12, tzinfo=UTC)
    known = _galaxy_system(1, "Known", 10)
    undated = _galaxy_system(4, "Undated", 10)
    del undated["date"]
    for body in undated["bodies"]:
        body.pop("updateTime", None)
    path = tmp_path / "catalog.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write("[\n" + ",\n".join(map(json.dumps, (known, undated))) + "\n]\n")
    os.utime(path, (stamp.timestamp(), stamp.timestamp()))
    spansh.import_dump(conn, settings, path, reference=(0, 0, 0))
    rows = dict(conn.execute("SELECT system_address,enriched_at FROM systems"))
    assert rows == {1: "2026-09-15T06:00:00Z", 4: "2026-09-15T12:00:00Z"}
    assert conn.execute("SELECT observed_at FROM body_rings WHERE system_address=4").fetchone()[0] == rows[4]
    now = datetime(2026, 11, 27, tzinfo=UTC)
    assert not repo.enriched_recently(conn, 1, now, 30)
    repo.mark_enriched(conn, 1, "2026-11-20T06:00:00Z")
    spansh.import_dump(conn, settings, path, reference=(0, 0, 0))
    assert repo.enriched_recently(conn, 1, now, 30)


@pytest.mark.parametrize(
    ("response", "failure", "remembered"),
    [
        ([], None, True),
        ({}, None, True),
        ({"system": None}, None, True),
        ({"system": {}}, None, True),
        ({"error": "not a dump"}, ValueError, False),
        ({"system": {"id64": 7654321}}, ValueError, False),
        (404, HttpError, True),
        (503, HttpError, False),
    ],
)
def test_empty_dump_is_remembered_only_after_a_definitive_response(
    conn, settings, monkeypatch, response, failure, remembered
):
    from contextlib import nullcontext
    from datetime import UTC, datetime

    now = datetime(2026, 1, 17, 12, tzinfo=UTC)
    monkeypatch.setattr(spansh, "now_iso", lambda: now.isoformat())

    payload = HttpError(response, "Synthetic response") if type(response) is int else response
    client = FakeClient(jsons={f"{spansh.BASE}/dump/1": payload})
    with pytest.raises(failure) if failure else nullcontext():
        assert spansh.enrich_system(conn, client, settings, 1) == {}
    assert repo.empty_dump_recently(conn, 1, now, 30) is remembered
    assert not repo.enriched_recently(conn, 1, now, 30)


def test_failed_empty_dump_bookkeeping_leaves_the_address_eligible(conn, settings, monkeypatch):
    from datetime import UTC, datetime

    now = datetime(2026, 1, 17, tzinfo=UTC)
    monkeypatch.setattr(spansh, "now_iso", lambda: now.isoformat())
    client = FakeClient(jsons={f"{spansh.BASE}/dump/1": {"system": None}})

    conn.execute(
        "CREATE TEMP TRIGGER reject_empty BEFORE INSERT ON meta WHEN NEW.key LIKE 'job:enrich:empty_dump:%'"
        " BEGIN SELECT RAISE(ABORT,'synthetic failure'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic failure"):
        spansh.enrich_system(conn, client, settings, 1)
    assert not conn.in_transaction
    assert not repo.empty_dump_recently(conn, 1, now, 30)
