# SPDX-License-Identifier: GPL-3.0-or-later
"""Public site fixtures and journal-only observations for inherited D419 contracts."""

import json
from datetime import UTC, datetime, timedelta

from emerit import trials
from tests.test_candidates import RULES, _market, _res, _ring, _site, _station, _system


def site(conn, *, address=1700, name="Twin", rings=None):
    """Prepare public observations, never visits, mining sessions or sales."""
    rings = rings or [("2 A Ring", "eRingClass_Metalic", {"platinum": 200000})]
    _system(conn, address, name, "Zemina Torval", "Exploited")
    _res(conn, address, "res_hazardous", "eddn", 3)
    _station(conn, address * 10 + 1, address, name + " Port", "L")
    for index, (suffix, klass, prices) in enumerate(rings, 1):
        _ring(conn, address, name, index * 10, name + " " + suffix.split()[0], [(name + " " + suffix, klass)])
        _site(conn, address, name, suffix, "Hazardous")
        for material, price in prices.items():
            _market(conn, address * 10 + 1, material, price, 3000, 2)


def journal_sessions(conn, settings, sessions, *, address=1700, name="Twin", same_times=False):
    """Derive each synthetic session from ordered journal events only."""
    start = datetime(2026, 9, 14, 17, tzinfo=UTC)
    records = []

    def event(seconds, kind, **payload):
        stamp = (start + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")
        records.append({"timestamp": stamp, "event": kind, **payload})

    event(0, "FSDJump", StarSystem=name, SystemAddress=address)
    for number, (ring, observations) in enumerate(sessions):
        offset = 1 if same_times else 1 + number * 600
        event(offset, "SupercruiseExit", BodyType="PlanetaryRing", Body=ring)
        for index, observation in enumerate(observations, 1):
            event(offset + index, "ProspectedAsteroid", **observation)
        event(offset + 180, "MiningRefined", Type="platinum")
        event(offset + 240, "SupercruiseEntry")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO journal_files (file_id,file_name,first_seen_at) VALUES (1,'synthetic-contract',?)",
        (records[0]["timestamp"],),
    )
    for index, record in enumerate(records, 1):
        conn.execute(
            "INSERT INTO journal_events (event_id,file_id,line_no,byte_offset,timestamp,event,system_address,"
            "star_system,payload,ingested_at) VALUES (?,1,?,0,?,?,?,?,?,?)",
            (
                index,
                index,
                record["timestamp"],
                record["event"],
                address,
                name,
                json.dumps(record),
                record["timestamp"],
            ),
        )
    conn.execute("COMMIT")
    assert trials.rebuild(conn, settings, RULES)


def material(name, proportion, **extra):
    return {"Materials": [{"Name": name, "Proportion": proportion}], **extra}
