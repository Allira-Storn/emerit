# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The seed database (decision D165): built from a dump into a fresh database, published with a manifest, fetched
with hash and schema checks, installed only over an empty database, then migrated."""

from __future__ import annotations

import gzip
import io
import json
import os
import urllib.error
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import cli, seed
from emerit.config import Settings
from emerit.net import HttpClient
from emerit.storage import db, repo
from emerit.storage.schema import SCHEMA_VERSION
from tests.test_sources import _galaxy_system

MANIFEST_URL = "https://github.com/example/emerit/releases/download/seed/seed.json"


def test_the_offer_survives_a_failure_and_stops_after_a_decline(settings: Settings) -> None:
    """D169 : le seed est proposé sur une base absente ou presque vide, jamais après une installation ou un refus."""
    from emerit import config
    from emerit.storage import schema

    assert seed.offer_wanted(settings.db_path)  # pas de base
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    for address in range(seed.OFFER_MAX_SYSTEMS - 1):
        repo.upsert_system(conn, address + 1, f"S{address}", 0.0, 0.0, 0.0, "2026-09-26T10:00:00Z")
    conn.execute("COMMIT")
    conn.close()
    assert seed.offer_wanted(settings.db_path)  # The legacy size filter alone is not automatic-offer admission.
    assert not seed.database_is_empty(settings.db_path)  # la ligne de commande, elle, exige --force
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_system(conn, 10**6, "Un de plus", 0.0, 0.0, 0.0, "2026-09-26T10:00:00Z")
    conn.execute("COMMIT")
    conn.close()
    assert not seed.offer_wanted(settings.db_path)
    other = replace(settings, data_dir=settings.data_dir / "declined")
    seed.decline(other)
    assert not seed.offer_wanted(other.db_path)
    # les mots qui refusent le seed publié ; une valeur vide garde celui d'Emerit
    assert config._seed_url("none") == "" and config._seed_url("FALSE") == "" and config._seed_url("0") == ""
    assert (
        config._seed_url("") == config.DEFAULT_SEED_URL and config._seed_url("https://x/s.json") == "https://x/s.json"
    )


def test_the_published_seed_lives_on_an_allowed_https_host() -> None:
    """D169 : le manifeste par défaut est servi par la page du projet, un hôte de la liste, en HTTPS."""
    import urllib.parse

    from emerit import config, net

    parts = urllib.parse.urlsplit(config.DEFAULT_SEED_URL)
    assert parts.scheme == "https" and parts.hostname in net.ALLOWED_HOSTS and parts.path.endswith("/seed.json")


def _dump(path: Path) -> Path:
    lines = ["[", json.dumps(_galaxy_system(1, "Near", 10.0)) + ",", json.dumps(_galaxy_system(4, "Edge", 100.0)), "]"]
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(chr(10).join(lines) + chr(10))
    return path


class _Stream:
    """A streamed response: `read(n)` like urllib's, with headers."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self.headers = {"Content-Length": str(len(body))}
        self._buffer = io.BytesIO(body)

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        return self._buffer.read(size)


class _Server:
    """Serves the manifest and the seed file; anything else is a 404."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.requests: list[str] = []

    def __call__(self, request: Any, timeout: float) -> _Stream:
        self.requests.append(request.full_url)
        body = self.files.get(request.full_url)
        if body is None:
            raise urllib.error.HTTPError(request.full_url, 404, "absent", {}, None)  # type: ignore[arg-type]
        return _Stream(200, body)


def _published(settings: Settings, tmp_path: Path) -> tuple[seed.Manifest, dict[str, bytes]]:
    dump = _dump(tmp_path / "galaxy_populated.json.gz")
    manifest = seed.build(settings, dump, tmp_path / "out", center=(0.0, 0.0, 0.0), radius_ly=100.0)
    out = tmp_path / "out"
    assert not (out / "build").exists() and not (out / "seed.sqlite3").exists()
    files = {
        MANIFEST_URL: (out / seed.MANIFEST_FILE).read_bytes(),
        MANIFEST_URL.replace("seed.json", seed.SEED_FILE): (out / seed.SEED_FILE).read_bytes(),
    }
    return manifest, files


def test_the_seed_is_built_from_the_dump_without_personal_tables(settings: Settings, tmp_path: Path) -> None:
    manifest, files = _published(settings, tmp_path)
    assert manifest.schema_version == SCHEMA_VERSION and manifest.systems == 2 and manifest.sha256
    assert manifest.size_gz == len(files[MANIFEST_URL.replace("seed.json", seed.SEED_FILE)])
    assert json.loads(files[MANIFEST_URL])["systems"] == 2
    raw = gzip.decompress(files[MANIFEST_URL.replace("seed.json", seed.SEED_FILE)])
    path = tmp_path / "check.sqlite3"
    path.write_bytes(raw)
    conn = db.connect_readonly(path)
    assert sorted(r[0] for r in conn.execute("SELECT name FROM systems")) == ["Edge", "Near"]
    for table in (
        "journal_events",
        "source_requests",
        "candidates",
        "job_runs",
        "pp_cycle_revisions",
        "ranking_input_changes",
    ):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION
    conn.close()


def test_community_seed_keeps_one_original_public_quote_per_fixed_market(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.collector import prepare_database
    from emerit.records import MarketItem

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 1, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(seed, "datetime", Clock)
    dump = tmp_path / "public.json.gz"
    systems = [_galaxy_system(i, f"Port {i}", 10.0) for i in range(1, 6)]
    systems[0]["stations"][0]["market"]["commodities"].append(
        {"symbol": "bertrandite", "sellPrice": 23500, "demand": 100, "supply": 0}
    )
    systems[1]["stations"][0]["market"]["commodities"].append(
        {"symbol": "palladium", "sellPrice": 81000, "demand": 100, "supply": 0}
    )
    systems[2]["stations"][0]["type"] = "Mega ship"
    systems[3]["stations"][0]["type"] = None
    systems[4]["coords"]["x"] = 1600.0
    with gzip.open(dump, "wt", encoding="utf-8") as handle:
        handle.write("[\n" + ",\n".join(map(json.dumps, systems)) + "\n]\n")
    observed = "2026-09-30T08:00:00Z"
    earlier = "2026-08-01T00:00:00Z"
    projections = []
    for variant in range(2):
        profile = replace(settings, data_dir=tmp_path / f"profile{variant}", commodity_watchlist=frozenset({"gold"}))
        prepare_database(profile)
        with closing(db.connect(profile.db_path)) as source, db.write_transaction(source):
            rows = [(market, "platinum", 360000, observed, "eddn", "change") for market in (10, 30, 40, 50, 999)] + [
                (10, "platinum", 190000, earlier, "eddn", "late"),
                (10, "platinum", 799000, "2198-03-02T00:00:00Z", "eddn", "change"),
                (10, "platinum", 699000 + variant, "2026-10-01T00:00:00Z", "local", "change"),
                (20, "platinum", 190000, earlier, "eddn", "late"),
                (20, "platinum", 250000, observed, "eddn", "late"),
                (20, "platinum", 240000, observed, "eddn", "late"),
                (20, "palladium", 70000, earlier, "eddn", "first"),
                (10, "silver", 0, observed, "eddn", "change"),
                (10, "gold", None, observed, "eddn", "prohibited"),
                (10, "private_symbol", 900000, observed, "eddn", "change"),
            ]
            repo.upsert_market(source, 10, "PRIVATE-CONTEXT", f"Private port {variant}", False, earlier, "local")
            repo.set_meta(source, "private_context", f"PRIVATE-CONTEXT-{variant}")
            public_bid = MarketItem("osmium", 123000, 0, 100, 0)
            repo.record_public_market_observations(
                source, 10, earlier, None, "eddn", [public_bid], None, _transaction_owned=True
            )
            repo.record_market_observations(
                source,
                10,
                "2026-10-01T00:00:00Z",
                None,
                "local",
                [MarketItem("osmium", 145000 + variant, 0, 10, 0)],
                None,
                _transaction_owned=True,
            )
            repo.record_public_market_observations(
                source, 10, observed, None, "eddn", [], None, ("osmium",), _transaction_owned=True
            )
            assert (
                source.execute(
                    "SELECT change_kind FROM market_observations WHERE commodity='osmium' AND observed_at=?",
                    (observed,),
                ).fetchone()[0]
                == "late"
            )
            source.executemany(
                "INSERT INTO market_observations(market_id,commodity,sell_price,observed_at,source,change_kind,"
                " last_confirmed_at,demand,supply,demand_bracket,is_latest,gateway_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                [(*r, f"2026-10-0{2 + variant}T00:00:00Z", 0, 0, variant, 0, "PRIVATE-CONTEXT") for r in rows],
            )
        destination = tmp_path / f"export{variant}"
        marker = destination / "build" / "keep-me"
        marker.parent.mkdir(parents=True)
        marker.write_text("unrelated", encoding="utf-8")
        assert (
            cli.main(
                [
                    "--no-env-file",
                    "--data-dir",
                    str(profile.data_dir),
                    "--journal-dir",
                    str(settings.journal_dir),
                    "seed",
                    "build",
                    "--dump",
                    str(dump),
                    "--community-db",
                    str(profile.db_path),
                    "--out",
                    str(destination),
                ]
            )
            == 0
        )
        manifest = seed.Manifest.from_json(json.loads((destination / seed.MANIFEST_FILE).read_bytes()))
        assert manifest.community_quotes == 3 and manifest.community_latest == observed
        assert marker.read_text(encoding="utf-8") == "unrelated"
        packed = destination / manifest.file
        assert b"PRIVATE-CONTEXT" not in gzip.decompress(packed.read_bytes())
        fresh = replace(settings, data_dir=tmp_path / f"installed{variant}")
        seed.install_file(fresh, destination if variant else destination / seed.MANIFEST_FILE)
        with closing(db.connect_readonly(fresh.db_path)) as installed:
            prices = [
                tuple(row)
                for row in installed.execute(
                    "SELECT market_id,commodity,sell_price,source,observed_at,last_confirmed_at,demand_bracket,gateway_at,"
                    "is_latest,change_kind FROM market_observations ORDER BY market_id,commodity"
                )
            ]
            assert [(r[0], r[1], r[2]) for r in prices] == [
                (10, "gold", None),
                (10, "platinum", 360000),
                (10, "silver", 0),
                (20, "palladium", 81000),
                (20, "platinum", 200000),
            ]
            assert prices[0][-1] == "prohibited"
            assert all(r[3:9] == ("eddn", observed, observed, None, None, 1) for r in prices[:3])
            assert (
                installed.execute("SELECT station_name FROM markets WHERE market_id=10").fetchone()[0] == "Port 1 Dock"
            )
            assert all(
                not installed.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                for table in ("journal_events", "candidates", "sales", "system_visits", "source_requests")
            )
            projections.append(prices)
    assert projections[0] == projections[1]


@pytest.fixture
def dated_seed_build(monkeypatch):
    from emerit.sources import spansh

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 1, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(seed, "datetime", Clock)
    monkeypatch.setattr(spansh, "now_iso", lambda: "2026-11-01T00:00:00Z")


def test_latest_public_politics_ports_and_ring_surveys_survive_both_installation_routes(
    settings, tmp_path, dated_seed_build
):
    import bz2

    from emerit import ring_hotspots
    from emerit.collector import prepare_database
    from emerit.eddn.normalize import SCHEMA_JOURNAL
    from emerit.observations import pp_observation_from_event

    earlier = "2026-10-21T11:00:00Z"
    dated = "2026-10-22T12:00:00Z"
    latest = "2026-10-22T13:00:00Z"
    source = replace(settings, data_dir=tmp_path / "community")
    prepare_database(source)
    dump = tmp_path / "catalog.gz"
    sample = _galaxy_system(1, "Near", 10)
    sample["bodies"][0]["rings"][0]["id64"] = (21 << 55) + 1
    with gzip.open(dump, "wt", encoding="utf-8") as handle:
        handle.write("[\n" + json.dumps(sample) + "\n]\n")
    public = dict(
        event="Location",
        timestamp=dated,
        SystemAddress=1,
        StarSystem="Near",
        StarPos=[10.0, 0, 0],
        PowerplayState="Stronghold",
        ControllingPower="Zemina Torval",
        Powers=["Zemina Torval"],
        PowerplayStateControlProgress=42.5,
        PowerplayStateReinforcement=324,
        Factions=[
            dict(Name="A", Influence=0.6, FactionState="Boom", ActiveStates=[{"State": "Boom"}], MyReputation=72),
            dict(Name="B", Influence=0.4, FactionState="None"),
        ],
        SystemFaction={"Name": "A"},
        SystemEconomy="Extraction",
        Population=25000,
    )
    with closing(db.connect(source.db_path)) as c, db.write_transaction(c):
        for stamp, owner, source_name, amount in (
            (earlier, "Zemina Torval", "eddn", 12),
            (latest, "Zemina Torval", "eddn", 800),
            ("2026-10-23T12:00:00Z", "Zemina Torval", "journal", 999),
        ):
            event = {**public, "timestamp": stamp, "ControllingPower": owner, "PowerplayStateReinforcement": amount}
            obs = pp_observation_from_event(event, source=source_name, gateway_at=stamp)
            repo.record_pp_observation(c, obs, sample_interval_minutes=0)
        ring_hotspots.store(
            c, 1, "PRIVATE-SEED-SYSTEM", 21, "Near 2 A Ring", {"platinum": 3}, dated, "eddn", "complete"
        )
        ring_hotspots.store(c, 1, "Near", 21, "Near 2 A Ring", {"platinum": 6}, latest, "journal", "partial")
        ring_hotspots.store(c, 1, "Near", 28, "Near 2 B Ring", {"tritium": 4}, latest, "eddn", "partial")
        c.execute(
            "INSERT INTO market_observations(market_id,commodity,sell_price,observed_at,last_confirmed_at,source,change_kind)"
            " VALUES(71,'platinum',300000,?,?,'eddn','first')",
            (latest, latest),
        )
        repo.set_meta(c, "ui:private", "PRIVATE-SEED-PROFILE")
    archives = tmp_path / "archives"
    day = archives / "2026-10-22"
    day.mkdir(parents=True)
    extra = {
        **public,
        "SystemAddress": 7,
        "StarSystem": "New independent system",
        "StarPos": [4, 4, 4],
        "Docked": True,
        "MarketID": 71,
        "StationType": "Coriolis",
        "StationName": "New fixed port",
        "StationFaction": {"Name": "Port owner", "FactionState": "Bust", "ActiveStates": [{"State": "Bust"}]},
    }
    late_roster = {
        **public,
        "timestamp": latest,
        "PowerplayState": None,
        "Factions": [{"Name": "A", "Influence": 0.8}, {"MyReputation": 5}],
    }

    def tied(members):
        return {
            **public,
            "timestamp": latest,
            "PowerplayState": None,
            "Factions": [{"Name": n, "FactionState": "None"} for n in members],
        }

    unnamed = {**public, "SystemAddress": 8, "StarSystem": "Independent roster", "StarPos": [8, 0, 0]}
    for key in (
        "SystemFaction",
        "PowerplayState",
        "Powers",
        "ControllingPower",
        "PowerplayStateControlProgress",
        "PowerplayStateReinforcement",
    ):
        unnamed.pop(key)
    packets = [
        extra,
        public,
        unnamed,
        {**extra, "MarketID": 72, "StationType": "FleetCarrier", "StationName": "PRIVATE-SEED-CARRIER"},
        {**extra, "MarketID": 73, "Docked": False},
        late_roster,
        tied(["A", "C"]),
        tied(["A", "D"]),
        {**extra, "SystemAddress": 1000, "StarPos": [10000, 0, 0], "StarSystem": "Outside", "MarketID": 1000},
        {**public, "timestamp": "2198-10-22T11:59:00Z"},
        {**public, "timestamp": "2026-10-22T14:00:00Z", "PowerplayState": None, "Factions": []},
    ]
    with bz2.open(day / "Journal.Location-2026-10-22.jsonl.bz2", "wt", encoding="utf-8") as stream:
        for msg in packets:
            env = {
                "$schemaRef": SCHEMA_JOURNAL,
                "header": {
                    "gameversion": "4.0",
                    "gatewayTimestamp": msg["timestamp"],
                    "uploaderID": "PRIVATE-SEED-UPLOADER",
                },
                "message": msg,
            }
            stream.write(json.dumps(env) + "\n")
    out = tmp_path / "published"
    manifest = seed.build(settings, dump, out, community_db=source.db_path, public_archives=archives)
    assert (manifest.community_power_systems, manifest.community_faction_systems, manifest.community_ring_surveys) == (
        2,
        3,
        1,
    )
    assert manifest.community_quotes == 1
    packed = (out / manifest.file).read_bytes()
    assert b"PRIVATE-SEED" not in gzip.decompress(packed)
    files = {MANIFEST_URL: (out / "seed.json").read_bytes(), MANIFEST_URL.replace("seed.json", manifest.file): packed}
    for method in ("file", "download"):
        fresh = replace(settings, data_dir=tmp_path / method, seed_url=MANIFEST_URL, http_min_interval_seconds=0.0)
        if method == "file":
            assert seed.install_file(fresh, out) == manifest.built_at
        else:
            server = _Server(files)
            assert seed.fetch(fresh, MANIFEST_URL, client=HttpClient(fresh, opener=server)).file == manifest.file
            assert server.requests == list(files)
        with closing(db.connect_readonly(fresh.db_path)) as c:
            assert tuple(
                c.execute(
                    "SELECT powerplay_state,reinforcement,pp_observed_at,pp_source FROM systems WHERE system_address=1"
                ).fetchone()
            ) == ("Stronghold", 800, latest, "eddn")
            assert [
                tuple(r)
                for r in c.execute(
                    "SELECT system_address,count(*) FROM pp_observations GROUP BY system_address ORDER BY 1"
                )
            ] == [(1, 1), (7, 1)]
            assert list(
                map(
                    tuple,
                    c.execute(
                        "SELECT faction,observed_at FROM system_factions WHERE system_address=1 ORDER BY faction"
                    ),
                )
            ) == [("A", dated), ("B", dated)]
            assert tuple(
                c.execute(
                    "SELECT controlling_faction,faction_state,faction_state_at FROM systems WHERE system_address=1"
                ).fetchone()
            ) == ("A", "Boom", dated)
            assert tuple(
                c.execute(
                    "SELECT station_name,system_address,controlling_faction FROM stations WHERE market_id=71"
                ).fetchone()
            ) == ("New fixed port", 7, "Port owner")
            assert not c.execute("SELECT 1 FROM stations WHERE market_id IN (72,73,1000)").fetchone()
            survey = c.execute(
                "SELECT star_system,signals,coverage,observed_at,later_positives FROM ring_signals WHERE body_id=21"
            ).fetchone()
            assert tuple(survey) == ("Near", '{"platinum":3}', "complete", dated, None)
            assert not c.execute("SELECT 1 FROM ring_signals WHERE body_id=28").fetchone()
            assert tuple(c.execute("SELECT market_id,sell_price FROM market_observations").fetchone()) == (71, 300000)
            assert not c.execute("SELECT 1 FROM faction_history").fetchone()

        with closing(db.connect(fresh.db_path)) as c, db.write_transaction(c):
            witness = c.execute(
                "SELECT members,controller,economy,observed_at FROM system_faction_rosters WHERE system_address=1"
            ).fetchone()
            assert tuple(witness) == ('["A","B"]', "A", "Extraction", dated)
            repo.set_system_faction(c, 1, "C", "Bust", ["Bust"], "Tourism", dated, partial=True)
            assert tuple(
                c.execute(
                    "SELECT controlling_faction,faction_state,economy,faction_state_at FROM systems WHERE system_address=1"
                ).fetchone()
            ) == ("A", "Boom", "Extraction", dated)
            # The absence of a named controller survives both installation paths.
            current = "SELECT controlling_faction,economy,faction_state_at FROM systems WHERE system_address=8"
            repo.set_system_faction(c, 8, "Outside", "War", ["War"], "Tourism", earlier, partial=True)
            assert tuple(c.execute(current).fetchone()) == (None, "Extraction", None)
            repo.set_system_faction(c, 8, "New controller", "Boom", ["Boom"], "Tourism", latest, partial=True)
            assert tuple(c.execute(current).fetchone()) == ("New controller", "Tourism", latest)


def test_archive_owner_requires_consistent_public_receipts_and_dated_membership(settings):
    from emerit import seed_archive, seed_observations
    from emerit.collector import prepare_database

    prepare_database(settings)
    before = "2026-10-20T12:00:00Z"
    at = "2026-10-21T12:00:00Z"
    after = "2026-10-22T12:00:00Z"
    with closing(db.connect(settings.db_path)) as c, db.write_transaction(c):
        seed_observations.prepare(c)
        for address in range(1, 9):
            repo.upsert_system(c, address, f"Test {address}", address, 0, 0, before)
            if address != 8:
                repo.set_system_faction(c, address, "Prior", "War", ["War"], "Tourism", before)
            rows = seed_archive._roster({"Factions": [{"Name": "A"}, {"Name": "B", "FactionState": "None"}]})
            seed_observations.receipt(c, "roster", address, at, rows, "archive")
            seed_observations.receipt(c, "roster_economy", address, at, "Industrial", "archive")
        for address, name, when in (
            (1, "A", at),
            (2, "B", at),
            (3, "A", at),
            (3, "B", at),
            (4, "Outside", at),
            (5, "B", at),
            (5, "Later", after),
            (6, "Outside", before),
            (7, "B", at),
        ):
            seed_observations.receipt(c, "owner", address, when, name, "archive")
        repo.set_system_faction(c, 7, "Newer", "Boom", ["Boom"], "HighTech", after)
        seed_archive._install_rosters(c, set())
        seed_archive._install_owners(c, set())
        select = "SELECT controlling_faction,faction_state,economy,faction_state_at FROM systems WHERE system_address=?"
        assert [tuple(c.execute(select, (i,)).fetchone()) for i in range(1, 8)] == [
            ("A", None, "Industrial", at),
            ("B", "None", "Industrial", at),
            (None, None, "Industrial", at),
            (None, None, "Industrial", at),
            ("Later", None, "Industrial", after),
            (None, None, "Industrial", at),
            ("Newer", "Boom", "HighTech", after),
        ]
        assert list(
            map(tuple, c.execute("SELECT controller,economy FROM system_faction_rosters ORDER BY system_address"))
        ) == [(name, "Industrial") for name in ("A", "B", None, None, "B", None, "B", None)]
        # A seed without an initial controller can still rule out an older report after installation.
        repo.set_system_faction(c, 8, "Outside", "Bust", ["Bust"], "Tourism", before, partial=True)
        assert tuple(c.execute(select, (8,)).fetchone()) == (None, None, "Industrial", None)
        repo.set_system_faction(c, 8, "A", "Bust", ["Bust"], "Tourism", before, partial=True)
        assert tuple(c.execute(select, (8,)).fetchone()) == ("A", "Bust", "Industrial", before)
        # An incomplete packet can name an actual member where the original full list left the owner open.
        # Its simultaneous economy cannot replace the one in the complete packet.
        repo.set_system_faction(c, 4, "Outside", "Bust", ["Bust"], "Tourism", at, partial=True)
        assert tuple(c.execute(select, (4,)).fetchone()) == (None, None, "Industrial", at)
        repo.set_system_faction(c, 4, "b", "Bust", ["Bust"], "Tourism", at, partial=True)
        assert tuple(c.execute(select, (4,)).fetchone()) == ("B", "Bust", "Industrial", at)


def test_disputed_market_and_ring_ids_cannot_assign_a_quote_or_a_hotspot_to_the_wrong_place(
    settings, tmp_path, dated_seed_build
):
    import bz2

    from emerit import ring_hotspots
    from emerit.collector import prepare_database
    from emerit.eddn.normalize import SCHEMA_JOURNAL

    stamp = "2026-10-22T12:00:00Z"
    prepare_database(settings)
    near = _galaxy_system(1, "Near", 10)
    neighbor = _galaxy_system(2, "Neighbor", 15)
    # A has no catalogue ID. B's ID is independently known despite having no survey.
    near["bodies"][0]["rings"].append({"name": "Near 2 B Ring", "type": "Icy", "id64": (25 << 55) + 1})
    with closing(db.connect(settings.db_path)) as source, db.write_transaction(source):
        for address, ring_id, name in (
            (1, 25, "Near 2 A Ring"),
            (2, 35, "Neighbor 2 A Ring"),
            (2, 36, "Neighbor 2 A Ring"),
        ):
            ring_hotspots.store(source, address, "Either", ring_id, name, {"platinum": 2}, stamp, "eddn", "complete")
        for market in (10, 20, 30):
            source.execute(
                "INSERT INTO market_observations(market_id,commodity,sell_price,observed_at,last_confirmed_at,source,change_kind)"
                " VALUES(?,'platinum',300000,?,?,'eddn','first')",
                (market, stamp, stamp),
            )
    dump = tmp_path / "catalog.gz"
    with gzip.open(dump, "wt", encoding="utf-8") as f:
        f.write(
            "[\n"
            + ",\n".join(
                map(json.dumps, (near, neighbor, _galaxy_system(3, "Third", 30), _galaxy_system(4, "Fourth", 40)))
            )
            + "\n]\n"
        )
    day = tmp_path / "archive" / "2026-10-22"
    day.mkdir(parents=True)
    with bz2.open(day / "Journal.Location-2026-10-22.jsonl.bz2", "wt", encoding="utf-8") as f:
        for market, kind, name in ((10, "Coriolis", "A different port"), (20, "FleetCarrier", "New carrier")):
            msg = dict(
                event="Location",
                timestamp=stamp,
                StarSystem="Near",
                SystemAddress=1,
                StarPos=[10, 0, 0],
                Docked=True,
                MarketID=market,
                StationType=kind,
                StationName=name,
                SystemFaction={"Name": "New controller"},
            )
            f.write(json.dumps({"$schemaRef": SCHEMA_JOURNAL, "header": {"gameversion": "4.1"}, "message": msg}) + "\n")
        for at, owner in ((stamp, "Temporary controller"), ("2026-10-22T13:00:00Z", "Dump Corp")):
            visit = dict(
                event="Location",
                timestamp=at,
                SystemAddress=4,
                StarSystem="Fourth",
                StarPos=[40, 0, 0],
                Docked=True,
                MarketID=40,
                StationName="Fourth Dock",
                StationType="Coriolis",
                StationFaction={"Name": owner},
                SystemFaction={"Name": owner},
            )
            f.write(
                json.dumps({"$schemaRef": SCHEMA_JOURNAL, "header": {"gameversion": "4.1"}, "message": visit}) + "\n"
            )
        for market in (50, 60):
            receipts = [
                ("10:00:00", "A", "Bust", ["Bust"]),
                ("11:00:00", "A", "Boom", ["Boom"] if market == 50 else ["War"]),
            ]
            if market == 50:
                receipts.append(("11:00:00", "B", None, None))
            receipts.append(("12:00:00", "A", None, None))
            for clock, name, display, states in receipts:
                owner = {"Name": name}
                if display:
                    owner.update(FactionState=display, ActiveStates=[{"State": s} for s in states])
                msg = dict(
                    event="Location",
                    timestamp=f"2026-10-22T{clock}Z",
                    SystemAddress=4,
                    StarSystem="Fourth",
                    StarPos=[40, 0, 0],
                    Docked=True,
                    MarketID=market,
                    StationName=f"Port {market}",
                    StationType="Coriolis",
                    StationFaction=owner,
                )
                f.write(
                    json.dumps({"$schemaRef": SCHEMA_JOURNAL, "header": {"gameversion": "4.1"}, "message": msg}) + "\n"
                )
    with bz2.open(day / "Journal.CarrierJump-2026-10-22.jsonl.bz2", "wt", encoding="utf-8") as f:
        msg = dict(event="CarrierJump", timestamp=stamp, MarketID=30)
        f.write(json.dumps({"$schemaRef": SCHEMA_JOURNAL, "header": {"gameversion": "4.1"}, "message": msg}) + "\n")
    out = tmp_path / "published"
    manifest = seed.build(settings, dump, out, community_db=settings.db_path, public_archives=day.parent)
    assert manifest.community_ring_surveys == manifest.community_quotes == 0
    cfg = replace(settings, data_dir=tmp_path / "installed")
    seed.install_file(cfg, out)
    with closing(db.connect_readonly(cfg.db_path)) as c:
        assert not c.execute("SELECT 1 FROM markets").fetchone()
        assert not c.execute("SELECT 1 FROM ring_signals").fetchone()
        assert tuple(
            c.execute("SELECT controlling_faction,faction_state FROM systems WHERE system_address=1").fetchone()
        ) == ("New controller", None)
        assert list(
            map(
                tuple,
                c.execute(
                    "SELECT market_id,controlling_faction,faction_state FROM stations WHERE market_id IN (50,60) ORDER BY market_id"
                ),
            )
        ) == [(50, "A", "Bust"), (60, "A", "Bust")]
        for table in ("systems", "stations"):
            assert tuple(
                c.execute(f"SELECT controlling_faction,faction_state FROM {table} WHERE system_address=4").fetchone()
            ) == ("Dump Corp", None)


def test_partial_catalog_entries_and_late_population_do_not_hide_a_dated_power_observation(
    settings, tmp_path, dated_seed_build
):
    import bz2

    from emerit.eddn.normalize import SCHEMA_JOURNAL

    near = _galaxy_system(1, "Near", 10)
    near.pop("powerState")
    near["timestamps"]["powerState"] = "2026-10-26T00:00:00Z"
    with gzip.open(dump := tmp_path / "catalog.gz", "wt", encoding="utf-8") as f:
        f.write("[\n" + json.dumps(near) + "\n]\n")
    day = tmp_path / "archive" / "2026-10-25"
    day.mkdir(parents=True)
    proto = dict(
        event="FSDJump",
        timestamp="2026-10-25T01:00:00Z",
        StarSystem="Near",
        SystemAddress=1,
        StarPos=[10, 0, 0],
        PowerplayState="Fortified",
        ControllingPower="Zemina Torval",
        PowerplayStateReinforcement=55,
    )
    new = {**proto, "StarSystem": "New", "SystemAddress": 2, "StarPos": [20, 0, 0]}
    later = dict(
        event="FSDJump", timestamp="2026-10-25T03:00:00Z", StarSystem="New", SystemAddress=2, StarPos=[20, 0, 0]
    )
    with bz2.open(day / "Journal.FSDJump-2026-10-25.jsonl.bz2", "wt", encoding="utf-8") as f:
        for msg in (
            proto,
            new,
            {**later, "Population": 100},
            {**later, "timestamp": "2026-10-25T04:00:00Z"},
            {**new, "timestamp": "2026-10-25T02:00:00Z", "PowerplayStateReinforcement": 100},
            {**new, "timestamp": "2026-10-25T02:00:00Z", "PowerplayStateReinforcement": 90},
        ):
            f.write(json.dumps({"$schemaRef": SCHEMA_JOURNAL, "header": {"gameversion": "4.1"}, "message": msg}) + "\n")
    out = tmp_path / "published"
    manifest = seed.build(settings, dump, out, public_archives=day.parent)
    assert manifest.community_power_systems == 2
    cfg = replace(settings, data_dir=tmp_path / "installed")
    seed.install_file(cfg, out)
    with closing(db.connect_readonly(cfg.db_path)) as c:
        assert list(
            map(
                tuple,
                c.execute("SELECT system_address,powerplay_state,pp_observed_at,reinforcement FROM systems ORDER BY 1"),
            )
        ) == [(a, "Fortified", proto["timestamp"], 55) for a in (1, 2)]
        assert c.execute("SELECT population FROM systems WHERE system_address=2").fetchone()[0] == 100


def test_failed_community_export_preserves_the_previous_seed_and_journal_directory(settings: Settings, tmp_path: Path):
    dump = _dump(tmp_path / "dump.gz")
    out = tmp_path / "seed"
    first = seed.build(settings, dump, out)
    unknown = tmp_path / "unknown.sqlite3"
    unknown.write_bytes(b"not an Emerit database")
    with pytest.raises(seed.SeedError):
        seed.build(settings, dump, out, community_db=unknown)
    assert seed.Manifest.from_json(json.loads((out / seed.MANIFEST_FILE).read_bytes())) == first
    assert seed._sha256(out / seed.SEED_FILE) == first.sha256
    with pytest.raises(seed.SeedError):
        seed.build(settings, dump, settings.journal_dir / "export")
    assert not (settings.journal_dir / "export").exists()


def test_overlapping_community_builds_keep_each_manifest_installable(settings, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread

    from emerit.collector import prepare_database

    dump = _dump(tmp_path / "map.gz")
    prepare_database(settings)
    output = tmp_path / "distribution"
    waiting = Event()
    resume = Event()
    replace_file = os.replace

    def controlled_replace(src, dst):
        if dst == output / seed.MANIFEST_FILE and current_thread().name.startswith("first-publisher"):
            waiting.set()
            assert resume.wait(timeout=30)
        replace_file(src, dst)

    monkeypatch.setattr(seed.os, "replace", controlled_replace)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="first-publisher") as pool:
        future = pool.submit(seed.build, settings, dump, output, radius_ly=20, community_db=settings.db_path)
        try:
            assert waiting.wait(timeout=30)
            second = seed.build(settings, dump, output, radius_ly=120, community_db=settings.db_path)
        finally:
            resume.set()
        first = future.result()
    assert first.file != second.file and first.systems == 1 and second.systems == 2
    assert seed.Manifest.from_json(json.loads((output / seed.MANIFEST_FILE).read_bytes())) == first
    for manifest in (first, second):
        assert seed._sha256(output / manifest.file) == manifest.sha256

    def failed_manifest(src, dst):
        if dst == output / seed.MANIFEST_FILE:
            raise PermissionError("synthetic publication failure")
        replace_file(src, dst)

    monkeypatch.setattr(seed.os, "replace", failed_manifest)
    with pytest.raises(seed.SeedError):
        seed.build(settings, dump, output, radius_ly=90, community_db=settings.db_path)
    fresh = replace(settings, data_dir=tmp_path / "fresh")
    assert seed.install_file(fresh, output) == first.built_at
    with closing(db.connect_readonly(fresh.db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] == 1


def test_seed_expunges_only_the_named_private_bgs_goal_prefix_and_preserves_public_meta(tmp_path, monkeypatch):
    """Inspect the actual exported SQLite bytes, without a source or personal database."""
    from emerit import bgs_goals
    from emerit.sources import spansh

    moment = datetime(2026, 10, 12, 10, tzinfo=UTC)
    stamp = "2026-10-12T10:00:00Z"

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)

    monkeypatch.setattr(seed, "datetime", FrozenDateTime)
    monkeypatch.setattr(spansh, "now_iso", lambda: stamp)
    monkeypatch.setattr(repo, "now_iso", lambda: stamp)
    journal = tmp_path / "invented-journals"
    journal.mkdir()
    settings = Settings(
        journal_dir=journal, data_dir=tmp_path / "data", jobs_enabled=False, offline_mode=True, eddn_enabled=False
    )
    dump = _dump(tmp_path / "synthetic_dump.json.gz")
    os.utime(dump, (moment.timestamp(), moment.timestamp()))
    private_marker = "SYNTHETIC_PRIVATE_BGS_GOAL_SENTINEL"
    public_key, public_value = "bgs:reference:public_marker", "SYNTHETIC_PUBLIC_BGS_REFERENCE"
    goal = bgs_goals.Goal(1, private_marker, "observe_state", state_key="Boom")
    document = bgs_goals.GoalDocument(1, 1, private_marker, (bgs_goals.GoalEntry(private_marker, 1, stamp, goal),))
    real_import = spansh.import_dump

    def import_with_private_goal(conn, *args, **kwargs):
        result = real_import(conn, *args, **kwargs)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "bgs:goals:v1:1", bgs_goals.dump_document(document))
        repo.set_meta(conn, "bgs:goals:v1:unreadable", private_marker)
        for key in ("fleet:dataset_id", "fleet:scope", "fleet:future_private_value"):
            repo.set_meta(conn, key, "SYNTHETIC_PRIVATE_FLEET_SENTINEL")
        conn.execute("INSERT INTO station_owner_changes(market_id,observed_at) VALUES (?,?)", (7, stamp))
        repo.set_meta(conn, public_key, public_value)
        conn.execute("COMMIT")
        return result

    monkeypatch.setattr(spansh, "import_dump", import_with_private_goal)
    out = tmp_path / "synthetic_seed"
    manifest = seed.build(settings, dump, out, center=(0.0, 0.0, 0.0), radius_ly=100.0)
    assert manifest.built_at == stamp
    exported = gzip.decompress((out / seed.SEED_FILE).read_bytes())
    assert private_marker.encode("utf-8") not in exported
    assert b"SYNTHETIC_PRIVATE_FLEET_SENTINEL" not in exported
    checked = tmp_path / "exported_check.sqlite3"
    checked.write_bytes(exported)
    conn = db.connect_readonly(checked)
    try:
        assert conn.execute("SELECT count(*) FROM meta WHERE key LIKE 'bgs:goals:v1:%'").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM meta WHERE key LIKE 'fleet:%'").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM station_owner_changes").fetchone()[0] == 0
        assert repo.get_meta(conn, public_key) == public_value
        assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    finally:
        conn.close()


def test_fetch_installs_the_seed_only_over_an_empty_database(settings: Settings, tmp_path: Path) -> None:
    manifest, files = _published(settings, tmp_path)
    target = replace(settings, data_dir=tmp_path / "fresh", seed_url=MANIFEST_URL)
    assert seed.database_is_empty(target.db_path)
    server = _Server(files)
    client = HttpClient(replace(target, http_min_interval_seconds=0.0), opener=server)
    steps: list[tuple[str, int, int | None]] = []
    installed = seed.fetch(target, MANIFEST_URL, client=client, progress=lambda *a: steps.append(a))
    assert installed.sha256 == manifest.sha256 and target.db_path.is_file()
    assert not (target.data_dir / seed.SEED_FILE).exists()
    assert {step for step, _d, _t in steps} == {"download", "install"}
    conn = db.connect_readonly(target.db_path)
    assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] == 2
    assert conn.execute("SELECT value FROM meta WHERE key = 'seed:installed'").fetchone()[0] == manifest.built_at
    assert {row[0] for row in conn.execute("SELECT cycle_id FROM pp_cycle_revisions")} == {
        row[0] for row in conn.execute("SELECT DISTINCT cycle_id FROM pp_observations")
    }
    conn.close()
    assert not seed.database_is_empty(target.db_path)
    # a second fetch refuses to replace a database that has systems, unless forced
    with pytest.raises(seed.SeedError, match="contient déjà"):
        seed.fetch(target, MANIFEST_URL, client=client)
    if os.name == "nt":
        seed.fetch(target, MANIFEST_URL, client=client, force=True)
    else:
        with pytest.raises(seed.SeedError, match="pas pris en charge"):
            seed.fetch(target, MANIFEST_URL, client=client, force=True)


def test_fetch_refuses_a_bad_hash_and_a_newer_schema(settings: Settings, tmp_path: Path) -> None:
    manifest, files = _published(settings, tmp_path)
    target = replace(settings, data_dir=tmp_path / "fresh", seed_url=MANIFEST_URL)
    wrong = dict(json.loads(files[MANIFEST_URL]))
    wrong["sha256"] = "0" * 64
    server = _Server({**files, MANIFEST_URL: json.dumps(wrong).encode()})
    client = HttpClient(replace(target, http_min_interval_seconds=0.0), opener=server)
    with pytest.raises(seed.SeedError, match="empreinte"):
        seed.fetch(target, MANIFEST_URL, client=client)
    assert not target.db_path.exists() and not (target.data_dir / seed.SEED_FILE).exists()
    newer = dict(json.loads(files[MANIFEST_URL]))
    newer["schema_version"] = SCHEMA_VERSION + 1
    server = _Server({**files, MANIFEST_URL: json.dumps(newer).encode()})
    client = HttpClient(replace(target, http_min_interval_seconds=0.0), opener=server)
    with pytest.raises(seed.SeedError, match="plus récente"):
        seed.fetch(target, MANIFEST_URL, client=client)
    assert server.requests == [MANIFEST_URL]  # nothing downloaded
    with pytest.raises(seed.SeedError, match="Aucune adresse"):
        seed.fetch(replace(target, seed_url=""), "", client=client)


def test_the_seed_commands_build_and_report(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = _dump(tmp_path / "galaxy_populated.json.gz")
    args = ["--no-env-file", "--data-dir", str(settings.data_dir), "--journal-dir", str(settings.journal_dir)]
    assert (
        cli.main([*args, "seed", "build", "--dump", str(dump), "--out", str(tmp_path / "out"), "--radius", "100"]) == 0
    )
    out = capsys.readouterr().out
    assert "2 systèmes" in out and (tmp_path / "out" / seed.MANIFEST_FILE).is_file()
    assert cli.main([*args, "seed", "build", "--dump", str(tmp_path / "absent.gz"), "--out", str(tmp_path / "o")]) == 1
    assert "introuvable" in capsys.readouterr().out
    monkeypatch.setenv("EMERIT_SEED_URL", "none")  # the published seed is opted out
    assert cli.main([*args, "seed", "fetch"]) == 1  # no seed URL configured
    assert "aucune adresse" in capsys.readouterr().out.casefold()


def test_a_seed_received_as_a_file_installs_with_its_manifest_checked(settings: Settings, tmp_path: Path) -> None:
    manifest, files = _published(settings, tmp_path)
    out = tmp_path / "out"
    target = replace(settings, data_dir=tmp_path / "fresh")
    assert seed.install_file(target, out) == manifest.built_at  # the folder holding both files
    conn = db.connect_readonly(target.db_path)
    assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] == 2
    assert conn.execute("SELECT value FROM meta WHERE key = 'seed:installed'").fetchone()[0] == manifest.built_at
    conn.close()
    with pytest.raises(seed.SeedError, match="contient déjà"):
        seed.install_file(target, out / seed.SEED_FILE)
    # a corrupted archive is refused by the manifest's hash; a file that is not SQLite is refused as well
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / seed.SEED_FILE).write_bytes(gzip.compress(b"not a database"))
    other = replace(settings, data_dir=tmp_path / "other")
    with pytest.raises(seed.SeedError, match="SQLite"):
        seed.install_file(other, broken / seed.SEED_FILE)
    assert not other.db_path.exists()
    (broken / seed.MANIFEST_FILE).write_bytes(files[MANIFEST_URL])
    with pytest.raises(seed.SeedError, match="empreinte"):
        seed.install_file(other, broken)
    with pytest.raises(seed.SeedError, match="introuvable"):
        seed.install_file(other, tmp_path / "absent.gz")
    args = ["--no-env-file", "--data-dir", str(tmp_path / "cli"), "--journal-dir", str(settings.journal_dir)]
    assert cli.main([*args, "seed", "install", str(out)]) == 0
    assert cli.main([*args, "seed", "install", str(out)]) == 1  # already filled
