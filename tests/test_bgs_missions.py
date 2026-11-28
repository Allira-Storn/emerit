# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure mission-only projections from synthetic captured snapshots."""

from __future__ import annotations

import copy
import json
import sqlite3
from typing import Any

import pytest

from emerit import bgs_missions, i18n, share
from tests.test_bgs_mission_facts import NOW, acquire, effect, influence, mission, seed


def snapshot(conn, *, count: int = 2, lang: str = "fr") -> dict[str, Any]:
    seed(
        conn,
        [
            mission(
                effect("A Corp", influence(), influence(None, "DownBad", None)),
                effect(None, influence()),
                giver="Other Giver",
            )
            for _ in range(count)
        ],
    )
    return {
        "schema_version": 1,
        "identity": {"generation": 0, "snapshot_id": 1},
        "facts": acquire(conn)["mission_facts"],
        "computed_at": NOW.isoformat(),
        "signature": "Synthetic Commander",
        "report_lang": i18n.lang(lang),
    }


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_overview_uses_distinct_events_and_table_rows_have_no_system_navigation(conn, lang) -> None:
    data = snapshot(conn, lang=lang)
    language = i18n.lang(lang)
    before = copy.deepcopy(data)
    before["report_lang"] = data["report_lang"]
    overview = bgs_missions.overview(data, lang=language)
    assert 2 <= len(overview) <= 4
    assert "2" in overview[0] and "1" in overview[1]
    factions = bgs_missions.factions(data, lang=language)
    rows = bgs_missions.rows(data, "acorp", lang=language)
    assert len(factions) == 1 and len(rows) == 2
    assert all("address" not in row for row in [*factions, *rows])
    assert all(len(row["cells"]) == 4 for row in [*factions, *rows])
    assert rows[0]["cells"][1][0] == "Other Giver"
    assert "Eleven" in rows[0]["cells"][2][0]
    assert len(bgs_missions.unattributed_rows(data, lang=language)) == 2
    assert bgs_missions.unattributed_count(data) == 2
    assert data["facts"]["coverage"]["events_without_named_effect"] == 0
    assert data == before


@pytest.mark.parametrize("lang", ["fr", "en"])
@pytest.mark.parametrize("value", [2**53 + 1, 2**63 + 1])
def test_integer_formatting_remains_exact_in_tables_overview_and_report(conn, lang, value) -> None:
    data = snapshot(conn, lang=lang)
    faction = data["facts"]["factions"][0]
    faction["completed_count"] = value
    faction["up"]["known"] = value
    data["facts"]["coverage"]["completed_events"] = value
    language = i18n.lang(lang)
    expected = f"{value:,}".replace(",", "\u202f") if lang == "fr" else f"{value:,}"
    assert bgs_missions.integer_text(value, lang=language) == expected
    assert expected in bgs_missions.factions(data, lang=language)[0]["cells"][1][0]
    assert expected in bgs_missions.overview(data, lang=language)[0]
    assert expected in share.to_markdown(
        bgs_missions.report(data, "acorp", lang=language, signature=data["signature"], now=NOW),
        limit=None,
        lang=language,
    )


@pytest.mark.parametrize("field", ["completed_count", "incomplete_effects", "unlocated_entries"])
@pytest.mark.parametrize("bad", [True, None, -1, 1.5])
def test_invalid_counter_is_refused_not_repaired_to_zero(conn, field, bad) -> None:
    data = snapshot(conn)
    data["facts"]["factions"][0][field] = bad
    with pytest.raises(ValueError):
        bgs_missions.factions(data, lang=i18n.lang("fr"))


@pytest.mark.parametrize("key", ["", "giver", "other", "A Corp"])
def test_absent_selected_faction_cannot_create_a_report_under_another_name(conn, key) -> None:
    data = snapshot(conn)
    with pytest.raises(ValueError):
        bgs_missions.report(data, key, lang=i18n.lang("fr"), signature=data["signature"], now=NOW)


def test_projection_and_personal_report_open_no_reader_or_file(conn, monkeypatch) -> None:
    data = snapshot(conn)
    language = i18n.lang("fr")

    def forbidden(*args, **kwargs):
        pytest.fail("captured mission projections must not acquire more data")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    import builtins

    monkeypatch.setattr(builtins, "open", forbidden)
    assert bgs_missions.factions(data, lang=language)
    assert bgs_missions.rows(data, "acorp", lang=language)
    assert bgs_missions.overview(data, lang=language)
    assert bgs_missions.report(data, "acorp", lang=language, signature=data["signature"], now=NOW)


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_report_is_missions_only_and_omission_count_matches_retained_fields(conn, lang) -> None:
    data = snapshot(conn, count=12, lang=lang)
    # These fields are deliberately not part of the mission whitelist.
    data.update(position="POSITION_SECRET", equipment="EQUIPMENT_SECRET", merits=99999, credits=88888)
    language = i18n.lang(lang)
    payload = bgs_missions.report(data, "acorp", lang=language, signature="Synthetic Commander", now=NOW, per_report=3)
    text = share.to_markdown(payload, limit=None, lang=language)
    assert "A Corp" in text and "Other Giver" in text and "Synthetic Commander" in text
    assert "POSITION_SECRET" not in text and "EQUIPMENT_SECRET" not in text
    assert "99999" not in text and "88888" not in text
    assert "event_id" not in text and "schema_version" not in text
    assert len(payload["embeds"][1]["fields"]) == 3
    assert "9" in payload["embeds"][1]["description"]
    assert "12" in payload["embeds"][0]["description"]
    assert share._size(payload) <= share.LIMITS["total"]
    assert json.loads(json.dumps(payload)) == payload


def test_known_zero_unknown_amount_and_nonlocalized_amount_remain_distinct(conn) -> None:
    seed(
        conn,
        [
            mission(
                effect(
                    "A", influence(11, "UpGood", ""), influence(11, "UpGood", None), influence(None, "UpGood", "+++")
                )
            )
        ],
    )
    data = {
        "schema_version": 1,
        "identity": {"generation": 0, "snapshot_id": 1},
        "facts": acquire(conn)["mission_facts"],
    }
    row = bgs_missions.rows(data, "a", lang=i18n.lang("fr"))[0]
    assert "crans relevés : 0" in row["cells"][2][0]
    assert "crans relevés : inconnu" in row["cells"][2][0]
    assert "système inconnu · favorable · crans relevés : 3" in row["cells"][2][0]


@pytest.mark.parametrize("field,bad", [("direction", []), ("system_name", 7), ("reasons", ["not_a_reason"])])
def test_invalid_influence_shape_is_a_bounded_projection_refusal(conn, field, bad) -> None:
    data = snapshot(conn)
    data["facts"]["missions"][0]["effects"][0]["influence"][0][field] = bad
    with pytest.raises(ValueError):
        bgs_missions.rows(data, "acorp", lang=i18n.lang("fr"))


@pytest.mark.parametrize(
    "owner,field,bad",
    [
        ("mission", "effects_state", "unknown"),
        ("mission", "effects_state", None),
        ("mission", "effects_state", True),
        ("mission", "at", 7),
        ("mission", "at", ""),
        ("mission", "at", "not-a-date"),
        ("mission", "giver", 7),
        ("mission", "giver", []),
        ("mission", "giver", False),
        ("effect", "index", True),
        ("effect", "index", -1),
        ("effect", "index", "0"),
        ("influence", "index", True),
        ("influence", "index", None),
        ("influence", "index", -1),
        ("effect", "influence_state", "unknown"),
        ("effect", "influence_state", None),
        ("effect", "influence_state", True),
        ("effect", "faction_key", 7),
        ("effect", "faction_key", []),
        ("effect", "faction_key", ""),
        ("effect", "faction_name", 7),
        ("effect", "faction_name", {}),
        ("effect", "faction_name", False),
    ],
)
def test_invalid_indices_states_and_optional_fields_are_bounded_refusals(conn, owner, field, bad) -> None:
    data = snapshot(conn)
    mission = data["facts"]["missions"][0]
    effect = mission["effects"][0]
    objects = {"mission": mission, "effect": effect, "influence": effect["influence"][0]}
    objects[owner][field] = bad
    with pytest.raises(ValueError):
        bgs_missions.rows(data, "acorp", lang=i18n.lang("fr"))


def test_nullable_mission_fields_and_zero_indices_remain_valid(conn) -> None:
    data = snapshot(conn)
    mission = data["facts"]["missions"][0]
    mission.update(at=None, giver=None)
    row = bgs_missions.rows(data, "acorp", lang=i18n.lang("fr"))[0]
    assert row["cells"][0][0] == "Date de remise inconnue"
    assert row["cells"][1][0] == "inconnu"
    assert "Eleven" in row["cells"][2][0]
