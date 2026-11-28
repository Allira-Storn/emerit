# SPDX-License-Identifier: GPL-3.0-or-later
"""Score documents retain their data and independent interface/client context."""

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest

from emerit import i18n, rank_prose, score, sheet, terms
from tests.test_mining_section_language import metadata

CONTEXTS = [("en", "en"), ("en", "fr"), ("fr", "en"), ("fr", "fr")]


@pytest.fixture(autouse=True)
def isolated_language():
    assert Path(sheet.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    before = i18n.current(), terms.current()
    yield
    i18n.install(before[0])
    terms.install(before[1])


def factor_rows(section):
    return next(value.rows for kind, value in section.blocks if kind == "table" and not value.key)


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_whole_unknown_and_zero_sections_keep_typed_gap_and_exact_columns(ui, client):
    language = i18n.lang(ui)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    en = ui == "en"
    data = {
        "merits_per_hour": None,
        "tons_per_hour": {"value": 0, "source": "foreign", "detail": "Opaque <rate>"},
        "merits_per_ton": {"value": None},
        "price": 0,
    }
    before = deepcopy(data)
    expected = sheet.Section(
        "Score: merits per hour" if en else "Score : mérites par heure",
        [
            (
                "p",
                sheet.Gap(
                    "no score: it needs a retained price and a measured rate or a rate rule"
                    if en
                    else "pas de score : il faut un prix retenu et un débit mesuré ou une règle de débit",
                    "score",
                ),
            ),
            (
                "table",
                sheet.Table(
                    ("Factor", "Value", "Source") if en else ("Facteur", "Valeur", "Source"),
                    [
                        ["mining rate" if en else "débit", "0 t/h", "Opaque <rate>"],
                        ["value" if en else "valeur", "unknown" if en else "inconnu", "-"],
                        [
                            "price used" if en else "prix retenu",
                            "0 cr/t",
                            "indicative sale" if en else "vente indicative",
                        ],
                    ],
                    strong=frozenset({1}),
                ),
            ),
        ],
        key="score",
    )
    result = sheet._score_section(data, lang=language, terms_code=client)
    assert result == expected
    assert [(kind, metadata(value)) for kind, value in result.blocks] == [
        (kind, metadata(value)) for kind, value in expected.blocks
    ]
    assert data == before
    zero = sheet._score_section({"merits_per_hour": 0}, lang=language, terms_code=client)
    assert zero.blocks == [("strong", "≈ 0 merits/h, confidence ?" if en else "≈ 0 mérites/h, confiance ?")]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_exclusion_is_complete_and_does_not_show_any_promise(ui, client):
    language = i18n.lang(ui)
    result = sheet._score_section(
        {"merits_per_hour": 5000, "price": 0},
        "Opaque <exclusion>",
        [{"key": "opaque"}],
        lang=language,
        terms_code=client,
    )
    expected = sheet.Section(
        "Score: merits per hour" if ui == "en" else "Score : mérites par heure",
        [
            (
                "p",
                "no score: system excluded (Opaque <exclusion>)"
                if ui == "en"
                else "pas de score : système écarté (Opaque <exclusion>)",
            )
        ],
        key="score",
    )
    assert result == expected
    assert [(kind, metadata(value)) for kind, value in result.blocks] == [
        (kind, metadata(value)) for kind, value in expected.blocks
    ]


@pytest.mark.parametrize("difference,shown", [(0, False), (1, False), (-1, False), (1.01, True), (-1.01, True)])
@pytest.mark.parametrize("ui", ["fr", "en"])
def test_mining_only_strict_threshold_preserves_supplied_rates(difference, shown, ui):
    data = {"merits_per_hour": 12000, "merits_per_hour_mining": 12000 + difference}
    before = deepcopy(data)
    result = sheet._score_section(data, lang=i18n.lang(ui))
    line = result.blocks[0][1]
    assert ("mining alone" in line if ui == "en" else "minage seul" in line) is shown
    assert ("12,000" if ui == "en" else "12\u202f000") in line
    assert data == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("mining", [0, 12000])
def test_mining_only_is_visible_when_loop_score_is_unknown(ui, client, mining):
    data = {"merits_per_hour": None, "merits_per_hour_mining": mining}
    language = i18n.lang(ui)
    result = sheet._score_section(data, lang=language, terms_code=client)
    line = result.blocks[0][1]
    assert result.blocks[0][0] == "strong"
    assert ("mining alone, excluding travel and selling" if ui == "en" else "minage seul, hors trajet et vente") in line
    assert "no score" not in line and "pas de score" not in line
    assert ("0" if mining == 0 else "12,000" if ui == "en" else "12\u202f000") in line
    tooltip = score.describe(data, lang=language, terms_code=client)
    assert ("mining alone" if ui == "en" else "minage seul") in tooltip
    assert ("0" if mining == 0 else "12,000" if ui == "en" else "12\u202f000") in tooltip
    excluded = sheet._score_section(data, "excluded", lang=language, terms_code=client)
    assert all(kind != "strong" for kind, _ in excluded.blocks)


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("bonus", [0, -0.125, 0.125])
def test_factors_keep_g_signed_percent_and_two_decimal_formats(ui, bonus):
    data = {
        "activity": "undermining",
        "bonus": bonus,
        "vulnerability": 1.23456,
        "ethos": 1.23456,
        "penalty": {"value": 0},
        "demand_share": 0.531,
        "capacity": 130,
        "demand": 69,
        "tons_per_hour": {"value": 1.23456},
    }
    before = deepcopy(data)
    result = sheet._score_section(data, lang=i18n.lang(ui), terms_code="fr")
    rows = factor_rows(result)
    assert rows[0][1] == ("1.23456 t/h" if ui == "en" else "1,23456 t/h")
    assert terms.term("effect", "undermining", "fr") in sheet.plain(rows[1][1])
    assert rows[1][2] == (
        ("no bonus" if ui == "en" else "sans bonus")
        if not bonus
        else (f"your power's bonus: {bonus:+.0%}" if ui == "en" else f"bonus {bonus * 100:+.0f} % de ta puissance")
    )
    assert rows[2][1] == rows[3][1] == ("×1.23456" if ui == "en" else "×1,23456")
    assert rows[4][1] == "×0"
    assert rows[5][1] == ("×0.53" if ui == "en" else "×0,53")
    assert rows[5][2].startswith("hold:" if ui == "en" else "soute :")
    assert data == before


@pytest.mark.parametrize("value", [None, 0, 1, 1.25])
def test_vulnerability_and_ethos_keep_the_original_or_one_semantics(value):
    result = sheet._score_section({"vulnerability": value, "ethos": value}, lang=i18n.lang("en"))
    tables = [payload for kind, payload in result.blocks if kind == "table"]
    assert bool(tables) is (value == 1.25)
    if tables:
        assert [row[1] for row in tables[0].rows] == ["×1.25", "×1.25"]


@pytest.mark.parametrize("share", [None, 0, 0.531, 1, 1.5])
@pytest.mark.parametrize("ui", ["fr", "en"])
def test_hold_unknown_zero_and_clamping_do_not_strip_the_translated_prefix(share, ui):
    data = {"demand_share": share, "capacity": 130, "demand": 0}
    result = sheet._score_section(data, lang=i18n.lang(ui))
    tables = [value for kind, value in result.blocks if kind == "table"]
    assert bool(tables) is (share is not None)
    if tables:
        row = tables[0].rows[0]
        assert row[1] == f"×{min(1.0, share):.2f}".replace(".", "," if ui == "fr" else ".")
        assert row[2] == score.hold_text(data, lang=i18n.lang(ui), terms_code=ui)
        assert row[2].startswith("hold:" if ui == "en" else "soute :")


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_owned_factor_and_notes_render_before_string_conversion_and_raw_text_stays_opaque(ui, client):
    language = i18n.lang(ui)
    with rank_prose.structured():
        owned = rank_prose.text("state {0}", rank_prose.term("pp_state", "Fortified", "fr"))
    data = {
        "tons_per_hour": {"value": 0, "source": "toi", "detail": owned},
        "penalty": {"value": None, "detail": owned},
        "notes": [owned, "Opaque <note>; état {0}"],
    }
    before = deepcopy(data)
    receipt = {
        "version": 1,
        "branch": "single_price",
        "state": "not_historical",
        "source_address": 1,
        "summary_scope": "commodity",
        "selected": {
            "market_id": 1,
            "commodity": "platinum",
            "station": "Synthetic",
            "usable": True,
            "merits_per_ton": 0,
        },
        "score_merits_per_ton": 0,
        "score_merits_per_hour": None,
        "loop_note": {"index": None, "count": 2},
        "notes_guard": {"sale_claim_absent": True, "count": 2},
    }
    result = sheet._score_section(
        data, candidate={"evidence": {"mining_basket_receipt": receipt}}, lang=language, terms_code=client
    )
    rendered = rank_prose.render(owned, rank_prose.RankProseContext(language, client))
    rows = factor_rows(result)
    assert rendered in rows[0][2] and rows[1][2] == rendered
    assert [value for kind, value in result.blocks if kind == "note"] == ["Opaque <note>; état {0}"]
    assert data == before


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_activities_keep_order_muting_typed_note_and_warning_for_non_mining_winner(ui):
    activities = [
        {"key": "opaque-a", "label": "Opaque A", "merits_per_hour": 0, "confidence": "B", "detail": "source A"},
        {"key": "opaque-b", "label": "Opaque B", "merits_per_hour": 8000, "avoided": True, "detail": "source B"},
        {"key": "opaque-c", "label": "Opaque C", "merits_per_hour": None, "detail": "source C"},
    ]
    before = deepcopy(activities)
    result = sheet._score_section(
        {}, activities=activities, ticked=["opaque-a", "opaque-b", "opaque-c"], lang=i18n.lang(ui), terms_code="fr"
    )
    table = result.blocks[0][1]
    assert table.key == sheet.ACTIVITIES_TABLE and table.muted == frozenset({2})
    assert [row[0] for row in table.rows] == ["Opaque A", "Opaque C", "Opaque B"]
    assert [row[1] for row in table.rows] == [
        "0 merits/h" if ui == "en" else "0 mérites/h",
        "-",
        "8,000 merits/h" if ui == "en" else "8\u202f000 mérites/h",
    ]
    first_row = result.blocks[1][1]
    assert type(first_row) is sheet.BlockText and first_row.key == "first_row"
    assert first_row.annotations == sheet.FIRST_ROW_NOTE.annotations
    assert result.blocks[2] == (
        "note",
        "The factors below are for mining; they do not explain the score selected here."
        if ui == "en"
        else "Les facteurs ci-dessous sont ceux du minage : ils n'expliquent pas le score retenu ici.",
    )
    assert activities == before


def test_canonical_default_and_stray_client_option_keep_the_complete_received_structure():
    data = {
        "merits_per_hour": 12345,
        "confidence": "C",
        "tons_per_hour": {"value": 12.5, "source": "toi"},
        "demand_share": 0.531,
        "capacity": 130,
        "demand": 69,
        "price": 200000,
        "penalty": {"value": 1.25},
        "notes": ["Opaque <note>"],
    }
    i18n.install("en")
    before = deepcopy(data)
    canonical = sheet._score_section(data)
    assert asdict(canonical) == asdict(sheet._score_section(data, lang=None, terms_code="en"))
    assert canonical.title == "Score : mérites par heure"
    rows = factor_rows(canonical)
    assert rows[0] == ["débit", "12.5 t/h", "tes mesures"]
    assert rows[1] == ["pénalités", "×1.25", "-"]
    assert rows[2][2] == score.hold_text(data).removeprefix("soute : ")
    assert data == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_confidence_and_past_measure_keep_their_existing_owner_and_caveats(ui, client):
    language = i18n.lang(ui)
    measured = {
        "merits_per_hour": 12500,
        "loops": 2,
        "merits_per_ton": 100,
        "lost_tons": 3,
        "sold_tons": 20,
        "backlog_tons": 3,
    }
    data = {"merits_per_hour": 12000, "confidence": "C", "measured": measured}
    before = deepcopy(data)
    result = sheet._score_section(data, lang=language, terms_code=client)
    notes = [payload for kind, payload in result.blocks if kind == "note"]
    confidence = score.confidence_help("C", lang=language, terms_code=client)
    past = score.measured_text(measured, lang=language, terms_code=client)
    assert notes == [confidence, past[0].upper() + past[1:] + "."]
    assert ("exact mining rate" if ui == "en" else "cadence exacte de minage") in confidence
    assert ("prices at the time" if ui == "en" else "aux prix d'alors") in notes[1]
    assert ("today's price" if ui == "en" else "prix d'aujourd'hui") not in notes[1]
    assert ("your mining rate" if ui == "en" else "ton débit") not in notes[1]
    assert data == before


def test_document_preserves_five_positional_arguments_and_only_forwards_explicit_context(monkeypatch, settings):
    from emerit.rules import load_rules
    from tests.test_candidates import NOW

    real = sheet._score_section
    received = []

    def record(*args, **kwargs):
        received.append((len(args), dict(kwargs)))
        return real(*args, **kwargs)

    monkeypatch.setattr(sheet, "_score_section", record)
    data = {"candidate": {"system_name": "Opaque", "status": "exclu", "evidence": {"exclusion": "Opaque"}}}
    sheet.document(data, settings, load_rules(), NOW)
    sheet.document(data, settings, load_rules(), NOW, lang=None, terms_code="en")
    language = i18n.lang("en")
    sheet.document(data, settings, load_rules(), NOW, lang=language, terms_code="fr")
    assert received == [(5, {}), (5, {}), (5, {"lang": language, "terms_code": "fr"})]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_activity_terms_follow_client_and_foreign_labels_remain_opaque(ui, client):
    language = i18n.lang(ui)
    terms.install("fr" if client == "en" else "en")
    known = sheet.activity_name({"key": "sell_mined_resources"}, lang=language, terms_code=client)
    assert sheet.plain(known) == terms.term("activity", "sell_mined_resources", client)
    assert f"\x1f{client}\x1e" in known
    assert (
        sheet.activity_name({"key": "foreign", "label": "Opaque <Activity>"}, lang=language, terms_code=client)
        == "Opaque <Activity>"
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_zero_price_does_not_invent_a_restocking_reason(monkeypatch, ui, client):
    language = i18n.lang(ui)
    option = {
        "market_id": 1,
        "commodity": "bromellite",
        "station": "Opaque <Port>",
        "usable": True,
        "merits_per_ton": 0,
    }
    candidate = {
        "opaque": "candidate",
        "evidence": {
            "mining_basket_receipt": {
                "version": 1,
                "branch": "single_price",
                "state": "not_historical",
                "source_address": 1,
                "summary_scope": "commodity",
                "selected": option,
                "score_merits_per_ton": 0,
                "score_merits_per_hour": None,
            }
        },
    }
    calls = []

    def retained(value, *, lang=None):
        calls.append((value, lang))
        return "Opaque <Port>"

    monkeypatch.setattr(sheet, "_rearm_retained", retained)
    result = sheet._score_section({"price": 0}, candidate=candidate, lang=language, terms_code=client)
    row = factor_rows(result)[0]
    assert row[1] == "0 cr/t" and row[2] == ("indicative sale" if ui == "en" else "vente indicative")
    assert "Opaque <Port>" not in row[2] and not calls
