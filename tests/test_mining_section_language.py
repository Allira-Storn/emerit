# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Whole mining sections keep independent UI/client context and canonical contracts."""

import inspect
from copy import deepcopy
from dataclasses import asdict
from html import escape

import pytest

from emerit import i18n, sheet, terms
from emerit.acquisition_advice import project
from emerit.rules import load_rules
from tests.test_candidates import NOW

CONTEXTS = [("en", "en"), ("en", "fr"), ("fr", "en"), ("fr", "fr")]


@pytest.fixture(autouse=True)
def restore_languages():
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def mark(family, key, client, *, short=False):
    word = terms.term(family, key, client, short=short)
    canonical = terms.canonical(family, key)
    if canonical is None:
        return word
    return f"\x0e{family}\x1f{canonical}\x1f{client}{'+short' if short else ''}\x1e{word}\x0f"


def metadata(value):
    if isinstance(value, sheet.Table):
        return (
            type(value),
            value.columns,
            value.rows,
            value.numeric,
            value.strong,
            value.highlight,
            value.muted,
            value.key,
            tuple(metadata(item) for item in value.annotations),
        )
    if isinstance(value, str):
        return (
            type(value),
            str(value),
            getattr(value, "key", None),
            tuple(metadata(item) for item in getattr(value, "annotations", ())),
        )
    if isinstance(value, (list, tuple)):
        return type(value), tuple(metadata(item) for item in value)
    return type(value), value


def received():
    evidence = {
        "rings": [
            {
                "kind": "ring",
                "key": "2 a",
                "ring": "Test 2 A Ring",
                "body": "Test 2",
                "class": "eRingClass_Icy",
                "distance_ls": None,
            },
            {"kind": "belt", "ring": "Test A Belt Cluster 1", "class": "eRingClass_Rocky"},
            {
                "kind": "ring",
                "key": "1 a",
                "ring": "Test 1 A Ring",
                "body": "Test 1",
                "class": "eRingClass_Metalic",
                "reserve": "PristineResources",
                "distance_ls": 0,
            },
        ],
        "hotspots_by_ring": {
            "1 a": {"signals": {"osmium": 1, "platinum": 2}, "observed_at": "2026-09-14T18:00:00Z", "source": "eddn"},
            "2 a": {"signals": {}, "observed_at": None, "source": "opaque source <&>"},
        },
        "sites": [
            {
                "key": "1 a",
                "res_class": "res_high",
                "sources": [
                    {"kind": "drop", "at": "2026-09-14T18:00:00Z"},
                    {"kind": "note", "res_class": None, "at": None},
                    {"kind": "catalog", "source": "Opaque <list>", "material": "platinum", "res_level": "res_low"},
                ],
            },
            {
                "key": "2 a",
                "res_class": "opaque",
                "no_res": True,
                "sources": [
                    {"kind": "note", "res_class": "res_high", "at": "invalid timestamp"},
                ],
            },
        ],
        "alternatives": [{"commodity": "platinum", "site": "Test 1 A Ring"}],
        "target_rings": ["Test 2 A Ring"],
        "prospecting": {
            "1 a": {
                "ring": "Test 1 A Ring",
                "asteroids": 2,
                "materials": {
                    "osmium": {"hits": 0, "mean": 0},
                    "platinum": {"hits": 2, "mean": 25.5},
                },
            }
        },
        "overlaps": [
            {"commodity": "platinum", "ring": "Test 1 A Ring", "res_class": "res_high", "proof": "mesuré"},
            {"commodity": "osmium", "ring": "Test 2 A Ring", "res_class": "res_low", "proof": "note"},
        ],
        "res": [
            {
                "kind": "signal",
                "class": "res_high",
                "sightings": 3,
                "seen_at": "2026-09-14T18:00:00Z",
                "source": "eddn",
            },
            {
                "kind": "signal",
                "class": "res_hazardous",
                "sightings": 2,
                "seen_at": "2026-09-13T18:00:00Z",
                "source": "spansh",
            },
            {"kind": "catalog", "source": "not repeated with rings", "ring": "Test 1 A Ring"},
        ],
        "bodies": [
            {"landable": True, "short": "1 a", "class": "RockyBody", "mining_locations": 1, "gravity": 0},
            {"landable": False, "name": "Raw <body>", "class": None, "mining_locations": 2, "gravity": None},
        ],
    }
    candidate = {
        "system_name": "Test",
        "system_address": 900,
        "best_commodity": "platinum",
        "res_level": "res_hazardous",
        "res_source": "eddn",
        "res_seen_at": "2026-09-14T18:00:00Z",
        "landable_bodies": 0,
        "evidence": evidence,
    }
    data = {"candidate": candidate, "res_counts": {"counts": {}}, "mixed_hold": None, "mixed_hold_gain": 0.1}
    return data, candidate, evidence


def expected_complete(ui, client):
    en = ui == "en"
    p, o = mark("commodity", "platinum", client), mark("commodity", "osmium", client)
    high, low, haz = (mark("site", key, client, short=True) for key in ("res_high", "res_low", "res_hazardous"))
    date = "14 Sep" if en else "14/09"
    first_site = (
        f"RES {high}; drop from supercruise on {date}; no RES noted by you on ?; list Opaque <list> ({p}, {low})"
        if en
        else f"RES {high} ; drop du {date} ; aucun RES noté par toi le ? ; liste Opaque <list> ({p}, {low})"
    )
    second_site = (
        f"no RES (your note); RES {high} noted by you on ?"
        if en
        else f"sans RES (ta note) ; RES {high} noté par toi le ?"
    )
    columns = (
        ("Ring", "Body", "Class", "Reserves", "Dist. (ls)", "Hotspots", "RES / site", "Observation")
        if en
        else ("Anneau", "Corps", "Classe", "Réserves", "Dist. (sl)", "Hotspots", "RES / site", "Relevé")
    )
    table = sheet.Table(
        columns,
        [
            [
                "1 A Ring",
                "1",
                mark("ring_class", "eRingClass_Metalic", client),
                mark("reserve", "PristineResources", client),
                "0",
                f"{p} ×2, {o} ×1",
                first_site,
                f"{date}, EDDN",
            ],
            [
                "2 A Ring",
                "2",
                mark("ring_class", "eRingClass_Icy", client),
                "?",
                "?",
                "none (recorded)" if en else "aucun (relevé)",
                second_site,
                "?, opaque source <&>",
            ],
        ],
        numeric=frozenset({4}),
        strong=frozenset({5}),
        highlight=frozenset({0}),
    )
    measured = (
        f"On 1 A Ring: 2 prospecting records; {p}: 2 mineral entries with a recorded proportion; mean proportion unavailable; {o}: proportion unknown"
        if en
        else f"Relevés sur 1 A Ring : 2 prospections ; {p} : 2 mentions avec proportion ; proportion moyenne indisponible ; {o} : proportion inconnue"
    )
    overlaps = (
        f"Confirmed hotspot + RES overlap: {p} in 1 A Ring (RES {high}, measured); {o} in 2 A Ring (RES {low}, noted by you)"
        if en
        else f"Recoupement certain hotspot + RES : {p} sur 1 A Ring (RES {high}, mesuré) ; {o} sur 2 A Ring (RES {low}, noté par toi)"
    )
    belts = (
        "Stellar belts, never a mining site: " if en else "Ceintures de l'étoile, jamais un site : "
    ) + f"A Belt Cluster 1 ({mark('ring_class', 'eRingClass_Rocky', client)})"
    summary = (
        f"RES: highest known level {haz} (EDDN, {date})" if en else f"RES : meilleur niveau connu {haz} (EDDN, {date})"
    )
    proof = (
        f"Evidence: cumulative FSS signals {haz} ×2, {high} ×3 (latest on {date}, EDDN)"
        if en
        else f"Preuves : signaux FSS cumulés {haz} ×2, {high} ×3 (dernier le {date}, EDDN)"
    )
    rocky = mark("body_class", "RockyBody", client)
    bodies = (
        f"Landable bodies (Rhino): 2 known; 1 a ({rocky}, 1 location, 0.00 g); Raw <body> (unknown class, 2 locations)"
        if en
        else f"Corps posables (Rhino) : 2 connus ; 1 a ({rocky}, 1 emplacement, 0,00 g) ; Raw <body> (classe inconnue, 2 emplacements)"
    )
    return sheet.Section(
        "Where to mine: rings, hotspots, RES" if en else "Où miner : anneaux, hotspots, RES",
        [
            ("table", table),
            ("p", measured),
            ("strong", overlaps),
            ("note", belts),
            ("p", summary),
            ("note", proof),
            ("p", bodies),
        ],
        key="mining",
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_complete_mining_section_has_independent_literal_oracle_and_captured_terms(ui, client):
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    data, candidate, evidence = received()
    before = deepcopy((data, candidate, evidence))
    globals_before = i18n.current(), terms.current()
    actual = sheet._mining_section(data, candidate, evidence, "Test", lang=i18n.lang(ui), terms_code=client)
    expected = expected_complete(ui, client)
    assert actual == expected
    assert [(kind, metadata(payload)) for kind, payload in actual.blocks] == [
        (kind, metadata(payload)) for kind, payload in expected.blocks
    ]
    with_rules = sheet._mining_section(
        data, candidate, evidence, "Test", rules=load_rules(), lang=i18n.lang(ui), terms_code=client
    )
    expected_with_rules = deepcopy(expected)
    p, o = mark("commodity", "platinum", client), mark("commodity", "osmium", client)
    label = "method needs confirmation" if ui == "en" else "méthode à confirmer"
    expected_with_rules.blocks[0][1].rows[0][5] = f"{o} ×1 ({label}), {p} ×2 ({label})"
    expected_with_rules.blocks[1] = (
        "p",
        f"On 1 A Ring: 2 prospecting records; {p} ({label}): 2 mineral entries with a recorded proportion; mean proportion unavailable; {o} ({label}): proportion unknown"
        if ui == "en"
        else f"Relevés sur 1 A Ring : 2 prospections ; {p} ({label}) : 2 mentions avec proportion ; proportion moyenne indisponible ; {o} ({label}) : proportion inconnue",
    )
    expected_with_rules.blocks.insert(
        1,
        (
            "note",
            "Evaluated methods follow the calculation settings; ship equipment is not confirmed."
            if ui == "en"
            else "Méthodes évaluées : réglages du calcul, équipement du vaisseau non confirmé.",
        ),
    )
    expected_with_rules.blocks.append(
        (
            "note",
            "Mixed hold advice unavailable: the link between prospecting events and sessions needs confirmation."
            if ui == "en"
            else "Conseil de soute mêlée indisponible : le lien entre prospections et sessions reste à confirmer.",
        )
    )
    assert with_rules == expected_with_rules
    assert [(kind, metadata(payload)) for kind, payload in with_rules.blocks] == [
        (kind, metadata(payload)) for kind, payload in expected_with_rules.blocks
    ]
    assert (data, candidate, evidence) == before
    assert (i18n.current(), terms.current()) == globals_before
    document = sheet.Document("Test", "", [], [actual])
    html = sheet.render_html_doc(document, lang=i18n.lang(ui))
    text = sheet.render_text(document)
    assert "Opaque &lt;list&gt;" in html and "Raw &lt;body&gt;" in html
    assert sheet.TERM_OPEN not in text
    for family, key, short in [
        ("commodity", "platinum", False),
        ("site", "res_high", True),
        ("ring_class", "eRingClass_Metalic", False),
    ]:
        word = terms.term(family, key, client, short=short)
        tip = terms.tip(family, key, client, short=short, translate=i18n.lang(ui).tr)
        assert word in text
        if tip:
            encoded = escape(tip, quote=True).replace("\n", "&#10;")
            assert f'<span title="{encoded}">{escape(word)}</span>' in html


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_client_only_keeps_canonical_section_and_plain_call_shapes(monkeypatch, ui, client):
    i18n.install(ui)
    terms.install(client)
    data, candidate, evidence = received()
    canonical = sheet._mining_section(data, candidate, evidence, "Test")
    assert (
        sheet._mining_section(data, candidate, evidence, "Test", lang=None, terms_code="fr" if client == "en" else "en")
        == canonical
    )
    assert canonical.title == "Où miner : anneaux, hotspots, RES"
    assert next(payload for kind, payload in canonical.blocks if kind == "table").columns == (
        "Anneau",
        "Corps",
        "Classe",
        "Réserves",
        "Dist. (sl)",
        "Hotspots",
        "RES / site",
        "Relevé",
    )


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_unknown_rings_keep_typed_gap_and_separate_res_summary(ui):
    language = i18n.lang(ui)
    actual = sheet._mining_section({}, {}, {}, "Test", lang=language, terms_code="en")
    expected = sheet.Section(
        "Where to mine: rings, hotspots, RES" if ui == "en" else "Où miner : anneaux, hotspots, RES",
        [
            (
                "p",
                sheet.Gap(
                    "Rings: unknown (scan the system on site, or `emerit enrich`)"
                    if ui == "en"
                    else str(sheet.RINGS_UNKNOWN),
                    "rings",
                ),
            ),
            (
                "p",
                "RES: not confirmed by any signal or list; RES ring not identified: a drop from supercruise records it"
                if ui == "en"
                else "RES : aucun signal ni liste ne l'atteste ; anneau du RES non identifié : le drop depuis la supercroisière l'enregistre",
            ),
        ],
        key="mining",
    )
    assert actual == expected
    assert [(kind, metadata(payload)) for kind, payload in actual.blocks] == [
        (kind, metadata(payload)) for kind, payload in expected.blocks
    ]


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_mixed_hold_warning_is_absent_without_prospecting_observations(ui):
    language = i18n.lang(ui)
    without_rules = sheet._mining_section({}, {}, {}, "Test", lang=language, terms_code="en")
    with_rules = sheet._mining_section({}, {}, {}, "Test", rules=load_rules(), lang=language, terms_code="en")
    assert with_rules == without_rules


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize(
    "value,expected_fr,expected_en",
    [
        (None, "?", "?"),
        (0, "0", "0"),
        (True, "1", "1"),
        (1234.5, "1\u202f234", "1,234"),
        ("opaque", "opaque", "opaque"),
    ],
)
def test_ring_distance_keeps_unknown_zero_rounding_bool_and_opaque_fallback(ui, value, expected_fr, expected_en):
    ring = {"kind": "ring", "ring": "Test 1 A Ring", "distance_ls": value}
    actual = sheet._mining_section({}, {}, {"rings": [ring]}, "Test", lang=i18n.lang(ui))
    table = next(payload for kind, payload in actual.blocks if kind == "table")
    assert table.rows[0][4] == (expected_en if ui == "en" else expected_fr)


@pytest.mark.parametrize(
    "owner",
    [
        sheet._mining_section,
        sheet._site_res_text,
        sheet._hotspot_text,
        sheet._res_proofs,
        sheet.mixed_hold_text,
        sheet.acquisition_distance_text,
        sheet.acquisition_advice_text,
    ],
)
def test_new_display_arguments_are_optional_and_keyword_only(owner):
    parameters = inspect.signature(owner).parameters
    assert parameters["lang"].default is None and parameters["lang"].kind is inspect.Parameter.KEYWORD_ONLY
    if "terms_code" in parameters:
        assert (
            parameters["terms_code"].default is None and parameters["terms_code"].kind is inspect.Parameter.KEYWORD_ONLY
        )


def test_document_only_forwards_explicit_mining_context(monkeypatch, settings):
    calls = []
    original = sheet._mining_section

    def receive(*args, **kwargs):
        calls.append((len(args), dict(kwargs)))
        return original(*args, **kwargs)

    monkeypatch.setattr(sheet, "_mining_section", receive)
    data = {"candidate": {"system_name": "Test", "status": "exclu", "evidence": {"exclusion": "opaque"}}}
    before = deepcopy(data)
    canonical = sheet.document(data, settings, load_rules(), NOW)
    client_only = sheet.document(data, settings, load_rules(), NOW, lang=None, terms_code="en")
    language = i18n.lang("en")
    sheet.document(data, settings, load_rules(), NOW, lang=language, terms_code="fr")
    assert [count for count, _ in calls] == [5, 5, 5]
    assert all(call["rules"] == load_rules() and call["now"] == NOW for _, call in calls)
    assert set(calls[0][1]) == set(calls[1][1]) == {"rules", "now"}
    assert calls[2][1]["lang"] == language and calls[2][1]["terms_code"] == "fr"
    assert asdict(client_only) == asdict(canonical) and data == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("kind", ["body", "unrecorded", "recorded_empty"])
def test_body_level_signal_unrecorded_ring_and_explicit_empty_ring_stay_distinct(ui, client, kind):
    ring = {"kind": "ring", "key": "2 a", "ring": "Test 2 A Ring", "body": "Test 2"}
    entry = {"signals": {"tritium": 1}, "observed_at": "2026-09-14T18:00:00Z", "source": "spansh"}
    observations = (
        {"2": entry} if kind == "body" else {"2 a": dict(entry, signals={})} if kind == "recorded_empty" else {}
    )
    actual = sheet._mining_section(
        {}, {}, {"rings": [ring], "hotspots_by_ring": observations}, "Test", lang=i18n.lang(ui), terms_code=client
    )
    table = next(payload for block, payload in actual.blocks if block == "table")
    expected = (
        ("body: " if ui == "en" else "corps : ") + mark("commodity", "tritium", client) + " ×1"
        if kind == "body"
        else ("none (recorded)" if ui == "en" else "aucun (relevé)")
        if kind == "recorded_empty"
        else "not recorded"
        if ui == "en"
        else "non relevé"
    )
    assert table.rows[0][5] == expected
    assert table.rows[0][7] == ("-" if kind == "unrecorded" else "14 Sep, Spansh" if ui == "en" else "14/09, Spansh")
    assert table.key == "" and table.numeric == {4} and table.strong == {5}


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_all_res_proof_kinds_preserve_dates_opaque_catalogues_and_unknown_age(ui, client):
    proofs = [
        {"kind": "signal", "class": "res_high", "sightings": 3, "seen_at": "2026-09-14T18:00:00Z", "source": "eddn"},
        {"kind": "signal", "class": "res_hazardous", "sightings": 2, "seen_at": None, "source": "opaque"},
        {
            "kind": "catalog",
            "source": "Opaque <list>",
            "ring": "Test 1 A Ring",
            "material": "platinum",
            "res_level": "res_low",
        },
        {"kind": "catalog", "source": "No details"},
        {"kind": "note", "res_class": "none", "ring": None, "at": "invalid"},
        {"kind": "drop", "res_class": "res_high", "body_name": None, "at": None, "valid": False, "age_days": None},
        {
            "kind": "drop",
            "res_class": "res_low",
            "body_name": "Test 2 A Ring",
            "at": "2026-09-14T18:00:00Z",
            "valid": True,
            "age_days": 0,
        },
    ]
    before = deepcopy(proofs)
    high, low, haz = (mark("site", key, client, short=True) for key in ("res_high", "res_low", "res_hazardous"))
    p = mark("commodity", "platinum", client)
    expected = (
        [
            f"cumulative FSS signals {haz} ×2, {high} ×3 (latest on 14 Sep, EDDN)",
            f"list Opaque <list>: Test 1 A Ring, {p}, {low}",
            "list No details: no details",
            "no RES at ?, noted by you on ?",
            f"verified drop from supercruise on ? at unknown ring, RES {high}, old (age unknown)",
            f"verified drop from supercruise on 14 Sep at Test 2 A Ring, RES {low}, valid",
        ]
        if ui == "en"
        else [
            f"signaux FSS cumulés {haz} ×2, {high} ×3 (dernier le 14/09, EDDN)",
            f"liste Opaque <list> : Test 1 A Ring, {p}, {low}",
            "liste No details : sans détail",
            "aucun RES sur ?, noté par toi le ?",
            f"drop vérifié le ? sur anneau inconnu, RES {high}, ancien (âge inconnu)",
            f"drop vérifié le 14/09 sur Test 2 A Ring, RES {low}, valide",
        ]
    )
    assert sheet._res_proofs(proofs, lang=i18n.lang(ui), terms_code=client) == expected
    assert proofs == before


def mixed_advice(asteroids=2):
    return {
        "ring": "Test 1 A Ring",
        "asteroids": asteroids,
        "trip_seconds": None,
        "gain": 0.2,
        "best": {
            "commodities": ["platinum", "osmium"],
            "thresholds": {"platinum": 1.25, "osmium": None},
            "merits_per_hour": 1234.5,
            "mining_seconds": 90,
            "loop_seconds": 180,
        },
        "single": {"commodities": ["osmium"], "thresholds": {"osmium": 0.49}, "merits_per_hour": 1000.5},
    }


def expected_mixed(ui, client, asteroids):
    p, o = mark("commodity", "platinum", client), mark("commodity", "osmium", client)
    if ui == "en":
        noun = "asteroid" if asteroids == 1 else "asteroids"
        return (
            f"Mixed hold recommended in 1 A Ring: keep an asteroid with {p} from 1.2%, {o} at any concentration "
            "(assess an asteroid containing several of these by their combined content): ≈ 1,234 merits/h, "
            f"hold full in 2 min, 3 min loop (travel not counted), versus ≈ 1,000 with {o} only (at any concentration); "
            f"estimated from the {asteroids} {noun} you prospected in the ring and your sessions’ time model (confidence C)"
        )
    noun = "prospection" if asteroids == 1 else "prospections"
    possessive = "ta" if asteroids == 1 else "tes"
    return (
        f"Soute mêlée conseillée sur 1 A Ring : garde un caillou de {p} dès 1,2 %, {o} à toute teneur "
        "(un caillou qui en porte plusieurs se juge sur leur somme) : ≈ 1\u202f234 mérites/h, "
        f"soute pleine en 2 min, boucle de 3 min (trajet non compté), contre ≈ 1\u202f000 en {o} seulement "
        f"(à toute teneur) ; estimé d'après {possessive} {asteroids} {noun} de l'anneau et la loi de temps de tes sessions (confiance C)"
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("asteroids", [1, 2])
def test_complete_mixed_hold_note_retains_threshold_precision_rounding_and_confidence(ui, client, asteroids):
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    advice = mixed_advice(asteroids)
    before = deepcopy(advice)
    assert sheet.mixed_hold_text(advice, "Test", lang=i18n.lang(ui), terms_code=client) == expected_mixed(
        ui, client, asteroids
    )
    assert advice == before


@pytest.mark.parametrize(
    "gain,commodities,shown", [(None, 2, False), (0.21, 2, False), (0.2, 2, True), (0.1, 1, False)]
)
def test_mixed_hold_visibility_keeps_the_received_gain_and_multi_commodity_guards(gain, commodities, shown):
    advice = mixed_advice()
    advice["best"]["commodities"] = advice["best"]["commodities"][:commodities]
    data = {"mixed_hold": advice, "mixed_hold_gain": gain}
    section = sheet._mining_section(data, {}, {}, "Test", lang=i18n.lang("en"), terms_code="fr")
    notes = [payload for _, payload in section.blocks if str(payload).startswith("Mixed hold")]
    assert notes == ([expected_mixed("en", "fr", 2)] if shown else [])


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("distance", [None, 0, 1.25])
def test_acquisition_distance_and_nested_advice_share_the_received_language(ui, distance):
    candidate = {
        "pp_activity": "acquisition",
        "system_address": 900,
        "system_name": "Sale target",
        "evidence": {"acquisition_source": {"address": 901, "name": "Support <&>", "distance_ly": distance}},
    }
    advice = project(candidate)
    assert advice is not None and advice.copy_name == "Support <&>"
    i18n.install("fr" if ui == "en" else "en")
    expected_distance = (
        (
            "Distance from Sale target unknown"
            if distance is None
            else "0.0 LY from Sale target"
            if distance == 0
            else "1.2 LY from Sale target"
        )
        if ui == "en"
        else (
            "Distance depuis Sale target inconnue"
            if distance is None
            else "0,0 AL de Sale target"
            if distance == 0
            else "1,2 AL de Sale target"
        )
    )
    assert sheet.acquisition_distance_text(advice, lang=i18n.lang(ui)) == expected_distance
    expected = (
        f"Advice: mine in Support <&> · {expected_distance}, then sell here"
        if ui == "en"
        else f"Conseil : miner à Support <&> · {expected_distance}, puis vendre ici"
    )
    assert sheet.acquisition_advice_text(advice, lang=i18n.lang(ui)) == expected


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize(
    "source,expected_fr,expected_en",
    [
        (
            None,
            "Conseil de minage : le système où miner n'est pas indiqué dans cette évaluation.",
            "Mining advice: this evaluation does not identify the system to mine in.",
        ),
        (
            "opaque",
            "Conseil de minage : le système où miner n'est pas utilisable dans cette évaluation.",
            "Mining advice: the system recorded for mining cannot be used in this evaluation.",
        ),
        (
            {"address": 900, "name": "Same"},
            "Conseil de minage : l'appui reçu désigne le système consulté ; le lieu où miner ailleurs reste inconnu.",
            "Mining advice: the recorded support system is the system being viewed; the external mining location remains unknown.",
        ),
    ],
)
def test_acquisition_refusals_preserve_their_issue_and_captured_coquille(ui, source, expected_fr, expected_en):
    candidate = {
        "pp_activity": "acquisition",
        "system_address": 900,
        "system_name": "Sale target",
        "evidence": {"acquisition_source": source},
    }
    advice = project(candidate)
    assert advice is not None and advice.copy_name is None
    i18n.install("fr" if ui == "en" else "en")
    assert sheet.acquisition_advice_text(advice, lang=i18n.lang(ui)) == (expected_en if ui == "en" else expected_fr)


def test_canonical_leaf_calls_keep_their_plain_positional_shape(monkeypatch):
    data, candidate, evidence = received()
    data.update(mixed_hold=mixed_advice(), mixed_hold_gain=0.1)
    calls = []
    expected_names = {"_site_res_text", "_hotspot_text", "_res_proofs", "mixed_hold_text"}
    for name in expected_names:
        original = getattr(sheet, name)

        def receive(*args, _name=name, _original=original, **kwargs):
            calls.append((_name, len(args), dict(kwargs)))
            return _original(*args, **kwargs)

        monkeypatch.setattr(sheet, name, receive)
    sheet._mining_section(data, candidate, evidence, "Test", terms_code="en")
    assert {name for name, _, _ in calls} == expected_names
    assert all(not kwargs and size == (2 if name == "mixed_hold_text" else 1) for name, size, kwargs in calls)


def test_canonical_missing_drop_age_is_not_rewritten_by_the_explicit_display_fix():
    terms.install("en")
    proof = {"kind": "drop", "res_class": "res_high", "valid": False, "age_days": None}
    high = mark("site", "res_high", "en", short=True)
    expected = [f"drop vérifié le ? sur anneau inconnu, RES {high}, ancien (None j)"]
    assert sheet._res_proofs([proof]) == expected
    assert sheet._res_proofs([proof], lang=None, terms_code="fr") == expected


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_complete_acquisition_section_keeps_the_target_origin_and_community_limit(ui, client):
    en = ui == "en"
    source = {
        "address": 901,
        "name": "Support <&>",
        "state": "Exploited",
        "distance_ly": 0,
        "here_rings": [{"kind": "ring", "ring": "Test 4 A Ring"}, {"kind": "belt", "ring": "never a ring"}],
        "others": [
            "not a mapping",
            {
                "address": 902,
                "name": "Other",
                "state": "Unoccupied",
                "distance_ly": None,
                "merits_per_hour": 0,
                "confidence": "C",
                "commodity": "osmium",
            },
        ],
    }
    evidence = {"acquisition_source": source}
    candidate = {"system_name": "Test", "system_address": 900, "pp_activity": "acquisition", "evidence": evidence}
    data = {"generated_at": "2026-09-14T20:00:00Z"}
    before = deepcopy((data, candidate, evidence))
    i18n.install("fr" if en else "en")
    terms.install("fr" if client == "en" else "en")
    state, other_state = mark("pp_state", "Exploited", client), mark("pp_state", "Unoccupied", client)
    effect, osmium = mark("effect", "acquisition", client), mark("commodity", "osmium", client)
    expected = sheet.Section(
        "Where to mine: rings, hotspots, RES" if en else "Où miner : anneaux, hotspots, RES",
        [
            (
                "strong",
                f"Ore to extract in Support <&> ({state}, 0.0 LY from Test) and sell here: for {effect}, ore extracted here (4 A Ring) would earn no merits (community guides, unmeasured)."
                if en
                else f"Minerai à extraire à Support <&> ({state}, 0,0 AL de Test), à vendre ici : en {effect}, le minerai extrait ici (4 A Ring) ne paierait rien (guides de la communauté, non mesuré).",
            ),
            (
                "note",
                f"Alternative support system: Other ({other_state}, Distance from Test unknown), ≈ 0 merits/h, confidence C ({osmium})"
                if en
                else f"Autre appui : Other ({other_state}, Distance depuis Test inconnue), ≈ 0 mérites/h, confiance C ({osmium})",
            ),
            (
                "p",
                sheet.Gap(
                    "Rings: unknown (scan the system on site, or `emerit enrich`)" if en else str(sheet.RINGS_UNKNOWN),
                    "rings",
                ),
            ),
            (
                "p",
                "Local RES (bounty hunting): not confirmed by any signal or list; RES ring not identified: a drop from supercruise records it"
                if en
                else "RES d'ici (chasse aux primes) : aucun signal ni liste ne l'atteste ; anneau du RES non identifié : le drop depuis la supercroisière l'enregistre",
            ),
        ],
        key="mining",
    )
    actual = sheet._mining_section(
        data, candidate, evidence, "Test", "Support <&>", lang=i18n.lang(ui), terms_code=client
    )
    assert actual == expected
    assert [(kind, metadata(payload)) for kind, payload in actual.blocks] == [
        (kind, metadata(payload)) for kind, payload in expected.blocks
    ]
    assert (data, candidate, evidence) == before
