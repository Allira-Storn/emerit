# SPDX-License-Identifier: GPL-3.0-or-later
"""Historical sale checks retain their evidence and captured UI/client context."""

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present
from tests.test_candidates import NOW, RULES

CONTEXTS = [(ui, client) for ui in ("fr", "en") for client in ("fr", "en")]
CASES = [
    (
        {"tons": 4, "quay_tons": 4, "rule_expects": 0, "merits": None, "donation_overlap": 1},
        "sorti de la raffinerie à quai, aucun mérite attendu · Don de crédits au même moment, gain de la vente non identifié",
        "released from the refinery while docked, no merits expected · A credit donation was completed at the same time. No separate award could be identified for this sale.",
    ),
    (
        {"tons": 4, "rule_expects": 0, "merits": None, "payment_pending": True},
        "Gain reçu, attribution en cours",
        "Merits received. Checking which activity earned them.",
    ),
    (
        {"tons": 4, "quay_tons": 2, "backlog_tons": 2, "from_carrier": 1, "rule_expects": 0, "merits": 7},
        "sorti de la raffinerie à quai, règle infirmée",
        "released from the refinery while docked, rule contradicted",
    ),
    (
        {"tons": 4, "quay_tons": 2, "backlog_tons": 2, "rule_expects": 0, "merits": 0},
        "sorti de la raffinerie à quai, aucun mérite attendu",
        "released from the refinery while docked, no merits expected",
    ),
    (
        {"tons": 4, "quay_tons": 1, "backlog_tons": 3, "rule_expects": 0, "merits": 8},
        "rendu par la raffinerie après soute pleine, règle infirmée",
        "released from the refinery after the hold was full, rule contradicted",
    ),
    (
        {"tons": 4, "backlog_tons": 6, "merits": None},
        "rendu par la raffinerie après soute pleine, aucun gain retrouvé pour cette vente",
        "released from the refinery after the hold was full, no merit award found for this sale",
    ),
    (
        {"tons": 0, "quay_tons": 9, "from_carrier": 1, "rule_expects": 0, "merits": 1},
        "repris du porte-vaisseaux, règle infirmée",
        "retrieved from the Fleet Carrier, rule contradicted",
    ),
    (
        {"from_carrier": 1, "mined_here": 0, "rule_expects": 0, "merits": 0},
        "repris du porte-vaisseaux, aucun mérite attendu",
        "retrieved from the Fleet Carrier, no merits expected",
    ),
    (
        {"from_carrier": 1, "mined_here": 1, "pp_activity": "acquisition", "merits": None},
        "repris du porte-vaisseaux, aucun gain retrouvé pour cette vente",
        "retrieved from the Fleet Carrier, no merit award found for this sale",
    ),
    (
        {"mined_here": 0, "rule_expects": 0, "merits": 9},
        "extrait ailleurs, règle infirmée",
        "mined elsewhere, rule contradicted",
    ),
    (
        {"mined_here": 0, "rule_expects": 0, "merits": None},
        "extrait ailleurs, aucun mérite attendu",
        "mined elsewhere, no merits expected",
    ),
    ({"mined_here": 0, "rule_expects": None, "merits": 9}, "extrait ailleurs", "mined elsewhere"),
    (
        {"from_carrier": 1, "rule_expects": 1, "merits": 45, "expected_merits": 45},
        "repris du porte-vaisseaux, +0 % vs attendu",
        "retrieved from the Fleet Carrier, +0% vs expected",
    ),
    ({"from_carrier": 1, "merits": 45}, "repris du porte-vaisseaux", "retrieved from the Fleet Carrier"),
    ({"mined_here": 0, "rule_expects": 1, "merits": 9}, "extrait ailleurs", "mined elsewhere"),
    (
        {"mined_here": 0, "pp_activity": "acquisition", "rule_expects": 1, "merits": 0},
        "extrait ailleurs",
        "mined elsewhere",
    ),
    (
        {"mined_here": 1, "pp_activity": "acquisition", "rule_expects": 0, "merits": 0},
        "extrait ici en {effect}, aucun mérite attendu",
        "mined here during {effect}, no merits expected",
    ),
    (
        {"mined_here": 1, "pp_activity": "acquisition", "rule_expects": 0, "merits": 3},
        "extrait ici en {effect}, règle infirmée",
        "mined here during {effect}, rule contradicted",
    ),
    (
        {"mined_here": None, "pp_activity": "acquisition", "merits": None},
        "aucun gain retrouvé pour cette vente",
        "no merit award found for this sale",
    ),
    (
        {"merits": None, "expected_merits": 18900.4},
        "environ 18 900 mérites attendus, pas encore reçus",
        "about 18,900 merits expected, not yet received",
    ),
    (
        {"merits": None, "rule_expects": 1, "expected_merits": 1},
        "environ 1 mérite attendu, pas encore reçu",
        "about 1 merit expected, not yet received",
        "environ 1 mérites attendus, pas encore reçus",
    ),
    (
        {"merits": None, "rule_expects": 1, "expected_merits": 0.49},
        "mérites attendus, pas encore reçus",
        "merits expected, not yet received",
    ),
    (
        {"merits": None, "expected_merits": 0.5},
        "environ 0 mérite attendu, pas encore reçu",
        "about 0 merits expected, not yet received",
        "environ 0 mérites attendus, pas encore reçus",
    ),
    ({"merits": None, "rule_expects": 1}, "mérites attendus, pas encore reçus", "merits expected, not yet received"),
    ({"merits": 0, "rule_expects": 1}, "-", "-"),
    ({"merits": 10, "expected_merits": 0}, "-", "-"),
    ({"merits": 95, "expected_merits": 100}, "-5 % vs attendu", "-5% vs expected"),
    (
        {"merits": 0, "expected_merits": 100},
        "-100 % vs attendu (moins qu'attendu : pénalités du système non relevées, ou plus fortes ?)",
        "-100% vs expected (less than expected: system penalties not recorded, or heavier?)",
    ),
    (
        {"merits": 130, "expected_merits": 100},
        "+30 % vs attendu (plus qu'attendu : avantage d'escadron non déclaré, ou pénalités du système plus douces ?)",
        "+30% vs expected (more than expected: unreported squadron advantage, or lighter system penalties?)",
    ),
    (
        {"merits": 1217, "expected_merits": 1000, "expected_focused": 1217},
        "+22 % vs attendu (⌖ cible Powerplay de ta puissance non relevée ce jour-là ?)",
        "+22% vs expected (⌖ your power’s Powerplay target not recorded that day?)",
    ),
    (
        {"tons": 12, "quay_tons": 2, "backlog_tons": 3, "merits": 100, "expected_merits": 100},
        "+0 % vs attendu, 2 t sorties à quai et ≈ 3 t rendues après soute pleine",
        "+0% vs expected, 2 t released while docked and ≈ 3 t released after the hold was full",
    ),
    (
        {"tons": 12, "quay_tons": 2, "merits": 100, "expected_merits": 100},
        "+0 % vs attendu, 2 t sorties à quai",
        "+0% vs expected, 2 t released while docked",
    ),
    (
        {"tons": 12, "backlog_tons": 3, "merits": 100, "expected_merits": 100},
        "+0 % vs attendu, ≈ 3 t rendues après soute pleine",
        "+0% vs expected, ≈ 3 t released after the hold was full",
    ),
]

# The canonical wording retains its original plurals and percentage spacing.
CASES = [(*case[:3], case[3] if len(case) == 4 else case[1].replace(" % vs attendu", "% vs attendu")) for case in CASES]


@pytest.fixture(autouse=True)
def isolated_languages_and_imports():
    root = Path(__file__).resolve().parents[1]
    assert Path(sheet.__file__).resolve().is_relative_to(root / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def marker(family, key, client, *, inline=False, short=False):
    word = terms.inline(family, key, client) if inline else terms.term(family, key, client, short=short)
    code = client + ("+short" if short else "")
    return f"\x0e{family}\x1f{terms.canonical(family, key)}\x1f{code}\x1e{word}\x0f"


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
@pytest.mark.parametrize(("row", "fr", "en", "legacy"), CASES)
def test_complete_control_preserves_evidence_and_priority_under_opposed_globals(ui, client, row, fr, en, legacy):
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    previous = i18n.current(), terms.current()
    before = deepcopy(row)
    expected = (fr if ui == "fr" else en).format(effect=marker("effect", "acquisition", client, inline=True))
    assert sheet.sale_control(row, lang=i18n.lang(ui), terms_code=client) == expected
    assert row == before and (i18n.current(), terms.current()) == previous


@pytest.mark.parametrize("ambient", ["fr", "en"])
@pytest.mark.parametrize(("row", "fr", "en", "legacy"), CASES)
def test_legacy_control_ignores_global_ui_and_stray_client_option(ambient, row, fr, en, legacy):
    i18n.install(ambient)
    terms.install(ambient)
    # The legacy acquisition prose is raw French, without a term marker.
    expected = legacy.format(effect="acquisition")
    assert sheet.sale_control(row) == expected
    assert sheet.sale_control(row, lang=None, terms_code="en" if ambient == "fr" else "fr") == expected


def sales():
    return [
        {
            "sold_at": "2026-10-19T12:15:07+02:00",
            "commodity": "platinum",
            "tons": 2,
            "sell_price": 123456.7,
            "station_name": "Opaque <Port> : aucun mérite",
            "merits": 95,
            "merits_per_ton": 47.5,
            "expected_merits": 100,
            "mined_here": 1,
        },
        {
            "sold_at": "invalid",
            "commodity": "tritium",
            "tons": 3,
            "sell_price": None,
            "station_name": "",
            "merits": None,
            "merits_per_ton": None,
            "expected_merits": 1,
            "rule_expects": 1,
        },
        {
            "sold_at": None,
            "commodity": "",
            "tons": 0,
            "sell_price": 0,
            "station_name": None,
            "merits": 0,
            "merits_per_ton": 0,
        },
    ]


def expected_sale_table(ui, client):
    return sheet.Table(
        ("Vente (UTC)", "Marchandise", "t", "cr/t", "Station", "Mérites", "Mérites/t", "Contrôle")
        if ui == "fr"
        else ("Sale (UTC)", "Commodity", "t", "cr/t", "Station", "Merits", "Merits/t", "Check"),
        [
            [
                "19/10 10:15" if ui == "fr" else "19 Oct 10:15",
                marker("commodity", "platinum", client),
                "2",
                "123 457" if ui == "fr" else "123,457",
                "Opaque <Port> : aucun mérite",
                "95",
                "47,5" if ui == "fr" else "47.5",
                "-5 % vs attendu" if ui == "fr" else "-5% vs expected",
            ],
            [
                "?",
                marker("commodity", "tritium", client),
                "3",
                "?",
                "station inconnue" if ui == "fr" else "unknown station",
                "-",
                "-",
                "environ 1 mérite attendu, pas encore reçu"
                if ui == "fr"
                else "about 1 merit expected, not yet received",
            ],
            [
                "?",
                "-",
                "0",
                "0",
                "station inconnue" if ui == "fr" else "unknown station",
                "0",
                "0,0" if ui == "fr" else "0.0",
                "-",
            ],
        ],
        numeric=frozenset({2, 3, 5, 6}),
        strong=frozenset({6}),
        highlight=frozenset(),
        muted=frozenset(),
        key="",
        annotations=(),
    )


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_whole_sales_table_and_opaque_section_complement(ui, client):
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    data = {
        "trials": {"sessions": 1, "tons": 4, "mining_seconds": 120, "tons_per_hour": 120},
        "sessions": [
            {
                "started_at": "2026-10-19T10:00:00Z",
                "body_name": "Opaque 2 A Ring",
                "res_class": None,
                "duration_s": 120,
                "tons": 4,
                "tons_per_hour": 120,
                "prospected": 8,
                "refined": '{"platinum": 4}',
            }
        ],
        "sales": sales(),
        "ledger": [
            {
                "started_at": "2026-10-19T10:00:00Z",
                "body_name": "Opaque 2 A Ring",
                "predicted_per_hour": None,
                "measured_per_hour": 120,
                "merits": 12,
                "loop_s": 360,
                "mining_s": 120,
            }
        ],
        "overall_undermining": {"sessions": 1, "tons": 4, "mining_seconds": 120},
        "visits": [{"arrived_at": "2026-10-19T09:00:00Z", "honk_at": None, "carrier_seen_at": None}],
    }
    before = deepcopy(data)
    # Receive the whole complementary unit from the fixture, not the affected composers.
    summary = (
        [["Miné", "4 t en 2 min, 120 t/h, 1 session"]]
        if ui == "fr"
        else [["Mined", "4 t in 2 min, 120 t/h, 1 session"]]
    )
    session = [
        "19/10 10:00" if ui == "fr" else "19 Oct 10:00",
        "2 A Ring",
        "-",
        "-",
        "2 min",
        "4",
        "120",
        "8",
        marker("commodity", "platinum", client, short=True) + " 4",
    ]
    ledger = [
        "19/10 10:00" if ui == "fr" else "19 Oct 10:00",
        "2 A Ring",
        "Indisponible" if ui == "fr" else "Unavailable",
        "120 (12 mérites en 6 min)" if ui == "fr" else "120 (12 merits in 6 min)",
        "-",
        "-",
    ]
    reference_effect = marker("effect", "undermining", client)
    reference = (
        f"Référence, toutes cibles confondues en {reference_effect} : 1 session de minage, 4 t en 2 min"
        if ui == "fr"
        else f"Reference across all targets for {reference_effect}: 1 mining session, 4 t in 2 min"
    )
    expected = sheet.Section(
        "Tes sessions ici" if ui == "fr" else "Your sessions here",
        [
            (
                "table",
                sheet.Table(
                    ("Mesure", "Valeur") if ui == "fr" else ("Measure", "Value"), summary, highlight=frozenset({0})
                ),
            ),
            (
                "table",
                sheet.Table(
                    ("Début (UTC)", "Site", "RES", "Outil", "Durée", "t", "t/h", "Prosp.", "Raffiné")
                    if ui == "fr"
                    else ("Start (UTC)", "Site", "RES", "Tool", "Length", "t", "t/h", "Prosp.", "Refined"),
                    [session],
                    numeric=frozenset({5, 6, 7}),
                ),
            ),
            ("table", expected_sale_table(ui, client)),
            (
                "p",
                "Prédictions contre réalité, une ligne par boucle mesurée :"
                if ui == "fr"
                else "Predictions against measurements, one row per measured loop:",
            ),
            (
                "note",
                "Comparaison indisponible : chronologie des prédictions non confirmée."
                if ui == "fr"
                else "Comparison unavailable: prediction timeline not confirmed.",
            ),
            (
                "table",
                sheet.Table(
                    (
                        "Début (UTC)",
                        "Anneau",
                        "Prévu (mérites/h)",
                        "Boucle (mérites/h)",
                        "Minage (mérites/h)",
                        "Rapport",
                    )
                    if ui == "fr"
                    else (
                        "Start (UTC)",
                        "Ring",
                        "Predicted (merits/h)",
                        "Loop (merits/h)",
                        "Mining (merits/h)",
                        "Ratio",
                    ),
                    [ledger],
                    numeric=frozenset({2, 5}),
                ),
            ),
            ("note", reference),
            (
                "p",
                "Passages : 1 récent, dernier le 19/10 (sans honk, pas de carrier vu)"
                if ui == "fr"
                else "Visits: 1 recent visit, latest on 19 Oct (no honk, no carrier seen)",
            ),
        ],
        key="trials",
    )
    received = sheet._trials_section(data, "Opaque", RULES, lang=i18n.lang(ui), terms_code=client)
    assert received == expected and asdict(received) == asdict(expected)
    assert data == before
    assert expected_sale_table(ui, client).rows == [
        sheet._sale_row(row, lang=i18n.lang(ui), terms_code=client) for row in data["sales"]
    ]


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_empty_source_is_opaque_and_only_the_keyed_facet_phrase_changes(ui, client):
    language = i18n.lang(ui)
    source = sheet._trials_section({}, "Opaque", RULES, lang=language, terms_code=client)
    expected = sheet.Section(
        "Tes sessions ici" if ui == "fr" else "Your sessions here",
        [("p", sheet.BlockText("aucun", "no_trials"))],
        key="trials",
    )
    assert source == expected
    payload = source.blocks[0][1]
    assert type(payload) is sheet.BlockText and payload.key == "no_trials" and payload.annotations == ()
    source.blocks += [("p", "Opaque adjacent paragraph"), ("note", sheet.BlockText("Opaque", "other_key"))]
    before = deepcopy(source)
    phrase = (
        "Aucune mesure de minage ou de vente ici. Une session apparaît dès que tes journaux indiquent une tonne de minerai raffinée."
        if ui == "fr"
        else "No mining or sales recorded here. A mining session appears as soon as your journals record a tonne of refined ore."
    )
    projected = present._facet_section("trials", source, lang=language)
    assert projected == sheet.Section(
        expected.title,
        [("p", phrase), ("p", "Opaque adjacent paragraph"), ("note", sheet.BlockText("Opaque", "other_key"))],
        key="trials",
    )
    assert type(projected.blocks[0][1]) is str
    assert projected.blocks[2][1].annotations == ()
    assert source == before
    assert present._facet_section("trials", source) == sheet.Section(
        source.title, [("p", present.NO_MEASURES), *source.blocks[1:]], key="trials"
    )
    assert present._facet_section("other", source, lang=language) == source


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_missing_client_uses_captured_ui_and_legacy_calls_keep_their_shapes(ui, monkeypatch, settings):
    terms.install("en" if ui == "fr" else "fr")
    language = i18n.lang(ui)
    row = sales()[0]
    assert sheet._sale_row(row, lang=language) == sheet._sale_row(row, lang=language, terms_code=ui)
    acquisition = {"mined_here": 1, "pp_activity": "acquisition", "merits": 0}
    assert sheet.sale_control(acquisition, lang=language) == sheet.sale_control(
        acquisition, lang=language, terms_code=ui
    )
    child_calls = []
    original = sheet.sale_control

    def record(*args, **kwargs):
        child_calls.append((args, dict(kwargs)))
        return original(*args, **kwargs)

    monkeypatch.setattr(sheet, "sale_control", record)
    sheet._sale_row(row)
    sheet._sale_row(row, terms_code=ui)
    sheet._sale_row(row, lang=language, terms_code="fr")
    assert child_calls == [((row,), {}), ((row,), {}), ((row,), {"lang": language, "terms_code": "fr"})]
    row_calls = []
    original_row = sheet._sale_row

    def record_row(*args, **kwargs):
        row_calls.append((args, dict(kwargs)))
        return original_row(*args, **kwargs)

    monkeypatch.setattr(sheet, "_sale_row", record_row)
    sheet._trials_section({"sales": [row]}, "Opaque")
    sheet._trials_section({"sales": [row]}, "Opaque", terms_code=ui)
    sheet._trials_section({"sales": [row]}, "Opaque", lang=language, terms_code="fr")
    assert row_calls == [((row,), {}), ((row,), {}), ((row,), {"lang": language, "terms_code": "fr"})]
    section_calls = []
    original_section = sheet._trials_section

    def record_section(*args, **kwargs):
        section_calls.append((args, dict(kwargs)))
        return original_section(*args, **kwargs)

    monkeypatch.setattr(sheet, "_trials_section", record_section)
    data = {"candidate": {"system_name": "Opaque", "status": "exclu", "evidence": {"exclusion": "Opaque"}}}
    sheet.document(data, settings, RULES, NOW)
    sheet.document(data, settings, RULES, NOW, terms_code=ui)
    sheet.document(data, settings, RULES, NOW, lang=language, terms_code="fr")
    assert section_calls == [
        ((data, "Opaque", RULES), {}),
        ((data, "Opaque", RULES), {}),
        ((data, "Opaque", RULES), {"lang": language, "terms_code": "fr"}),
    ]
