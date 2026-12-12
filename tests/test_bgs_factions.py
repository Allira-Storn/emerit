# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Synthetic all-faction BGS attribution, projections and bounded reports."""

from __future__ import annotations

import copy
import json
import sqlite3
from datetime import UTC
from pathlib import Path

import pytest

from emerit import bgs_factions, contribution, i18n, share
from tests.test_bgs_mission_facts import NOW, POWER, RULES, effect, influence, mission, seed


def snapshot(conn, events, *, faction=None, lang="fr"):
    seed(conn, events)
    loaded = contribution.load_recap(conn, RULES, power=POWER, faction=faction, squad=(), period="today", now=NOW)
    return loaded, {
        "schema_version": 1,
        "identity": {"generation": 0, "snapshot_id": 1},
        "facts": loaded["bgs_facts"],
        "computed_at": NOW.isoformat(),
        "report_lang": i18n.lang(lang),
        "signature": "Synthetic Commander",
    }


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_ally_and_opponent_effects_are_visible_without_a_followed_faction(conn, lang):
    loaded, data = snapshot(
        conn,
        [
            mission(
                effect("Empire Ally", influence(11, "UpGood", "+++")),
                effect("Federal Main", influence(11, "DownBad", "++")),
            ),
            mission(
                effect("Empire Ally", influence(12, "DownBad", "+")),
                effect("Federal Main", influence(11, "UpGood", "+")),
            ),
        ],
        lang=lang,
    )
    bgs_factions.validate(data)
    assert loaded["activity"]["faction"] is None and loaded["activity"]["totals"]["total_merits"] == 0
    assert bgs_factions.action_count(data) == 2
    assert [x["name"] for x in bgs_factions.faction_options(data, lang=data["report_lang"])] == [
        "Empire Ally",
        "Federal Main",
    ]
    ally = bgs_factions.rows(data, lang=data["report_lang"], faction_key="empireally")
    assert len(ally) == 2 and sum(x["action_count"] for x in ally) == 2
    assert all(len(x["cells"]) == 5 for x in ally)
    text = "\n".join(bgs_factions.summary_lines(data, lang=data["report_lang"], faction_key="empireally"))
    assert "+3" in text and "−1" in text
    report = share.activity_report(
        loaded["activity"], lang=data["report_lang"], signature=data["signature"], bgs_snapshot=data
    )
    rendered = json.dumps(report, ensure_ascii=False)
    assert "Empire Ally" in rendered and "Federal Main" in rendered and "BGS" in rendered
    first = report["embeds"][0]["description"]
    assert data["report_lang"].tr("Powerplay") in first
    assert data["report_lang"].tr("Aucun mérite sur la période.") in first
    assert (
        "BGS" in first and data["report_lang"].tr("Actions relevées attribuables aux factions : {0}").format(2) in first
    )
    assert "VALE" not in rendered and "SystemAddress" not in rendered


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_combat_bonds_separate_awards_and_redemption_without_crediting_the_opponent(conn, lang):
    bond = {"event": "FactionKillBond", "AwardingFaction": "Allies", "VictimFaction": "Opponents"}
    loaded, data = snapshot(
        conn,
        [
            dict(bond, Reward=400),
            dict(bond, Reward=150),
            {"event": "GameModeChange", "GameMode": "Operation"},
            dict(bond, Reward=777),
            {"event": "GameModeChange", "GameMode": "Open"},
            {"event": "FSDJump", "StarSystem": "Eleven", "SystemAddress": 11},
            {"event": "RedeemVoucher", "Type": "CombatBond", "Amount": 550, "Faction": "Allies"},
        ],
        faction="Allies",
        lang=lang,
    )
    bgs_factions.validate(data)
    language = data["report_lang"]
    assert loaded["activity"]["totals"]["faction"]["bounties"] == 550
    assert bgs_factions.action_count(data, faction_key="allies") == 3
    assert [f["name"] for f in data["facts"]["factions"]] == ["Allies"]
    by_place = {r["name"]: r for r in bgs_factions.rows(data, lang=language, faction_key="allies")}
    earned = by_place["Origin"]["cells"][3][0]
    redeemed = by_place["Eleven"]["cells"][3][0]
    assert "(2)" in earned and "550" in earned and "550" in redeemed and earned != redeemed
    details = bgs_factions.detail_rows(data, lang=language, row_key=by_place["Origin"]["key"])
    assert len(details) == 2 and all("Opponents" in row["cells"][4][0] for row in details)
    preview = bgs_factions.report(data, lang=language, faction_key="allies", kind="activity_bgs")
    rendered = json.dumps(preview, ensure_ascii=False)
    assert earned in rendered and redeemed in rendered


def test_incomplete_combat_bond_does_not_infer_faction_or_value(conn):
    _, data = snapshot(conn, [{"event": "FactionKillBond", "VictimFaction": "Opponent", "Reward": True}])
    bgs_factions.validate(data)
    assert not data["facts"]["factions"]
    coverage = data["facts"]["coverage"]
    assert coverage["unknown_amount_event_count"] == coverage["events_without_named_faction"] == 1


def test_each_existing_nonmission_population_is_attributed_by_its_own_basis(conn):
    events = [
        {"event": "Docked", "StationFaction": {"Name": "Station A"}},
        {"event": "MarketSell", "TotalSale": 1000, "AvgPricePaid": 20, "Count": 10},
        {"event": "MarketSell", "TotalSale": 100, "AvgPricePaid": 20, "Count": 10},
        {"event": "SellExplorationData", "TotalEarnings": 1234},
        {"event": "SellOrganicData", "BioData": [{"Value": 10, "Bonus": 20}]},
        {
            "event": "RedeemVoucher",
            "Type": "bounty",
            "Amount": 999999,
            "Factions": [{"Faction": "Station A", "Amount": 7}, {"Faction": "Station B", "Amount": 11}],
        },
        {"event": "MissionAbandoned", "MissionID": 999},
        {"event": "CommitCrime", "CrimeType": "murder", "Faction": "Jurisdiction"},
    ]
    loaded, data = snapshot(conn, events, faction="Station A")
    old = contribution.load(conn, RULES, power=POWER, faction="Station A", squad=(), period="today", now=NOW)
    assert loaded["activity"] == old
    assert old["totals"]["faction"]["trade"] == 800
    facts = data["facts"]
    assert facts["coverage"]["event_count"] == 7 and facts["coverage"]["attributed_event_count"] == 6
    assert bgs_factions.action_count(data, faction_key="stationa") == 5
    assert bgs_factions.action_count(data, faction_key="stationb") == 1
    voucher = next(e for e in facts["events"] if e["kind"] == "bounties")
    assert [a["amount"] for a in voucher["assignments"]] == [7, 11]
    assert bgs_factions.action_count(data, unattributed=True) == 1
    assert any(e["kind"] == "trade" and e["assignments"][0]["amount"] == 0 for e in facts["events"])


def test_duplicate_effects_unknown_dimensions_and_zero_are_not_collapsed(conn):
    _, data = snapshot(
        conn,
        [
            mission(
                effect(
                    "A", influence(11, "UpGood", ""), influence(12, "DownBad", None), influence(None, "UpGood", "++")
                ),
                effect("A", influence(11, "UpGood", "+")),
                effect(None, influence()),
                {"Faction": "B"},
            ),
            mission(effect("A", influence(11))),
        ],
    )
    assert bgs_factions.action_count(data) == 2
    assert bgs_factions.action_count(data, faction_key="a") == 2
    assert bgs_factions.action_count(data, unattributed=True) == 1
    rows = bgs_factions.rows(data, lang=data["report_lang"], faction_key="a")
    assert len(rows) == 3 and sum(r["action_count"] for r in rows) == 4
    assert bgs_factions.action_count(data, row_key='["a",null]') == 1
    detail = bgs_factions.detail_rows(data, lang=data["report_lang"], faction_key="a")
    assert len(detail) == 2 and all(set(r) == {"key", "event_key", "cells"} for r in detail)
    assignments = data["facts"]["events"][0]["assignments"]
    assert any(a["quantity_state"] == "known" and a["amount"] == 0 for a in assignments)
    assert any(a["quantity_state"] == "unknown" and a["direction"] == "down" for a in assignments)
    assert any(a["quantity_state"] == "none" and a["faction_key"] == "b" for a in assignments)


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_bgs_only_report_preserves_actions_without_an_attributable_faction(conn, lang):
    loaded, data = snapshot(
        conn, [mission(), {"event": "MarketSell", "TotalSale": 150, "AvgPricePaid": 50, "Count": 1}], lang=lang
    )
    language = data["report_lang"]
    assert data["facts"]["coverage"]["event_count"] == 2
    assert bgs_factions.action_count(data) == 0
    assert bgs_factions.action_count(data, unattributed=True) == 2
    payload = share.activity_report(
        loaded["activity"], lang=language, scope="bgs", signature=data["signature"], bgs_snapshot=data
    )
    text = json.dumps(payload, ensure_ascii=False)
    assert language.tr(bgs_factions.EMPTY) not in text
    assert language.tr(bgs_factions.EMPTY_ATTRIBUTABLE) in text
    assert language.tr("Actions relevées attribuables aux factions : {0}").format(0) in text
    label = language.tr("Actions avec des éléments non attribués : {0}").format(2)
    assert label in payload["embeds"][0]["description"]
    detail = next(e for e in payload["embeds"] if e["title"] == label)
    assert len(detail["fields"]) == 2
    assert language.tr(bgs_factions.EXTRA_REASONS["unknown_station_faction"]) in text
    assert "Powerplay" not in text
    assert share._size(payload) <= share.LIMITS["total"]


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_bgs_only_report_keeps_named_and_unnamed_parts_without_adding_the_counts(conn, lang):
    _, data = snapshot(
        conn,
        [
            mission(effect("A", influence(11, "UpGood", "+++")), effect(None, influence(12, "DownBad", "++"))),
            {"event": "MarketSell", "TotalSale": 150, "AvgPricePaid": 50, "Count": 1},
        ],
        lang=lang,
    )
    language = data["report_lang"]
    assert data["facts"]["coverage"]["event_count"] == 2
    assert bgs_factions.action_count(data) == 1
    assert bgs_factions.action_count(data, unattributed=True) == 2
    payload = bgs_factions.report(data, lang=language)
    text = json.dumps(payload, ensure_ascii=False)
    assert language.tr(bgs_factions.EMPTY) not in text and language.tr(bgs_factions.EMPTY_ATTRIBUTABLE) not in text
    assert language.tr("Actions relevées attribuables aux factions : {0}").format(1) in text
    label = language.tr("Actions avec des éléments non attribués : {0}").format(2)
    assert label in payload["embeds"][0]["description"]
    assert len(next(e for e in payload["embeds"] if e["title"] == label)["fields"]) == 2
    assert (
        len(
            next(e for e in payload["embeds"] if e["title"] == language.tr("Faction et système ({0})").format(1))[
                "fields"
            ]
        )
        == 1
    )
    assert language.tr(bgs_factions.NONADDITIVE) in text
    scoped = bgs_factions.report(data, lang=language, faction_key="a")
    assert label not in json.dumps(scoped, ensure_ascii=False)


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_each_mission_effect_detail_keeps_its_own_system_and_direction(conn, lang):
    _, data = snapshot(
        conn, [mission(effect("A", influence(11, "UpGood", "+++"), influence(12, "DownBad", "++")))], lang=lang
    )
    language = data["report_lang"]
    table = bgs_factions.rows(data, lang=language, faction_key="a")
    assert len(table) == 2
    assert [language.tr(label) for label in bgs_factions.COLUMNS] == [
        language.tr(label) for label in ("Faction", "Système", "Missions et crans", "Crédits relevés", "Autres actions")
    ]
    assert all(len(row["cells"]) == 5 and all(len(cell) == 3 for cell in row["cells"]) for row in table)
    by_system = {row["name"]: row for row in table}
    assert set(by_system) == {"Eleven", "Twelve"}
    assert by_system["Eleven"]["cells"][0][0] == by_system["Twelve"]["cells"][0][0] == "A"
    assert by_system["Eleven"]["cells"][1][0] == "Eleven"
    assert by_system["Twelve"]["cells"][1][0] == "Twelve"
    assert by_system["Eleven"]["cells"][2][0] == "\n".join(
        [language.tr("Missions terminées : {0}").format(1), language.tr("Crans favorables : {0}").format("+3")]
    )
    assert by_system["Twelve"]["cells"][2][0] == "\n".join(
        [language.tr("Missions terminées : {0}").format(1), language.tr("Crans défavorables : {0}").format("−2")]
    )
    assert all(row["cells"][3][0] == row["cells"][4][0] == "" for row in table)
    assert [by_system[name]["action_count"] for name in ("Eleven", "Twelve")] == [1, 1]
    assert by_system["Eleven"]["event_keys"] == by_system["Twelve"]["event_keys"]
    assert bgs_factions.action_count(data, faction_key="a") == 1
    details = bgs_factions.detail_rows(data, lang=language, faction_key="a")
    assert len(details) == 1
    lines = details[0]["cells"][4][0].splitlines()
    eleven = next(line for line in lines if line.startswith("A · Eleven · "))
    twelve = next(line for line in lines if line.startswith("A · Twelve · "))
    assert language.tr(bgs_factions.bgs_missions.DIRECTIONS["up"]) in eleven
    assert language.tr("Crans relevés : {0}").format(3) in eleven
    assert "Twelve" not in eleven
    assert language.tr(bgs_factions.bgs_missions.DIRECTIONS["down"]) in twelve
    assert language.tr("Crans relevés : {0}").format(2) in twelve
    assert "Eleven" not in twelve
    scoped = bgs_factions.detail_rows(data, lang=language, row_key='["a",11]')[0]["cells"][4][0]
    assert eleven in scoped and "Twelve" not in scoped


@pytest.mark.parametrize("bad", [True, -1, 1.0, "1", None])
def test_malformed_counts_are_refused_instead_of_becoming_zero(conn, bad):
    _, data = snapshot(conn, [mission(effect("A", influence()))])
    data["facts"]["coverage"]["event_count"] = bad
    with pytest.raises(ValueError):
        bgs_factions.overview(data, lang=data["report_lang"])


@pytest.mark.parametrize("entry_index,direction", [(0, None), (None, "up"), (0, "up")])
def test_absent_mission_quantity_cannot_claim_an_influence_entry(conn, entry_index, direction):
    _, data = snapshot(conn, [mission(effect("A"))])
    bgs_factions.validate(data)
    assignment = data["facts"]["events"][0]["assignments"][0]
    assert assignment["quantity_state"] == "none"
    assignment["entry_index"] = entry_index
    assignment["direction"] = direction
    with pytest.raises(ValueError, match="absent BGS quantity"):
        bgs_factions.validate(data)


@pytest.mark.parametrize("key", ["missing", "", True])
def test_unknown_faction_selection_cannot_share_a_different_faction(conn, key):
    _, data = snapshot(conn, [mission(effect("A", influence()))])
    with pytest.raises(ValueError):
        bgs_factions.report(data, lang=data["report_lang"], faction_key=key)


def test_projections_and_frozen_reports_read_no_database_file_or_mutable_selection(conn, monkeypatch):
    loaded, data = snapshot(conn, [mission(effect("A", influence()))])
    before = copy.deepcopy(data)
    before["report_lang"] = data["report_lang"]
    language = data["report_lang"]
    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: pytest.fail("unexpected SQL reader"))
    monkeypatch.setattr(Path, "read_bytes", lambda *_a, **_k: pytest.fail("unexpected file reader"))
    for operation in (
        bgs_factions.overview,
        bgs_factions.faction_options,
        bgs_factions.rows,
        bgs_factions.summary_lines,
        bgs_factions.detail_rows,
        bgs_factions.report,
    ):
        operation(data, lang=language)
    assert data == before
    for scope in ("all", "bgs"):
        share.activity_report(
            loaded["activity"], lang=language, scope=scope, signature=data["signature"], bgs_snapshot=data
        )


def test_large_integer_and_unqueryable_system_identity_remain_exact(conn):
    _, data = snapshot(
        conn,
        [
            mission(effect("A", influence(2**63 + 1, "UpGood", "+"))),
            {"event": "RedeemVoucher", "Type": "CombatBond", "Faction": "A", "Amount": 2**53 + 1},
        ],
    )
    assert any(a["system_address"] == 2**63 + 1 for e in data["facts"]["events"] for a in e["assignments"])
    text = "\n".join(bgs_factions.summary_lines(data, lang=i18n.lang("en")))
    assert "9,007,199,254,740,993" in text


def test_discord_budget_keeps_bgs_and_counts_actual_omitted_rows(conn):
    events = [mission(*(effect("Faction " + str(i) + "x" * 180, influence(11)) for i in range(30)))]
    loaded, data = snapshot(conn, events)
    for scope in ("all", "bgs"):
        payload = share.activity_report(
            loaded["activity"],
            lang=data["report_lang"],
            scope=scope,
            signature=data["signature"],
            bgs_snapshot=data,
            per_group=8,
        )
        assert share._size(payload) <= share.LIMITS["total"]
        assert any("BGS" in e.get("title", "") for e in payload["embeds"])
        retained = sum(len(e.get("fields", [])) for e in payload["embeds"])
        omitted = 30 - retained
        assert any(
            f"Lignes supplémentaires dans Emerit : {omitted}" in e.get("description", "") for e in payload["embeds"]
        )


@pytest.mark.parametrize("lang", ["fr", "en"])
@pytest.mark.parametrize("long_merit_line", [False, True])
def test_long_mixed_powerplay_bgs_report_protects_both_summaries_and_counts_final_omissions(
    conn, lang, long_merit_line, monkeypatch
):
    events = []
    total_rows = 35
    for index in range(total_rows):
        events.extend(
            [
                {
                    "event": "FSDJump",
                    "SystemAddress": 1000 + index,
                    "StarSystem": "Powerplay " + str(index) + "p" * 180,
                    "ControllingPower": POWER,
                    "PowerplayState": "Exploited",
                },
                {"event": "PowerplayMerits", "Power": POWER, "MeritsGained": 100, "TotalMerits": (index + 1) * 100},
            ]
        )
    events.append(mission(*(effect("Faction " + str(index) + "f" * 180, influence(11)) for index in range(total_rows))))
    loaded, data = snapshot(conn, events, lang=lang)
    language = data["report_lang"]
    assert loaded["activity"]["totals"]["total_merits"] == 3500
    assert sum(len(group["systems"]) for group in loaded["activity"]["groups"]) == total_rows
    assert len(bgs_factions.rows(data, lang=language)) == total_rows
    if long_merit_line:
        # A long formatted PP line must not consume the first block's BGS reserve.
        monkeypatch.setattr(share, "merits_line", lambda *_a, **_k: "PP_READABLE " + "m" * 3000)
    payload = share.activity_report(
        loaded["activity"], lang=language, scope="all", signature=data["signature"], bgs_snapshot=data, per_group=8
    )
    first = payload["embeds"][0]["description"]
    bgs_heading = language.tr("BGS · toutes les factions avec des actions relevées")
    count = language.tr("Actions relevées attribuables aux factions : {0}").format(1)
    assert bgs_heading in first and count in first
    assert language.tr("Factions nommées : {0}").format(total_rows) in first
    if long_merit_line:
        assert "PP_READABLE" in first and "m" * 601 not in first
    else:
        assert language.tr("Mérites : {0}").split("{0}")[0] in first
    compact = share.to_markdown(payload, lang=language)
    assert len(compact) <= share.MESSAGE_LIMIT and "BGS" in compact and count in compact
    assert ("PP_READABLE" if long_merit_line else language.tr("Mérites : {0}").split("{0}")[0]) in compact
    assert share._size(payload) <= share.LIMITS["total"]
    for title in ("Détail Powerplay", "Détail BGS"):
        section = next(embed for embed in payload["embeds"] if embed["title"] == language.tr(title))
        retained = len(section.get("fields", []))
        omitted = total_rows - retained
        assert 0 <= retained <= 8 and omitted > 0
        assert section["description"] == language.tr("Lignes supplémentaires dans Emerit : {0}").format(omitted)


def _timed(conn, events):
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO journal_files(file_id,file_name,first_seen_at) VALUES(1,'Synthetic.log',?)", (NOW.isoformat(),)
    )
    for key, (stamp, event) in enumerate(events, 1):
        conn.execute(
            "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,payload,ingested_at) VALUES(?,1,?,0,?,?,?,?)",
            (key, key, stamp, event["event"], json.dumps(event), NOW.isoformat()),
        )
    conn.execute("COMMIT")


@pytest.mark.parametrize("location_docked", [False, True])
def test_station_seed_proof_is_distinct_from_the_legacy_owner(conn, location_docked):
    _timed(
        conn,
        [
            ("2026-10-24T21:00:00Z", {"event": "Docked", "StationFaction": {"Name": "Old Owner"}}),
            (
                "2026-10-24T23:00:00Z",
                {
                    "event": "Location" if location_docked else "FSDJump",
                    "SystemAddress": 12,
                    "StarSystem": "New Place",
                    "Docked": location_docked,
                    "StationFaction": {"Name": "New Owner"},
                },
            ),
            ("2026-10-25T10:00:00Z", {"event": "MarketSell", "Count": 1, "TotalSale": 150, "AvgPricePaid": 50}),
        ],
    )
    loaded = contribution.load_recap(
        conn, RULES, power=POWER, faction="Old Owner", squad=(), period="today", now=NOW, local=UTC
    )
    assert loaded["activity"]["totals"]["faction"]["trade"] == 100
    assignment = loaded["bgs_facts"]["events"][0]["assignments"][0]
    assert assignment["system_address"] == 12 and assignment["system_name"] == "New Place"
    assert assignment["faction_name"] == ("New Owner" if location_docked else None)
    assert ("unknown_station_faction" in assignment["reasons"]) is (not location_docked)


def test_mismatched_docking_proof_and_missing_amount_stay_unknown(conn):
    _, data = snapshot(
        conn,
        [
            {"event": "Docked", "SystemAddress": 999, "StationFaction": {"Name": "Wrong"}},
            {"event": "MarketSell", "Count": 1, "TotalSale": 100},
        ],
    )
    a = data["facts"]["events"][0]["assignments"][0]
    assert a["faction_key"] is None and a["quantity_state"] == "unknown"
    assert {"unknown_station_faction", "unknown_amount"} <= set(a["reasons"])


def test_failed_mission_uses_its_received_acceptance_not_the_followed_faction(conn):
    _timed(
        conn,
        [
            ("2026-10-24T22:00:00Z", {"event": "Location", "SystemAddress": 12, "StarSystem": "Twelve"}),
            ("2026-10-24T23:00:00Z", {"event": "MissionAccepted", "MissionID": 100, "Faction": "Issuer"}),
            ("2026-10-25T10:00:00Z", {"event": "MissionFailed", "MissionID": 100}),
        ],
    )
    loaded = contribution.load_recap(
        conn, RULES, power=POWER, faction=None, squad=(), period="today", now=NOW, local=UTC
    )
    event = loaded["bgs_facts"]["events"][0]
    assert event["kind"] == "failed" and event["giver"] == "Issuer"
    assert event["assignments"][0]["faction_key"] == "issuer" and event["assignments"][0]["amount"] == 1


@pytest.mark.parametrize(
    "docking,expected",
    [
        ({"event": "Docked", "SystemAddress": 12, "StationFaction": {"Name": "Station"}}, "Station"),
        ({"event": "Docked", "SystemAddress": 13, "StationFaction": {"Name": "Station"}}, None),
        ({"event": "Undocked"}, None),
    ],
)
def test_newer_seed_docking_requires_compatible_context(conn, docking, expected):
    _timed(
        conn,
        [
            (
                "2026-10-24T22:00:00Z",
                {
                    "event": "Location",
                    "SystemAddress": 12,
                    "StarSystem": "Twelve",
                    "Docked": True,
                    "StationFaction": {"Name": "Earlier"},
                },
            ),
            ("2026-10-24T23:00:00Z", docking),
            ("2026-10-25T10:00:00Z", {"event": "MarketSell", "TotalSale": 100, "AvgPricePaid": 0, "Count": 1}),
        ],
    )
    loaded = contribution.load_recap(
        conn, RULES, power=POWER, faction=None, squad=(), period="today", now=NOW, local=UTC
    )
    assert loaded["bgs_facts"]["events"][0]["assignments"][0]["faction_name"] == expected


def test_targets_and_the_default_report_still_use_the_legacy_contract(conn):
    loaded, data = snapshot(conn, [mission(effect("A", influence()))], faction="A")
    activity = loaded["activity"]
    for scope in ("all", "targets", "bgs"):
        legacy = share.activity_report(
            activity, lang=data["report_lang"], scope=scope, signature=data["signature"], now=NOW
        )
        if scope == "targets":
            assert (
                share.activity_report(
                    activity,
                    lang=data["report_lang"],
                    scope=scope,
                    signature=data["signature"],
                    now=NOW,
                    bgs_snapshot=data,
                )
                == legacy
            )
        else:
            assert (
                share.activity_report(
                    activity,
                    lang=data["report_lang"],
                    scope=scope,
                    signature=data["signature"],
                    now=NOW,
                    bgs_snapshot=data,
                )
                != legacy
            )


@pytest.mark.parametrize(
    "context_address,dock_address,dock_name,expected",
    [
        (12, None, "Thirteen", None),
        (12, 12, "Thirteen", None),
        (None, None, "Thirteen", None),
        (None, None, "Twelve", "Station"),
        (12, 12, "Twelve", "Station"),
    ],
)
def test_station_proof_refuses_a_contradictory_explicit_system_name(
    conn, context_address, dock_address, dock_name, expected
):
    location = {"event": "Location", "StarSystem": "Twelve"}
    if context_address is not None:
        location["SystemAddress"] = context_address
    dock = {"event": "Docked", "StarSystem": dock_name, "StationFaction": {"Name": "Station"}}
    if dock_address is not None:
        dock["SystemAddress"] = dock_address
    loaded, data = snapshot(
        conn,
        [location, dock, {"event": "MarketSell", "TotalSale": 150, "AvgPricePaid": 50, "Count": 1}],
        faction="Station",
    )
    assignment = data["facts"]["events"][0]["assignments"][0]
    assert assignment["system_name"] == "Twelve" and assignment["system_address"] == context_address
    assert assignment["faction_name"] == expected
    assert ("unknown_station_faction" in assignment["reasons"]) is (expected is None)
    assert loaded["activity"]["totals"]["faction"]["trade"] == (100 if context_address is not None else 0)


@pytest.mark.parametrize("docked,expected", [(True, "Station"), (1, None), ("false", None), (False, None)])
def test_location_station_proof_requires_the_literal_docked_boolean(conn, docked, expected):
    loaded, data = snapshot(
        conn,
        [
            {
                "event": "Location",
                "SystemAddress": 12,
                "StarSystem": "Twelve",
                "Docked": docked,
                "StationFaction": {"Name": "Station"},
            },
            {"event": "MarketSell", "TotalSale": 150, "AvgPricePaid": 50, "Count": 1},
        ],
        faction="Station",
    )
    assignment = data["facts"]["events"][0]["assignments"][0]
    assert assignment["faction_name"] == expected
    assert ("unknown_station_faction" in assignment["reasons"]) is (expected is None)
    assert loaded["activity"]["totals"]["faction"]["trade"] == (100 if docked else 0)
