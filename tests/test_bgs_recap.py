# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Dedicated faction recaps preserve the received counters and personal scope."""

from __future__ import annotations

import copy
import json
import sqlite3
from dataclasses import asdict, fields
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any

import pytest

from emerit import bgs_recap, contribution, i18n, share
from emerit.config import Settings

NOW = datetime(2026, 9, 25, 12, tzinfo=UTC)
FACTION = "Faction <A & B>"
BIG = 2**53 + 1


def _work(**changes: Any) -> dict[str, Any]:
    return {**asdict(contribution.FactionWork()), **changes}


def _system(address: int, name: str, **work: Any) -> dict[str, Any]:
    return {
        "address": address,
        "name": name,
        "faction": _work(**work),
        "faction_present": True,
        "influence": 0.45,
        "influence_delta": -0.05,
        "target": True,
        "power": "POWER_SENTINEL",
        "state": "STATE_SENTINEL",
        "merits": {"reinforcement": 987654321},
        "cp": {"reinforcement": 123456789},
        "share": {"private": "SHARE_SENTINEL"},
        "last_at": "VISIT_TIME_SENTINEL",
        "distance_ly": "DISTANCE_SENTINEL",
        "position": "POSITION_SENTINEL",
        "personal_target": "PERSONAL_TARGET_SENTINEL",
    }


def _summary() -> dict[str, Any]:
    return {
        "faction": FACTION,
        "power": "POWER_SENTINEL",
        "period": "tick",
        "period_label": "depuis le tick",
        "start": "2026-09-24T07:00:00Z",
        "end": "2026-09-25T12:00:00Z",
        "totals": {
            "faction": _work(
                missions=1,
                influence_up=3,
                influence_down=2,
                bounties=1_200_000,
                trade=20_000,
                exploration=6_000,
                organic=2_000_000,
                failed=1,
                power_kills=2,
                faction_kills=3,
            ),
            "total_merits": 987654321,
        },
        "groups": [
            {"key": "squad", "systems": [_system(5, "Zulu", missions=1, influence_up=3)]},
            {"key": "power", "systems": [_system(6, "Beta", bounties=1_200_000, trade=20_000)]},
            {"key": "faction", "systems": [_system(7, "Gamma", exploration=6_000, organic=2_000_000)]},
            {
                "key": "other",
                "systems": [
                    _system(8, "Alpha", influence_down=2, failed=1, power_kills=2, faction_kills=3),
                    _system(9, "PP_ONLY_SENTINEL"),
                ],
            },
        ],
        "idle_targets": [{"address": 10, "name": "IDLE_TARGET_SENTINEL"}],
    }


def test_field_selection_follows_the_canonical_owner() -> None:
    assert bgs_recap.FIELDS == tuple(item.name for item in fields(contribution.FactionWork))
    assert len(bgs_recap.FIELDS) == 10
    for unknown in ({}, None, {"metadata": "present"}, {"missions": True}, {"trade": float("nan")}):
        assert not bgs_recap.has_work(unknown)


@pytest.mark.parametrize("field", bgs_recap.FIELDS)
def test_each_counter_is_sufficient_including_harm_neutral_and_steps(field: str) -> None:
    assert bgs_recap.has_work({field: 1})
    assert not bgs_recap.has_work({field: 0})


def test_system_selection_is_an_unmarked_union_not_a_powerplay_or_target_filter() -> None:
    data = _summary()
    before = copy.deepcopy(data)
    data["groups"].append({"key": "other", "systems": [data["groups"][0]["systems"][0]]})
    assert [row["name"] for row in bgs_recap.systems(data)] == ["Alpha", "Beta", "Gamma", "Zulu"]
    data["groups"].pop()
    assert data == before
    data["faction"] = None
    assert bgs_recap.systems(data) == []


def test_five_cells_keep_every_counter_raw_keys_and_observed_influence_distinct() -> None:
    data = _summary()
    (alpha, beta, gamma, zulu) = bgs_recap.rows(data, lang=i18n.lang("fr"))
    assert all(len(row["cells"]) == 5 for row in (alpha, beta, gamma, zulu))
    assert alpha["address"] == 8 and alpha["name"] == "Alpha"
    assert alpha["cells"][1][0] == "Missions terminées : 0\nCrans favorables : +0\nCrans défavorables : −2"
    assert alpha["cells"][3][0] == (
        "Missions échouées ou abandonnées : 1\nAgents de puissance abattus dans la juridiction : 2\nAutres meurtres dans la juridiction : 3"
    )
    assert beta["cells"][2][0] == (
        "Primes et obligations remises : 1,2 M cr\nBénéfice commercial : 20 k cr\nDonnées d'exploration vendues : 0 cr\nDonnées biologiques vendues : 0 cr"
    )
    assert beta["cells"][2][1] == (1_200_000, 20_000, 0, 0)
    assert "Données d'exploration vendues : 6 000 cr" in gamma["cells"][2][0]
    assert "Données biologiques vendues : 2,0 M cr" in gamma["cells"][2][0]
    assert (
        alpha["cells"][4][0]
        == "Influence relevée : 45,0 %\nÉvolution observée : −5,0 pt infl.\nDate du relevé inconnue"
    )
    assert "collective" in alpha["cells"][4][2] and alpha["cells"][4][1] == 0.45
    assert "VISIT_TIME_SENTINEL" not in json.dumps((alpha, beta, gamma, zulu))


def test_absent_counters_and_influence_remain_unknown_while_explicit_zero_is_visible() -> None:
    data = _summary()
    data["groups"] = [
        {
            "key": "other",
            "systems": [
                {
                    "address": 1,
                    "name": "Partial",
                    "faction": {"missions": 1},
                    "faction_present": True,
                    "influence": 0,
                    "influence_delta": 0,
                }
            ],
        }
    ]
    row = bgs_recap.rows(data, lang=i18n.lang("fr"))[0]
    assert row["cells"][1][0] == "Missions terminées : 1\nCrans favorables : inconnu\nCrans défavorables : inconnu"
    assert "Primes et obligations remises : inconnu" in row["cells"][2][0]
    assert row["cells"][2][1] == (-1, -1, -1, -1)
    assert row["cells"][4][0] == "Influence relevée : 0,0 %\nÉvolution observée : 0,0 pt infl.\nDate du relevé inconnue"
    data["groups"][0]["systems"][0]["influence"] = None
    assert "Influence relevée : inconnu" in bgs_recap.rows(data, lang=i18n.lang("fr"))[0]["cells"][4][0]


@pytest.mark.parametrize("code", ("fr", "en"))
def test_exact_integer_counts_are_not_rounded_through_float(code: str) -> None:
    data = _summary()
    data["totals"]["faction"]["missions"] = BIG
    expected = "9 007 199 254 740 993" if code == "fr" else "9,007,199,254,740,993"
    assert expected in bgs_recap.summary_lines(data, lang=i18n.lang(code))[0]


def test_three_summary_groups_read_canonical_totals_even_when_details_are_filtered() -> None:
    data = _summary()
    data["groups"] = []
    lines = bgs_recap.summary_lines(data, lang=i18n.lang("fr"))
    assert len(lines) == 3
    assert lines[0] == "Missions terminées : 1\nCrans favorables : +3\nCrans défavorables : −2"
    assert "1,2 M cr" in lines[1] and "2,0 M cr" in lines[1]
    assert "Autres meurtres dans la juridiction : 3" in lines[2]
    data["faction"] = None
    missing = bgs_recap.summary_lines(data, lang=i18n.lang("fr"))
    assert len(missing) == 3 and missing[1:] == ["", ""] and "Aucune faction suivie" in missing[0]


@pytest.mark.parametrize("scope", ("bgs",))
def test_dispatcher_report_has_only_the_personal_faction_content(scope: str) -> None:
    data = _summary()
    before = copy.deepcopy(data)
    payload = share.activity_report(data, scope=scope, signature="CMDR Synthetic", now=NOW, lang=i18n.lang("fr"))
    assert payload["username"] == "Emerit · Bilan" and payload["allowed_mentions"] == {"parse": []}
    assert payload["embeds"][0]["title"] == "📋 Bilan de CMDR Synthetic · Bilan BGS · ce cycle Powerplay"
    text = json.dumps(payload, ensure_ascii=False)
    for excluded in (
        "POWER_SENTINEL",
        "STATE_SENTINEL",
        "SHARE_SENTINEL",
        "VISIT_TIME_SENTINEL",
        "POSITION_SENTINEL",
        "DISTANCE_SENTINEL",
        "PERSONAL_TARGET_SENTINEL",
        "IDLE_TARGET_SENTINEL",
        "PP_ONLY_SENTINEL",
        "987654321",
        "123456789",
        "★",
        "45,0 %",
        "−5,0 pts",
        "−5,0 pt infl.",
    ):
        assert excluded not in text
    assert [field["name"] for field in payload["embeds"][1]["fields"]] == ["Alpha", "Beta", "Gamma", "Zulu"]
    assert "Faction suivie : Faction <A & B>" in payload["embeds"][0]["description"]
    assert "Crans défavorables : −2" in text and "Autres meurtres dans la juridiction : 3" in text
    assert payload["embeds"][-1]["timestamp"] == "2026-09-25T12:00:00Z"
    assert data == before
    rendered = share.preview_html(payload, now=NOW, lang=i18n.lang("fr"))

    class Parsed(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.text = []
            self.tags = []

        def handle_data(self, data):
            self.text.append(data)

        def handle_starttag(self, tag, attrs):
            self.tags.append(tag)

    parsed = Parsed()
    parsed.feed(rendered)
    assert "<A & B>" not in rendered
    assert FACTION in "".join(parsed.text)
    assert not {"a", "script"}.intersection(parsed.tags)


def test_no_faction_and_no_recorded_work_are_different_report_states() -> None:
    data = _summary()
    data["groups"] = []
    data["totals"]["faction"] = _work()
    empty = share.activity_report(data, scope="bgs", now=NOW, lang=i18n.lang("fr"))
    assert "Aucune action relevée" in empty["embeds"][0]["description"]
    assert "Missions terminées : 0" in empty["embeds"][0]["description"]
    data["faction"] = None
    absent = share.activity_report(data, scope="bgs", now=NOW, lang=i18n.lang("fr"))
    assert "Aucune faction suivie" in absent["embeds"][0]["description"]
    assert "Missions terminées : 0" not in absent["embeds"][0]["description"]


def test_missing_details_do_not_turn_nonzero_received_totals_into_a_claim_of_no_action() -> None:
    data = _summary()
    data["groups"] = []
    payload = share.activity_report(data, scope="bgs", now=NOW, lang=i18n.lang("fr"))
    assert "Missions terminées : 1" in payload["embeds"][0]["description"]
    assert "Aucune action relevée" not in payload["embeds"][0]["description"]


def test_report_announces_count_when_discord_limits_remove_more_than_the_requested_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _summary()
    work = data["totals"]["faction"]
    data["groups"] = [
        {"key": "other", "systems": [_system(index, f"System {index:02d}" + "x" * 200, **work) for index in range(20)]}
    ]
    data["faction"] = "Synthetic faction " + "z" * 3000
    observed_raw_sizes = []
    original_fit = share._fit

    def observe_fit(payload):
        observed_raw_sizes.append(share._size(payload))
        return original_fit(payload)

    monkeypatch.setattr(share, "_fit", observe_fit)
    payload = share.activity_report(data, scope="bgs", now=NOW, per_group=8, lang=i18n.lang("fr"))
    body = payload["embeds"][1]
    shown = len(body.get("fields") or [])
    assert any(size > share.LIMITS["total"] for size in observed_raw_sizes)
    assert 0 < shown < 8
    assert body["description"] == f"{20 - shown} autres systèmes dans Emerit."
    assert "Missions terminées : 1" in payload["embeds"][0]["description"]
    assert share._size(payload) <= share.LIMITS["total"]
    assert all(len(field["value"]) <= share.LIMITS["value"] for field in body.get("fields") or [])


def test_rendering_a_received_snapshot_opens_no_reader_or_file(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _summary()
    language = i18n.lang("fr")

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("received faction projections must not open another reader")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    assert len(bgs_recap.rows(data, lang=language)) == 4
    assert len(bgs_recap.summary_lines(data, lang=language)) == 3
    assert bgs_recap.report(data, lang=language, signature="Synthetic", now=NOW)["username"] == "Emerit · Bilan"


def test_native_snapshot_keeps_mission_steps_in_a_second_system_and_honest_kill_categories(settings: Settings) -> None:
    from tests.test_contribution import AILLEURS, MAISON, _prepare
    from tests.test_contribution import _summary as native_summary

    conn = _prepare(settings)
    try:
        data = native_summary(conn)
    finally:
        conn.close()
    rows = {entry["address"]: entry for entry in bgs_recap.rows(data, lang=i18n.lang("fr"))}
    assert rows[AILLEURS]["cells"][1][0] == "Missions terminées : 0\nCrans favorables : +2\nCrans défavorables : −0"
    assert "Primes et obligations remises : 1,2 M cr" in rows[MAISON]["cells"][2][0]
    assert "Agents de puissance abattus dans la juridiction : 2" in rows[MAISON]["cells"][3][0]
    assert "Autres meurtres dans la juridiction : 2" in rows[MAISON]["cells"][3][0]
    assert data["totals"]["faction"]["missions"] == 2
    report = share.activity_report(data, scope="bgs", now=NOW, lang=i18n.lang("fr"))
    fields_by_name = {entry["name"]: entry["value"] for entry in report["embeds"][1]["fields"]}
    assert "Missions terminées : 0\nCrans favorables : +2" in fields_by_name["Lyre Ailleurs"]


@pytest.mark.parametrize("field", ("influence_up", "influence_down", "failed", "power_kills", "faction_kills"))
def test_the_existing_faction_filter_also_keeps_previously_hidden_counters(field: str) -> None:
    from emerit.app import present

    data = _summary()
    data["groups"] = [{"key": "other", "systems": [_system(1, "Only this action", **{field: 1})]}]
    assert present.activity_rows(data)[0]["faction_work"] is True
