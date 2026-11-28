# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Keep each sale's recorded rank visible when rare-goods loops span rank changes."""

from emerit import local_activity_present, sheet
from tests.test_rare_local_notifications import _derive, _route


def test_group_rank_is_qualified_and_each_sale_keeps_its_recorded_rank():
    result = _derive(_route(ranks=True))
    assert len(result["groups"]) == 1
    assert result["groups"][0]["cycle_count"] == 2
    section = sheet.Section("Synthetic detail")
    local_activity_present._rare_details(result, section)
    tables = [value for kind, value in section.blocks if kind == "table"]
    assert len(tables) == 3
    assert "rang du premier lot 4" in tables[0].rows[0][-1]
    assert len(tables[1].rows) == 3
    for rank, row in zip((4, 5, 6), tables[1].rows, strict=True):
        assert f"Rang reçu pour cette vente : {rank}." in row[-1]
    assert result["proposal"]["merits_per_hour"] == 672


def test_missing_sale_rank_stays_unknown_in_the_existing_detail_cell():
    result = _derive(_route())
    result["lots"][0]["context"]["rank"] = None
    section = sheet.Section("Synthetic detail")
    local_activity_present._rare_details(result, section)
    tables = [value for kind, value in section.blocks if kind == "table"]
    assert "Rang reçu pour cette vente : inconnu." in tables[1].rows[0][-1]
    assert "Rang reçu pour cette vente : 0." not in tables[1].rows[0][-1]
