# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Public mining document: ring evidence, selected methods and dated quotes."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta

import pytest

from emerit import candidates, i18n, sheet, terms
from emerit.powerplay import iso_utc
from tests.test_candidates import NOW, RULES


def _ring(name: str, klass: str | None, *, body: str = "Fixture 2") -> dict:
    return {
        "ring": name,
        "body": body,
        "key": candidates.ring_key(name, "Fixture"),
        "kind": "ring",
        "class": klass,
        "reserve": None,
        "distance_ls": 1040,
        "observed_at": iso_utc(NOW - timedelta(hours=2)),
        "source": "journal",
    }


def _signal(name: str, minerals: dict[str, int]) -> dict:
    return {
        "ring": name,
        "signals": minerals,
        "observed_at": iso_utc(NOW - timedelta(hours=3)),
        "source": "journal",
    }


def _buyer(mineral: str, station: str, price: int, seen: str | None) -> dict:
    return {
        "commodity": mineral,
        "station": station,
        "sell_price": price,
        "seen_at": seen,
        "observed_at": seen,
        "source": "journal",
        "stale": False,
        "tier": 1,
        "pad": "L",
        "pad_ok": True,
        "dist_ls": 100,
        "station_type": "Outpost",
        "body": None,
        "station_status": None,
        "station_state": None,
        "station_economy": None,
        "demand": None,
        "state_price": None,
        "price_decay": None,
        "sibling_price": None,
        "methods": ["laser"],
        "presence": [{"kind": "hotspot", "ring": "Fixture 2 A Ring", "count": 1, "class": "metallic"}],
    }


def _data(conn, settings, *, methods=("laser",)) -> dict:
    candidate = candidates.Candidate(system_address=919001, system_name="Fixture", mining_methods=list(methods))
    data = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)
    data["candidate"]["evidence"].update(
        {
            "rings": [
                _ring("Fixture 2 A Ring", "metallic"),
                _ring("Fixture 2 B Ring", "metal_rich"),
                _ring("Fixture 2 C Ring", None),
            ],
            "mining_methods": list(methods),
            "hotspots_by_ring": {
                "2 a": _signal("Fixture 2 A Ring", {"painite": 1}),
                "2 b": _signal("Fixture 2 B Ring", {"painite": 1, "monazite": 1}),
                "2 c": _signal("Fixture 2 C Ring", {"platinum": 1}),
            },
            "prospecting": {},
            "system_ring_classes": ["metallic", "metal_rich"],
            "sites": [],
        }
    )
    return data


def _document(data, settings, language: str, terms_code: str):
    ui = i18n.lang(language)
    return sheet.document(data, settings, RULES, NOW, lang=ui, terms_code=terms_code)


def _mining(document):
    return next(section for section in document.sections if section.key == "mining")


def _text(document) -> str:
    section = _mining(document)
    doc = sheet.Document(document.name, document.status, [], [section])
    return sheet.render_text(doc)


def _ring_row(document, name: str) -> str:
    for kind, table in _mining(document).blocks:
        if kind != "table":
            continue
        for row in table.rows:
            cells = [sheet.plain(cell) for cell in row]
            if cells and cells[0] == name:
                return " | ".join(cells)
    raise AssertionError(f"Ring row {name!r} not visible")


def _line_with(text: str, fragment: str) -> str:
    return next(line for line in text.splitlines() if fragment in line)


def _price_line(text: str, mineral: str) -> str:
    name = terms.term("commodity", mineral, "fr")
    return next(line for line in text.splitlines() if line.lstrip().startswith(f"- {name}"))


@pytest.mark.parametrize("language,terms_code", [("fr", "en"), ("en", "fr")])
def test_each_ring_qualifies_its_own_recorded_method(conn, settings, language, terms_code):
    data = _data(conn, settings)
    doc = _document(data, settings, language, terms_code)
    ui = i18n.lang(language)
    painite = terms.term("commodity", "painite", terms_code)
    monazite = terms.term("commodity", "monazite", terms_code)
    platinum = terms.term("commodity", "platinum", terms_code)

    metallic = _ring_row(doc, "2 A Ring")
    rich = _ring_row(doc, "2 B Ring")
    unknown = _ring_row(doc, "2 C Ring")
    assert painite in metallic and ui.tr("méthodes évaluées : {0}").split("{0}")[0] in metallic
    assert painite in rich and monazite in rich and ui.tr("hors réglages : {0}").split("{0}")[0] in rich
    assert platinum in unknown and ui.tr("méthode à confirmer") in unknown

    both = deepcopy(data)
    both["candidate"]["evidence"]["mining_methods"] = ["laser", "core"]
    rich_both = _ring_row(_document(both, settings, language, terms_code), "2 B Ring")
    assert monazite in rich_both and ui.tr("méthodes évaluées : {0}").split("{0}")[0] in rich_both
    assert ui.tr("hors réglages : {0}").split("{0}")[0] not in rich_both


def test_empty_method_set_remains_unknown(conn, settings):
    data = _data(conn, settings, methods=())
    row = _ring_row(_document(data, settings, "fr", "fr"), "2 B Ring")
    assert "méthode à confirmer" in row and "hors réglages" not in row


def test_many_ring_hotspots_have_bounded_cell_and_all_names_in_detail(conn, settings):
    data = _data(conn, settings)
    minerals = {"painite": 1, "monazite": 1, "rhodplumsite": 2, "serendibite": 1, "platinum": 1, "osmium": 1}
    data["candidate"]["evidence"]["hotspots_by_ring"]["2 b"] = _signal("Fixture 2 B Ring", minerals)
    doc = _document(data, settings, "fr", "fr")
    row = _ring_row(doc, "2 B Ring")
    assert "2 autres, détail ci-dessous" in row
    text = _text(doc)
    assert "Autres hotspots relevés sur 2 B Ring" in text
    assert all(terms.term("commodity", key, "fr") in text for key in minerals)


def test_body_only_signal_is_not_assigned_to_either_ring(conn, settings):
    data = _data(conn, settings)
    evidence = data["candidate"]["evidence"]
    evidence["rings"] += [
        _ring("Fixture 3 A Ring", "metal_rich", body="Fixture 3"),
        _ring("Fixture 3 B Ring", None, body="Fixture 3"),
    ]
    evidence["hotspots_by_ring"]["3"] = _signal("Fixture 3", {"bromellite": 2})
    doc = _document(data, settings, "fr", "fr")
    text = _text(doc)
    bromellite = terms.term("commodity", "bromellite", "fr")
    assert bromellite in text and "corps" in text
    for ring in ("3 A Ring", "3 B Ring"):
        row = _ring_row(doc, ring)
        if bromellite in row:
            assert "corps" in row
            assert "méthodes évaluées" not in row and "hors réglages" not in row


def test_body_record_remains_visible_when_a_sibling_has_its_own_signals(conn, settings):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["hotspots_by_ring"]["2"] = _signal("Fixture 2", {"bromellite": 2})
    text = _text(_document(data, settings, "fr", "fr"))
    line = _line_with(text, "Signaux relevés pour le corps 2, anneau non identifié")
    assert terms.term("commodity", "bromellite", "fr") in line and "×2" in line


def test_zero_core_only_and_duplicate_mentions_are_distinct(conn, settings):
    """Historical identity: known event zero differs from duplicate mentions and core-only unknowns."""
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 2,
            "materials": {
                "painite": {
                    "hits": 3,
                    "sum": 0.0,
                    "mean": 0.0,
                    "motherlode": 0,
                    "event_known": 2,
                    "event_positive": 0,
                    "event_mean": 0.0,
                },
                "platinum": {
                    "hits": 0,
                    "sum": 0.0,
                    "mean": None,
                    "motherlode": 1,
                    "event_known": 0,
                    "event_positive": 0,
                    "event_mean": None,
                },
            },
        },
    }
    text = _text(_document(data, settings, "fr", "fr"))
    line = _line_with(text, "Relevés sur 2 A Ring")
    assert "3 mentions avec proportion" in line and "moyenne de 2 lectures connues : 0,0 %" in line
    assert "3/2" not in line and "3 / 2" not in line
    core_text = line.split(terms.term("commodity", "platinum", "fr"), 1)[1]
    assert "cœur" in core_text and "0,0 %" not in core_text


@pytest.mark.parametrize(("language", "expected"), [("fr", "0,1 %"), ("en", "0.1%")])
def test_legacy_document_localizes_the_received_proportion(conn, settings, language, expected):
    """Historical identity: D419 localises unavailability instead of publishing a legacy mean."""
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 1,
            "materials": {
                "painite": {"hits": 1, "sum": 0.1, "mean": 0.1, "motherlode": 0},
                "platinum": {"hits": 1, "sum": 0.2, "mean": 0.2, "motherlode": 0},
            },
        },
    }
    text = _text(_document(data, settings, language, language))
    line = _line_with(text, "Relevés sur 2 A Ring" if language == "fr" else "On 2 A Ring")
    unavailable = "proportion moyenne indisponible" if language == "fr" else "mean proportion unavailable"
    assert line.count(unavailable) == 2
    assert expected not in line and ("0.1%" if language == "fr" else "0,1 %") not in line
    assert terms.term("commodity", "painite", language) in line
    assert terms.term("commodity", "platinum", language) in line
    assert (" ; " if language == "fr" else "; ") in line


def test_legacy_zero_core_only_and_duplicate_mentions_are_distinct(conn, settings):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 2,
            "at": iso_utc(NOW - timedelta(days=1)),
            "materials": {
                "painite": {"hits": 3, "sum": 0.0, "mean": 0.0, "max": 0.0, "share": 0.0, "motherlode": 0},
                "platinum": {"hits": 0, "sum": 0.0, "mean": 0.0, "max": 0.0, "share": 0.0, "motherlode": 1},
            },
        }
    }
    text = _text(_document(data, settings, "fr", "fr"))
    painite = terms.term("commodity", "painite", "fr")
    line = _line_with(text, "Relevés sur 2 A Ring")
    assert painite in line and "2 prospections" in line and "3 mentions avec proportion" in line
    # The legacy average could have rounded a small positive value to zero.
    assert "proportion moyenne indisponible" in line and "0,0 %" not in line
    assert "3/2" not in text and "3 / 2" not in text
    assert "cœur" in line


def test_core_only_observation_does_not_create_a_zero_surface_percentage(conn, settings):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 2,
            "at": iso_utc(NOW - timedelta(days=1)),
            "materials": {"platinum": {"hits": 0, "sum": 0.0, "mean": 0.0, "max": 0.0, "share": 0.0, "motherlode": 1}},
        }
    }
    text = _text(_document(data, settings, "fr", "fr"))
    line = _line_with(text, "Relevés sur 2 A Ring")
    assert terms.term("commodity", "platinum", "fr") in line and "cœur" in line
    assert "aucune proportion relevée" in line
    assert "proportion moyenne relevée" not in line and "0,0 %" not in line


@pytest.mark.parametrize("invalid_mean", [float("nan"), -1.0, 101.0])
def test_invalid_proportion_does_not_become_a_measured_percentage(conn, settings, invalid_mean):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 1,
            "at": iso_utc(NOW - timedelta(days=1)),
            "materials": {
                "painite": {
                    "hits": 1,
                    "sum": invalid_mean,
                    "mean": invalid_mean,
                    "max": invalid_mean,
                    "share": 0.0,
                    "motherlode": 0,
                }
            },
        }
    }
    line = _line_with(_text(_document(data, settings, "fr", "fr")), "Relevés sur 2 A Ring")
    assert "nan" not in line.lower() and "-1 %" not in line and "101 %" not in line
    assert "1 mention avec proportion ; proportion moyenne indisponible" in line
    assert "0,0 %" not in line


def test_inconsistent_aggregate_does_not_become_a_measured_zero(conn, settings):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 1,
            "materials": {"painite": {"hits": 1, "sum": 50.0, "mean": 0.0, "motherlode": 0}},
        }
    }
    line = _line_with(_text(_document(data, settings, "fr", "fr")), "Relevés sur 2 A Ring")
    assert "1 mention avec proportion ; proportion moyenne indisponible" in line and "0,0 %" not in line


def test_small_nonzero_proportion_is_not_rounded_to_zero(conn, settings):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 1,
            "materials": {
                "painite": {
                    "hits": 1,
                    "sum": 0.1,
                    "mean": 0.1,
                    "motherlode": 0,
                    "event_known": 1,
                    "event_positive": 1,
                    "event_mean": 0.1,
                }
            },
        }
    }
    line = _line_with(_text(_document(data, settings, "fr", "fr")), "Relevés sur 2 A Ring")
    assert "moyenne de 1 lecture connue : 0,1 %" in line
    english = _text(_document(data, settings, "en", "fr"))
    assert "mean of 1 known reading: 0.1%" in english


@pytest.mark.parametrize("legacy_mean", [0.0, 0.1, 20.0])
def test_legacy_mean_is_unavailable_even_when_positive(conn, settings, legacy_mean):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 1,
            "materials": {"painite": {"hits": 1, "sum": legacy_mean, "mean": legacy_mean, "motherlode": 0}},
        }
    }
    line = _line_with(_text(_document(data, settings, "fr", "fr")), "Relevés sur 2 A Ring")
    assert "1 mention avec proportion ; proportion moyenne indisponible" in line
    assert "moyenne de" not in line and "%" not in line.split("Painite", 1)[1]


def test_event_mean_reports_only_known_readings_including_known_zero(conn, settings):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 2,
            "materials": {
                "painite": {
                    "hits": 2,
                    "sum": 90,
                    "mean": 45,
                    "motherlode": 0,
                    "event_known": 1,
                    "event_positive": 0,
                    "event_mean": 0.0,
                },
            },
        }
    }
    line = _line_with(_text(_document(data, settings, "fr", "fr")), "Relevés sur 2 A Ring")
    assert "2 prospections" in line and "2 mentions avec proportion" in line
    assert "moyenne de 1 lecture connue : 0,0 %" in line and "45" not in line


def test_event_small_positive_is_not_shown_as_zero(conn, settings):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 1,
            "materials": {
                "painite": {
                    "hits": 1,
                    "sum": 0.0,
                    "mean": 0.0,
                    "motherlode": 0,
                    "event_known": 1,
                    "event_positive": 1,
                    "event_mean": 0.001,
                },
            },
        }
    }
    line = _line_with(_text(_document(data, settings, "fr", "fr")), "Relevés sur 2 A Ring")
    assert "moyenne de 1 lecture connue : < 0,1 %" in line
    assert "0,0 %" not in line


@pytest.mark.parametrize(
    ("known", "positive", "mean"),
    [(0, 0, 0.0), (1, 1, 0.0), (1, 0, 12.0), (1, 1, float("nan")), (1, 1, -1.0), (1, 1, 101.0), (2, 1, 20.0)],
)
def test_invalid_event_mean_does_not_become_a_reading(conn, settings, known, positive, mean):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 1,
            "materials": {
                "painite": {
                    "hits": 1,
                    "sum": 20,
                    "mean": 20,
                    "motherlode": 0,
                    "event_known": known,
                    "event_positive": positive,
                    "event_mean": mean,
                },
            },
        }
    }
    line = _line_with(_text(_document(data, settings, "fr", "fr")), "Relevés sur 2 A Ring")
    assert "proportion moyenne indisponible" in line and "moyenne de" not in line


@pytest.mark.parametrize(("language", "expected"), [("fr", "0,1 %"), ("en", "0.1%")])
def test_document_localizes_the_known_event_mean(conn, settings, language, expected):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 1,
            "materials": {
                "painite": {
                    "hits": 1,
                    "sum": 0.1,
                    "mean": 0.1,
                    "motherlode": 0,
                    "event_known": 1,
                    "event_positive": 1,
                    "event_mean": 0.1,
                },
                "platinum": {
                    "hits": 1,
                    "sum": 0.2,
                    "mean": 0.2,
                    "motherlode": 0,
                    "event_known": 1,
                    "event_positive": 1,
                    "event_mean": 0.2,
                },
            },
        }
    }
    previous = i18n.current()
    try:
        i18n.install(language)
        text = _text(sheet.document(data, settings, RULES, NOW))
        line = _line_with(text, "Relevés sur 2 A Ring" if language == "fr" else "On 2 A Ring")
        assert expected in line
        assert expected + (" ; " if language == "fr" else "; ") in line
        assert ("0.1%" if language == "fr" else "0,1 %") not in line
    finally:
        i18n.install(previous)


def test_inconsistent_empty_aggregate_and_core_count_are_unknown(conn, settings):
    data = _data(conn, settings)
    data["candidate"]["evidence"]["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 2,
            "materials": {"painite": {"hits": 0, "sum": 0.0, "mean": 40.0, "motherlode": 3}},
        }
    }
    line = _line_with(_text(_document(data, settings, "fr", "fr")), "Relevés sur 2 A Ring")
    assert "proportion inconnue" in line and "nombre de cœurs inconnu" in line
    assert "40 %" not in line and "cœurs relevés : 3" not in line


def test_newest_received_quote_keeps_its_own_station_amount_and_date(conn, settings):
    data = _data(conn, settings)
    data["buyers"] = [
        _buyer("painite", "Ancienne station", 987_654, iso_utc(NOW - timedelta(hours=10))),
        _buyer("painite", "Station récente", 123_456, iso_utc(NOW - timedelta(hours=2))),
        _buyer("painite", "Station future", 999_999, iso_utc(NOW + timedelta(hours=2))),
    ]
    text = _text(_document(data, settings, "fr", "fr"))
    assert "Prix à Fixture : station au relevé le plus récent parmi celles reçues" in text
    price_note = _price_line(text, "painite")
    compact = "".join(price_note.split())
    assert "Station récente" in price_note and "123456" in compact
    assert "Ancienne station" not in price_note and "Station future" not in price_note
    assert "2 h" in price_note


def test_future_only_quote_has_unknown_date_and_no_buyer_is_not_a_negative_fact(conn, settings):
    data = _data(conn, settings)
    data["buyers"] = [_buyer("painite", "Station future", 123_456, iso_utc(NOW + timedelta(hours=2)))]
    text = _text(_document(data, settings, "fr", "fr"))
    assert "Prix à Fixture : station au relevé le plus récent parmi celles reçues" in text
    price_note = _price_line(text, "painite")
    assert "Station future" in price_note and "date future, âge inconnu" in price_note
    assert "moins d'une heure" not in price_note
    assert "prix indisponible dans cette vue" in text


def test_equal_time_quotes_have_stable_tie_break_independent_of_input_order(conn, settings):
    data = _data(conn, settings)
    seen = iso_utc(NOW - timedelta(hours=2))
    buyers = [_buyer("painite", "Z Station", 900_000, seen), _buyer("painite", "A Station", 100_000, seen)]
    data["buyers"] = buyers
    first = _price_line(_text(_document(data, settings, "fr", "fr")), "painite")
    data["buyers"] = list(reversed(buyers))
    second = _price_line(_text(_document(data, settings, "fr", "fr")), "painite")
    assert first == second


def test_indistinguishable_quotes_with_conflicting_staleness_are_not_selected(conn, settings):
    data = _data(conn, settings)
    first = _buyer("painite", "Station", 100_000, iso_utc(NOW - timedelta(hours=2)))
    second = deepcopy(first)
    second["stale"] = True
    data["buyers"] = [first, second]
    text = _text(_document(data, settings, "fr", "fr"))
    line = _line_with(text, terms.term("commodity", "painite", "fr") + " : prix indisponible")
    assert "100" not in line


@pytest.mark.parametrize(
    ("field", "kind"),
    [
        ("state_price", "prix estimé d’après le dernier état observé de la faction"),
        ("price_decay", "prix ajusté selon l'âge"),
    ],
)
def test_adjusted_prices_retain_reason_and_original_observation(conn, settings, field, kind):
    data = _data(conn, settings)
    buyer = _buyer("painite", "Station", 100_000, iso_utc(NOW - timedelta(hours=2)))
    buyer[field] = (
        {"seen_price": 120_000, "state": "Boom"}
        if field == "state_price"
        else {"seen_price": 120_000, "age_hours": 2, "share": 0.9}
    )
    data["buyers"] = [buyer]
    text = _text(_document(data, settings, "fr", "fr"))
    line = _line_with(text, terms.term("commodity", "painite", "fr") + " : Station")
    assert kind in line and "prix relevé à Station" in line and "120000" in "".join(line.split())


def test_acquisition_keeps_source_ring_and_target_station_separate(conn, settings):
    data = _data(conn, settings)
    candidate = data["candidate"]
    candidate["pp_activity"] = "acquisition"
    evidence = candidate["evidence"]
    evidence["acquisition_source"] = {
        "address": 919002,
        "name": "Appui fictif",
        "state": "Fortified",
        "distance_ly": 12.0,
        "here_rings": [],
        "here_hotspots_by_ring": {},
    }
    evidence["rings"] = [
        {
            **_ring("Fixture 2 A Ring", "metallic"),
            "ring": "Appui fictif 2 A Ring",
            "body": "Appui fictif 2",
        }
    ]
    evidence["hotspots_by_ring"] = {"2 a": _signal("Appui fictif 2 A Ring", {"painite": 1})}
    buyer = _buyer("painite", "Port de Fixture", 123_456, iso_utc(NOW - timedelta(hours=2)))
    buyer["presence"][0]["ring"] = "Appui fictif 2 A Ring"
    data["buyers"] = [buyer]
    doc = _document(data, settings, "fr", "fr")
    text = _text(doc)
    assert "Appui fictif" in text and "Appui fictif 2 A Ring" in text
    assert "Prix à Fixture : station au relevé le plus récent parmi celles reçues" in text
    quote = _price_line(text, "painite")
    assert "Port de Fixture" in quote and "123456" in "".join(quote.split())


@pytest.mark.parametrize("source_future", [False, True])
def test_sibling_estimate_distinguishes_target_and_source_dates(conn, settings, source_future):
    data = _data(conn, settings)
    target_seen = iso_utc(NOW - timedelta(hours=2))
    source_seen = iso_utc(NOW + timedelta(hours=5) if source_future else NOW - timedelta(hours=10))
    buyer = _buyer("painite", "Station cible", 123_456, target_seen)
    buyer["sibling_price"] = {
        "seen_price": 45_678,
        "price": 123_456,
        "station": "Station sœur",
        "seen_at": source_seen,
        "bracket": 3,
        "faction": "Faction fictive",
        "states": ["Boom"],
    }
    data["buyers"] = [buyer]
    note = _price_line(_text(_document(data, settings, "fr", "fr")), "painite")
    assert "Station cible" in note and "Station sœur" in note
    assert "123456" in "".join(note.split()) and "2 h" in note
    if source_future:
        assert "date future" in note and "moins d'une heure" not in note
    else:
        assert "10 h" in note


def test_identical_station_and_date_with_different_quotes_refuse_the_example(conn, settings):
    data = _data(conn, settings)
    seen = iso_utc(NOW - timedelta(hours=2))
    first = _buyer("painite", "Station homonyme", 100_000, seen)
    second = _buyer("painite", "Station homonyme", 900_000, seen)
    data["buyers"] = [first, second]
    text = _text(_document(data, settings, "fr", "fr"))
    data["buyers"] = [second, first]
    reverse = _text(_document(data, settings, "fr", "fr"))
    price_note = _price_line(text, "painite")
    reverse_note = _price_line(reverse, "painite")
    assert price_note == reverse_note
    assert "Station homonyme" not in price_note
    assert "100000" not in "".join(price_note.split()) and "900000" not in "".join(price_note.split())
    assert "prix indisponible dans cette vue" in price_note


def test_selected_and_unselected_documented_methods_are_both_visible(conn, settings):
    data = _data(conn, settings, methods=("laser",))
    row = _ring_row(_document(data, settings, "fr", "fr"), "2 A Ring")
    assert terms.term("commodity", "painite", "fr") in row
    assert "méthodes évaluées" in row and "laser" in row
    assert "hors réglages" in row and "cœur" in row
