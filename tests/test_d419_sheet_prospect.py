# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""French sheet evidence from synthetic prospect events and legacy mentions."""

from __future__ import annotations

import math

import pytest

from emerit import i18n, sheet, terms
from tests.test_candidates import NOW, RULES
from tests.test_d417_mining_ring_readability import _data, _document, _line_with, _text


def _sample(**changes):
    return {
        "hits": 3,
        "sum": 50.0,
        "max": 25.0,
        "mean": 16.7,
        "motherlode": 0,
        "event_known": 2,
        "event_positive": 1,
        "event_mean": 12.5,
        "event_share": 0.125,
        **changes,
    }


def _evidence(sample):
    return {
        "rings": [{"key": "2 a", "ring": "Fixture 2 A Ring", "kind": "ring", "class": "metallic"}],
        "prospecting": {"2 a": {"ring": "Fixture 2 A Ring", "asteroids": 2, "materials": {"platinum": sample}}},
    }


def _measured(sample):
    facts = sheet._presence(_evidence(sample), RULES, "Fixture").get("platinum", [])
    return [fact for fact in facts if fact["kind"] == "measured"]


def test_mixed_hold_unavailability_is_explained_where_prospects_exist(conn, settings):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = _evidence(_sample())["prospecting"]
    text = _text(_document(data, settings, "fr", "fr"))
    assert "Conseil de soute mêlée indisponible" in text
    assert "lien entre prospections et sessions reste à confirmer" in text


def test_presence_uses_event_counts_and_mean_not_duplicate_mentions():
    facts = _measured(_sample())
    assert len(facts) == 1
    assert (facts[0]["hits"], facts[0]["asteroids"], facts[0]["mean"], facts[0]["share"]) == (1, 2, 12.5, 0.125)
    text = sheet._presence_text(facts, "Fixture", lang=i18n.lang("fr"), terms_code="fr")
    assert "1/2 prospections" in text
    assert "3/2" not in text and "astéroïdes" not in text


@pytest.mark.parametrize(
    "sample",
    [
        _sample(event_known=None, event_positive=None, event_mean=None, event_share=None),
        _sample(event_known=1),
        _sample(event_positive=3),
        _sample(event_mean=None),
        _sample(event_share=None),
        _sample(event_positive=0, event_mean=0.0, event_share=0.0),
    ],
)
def test_raw_mentions_or_unknown_coverage_never_become_measured_presence(sample):
    assert _measured(sample) == []


def test_unconfirmed_core_counter_never_becomes_measured_presence():
    assert _measured(_sample(motherlode=1, event_share=None)) == []


@pytest.mark.parametrize(("value", "expected"), [(0.1, "0,1 %"), (0.04, "< 0,1 %"), (math.ulp(0.0), "< 0,1 %")])
def test_positive_surface_values_never_display_as_zero(value, expected):
    fact = _measured(_sample(event_mean=value, event_share=value / 100 if value > 0.001 else math.ulp(0.0)))[0]
    text = sheet._presence_text([fact], "Fixture", lang=i18n.lang("fr"), terms_code="fr")
    assert expected in text and "0 %" not in text and "0,0 %" not in text


def _option(prospect):
    return {
        "commodity": "platinum",
        "sell_price": 1000,
        "demand": 20,
        "station": "Synthetic Station",
        "method": "laser",
        "usable": True,
        "prospect": prospect,
    }


def test_selling_option_displays_event_measurement_but_never_claims_absence():
    with terms.using("fr"):
        missing_station = {**_option(None), "station": None}
        assert sheet.plain(sheet._option_line(missing_station, NOW, "Fixture")) == (
            "Platine 1\u202f000 cr/t, None (?), date inconnue ; laser"
        )
        named_station = {**_option(None), "station": "{X} & <Y>"}
        assert sheet.plain(sheet._option_line(named_station, NOW, "Fixture")) == (
            "Platine 1\u202f000 cr/t, {X} & <Y> (?), date inconnue ; laser"
        )
    prospect = {"hits": 1, "asteroids": 2, "method": "laser", "mean": 0.04, "share": 0.0004}
    text = sheet._option_line(_option(prospect), NOW, "Fixture", lang=i18n.lang("fr"), terms_code="fr")
    assert "1/2 prospections" in text and "< 0,1 %" in text
    assert "astéroïdes" not in text
    prospect["hits"] = 0
    text = sheet._option_line(_option(prospect), NOW, "Fixture", lang=i18n.lang("fr"), terms_code="fr")
    assert "absent" not in text and "0/2" not in text


def test_raw_zero_is_unavailable_without_event_proof_but_real_zero_is_retained():
    legacy = _sample(
        hits=2, sum=0.0, mean=0.0, event_known=None, event_positive=None, event_mean=None, event_share=None
    )
    assert sheet._prospect_mentions_text(legacy, 2, i18n.lang("fr")) == (
        "2 mentions avec proportion ; proportion moyenne indisponible"
    )
    proven = _sample(hits=2, sum=0.0, mean=0.0, event_known=2, event_positive=0, event_mean=0.0, event_share=0.0)
    assert sheet._prospect_mentions_text(proven, 2, i18n.lang("fr")) == (
        "2 mentions avec proportion ; moyenne de 2 lectures connues : 0,0 %"
    )


@pytest.mark.parametrize("with_rules", [True, False])
def test_public_mining_document_keeps_mentions_and_never_calls_them_asteroids(conn, settings, with_rules):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {"ring": "Fixture 2 A Ring", "asteroids": 2, "materials": {"platinum": _sample()}},
    }
    if with_rules:
        doc = _document(data, settings, "fr", "fr")
    else:
        candidate = data["candidate"]
        section = sheet._mining_section(
            data, candidate, candidate["evidence"], "Fixture", lang=i18n.lang("fr"), terms_code="fr", now=NOW
        )
        doc = sheet.Document("Fixture", "", [], [section])
    line = _line_with(_text(doc), "Relevés sur 2 A Ring")
    assert "2 prospections" in line and "3 mentions avec proportion" in line
    assert "3/2" not in line and "astéroïdes" not in line
