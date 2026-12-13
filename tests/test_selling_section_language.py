# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Whole captured sale sections, independent literal oracles and canonical call contracts."""

from copy import deepcopy
from datetime import UTC, datetime
from html import escape

import pytest

from emerit import candidates, i18n, rank_prose, sheet, terms
from emerit.rules import load_rules

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
RULES = load_rules()
CONTEXTS = [("en", "en"), ("en", "fr"), ("fr", "en"), ("fr", "fr")]


@pytest.fixture(autouse=True)
def restore_language_globals():
    previous = i18n.current(), terms.current()
    try:
        yield
    finally:
        i18n.install(previous[0])
        terms.install(previous[1])


def mark(family, key, client, *, short=False):
    word = terms.term(family, key, client, short=short)
    canon = terms.canonical(family, key)
    return word if canon is None else f"\x0e{family}\x1f{canon}\x1f{client}{'+short' if short else ''}\x1e{word}\x0f"


def received():
    first = {
        "commodity": "platinum",
        "station": "Port <&A>",
        "sell_price": 150000,
        "demand": 0,
        "pad": "L",
        "method": "laser",
        "dist_ls": 1234.6,
        "observed_at": "2026-09-14T18:00:00Z",
        "usable": True,
        "merits_per_ton": 100,
        "site": "Test 2 A Ring",
        "hotspot": True,
        "prospect": {"hits": 3, "asteroids": 10, "mean": 25.5},
    }
    second = dict(
        first,
        commodity="osmium",
        station="Other",
        sell_price=120000,
        demand=None,
        pad="M",
        site=None,
        hotspot=False,
        prospect=None,
        usable=False,
        merits_per_ton=None,
        observed_at=None,
        dist_ls=None,
    )
    facts = [
        {
            "kind": "measured",
            "ring": "Test 2 A Ring",
            "cores": 1,
            "hits": 3,
            "asteroids": 10,
            "mean": 25.5,
            "methods": ["laser"],
        }
    ]
    other_facts = [
        {"kind": "hotspot", "ring": "Test 3 B Ring", "count": 2, "methods": ["core"]},
        {"kind": "prior", "classes": ["metallic"], "prior": 0.126, "methods": ["laser"]},
    ]
    buyers = [
        dict(first, presence=facts, methods=["laser"], tier=0, station_type="Settlement", body="1 a", source="eddn"),
        dict(
            first,
            station="Higher",
            sell_price=170000,
            demand=None,
            pad="M",
            dist_ls=None,
            observed_at=None,
            presence=facts,
            methods=["laser"],
            tier=0,
            station_type="Coriolis Starport",
            body=None,
            source="eddn",
            stale=True,
        ),
        dict(
            second,
            presence=other_facts,
            methods=["laser", "core"],
            tier=1,
            station_type="Coriolis Starport",
            body=None,
            source="future-opaque",
        ),
    ]
    evidence = {
        "alternatives": [first, second],
        "mining_methods": ["laser"],
        "stations": [
            {
                "station_name": "Port <&A>",
                "station_type": "Settlement",
                "max_pad": "L",
                "dist_from_star_ls": 1234.6,
                "body_name": "Test 1 a",
            }
        ],
        "mining_capacity": 192,
    }
    candidate = {
        "system_name": "Test",
        "best_commodity": "platinum",
        "best_station": first["station"],
        "best_sell_price": 150000,
        "best_demand": 0,
        "best_station_pad": "L",
        "merit_score": {"penalty": {"value": 0.5}},
        "penalties_apply": True,
        "evidence": evidence,
    }
    data = {"buyers": buyers, "pad": "L", "market_selection": {"ids": [44], "names": ["Excluded"], "unknown_count": 0}}
    return data, candidate, evidence


def expected_complete(ui, client):
    en = ui == "en"
    platinum, osmium = mark("commodity", "platinum", client), mark("commodity", "osmium", client)
    ring_class = mark("ring_class", "metallic", client)
    retained = (
        f"Indicative sale option: {platinum} 150,000 cr/t, Port <&A> "
        "(L, surface settlement on 1 a, 1,235 ls), 2 h ago; laser, on 2 A Ring, hotspot; ≈ 50 merits/t"
        if en
        else f"Option de vente indicative : {platinum} 150\u202f000 cr/t, Port <&A> "
        "(L, base au sol sur 1 a, 1\u202f235 sl), il y a 2 h ; laser, sur 2 A Ring, hotspot ; ≈ 50 mérites/t"
    )
    columns = (
        ("Commodity", "Merits/t", "Presence here", "Method", "Best buyer", "Other buyers")
        if en
        else ("Marchandise", "Mérites/t", "Présence ici", "Méthode", "Meilleur acheteur", "Autres acheteurs")
    )
    rows = [
        [
            platinum,
            "50",
            "cores recorded in 1 of 10 prospecting events on 2 A Ring; present in 3 of 10 prospecting events; mean recorded proportion 26%, on 2 A Ring"
            if en
            else "cœurs relevés : 1/10 prospections sur 2 A Ring ; présent dans 3/10 prospections ; proportion moyenne relevée 26 %, sur 2 A Ring",
            "laser",
            "Port <&A> (L, surface settlement on 1 a, 1,235 ls) 150,000 cr/t, demand 0 (zero), 2 h ago (EDDN)"
            if en
            else "Port <&A> (L, base au sol sur 1 a, 1\u202f235 sl) 150\u202f000 cr/t, demande 0 (nulle), il y a 2 h (EDDN)",
            "Higher (M) \x02170,000 cr/t\x03, demand unknown, unknown date"
            if en
            else "Higher (M) \x02170\u202f000 cr/t\x03, demande inconnue, date inconnue",
        ],
        [
            osmium,
            "outside evaluation criteria" if en else "hors critères",
            f"hotspot 3 B Ring ×2 (core, method not enabled); prior estimate ({ring_class}) ~13%"
            if en
            else f"hotspot 3 B Ring ×2 (cœur, méthode non activée) ; a priori ({ring_class}) ~13 %",
            "laser",
            "Other (M) 120,000 cr/t, demand unknown, unknown date (future-opaque)"
            if en
            else "Other (M) 120\u202f000 cr/t, demande inconnue, date inconnue (future-opaque)",
            "-",
        ],
    ]
    annotations = (
        sheet.BlockText(
            "Your ship's pad: L (your profile)." if en else "Pad de ton vaisseau : L (ton profil).",
            "selling_profile_pad",
        ),
        sheet.BlockText(
            "Carriers are not included in merit calculations."
            if en
            else "Les carriers n'entrent pas dans le calcul des mérites.",
            "selling_carrier_scope",
        ),
    )
    station = (
        "System stations: Port <&A> (type as received: Settlement, pad L, 1,235 ls, body: 1 a). "
        "Your ship's pad: L (your profile). Carriers are not included in merit calculations."
        if en
        else "Stations du système : Port <&A> (type reçu : Settlement, pad L, 1\u202f235 sl, corps : 1 a). "
        "Pad de ton vaisseau : L (ton profil). Les carriers n'entrent pas dans le calcul des mérites."
    )
    return sheet.Section(
        "Where to sell what's here" if en else "Où vendre ce qui est ici",
        [
            ("strong", sheet.BlockText("excluding 1 market" if en else "sans 1 marché", "selling_restriction")),
            (
                "note",
                sheet.BlockText(
                    "Excluded markets: Excluded.\nThis selection applies to proposed prices and the local ranking. Past sales remain unchanged."
                    if en
                    else "Marchés écartés : Excluded.\nCe choix s'applique aux prix proposés et au classement local. Les ventes passées restent inchangées.",
                    "selling_restriction_detail",
                ),
            ),
            ("strong", sheet.BlockText(retained, "selling_retained")),
            (
                "table",
                sheet.Table(
                    columns,
                    rows,
                    numeric=frozenset({1}),
                    strong=frozenset({4}),
                    highlight=frozenset({0}),
                    key="selling_commodities",
                    annotations=(),
                ),
            ),
            (
                "note",
                "Merits/t use the factor recorded for this assessment (×0.50, as in the score)."
                if en
                else "Mérites/t : facteur retenu dans cette évaluation (×0,50, comme dans le score).",
            ),
            ("note", sheet.BlockText(station, "stations", annotations)),
        ],
        key="selling",
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_complete_six_column_section_and_all_notes_are_captured_and_independent(ui, client):
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    data, candidate, evidence = received()
    before = deepcopy((data, candidate, evidence))
    globals_before = i18n.current(), terms.current()
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=i18n.lang(ui), terms_code=client)
    expected = expected_complete(ui, client)
    assert shown == expected

    def identities(section):
        return [
            (
                kind,
                type(payload).__name__,
                getattr(payload, "key", None),
                tuple((type(item).__name__, item.key) for item in getattr(payload, "annotations", ())),
            )
            for kind, payload in section.blocks
        ]

    assert identities(shown) == identities(expected)
    assert (data, candidate, evidence) == before and (i18n.current(), terms.current()) == globals_before
    html = sheet.render_html_doc(sheet.Document("Test", "", [], [shown]), lang=i18n.lang(ui))
    plain = sheet.render_text(sheet.Document("Test", "", [], [shown]))
    assert "Port &lt;&amp;A&gt;" in html and sheet.TERM_OPEN not in plain
    for key in ("platinum", "osmium"):
        word = terms.term("commodity", key, client)
        tip = terms.tip("commodity", key, client, translate=i18n.lang(ui).tr)
        assert word in plain
        if tip:
            encoded = escape(tip, quote=True).replace("\n", "&#10;")
            assert f'<span title="{encoded}">{escape(word)}</span>' in html


@pytest.mark.parametrize("ui", [None, "fr", "en"])
@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("demand", [None, 0, 3])
def test_sale_headline_never_labels_adjusted_demand_as_a_relevé(ui, fallback, demand):
    data, candidate, evidence = received()
    candidate["best_demand"] = demand
    evidence["alternatives"][0]["demand"] = demand
    data["buyers"][0]["demand"] = 3
    if fallback:
        evidence["alternatives"] = []
    before = deepcopy((data, candidate, evidence))
    lang = None if ui is None else i18n.lang(ui)
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=lang, terms_code="en")
    headline = next(payload for kind, payload in shown.blocks if getattr(payload, "key", None) == "selling_retained")
    text = str(headline)
    assert "demande" not in text.lower() and "demand" not in text.lower()
    assert "Port <&A>" in text and "150" in text
    table = next(payload for kind, payload in shown.blocks if kind == "table")
    demand_label = "demand 3" if ui == "en" else "demande 3"
    assert any(demand_label in str(row[4]) and "Port <&A>" in str(row[4]) for row in table.rows)
    assert (data, candidate, evidence) == before


@pytest.mark.parametrize("ui", [None, "fr", "en"])
def test_recent_sale_can_adjust_observed_three_to_zero_without_changing_observation(ui):
    observed = {"market_id": 44, "commodity": "platinum", "demand": 3, "observed_at": "2026-09-14T18:00:00Z"}
    adjusted = candidates._adjust_demand([observed], {(44, "platinum"): [("2026-09-14T19:59:00Z", 10)]}, NOW)
    assert observed["demand"] == 3
    assert adjusted[0]["demand"] == 0 and adjusted[0]["demand_consumed"] > 3
    data, candidate, evidence = received()
    data["buyers"][0]["demand"] = observed["demand"]
    evidence["alternatives"][0].update({key: adjusted[0][key] for key in ("demand", "demand_consumed")})
    candidate["best_demand"] = adjusted[0]["demand"]
    lang = None if ui is None else i18n.lang(ui)
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=lang, terms_code="en")
    headline = next(payload for _, payload in shown.blocks if getattr(payload, "key", None) == "selling_retained")
    assert "demande" not in headline.lower() and "demand" not in headline.lower()
    table = next(payload for kind, payload in shown.blocks if kind == "table")
    demand_label = "demand 3" if ui == "en" else "demande 3"
    assert any(demand_label in str(row[4]) and "Port <&A>" in str(row[4]) for row in table.rows)


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_canonical_default_and_client_only_preserve_the_complete_document(ui, client):
    i18n.install(ui)
    terms.install(client)
    data, candidate, evidence = received()
    canonical = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES)
    assert (
        sheet._selling_section(
            data, candidate, evidence, "Test", NOW, RULES, terms_code="fr" if client == "en" else "en"
        )
        == canonical
    )
    assert canonical.title == "Où vendre ce qui est ici"
    table = next(payload for kind, payload in canonical.blocks if kind == "table")
    assert table.columns == (
        "Marchandise",
        "Mérites/t",
        "Présence ici",
        "Méthode",
        "Meilleur acheteur",
        "Autres acheteurs",
    )
    assert table.rows[0][1] == "50" and table.rows[1][1] == "hors critères"
    assert "150\u202f000 cr/t" in canonical.blocks[2][1]


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("value,expected", [(None, "100"), (0, "100"), (1, "100"), (0.5, "50")])
def test_factor_none_zero_and_value_use_the_original_scale(ui, value, expected):
    data, candidate, evidence = received()
    candidate["merit_score"]["penalty"]["value"] = value
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=i18n.lang(ui), terms_code="en")
    table = next(payload for kind, payload in shown.blocks if kind == "table")
    # Unknown factor retains the historic ×1 just as a known zero does.
    assert table.rows[0][1] == expected
    assert candidate["merit_score"]["penalty"]["value"] == value


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("mode", ["excluded", "blocked", "acquisition", "nonapplicable"])
def test_conditions_change_only_the_owned_labels_and_received_merits(ui, mode):
    data, candidate, evidence = received()
    if mode == "excluded":
        candidate["status"] = "exclu"
    elif mode == "blocked":
        candidate["activity_scores"] = [{"key": "sell_mined_resources", "blocked": "carrier"}]
    elif mode == "acquisition":
        evidence["acquisition_source"] = {"name": "Opaque support"}
    else:
        candidate["penalties_apply"] = False
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=i18n.lang(ui), terms_code="en")
    table = next(payload for kind, payload in shown.blocks if kind == "table")
    if mode in ("excluded", "blocked"):
        assert all(row[1] == "-" for row in table.rows)
        assert "no merits counted" in shown.blocks[2][1] if ui == "en" else "aucun mérite compté" in shown.blocks[2][1]
        assert not any(
            kind == "note" and str(payload).startswith("Merits/t" if ui == "en" else "Mérites/t")
            for kind, payload in shown.blocks
        )
    elif mode == "acquisition":
        assert shown.title == (
            "Where to sell ore from the support system" if ui == "en" else "Où vendre ici le minerai de l'appui"
        )
        assert table.columns[2] == ("Presence in the support system" if ui == "en" else "Présence à l'appui")
    else:
        assert (
            "note",
            "Merits/t: formula normalised to the level without penalties for this assessment (×0.50, as in the score)."
            if ui == "en"
            else "Mérites/t : loi ramenée au niveau sans pénalité pour cette évaluation (×0,50, comme dans le score).",
        ) in shown.blocks


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("demand", [None, 0, 12])
@pytest.mark.parametrize("compact", [False, True])
def test_unknown_demand_is_not_a_zero_in_either_buyer_shape(ui, demand, compact):
    buyer = {"station": "Opaque", "pad": "L", "sell_price": 100, "demand": demand, "source": "opaque-source"}
    actual = sheet._buyer_text(buyer, NOW, compact=compact, lang=i18n.lang(ui), terms_code="fr")
    if ui == "en":
        quantity = (
            "demand unknown"
            if demand is None
            else f"{demand} t"
            if compact
            else f"demand {demand}" + (" (zero)" if demand == 0 else "")
        )
        expected = f"Opaque (L) 100 cr/t, {quantity}, unknown date" + ("" if compact else " (opaque-source)")
    else:
        quantity = (
            "demande inconnue"
            if demand is None
            else f"{demand} t"
            if compact
            else f"demande {demand}" + (" (nulle)" if demand == 0 else "")
        )
        expected = f"Opaque (L) 100 cr/t, {quantity}, date inconnue" + ("" if compact else " (opaque-source)")
    assert actual == expected
    assert buyer["demand"] is demand
    assert sheet._buyer_text(buyer, NOW, compact=True) == (
        "Opaque (L) 100 cr/t, ? t, date inconnue"
        if demand is None
        else f"Opaque (L) 100 cr/t, {demand} t, date inconnue"
    )
    expected_demand = "?" if demand is None else f"{demand}" + (" (nulle)" if demand == 0 else "")
    assert (
        sheet._buyer_text(buyer, NOW)
        == f"Opaque (L) 100 cr/t, demande {expected_demand}, date inconnue (opaque-source)"
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("age", [None, 0, 48])
def test_decay_age_unknown_and_known_zero_are_distinct_without_a_new_price(ui, age):
    info = {"seen_price": 200, "price": 100, "share": 0.5, "age_hours": age}
    item = {"sell_price": 100, "price_decay": info}
    before = deepcopy(item)
    shown = sheet._price_text(item, NOW, lang=i18n.lang(ui), terms_code="en")
    if age is None:
        expected = (
            "~100 cr/t (200 recorded, quote age unknown; retained share 50%)"
            if ui == "en"
            else "~100 cr/t (200 relevés, âge du relevé inconnu ; part retenue 50 %)"
        )
    else:
        when = "0 h" if age == 0 else "2 d" if ui == "en" else "2 j"
        expected = (
            f"~100 cr/t (200 recorded {when} ago, boosted price reduced to 50%)"
            if ui == "en"
            else f"~100 cr/t (200 relevés il y a {when}, prix dopé usé à 50 %)"
        )
    assert shown == expected and item == before
    elapsed = {None: "âge du relevé inconnu", 0: "0 h"}.get(age, "2 j")
    assert elapsed in sheet._price_text(item, NOW)


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_adjusted_price_owner_is_reused_only_with_its_real_age_invariant(monkeypatch, ui):
    calls = []
    monkeypatch.setattr(
        sheet, "expected_price_text", lambda info, **kwargs: calls.append((deepcopy(info), kwargs)) or "owned-price"
    )
    language = i18n.lang(ui)
    known = {"price": 100, "seen_price": 200, "share": 0.5, "age_hours": 0}
    assert sheet._selling_adjusted_price_text(known, lang=language, terms_code="fr") == "owned-price"
    assert calls == [(known, {"ui_lang": language, "terms_code": "fr"})]
    calls.clear()
    unknown = dict(known, age_hours=None)
    expected = (
        "~100 cr/t (200 recorded, quote age unknown; retained share 50%)"
        if ui == "en"
        else "~100 cr/t (200 relevés, âge du relevé inconnu ; part retenue 50 %)"
    )
    assert sheet._selling_adjusted_price_text(unknown, lang=language, terms_code="fr") == expected
    assert calls == [] and unknown["age_hours"] is None
    state = {"state": "Boom", "price": 100, "seen_price": 200}
    assert sheet._selling_adjusted_price_text(state, lang=language, terms_code="fr") == "owned-price"
    assert calls == [(state, {"ui_lang": language, "terms_code": "fr"})]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_sibling_bgs_and_missing_state_keep_the_owned_client_and_received_prices(ui, client):
    lang = i18n.lang(ui)
    en = ui == "en"
    same = {
        "sell_price": 100,
        "sibling_price": {"seen_price": 100, "station": "Sister", "seen_at": "2026-09-14T18:00:00Z"},
    }
    changed = {**same, "sell_price": 80}
    assert sheet._price_text(same, NOW, lang=lang, terms_code=client) == (
        "100 cr/t (same price at Sister, recorded 2 h ago)"
        if en
        else "100 cr/t (même prix à Sister, relevé il y a 2 h)"
    )
    assert sheet._price_text(changed, NOW, lang=lang, terms_code=client) == (
        "≈ 80 cr/t from Sister, recorded 2 h ago (100 recorded here)"
        if en
        else "≈ 80 cr/t d'après Sister, relevé il y a 2 h (100 relevés ici)"
    )
    state = {"sell_price": 80, "state_price": {"seen_price": 100, "state": "Boom"}}
    expected_state = mark("bgs_state", "Boom", client)
    assert sheet._price_text(state, NOW, lang=lang, terms_code=client) == (
        f"≈ 80 cr/t if the observed state continues ({expected_state}) · 100 cr/t recorded"
        if en
        else f"≈ 80 cr/t si l’état observé persiste ({expected_state}) · 100 cr/t relevés"
    )
    state["state_price"]["state"] = "None"
    assert sheet._price_text(state, NOW, lang=lang, terms_code=client) == (
        "≈ 80 cr/t if the observed state continues (no price-raising state) · 100 cr/t recorded"
        if en
        else "≈ 80 cr/t si l’état observé persiste (aucun état qui monte les prix) · 100 cr/t relevés"
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_ground_observed_noted_possible_and_class_only_are_separate(ui, client):
    lang = i18n.lang(ui)
    en = ui == "en"
    observed = {
        "seen": [{"name": "Test 1 a", "tons": 0}],
        "noted": [{"name": "Test 1 a"}, {"name": "Test 2 a"}],
        "site": {"name": "Test 2 a", "class": "Rocky", "locations": 2},
    }
    assert sheet._ground_text(observed, "Test", lang=lang, terms_code=client) == (
        "on the ground: 0 t refined in the Rhino on 1 a, ore recorded on 2 a"
        if en
        else "au sol : 0 t raffinées au Rhino sur 1 a, minerai noté sur 2 a"
    )
    possible = {"site": {"name": "Test 3 a", "class": "Rocky", "locations": None}}
    klass = mark("body_class", "Rocky", client)
    assert sheet._ground_text(possible, "Test", lang=lang, terms_code=client) == (
        f"possible on the surface of 3 a ({klass}, locations to confirm)"
        if en
        else f"possible au sol sur 3 a ({klass}, emplacements à confirmer)"
    )
    possible["site"]["locations"] = 0
    assert sheet._ground_text(possible, "Test", lang=lang, terms_code=client) == (
        f"possible on the surface of 3 a ({klass}, 0 locations)"
        if en
        else f"possible au sol sur 3 a ({klass}, 0 emplacement)"
    )
    assert sheet._ground_text({"classes": ["Rocky"]}, "Test", lang=lang, terms_code=client) == (
        f"landable bodies {klass}" if en else f"corps posables {klass}"
    )
    assert sheet._methods_text([], lang=lang) == ("none in these rings" if en else "aucune sur ces anneaux")
    assert sheet._methods_text(["core", "laser"], frozenset({"laser"}), lang=lang) == "laser"


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_unknown_station_type_body_and_received_status_are_not_invented(ui, client):
    source = {
        "station_name": None,
        "station_type": None,
        "max_pad": None,
        "dist_from_star_ls": 0,
        "body_name": "Test 2 a",
        "status": "Opaque",
    }
    expected = (
        "unknown station (type unknown, pad ?, 0 ls, body: 2 a, status as received: Opaque)"
        if ui == "en"
        else "station inconnue (type inconnu, pad ?, 0 sl, corps : 2 a, statut reçu : Opaque)"
    )
    assert sheet._station_text(source, "Test", lang=i18n.lang(ui), terms_code=client) == expected
    assert sheet._option_tags(
        {"pad": "L", "dist_ls": 0}, {"station_type": None, "body_name": "Test 2 a"}, "Test", lang=i18n.lang(ui)
    ) == ("L, body: 2 a, 0 ls" if ui == "en" else "L, corps : 2 a, 0 sl")
    assert sheet._option_tags(
        {"pad": "L", "dist_ls": 0},
        {"station_type": "Coriolis Starport", "body_name": "Test 2 a"},
        "Test",
        lang=i18n.lang(ui),
    ) == ("L, 0 ls" if ui == "en" else "L, 0 sl")


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_opaque_rejection_is_not_matched_or_translated_and_missing_reason_is_owned(ui, client):
    items = [
        {"reason": "Opaque cœur Boom", "commodity": "platinum", "sell_price": 100},
        {"reason": "Opaque cœur Boom", "commodity": "platinum", "sell_price": 80},
        {"commodity": "osmium", "sell_price": 50},
    ]
    p, o = mark("commodity", "platinum", client), mark("commodity", "osmium", client)
    expected = (
        f"Set aside (reason (as received): Opaque cœur Boom): {p} 100 cr/t; (reason not specified): {o} 50 cr/t"
        if ui == "en"
        else f"Écartés (motif (texte reçu) : Opaque cœur Boom) : {p} 100 cr/t ; (raison non précisée) : {o} 50 cr/t"
    )
    before = deepcopy(items)
    assert sheet._rejected_note(items, lang=i18n.lang(ui), terms_code=client) == expected and items == before


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_no_order_no_station_and_no_buyer_keep_the_gap_identities(ui):
    data, candidate, evidence = received()
    data["buyers"] = []
    data["market_selection"] = {}
    candidate["best_commodity"] = None
    evidence["alternatives"] = []
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=i18n.lang(ui), terms_code="en")
    gaps = [value for kind, value in shown.blocks if isinstance(value, sheet.Gap)]
    assert [(g.key, g.annotations) for g in gaps] == [
        (sheet.NO_ORDER.key, sheet.NO_ORDER.annotations),
        (sheet.NO_BUY_ORDER.key, sheet.NO_BUY_ORDER.annotations),
    ]
    assert [str(g) for g in gaps] == (
        [
            "No usable order known: nothing for the evaluation to retain.",
            "No buy order known here for what is present in the system (`emerit markets`).",
        ]
        if ui == "en"
        else [str(sheet.NO_ORDER), str(sheet.NO_BUY_ORDER)]
    )
    evidence["stations"] = []
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=i18n.lang(ui), terms_code="en")
    gaps = [value for kind, value in shown.blocks if isinstance(value, sheet.Gap)]
    assert [(g.key, g.annotations) for g in gaps] == [
        (sheet.NO_ORDER.key, sheet.NO_ORDER.annotations),
        (sheet.NO_STATION.key, sheet.NO_STATION.annotations),
    ]
    assert str(gaps[-1]) == ("No known station (`emerit enrich`)." if ui == "en" else str(sheet.NO_STATION))


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_all_legacy_leaf_calls_stay_free_of_new_keywords(monkeypatch, ui):
    data, candidate, evidence = received()
    data["market_selection"] = {}
    calls = {}
    names = [
        "market_selection_words",
        "_option_line",
        "_buyer_text",
        "_presence_text",
        "_methods_text",
        "_others_text",
        "_hidden_note",
        "mining_ship_text",
        "_rejected_note",
        "_station_text",
    ]
    for name in names:
        owner = getattr(sheet, name)

        def spy(*args, _name=name, _owner=owner, **kwargs):
            calls.setdefault(_name, []).append(kwargs)
            return _owner(*args, **kwargs)

        monkeypatch.setattr(sheet, name, spy)
    sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, terms_code="fr" if ui == "en" else "en")
    assert calls and all(
        "lang" not in kwargs and "terms_code" not in kwargs for group in calls.values() for kwargs in group
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_rearm_keeps_the_same_maximum_quote_and_formats_only_its_received_price(ui):
    data, candidate, evidence = received()
    option = {**evidence["alternatives"][0], "market_id": 1}
    evidence["mining_basket_receipt"] = {
        "version": 1,
        "branch": "single_price",
        "state": "not_historical",
        "source_address": 1,
        "summary_scope": "commodity",
        "selected": option,
        "score_merits_per_ton": 100,
        "score_merits_per_hour": None,
    }
    higher = dict(evidence["alternatives"][0], station="Higher", sell_price=170000, merits_per_ton=120)
    evidence["alternatives"].append(higher)
    before = deepcopy(candidate)
    expected = "Higher (170,000 cr/t)" if ui == "en" else "Higher (170\u202f000 cr/t)"
    assert sheet._rearm_retained(candidate, lang=i18n.lang(ui)) == expected
    assert sheet._rearm_retained(candidate) == "Higher (170\u202f000 cr/t)"
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=i18n.lang(ui), terms_code="fr")
    table = next(payload for kind, payload in shown.blocks if kind == "table")
    assert table.annotations == ()
    assert "Higher" in table.rows[0][5] and "170" in table.rows[0][5]
    assert "sans détour" not in sheet.render_text(sheet.Document("Synthetic", "", [], [shown]))
    assert "without a detour" not in sheet.render_text(sheet.Document("Synthetic", "", [], [shown]))
    assert table.key == "selling_commodities"
    assert candidate == before


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_structured_rejection_keeps_its_received_owner_after_grouping(monkeypatch, ui):
    with rank_prose.structured():
        owned = rank_prose.text("Source {0}", rank_prose.native("Opaque"))
    assert rank_prose.is_owned(owned) and not rank_prose.is_owned(str(owned))
    source = [
        {"reason": owned, "commodity": "platinum", "sell_price": 100},
        {"reason": owned, "commodity": "platinum", "sell_price": 80},
    ]
    calls = []

    def render(value, context):
        assert value is owned
        calls.append((value, context.key))
        return "owned-context"

    monkeypatch.setattr(rank_prose, "render", render)
    commodity = mark("commodity", "platinum", "fr")
    expected = (
        f"Set aside (owned-context): {commodity} 100 cr/t"
        if ui == "en"
        else f"Écartés (owned-context) : {commodity} 100 cr/t"
    )
    assert sheet._rejected_note(source, lang=i18n.lang(ui), terms_code="fr") == expected
    assert calls == [(owned, (ui, "fr", rank_prose.PROSE_VERSION))]
    assert [row["sell_price"] for row in source] == [100, 80]


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_one_prospecting_event_and_one_other_buyer_use_received_counts(ui):
    lang = i18n.lang(ui)
    fact = [{"kind": "measured", "ring": "Test 2 A Ring", "hits": 1, "asteroids": 1, "mean": 0, "methods": ["laser"]}]
    expected = (
        "present in 1 of 1 prospecting event; mean recorded proportion 0%, on 2 A Ring"
        if ui == "en"
        else "présent dans 1/1 prospection ; proportion moyenne relevée 0 %, sur 2 A Ring"
    )
    assert sheet._presence_text(fact, "Test", lang=lang, terms_code="en") == expected
    unknown_mean = [{**fact[0], "mean": None}]
    unknown_text = (
        "present in 1 of 1 prospecting event, on 2 A Ring"
        if ui == "en"
        else "présent dans 1/1 prospection, sur 2 A Ring"
    )
    assert sheet._presence_text(unknown_mean, "Test", lang=lang, terms_code="en") == unknown_text
    assert sheet._presence_text(fact, "Test", lang=lang, terms_code="en") != unknown_text
    option = {
        "commodity": "platinum",
        "usable": True,
        "station": "P",
        "pad": "L",
        "method": "laser",
        "sell_price": 100,
        "demand": 1,
        "prospect": {"hits": 0, "asteroids": 1, "mean": 0},
    }
    expected = (
        f"{mark('commodity', 'platinum', 'en')} 100 cr/t, P (L), unknown date; laser"
        if ui == "en"
        else f"{mark('commodity', 'platinum', 'en')} 100 cr/t, P (L), date inconnue ; laser"
    )
    assert sheet._option_line(option, NOW, "Test", lang=lang, terms_code="en") == expected
    assert sheet._option_line({**option, "prospect": None}, NOW, "Test", lang=lang, terms_code="en") == expected
    buyers = [
        {"station": name, "pad": "L", "sell_price": value, "demand": 1}
        for name, value in [("A", 100), ("B", 90), ("C", 80)]
    ]
    expected = (
        "A (L) \x02100 cr/t\x03, 1 t, unknown date; B (L) 90 cr/t, 1 t, unknown date; +1 more (max 80 cr/t)"
        if ui == "en"
        else "A (L) \x02100 cr/t\x03, 1 t, date inconnue ; B (L) 90 cr/t, 1 t, date inconnue ; +1 autre (max 80 cr/t)"
    )
    assert sheet._others_text(buyers, NOW, lang=lang, terms_code="en") == expected
    buyers[-1]["stale"] = True
    expected += " · old price to confirm" if ui == "en" else " · prix ancien à confirmer"
    assert sheet._others_text(buyers, NOW, lang=lang, terms_code="en") == expected


def test_eight_rows_twelve_folded_and_remaining_count_keep_the_exact_selection():
    data, candidate, evidence = received()
    data["market_selection"] = {}
    base = data["buyers"][0]
    for index in range(21):
        data["buyers"].append(
            dict(
                base,
                commodity=f"synthetic{index:02d}",
                station=f"Q{index}",
                sell_price=99 - index,
                tier=3,
                presence=[{"kind": "prior", "classes": []}],
            )
        )
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=i18n.lang("fr"), terms_code="en")
    table = next(payload for kind, payload in shown.blocks if kind == "table")
    assert [sheet.plain(row[0]) for row in table.rows] == [
        "Platinum",
        "Osmium",
        "Synthetic00",
        "Synthetic01",
        "Synthetic02",
        "Synthetic03",
        "Synthetic04",
        "Synthetic05",
    ]
    expected = "Aussi présents et achetés ici : Synthetic06 93 cr/t, Synthetic07 92 cr/t, Synthetic08 91 cr/t, Synthetic09 90 cr/t, Synthetic10 89 cr/t, Synthetic11 88 cr/t, Synthetic12 87 cr/t, Synthetic13 86 cr/t, Synthetic14 85 cr/t, Synthetic15 84 cr/t, Synthetic16 83 cr/t, Synthetic17 82 cr/t … (3 de plus)"
    assert ("note", expected) in shown.blocks
    assert table.highlight == {0} and table.numeric == {1} and table.strong == {4}


def test_hidden_methods_ship_context_and_rejections_preserve_their_full_notes():
    lang = i18n.lang("fr")
    groups = [{"commodity": f"synthetic{n}", "methods": ["core"]} for n in range(5)]
    note = sheet._hidden_note({"pad": 2, "required_pad": "L"}, groups, frozenset({"laser"}), lang=lang, terms_code="en")
    assert (
        note
        == "Masqués : 2 acheteurs au pad trop petit pour ton vaisseau (pad ≥ L, ton profil) ; Synthetic0, Synthetic1, Synthetic2, Synthetic3 et 1 autre : il faudrait cœur, méthode non activée."
    )
    evidence = {
        "mining_ship": {"name": "Opaque Ship", "capacity": 214, "methods": ["laser", "abrasion"]},
        "mining_capacity": 192,
        "capacity_source": "réglage",
        "mining_methods": ["laser", "core"],
    }
    before = deepcopy(evidence)
    assert (
        sheet.mining_ship_text(evidence, lang=lang, terms_code="en")
        == "Soute de minage réglée à 192 t, ton dernier vaisseau de minage (Opaque Ship) en emporte 214 ; méthodes réglées non permises par l'outillage de ce vaisseau : cœur ; son outillage permet aussi : abrasion. Ton réglage reste celui du calcul (« Modifier ▾ » de l'écran Destinations)."
    )
    assert evidence == before
    evidence["capacity_source"] = "minage"
    evidence["mining_methods"] = ["laser", "abrasion"]
    assert (
        sheet.mining_ship_text(evidence, lang=lang, terms_code="en")
        == "Soute de 214 t de ton dernier vaisseau de minage (Opaque Ship), rien n'étant réglé."
    )
    assert sheet.mining_ship_text({}) is None


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_adjusted_price_note_keeps_three_examples_and_the_count_without_recalculating(monkeypatch, ui, client):
    data, candidate, evidence = received()
    evidence["state_prices"] = [
        {"station": f"S{i}", "commodity": "platinum", "state": "Boom", "price": 100, "seen_price": 200, "id": i}
        for i in range(4)
    ]
    calls = []

    def owner(info, **kwargs):
        calls.append((info["id"], kwargs))
        return f"owned{info['id']}"

    monkeypatch.setattr(sheet, "expected_price_text", owner)
    language = i18n.lang(ui)
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=language, terms_code=client)
    p = mark("commodity", "platinum", client)
    expected = (
        f"Estimated sale prices and supporting observations: S0, {p}: owned0; S1, {p}: owned1; S2, {p}: owned2; and 1 more"
        if ui == "en"
        else f"Prix de vente estimés et relevés utilisés : S0, {p} : owned0 ; S1, {p} : owned1 ; S2, {p} : owned2 ; et 1 autre"
    )
    assert ("note", expected) in shown.blocks
    assert calls == [(i, {"ui_lang": language, "terms_code": client}) for i in range(3)]


def test_community_goal_carrier_and_station_annotation_scope_are_explicit():
    data, candidate, evidence = received()
    evidence["stations"].append({"station_name": "Carrier", "is_carrier": True})
    candidate["community_goal"] = {"title": "Opaque <CG>", "market_name": None, "expiry": "2026-09-17T11:00:00Z"}
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=i18n.lang("fr"), terms_code="en")
    carrier = (
        "Un porte-vaisseaux est signalé ici. Vends le minerai depuis le vaisseau qui l’a extrait. Lors "
        "d’une vente observée, le minerai déposé dans la cale du porte-vaisseaux puis repris n’a "
        "rapporté aucun mérite."
    )
    assert ("note", carrier) in shown.blocks
    assert (
        "note",
        "* objectif communautaire « Opaque <CG> » à station inconnue jusqu'au 17/09 11:00 UTC : prix probablement dopé ; l'effet sur les mérites n'est pas connu, à mesurer sur une petite vente",
    ) in shown.blocks
    stations = next(
        payload for kind, payload in shown.blocks if isinstance(payload, sheet.BlockText) and payload.key == "stations"
    )
    assert "Carrier" not in stations and tuple(a.key for a in stations.annotations) == (
        "selling_profile_pad",
        "selling_carrier_scope",
    )


@pytest.mark.parametrize("ui", [None, "en", "fr"])
def test_document_passes_only_the_captured_selling_context(monkeypatch, settings, ui):
    for name in ("_mining_section", "_score_section", "_applied_section", "_trials_section", "_todo_section"):
        monkeypatch.setattr(sheet, name, lambda *args, _name=name, **kwargs: sheet.Section(_name, key=_name))
    monkeypatch.setattr(sheet, "_facts", lambda *args, **kwargs: [])
    monkeypatch.setattr(sheet, "exclusion_reason", lambda candidate: None)
    calls = []

    def selling(*args, **kwargs):
        calls.append((args, kwargs))
        return sheet.Section("sale", key="selling")

    monkeypatch.setattr(sheet, "_selling_section", selling)
    candidate = {"system_name": "Test", "evidence": {}}
    data = {"candidate": candidate}
    kwargs = {} if ui is None else {"lang": i18n.lang(ui), "terms_code": "fr"}
    document = sheet.document(data, settings, RULES, NOW, **kwargs)
    assert calls == [((data, candidate, candidate["evidence"], "Test", NOW, RULES), kwargs)]
    assert document.sections[1].key == "selling"


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("retained", [False, True])
def test_carrier_transfer_note_follows_loaded_rules(ui, retained):
    from dataclasses import replace

    data, candidate, evidence = received()
    evidence["stations"].append({"station_name": "Synthetic carrier", "is_carrier": True})
    rules = replace(RULES, mining_rules=replace(RULES.mining_rules, carrier_transfer_keeps_merits=retained))
    lang = i18n.lang(ui, strict=True)
    shown = sheet._selling_section(data, candidate, evidence, "Test", NOW, rules, lang=lang, terms_code="fr")
    expected = (
        ("remains eligible for merits" if retained else "earned no merits")
        if ui == "en"
        else ("reste admissible aux mérites" if retained else "n’a rapporté aucun mérite")
    )
    assert any(expected in note for kind, note in shown.blocks if kind == "note")
