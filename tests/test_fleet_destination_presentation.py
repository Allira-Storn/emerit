# SPDX-License-Identifier: GPL-3.0-or-later
"""The stored ship of the leading activity owns the table cell and the comparison."""

import pytest

from emerit import i18n, sheet
from emerit.app import present
from emerit.rules import MINING_ACTIVITY


@pytest.mark.parametrize("language", ["fr", "en"])
def test_ship_column_and_sheet_retain_the_original_fits_and_their_own_rates(language):
    ui = i18n.lang(language)
    winner = {
        "model": "lakonminer",
        "ship_key": ("data", "scope", 23, "a"),
        "fingerprint": "a",
        "name": "Copper",
        "pad": "M",
        "capacity": 240,
        "equipment": "observed",
        "merits_per_hour": 82000,
        "throughput": 700,
        "throughput_basis": "model_tools",
        "tool_counts": [("miningtoolv2_large", 1)],
        "commodity": "platinum",
        "station": "Medium Port",
        "sell_price": 320000,
        "local_trip": {"seconds": 712, "models": ["lakonminer"], "samples": 80, "measured_returns": 45},
        "loop_share": 0.55,
        "method": "laser",
        "confidence": "B",
    }
    other = {
        **winner,
        "model": "panthermkii",
        "ship_key": ("data", "scope", 17, "b"),
        "fingerprint": "b",
        "name": "Iron",
        "pad": "L",
        "capacity": 1110,
        "equipment": "proposed",
        "merits_per_hour": 12000,
        "throughput": 65,
        "throughput_basis": "tool_family",
        "tool_counts": [("laser_medium", 2)],
        "station": "Large Port",
        "sell_price": 275000,
        "confidence": "C",
    }
    evidence = {"mining_ship_options": [winner, other], "activity_ships": {MINING_ACTIVITY: winner}}
    row = {"evidence": evidence, "best_activity": MINING_ACTIVITY, "status": "à vérifier", "merits_per_hour_est": 82000}
    index = present.COLUMN_INDEX["ship"]
    assert "Copper" in present.candidate_row(row, lang=ui, terms_code="en")[index]
    assert "Copper" in present.historical_candidate_row(row, terms_code="en")[index]
    assert present.candidate_row({**row, "best_activity": "bounty_hunting"}, lang=ui)[index] == "—"
    assert present.candidate_row({**row, "merits_per_hour_est": None}, lang=ui)[index] == "—"
    assert present.historical_candidate_row({**row, "evidence": {}})[index] == "-"
    section = sheet._score_section({"merits_per_hour": 82000}, candidate=row, lang=ui, terms_code="en")
    document = sheet.Document("Synthetic", "", [], [section], "sheet")
    received = present.here_documents(document, None, row, lang=ui)
    facet = present.here_facets(received, "mining", mining_candidate=row, lang=ui, terms_code="en")["mining"]
    table = next(
        payload
        for section in facet.sections
        for kind, payload in section.blocks
        if kind == "table" and payload.key == "mining_ship_options"
    )
    assert table.highlight == {0}
    first, second = table.rows
    assert "Copper" in first[0] and "pad M" in first[1] and "Medium Port" in first[2] and ui.num(82000) in first[3]
    assert ui.decimal(712 / 60) in first[2] and ui.pct(0.55) in first[2] and "Type-11" in first[2]
    assert ui.num(320000) in first[2] and ui.num(275000) in second[2]
    assert "Iron" in second[0] and "2 ×" in second[1] and "Large Port" in second[2] and ui.num(12000) in second[3]
    assert ui.tr("équipement à prévoir") in second[1]


def test_an_unrated_ship_keeps_the_missing_fact_in_the_comparison():
    option = {"model": "anaconda", "reason": "useful_capacity_unknown", "merits_per_hour": None}
    section = sheet.Section("Mining")
    sheet._fleet_comparison(section, {"mining_ship_options": [option]}, i18n.lang("en"), "fr")
    table = next(payload for kind, payload in section.blocks if kind == "table")
    assert table.rows[0][-1] == "unknown usable cargo capacity" and not table.highlight
