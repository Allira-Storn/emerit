# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic prospect summaries count events and preserve small positive means."""

import pytest

from emerit import candidates, i18n, rank_prose, terms, trials
from tests.test_candidates import RULES
from tests.test_d418_derived_consistency import ADDRESS, STAMP, _event


@pytest.mark.parametrize(
    ("ui", "client", "word", "fraction", "separator", "event"),
    [
        ("fr", "fr", "Platine", "< 0,1 %", "à", "1 prospection"),
        ("fr", "en", "Platinum", "< 0,1 %", "à", "1 prospection"),
        ("en", "fr", "Platine", "< 0.1%", "at", "1 prospecting event"),
        ("en", "en", "Platinum", "< 0.1%", "at", "1 prospecting event"),
    ],
)
def test_small_positive_mean_is_an_event_not_duplicate_mentions(
    conn, settings, ui, client, word, fraction, separator, event
):
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO journal_files (file_id,file_name,first_seen_at) VALUES (1,'synthetic',?)", (STAMP,))
    _event(conn, 1, "FSDJump", {"StarSystem": "Synthetic", "SystemAddress": ADDRESS})
    _event(conn, 2, "SupercruiseExit", {"BodyType": "PlanetaryRing", "Body": "Synthetic 2 A Ring"})
    _event(
        conn,
        3,
        "ProspectedAsteroid",
        {
            "Materials": [
                {"Name": "platinum", "Proportion": 0.01},
                {"Name": "platinum", "Proportion": 0.01},
            ]
        },
    )
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)
    rings = candidates._prospecting(conn, ADDRESS, "Synthetic")
    key = next(iter(rings))
    item = rings[key]["materials"]["platinum"]
    assert item["hits"] == 2 and item["event_known"] == item["event_positive"] == 1
    assert item["event_mean"] == pytest.approx(0.01) and item["event_share"] == pytest.approx(0.0001)
    before = i18n.current(), terms.current()
    try:
        i18n.install("en" if ui == "fr" else "fr")
        terms.install("en" if client == "fr" else "fr")
        with rank_prose.structured():
            summary = candidates._prospect_summary([{"key": key}], rings)
        actual = rank_prose.render(summary, rank_prose.RankProseContext(i18n.lang(ui, strict=True), client))
        expected = (
            f"Synthetic 2 A Ring ({event})" + (" : " if ui == "fr" else ": ") + f"{word} 1/1 {separator} {fraction}"
        )
        assert actual == expected
        assert "2/1" not in actual and ("0,0 %" if ui == "fr" else "0.0%") not in actual
    finally:
        i18n.install(before[0])
        terms.install(before[1])
