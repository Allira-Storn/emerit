# SPDX-License-Identifier: GPL-3.0-or-later
"""Finite destination explanations keep their facts under crossed display contexts."""

from copy import deepcopy
from datetime import timedelta

import pytest

from emerit import i18n, terms
from emerit.app import destinations_view, present
from emerit.powerplay import iso_utc
from emerit.rules import load_rules
from tests.test_present_window_formats import BIG, NOW, _candidate


@pytest.fixture(autouse=True)
def restore_languages():
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def explanation_row(**changes):
    """Public synthetic facts exercise each of the thirty positional slots."""
    row = _candidate(
        merit_score=None,
        activity_scores=[],
        best_activity="sell_mined_resources",
        chosen_activities=["sell_mined_resources"],
        security="High",
        best_share=0.25,
        prospected=20,
        best_method="laser",
        best_hotspot=True,
        best_prior=0.03,
        ring_classes=["Metallic"],
        site_summary="Opaque site summary",
        res_level="res_hazardous",
        res_source="Opaque RES provider",
        res_seen_at="2026-10-15T12:00:00Z",
        frontline_system="Opaque frontline",
        frontline_state="Stronghold",
        station_state="Boom",
        station_states=["Boom", "CivilLiberty"],
        station_faction="Opaque station faction",
        station_economy="Industrial",
        station_state_at="2026-10-15T12:00:00Z",
        station_status="Opaque station status",
        faction_state="Boom",
        faction_states=["Boom", "CivilLiberty"],
        faction_pending_states=["War"],
        controlling_faction="Opaque controlling faction",
        economy="Extraction",
        pp_observed_at="2026-10-15T12:00:00Z",
        ssp="high",
        bfp="moderate",
        penalties_observed_at="2026-10-15T12:00:00Z",
        mining_capacity=250,
        capacity_source="toi",
        carrier_status="présent",
        checklist=["raison non précisée"],  # Ordinary prose is opaque even when it equals an owned label.
        reasons=["<Opaque & reason>"],
        hotspot_list=[{"commodity": "platinum", "ring": "<A & B> 1 A Ring", "count": 2, "price": 123456}],
        overlaps=[
            {
                "commodity": "platinum",
                "ring": "<A & B> 1 A Ring",
                "count": 2,
                "price": 123456,
                "res_class": "res_hazardous",
                "proof": "mesuré",
                "hits": 20,
                "asteroids": 20,
                "ratio": 6.7,
            },
            {"commodity": "painite", "ring": "<A & B> 1 A Ring", "res_class": "res_high", "proof": "note"},
            {
                "commodity": "tritium",
                "ring": "<A & B> 2 A Ring",
                "res_class": "res",
                "proof": "liste",
                "list_source": "Opaque community list",
            },
        ],
        alternatives=[
            {
                "commodity": "platinum",
                "site": "<A & B> 1 A Ring",
                "station": "<Full station & name>",
                "dist_ls": 1234.5,
                "source": "eddn",
            }
        ],
        evidence={
            "verified": ["Opaque verification"],
            "rate_reference": {"targets": ["Zemina Torval"], "ssp": "standard", "bfp": "standard"},
        },
    )
    row.update(changes)
    return row


@pytest.mark.parametrize("language", ["fr", "en"])
def test_observations_and_quantities_match_the_received_interface(language):
    french = language == "fr"
    other = "en" if french else "fr"
    i18n.install(other)
    row = explanation_row(
        pp_observed_at="2026-10-16T01:02:03.125+02:00",
        community_goal={"title": "Beacon", "expiry": "2026-10-16T01:02:03+02:00"},
    )
    row["evidence"]["hotspots_by_ring"] = {"1 a": {"observed_at": "2026-10-15", "source": "eddn"}}
    row["hotspot_list"][0]["price"] = row["overlaps"][1]["price"] = BIG
    original = deepcopy(row)
    tips = dict(
        zip(
            present.COLUMN_KEYS,
            present.candidate_tooltips(row, load_rules(), NOW, lang=i18n.lang(language, strict=True), terms_code=other),
            strict=True,
        )
    )
    exact = "9\u202f007\u202f199\u202f254\u202f740\u202f993" if french else "9,007,199,254,740,993"
    day = "15/10" if french else "15 Oct"
    full = "15/10/2026" if french else "15 Oct 2026"
    for column in ("price", "demand", "overlap", "hotspots"):
        assert exact in tips[column]
    assert ("1\u202f234,5 AL" if french else "1,234.5 LY") in tips["front"]
    assert ("1\u202f234 AL" if french else "1,234 LY") in tips["system"]
    assert ("1\u202f234 sl" if french else "1,234 ls") in tips["station"]
    assert ("5\u202f400\u202f000" if french else "5,400,000") in tips["population"]
    assert full in tips["res"] and full in tips["penalties"]
    assert day in tips["bgs"] and day in tips["share"]
    assert day + " 23:02 UTC" in tips["price"]
    assert ("05/10" if french else "5 Oct") + " 14:05 UTC" in tips["observed"]
    assert full + (" 23:02:03,125 UTC" if french else " 23:02:03.125 UTC") in tips["power"]
    assert row == original


@pytest.mark.parametrize("language", ["fr", "en"])
def test_only_the_precision_and_price_received_from_each_market_are_shown(language):
    lang = i18n.lang(language, strict=True)
    row = explanation_row(pp_observed_at="2026-10-15")
    row["evidence"]["quote_age_limits"] = {"fresh_hours": 24, "old_hours": 720}
    row["alternatives"][0].update(
        sell_price=BIG,
        direct_price=BIG - 2,
        sibling_price={
            "station": "Donor Port",
            "price": BIG,
            "seen_price": BIG - 2,
            "direct_price": BIG + 2,
            "price_decay": {"price": BIG},
            "seen_at": "2026-10-03",
        },
    )
    tips = dict(
        zip(
            present.COLUMN_KEYS,
            present.candidate_tooltips(row, load_rules(), NOW, lang=lang, terms_code="en"),
            strict=True,
        )
    )
    for value in (BIG, BIG - 2, BIG + 2):
        expected = f"{value:,}".replace(",", "\u202f") if lang.source else f"{value:,}"
        assert expected in tips["price"]
    assert "Donor Port" in tips["price"] and "Donor Port" in tips["observed"]
    assert ("15/10/2026" if lang.source else "15 Oct 2026") in tips["power"] and "00:00" not in tips["power"]
    row["pp_observed_at"] = "unspecified"
    tips = present.candidate_tooltips(row, load_rules(), NOW, lang=lang, terms_code="en")
    assert "unspecified" in tips[present.COLUMN_INDEX["power"]]


# Each branch selects existing domain facts, not displayed words or fabricated rank prose.
BRANCHES = [
    {},
    {
        "site_kind": "body",
        "site_label": "Opaque planet",
        "site_body_class": "Rocky body",
        "planetary_summary": "Opaque bodies",
    },
    {"best_share": None, "best_method": "core"},
    {"best_share": None},
    {"best_share": None, "best_hotspot": False},
    {"best_share": None, "best_prior": None, "best_hotspot": False},
    {"ring_classes": [], "site_summary": None, "best_station": None},
    {"station_state": None, "station_economy": None, "faction_state": None, "faction_pending_states": []},
    {"pp_activity": "reinforcement", "penalties_apply": False, "carrier_status": "sans objet"},
    {"carrier_status": "absent", "status": "exclu"},
    {"carrier_status": "inconnu", "status": "à vérifier"},
    {"ssp": None, "bfp": None, "ssp_estimated": "high", "bfp_estimated": "very_high", "penalty_readings": 1},
    {"ssp": None, "bfp": None, "ssp_estimated": None, "bfp_estimated": None},
    {
        "ssp": None,
        "bfp": None,
        "stale_penalties": {
            "ssp": "high",
            "bfp": "moderate",
            "state": "Fortified",
            "observed_at": "2026-10-14T12:00:00Z",
        },
    },
    {
        "best_demand": 0,
        "best_sell_price": 0,
        "best_merits_per_ton": 0,
        "best_share": 0,
        "population": 0,
        "frontline_distance_ly": 0,
    },
    {
        "system_factor": None,
        "system_factor_detail": None,
        "best_demand": None,
        "best_price_observed_at": None,
        "frontline_distance_ly": None,
        "population": None,
    },
    {"community_goal": {"title": "Opaque community goal", "expiry": "2026-10-22T00:00:00Z"}},
    {"market_selection_pending": True},
    {
        "evidence": {"acquisition_source": {"name": "Opaque support"}},
        "alternatives": [{"commodity": "platinum", "site": "Opaque support 1 A Ring", "site_class": "Metallic"}],
    },
    {"evidence": {"market_selection": {"ids": [1], "names": ["Opaque excluded market"], "unknown_count": 0}}},
]


@pytest.mark.parametrize("changes", BRANCHES)
@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_all_owned_tooltips_use_the_received_context_and_preserve_facts(changes, ui, client):
    row = explanation_row(**changes)
    before = deepcopy(row)
    rules = load_rules()
    lang = i18n.lang(ui, strict=True)
    i18n.install(ui)
    terms.install(client)
    matching = present.candidate_tooltips(row, rules, NOW, lang=lang, terms_code=client)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    crossed = present.candidate_tooltips(row, rules, NOW, lang=lang, terms_code=client)
    assert crossed == matching
    assert len(crossed) == len(present.COLUMN_KEYS) == 31
    assert crossed[present.COLUMN_INDEX["rank"]] is crossed[present.COLUMN_INDEX["distance"]] is None
    assert "⟦" not in "\n".join(text or "" for text in crossed)
    assert row == before


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_detail_uses_the_same_explanations_and_keeps_opaque_content_escaped(ui, client):
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    row, rules, lang = explanation_row(), load_rules(), i18n.lang(ui, strict=True)
    tips = present.candidate_tooltips(row, rules, NOW, lang=lang, terms_code=client)
    detail = destinations_view.candidate_detail(row, rules, NOW, lang=lang, terms_code=client)
    assert detail.facts == tuple(present.system_facts(row, lang=lang, terms_code=client))
    rendered = destinations_view.detail_html(detail)
    assert "&lt;Opaque &amp; reason&gt;" in rendered and "<Opaque & reason>" not in rendered
    assert "raison non précisée" in rendered and "Opaque site summary" in rendered
    assert [group.title for group in detail.groups] == [
        lang.tr(title) for key, title, _columns in destinations_view.DETAIL_GROUPS
    ] + [lang.tr(destinations_view.NOTES_TITLE)]
    expected = {
        p
        for key in present.COLUMN_KEYS
        if key not in {"copy", "system", "notes"}
        for p in destinations_view.paragraphs(tips[present.COLUMN_INDEX[key]])
    }
    assert expected <= set(detail.paragraphs())
    assert "⟦" not in rendered


@pytest.mark.parametrize("proof", ["mesuré", "note", "liste", "Opaque proof"])
@pytest.mark.parametrize("ui", ["fr", "en"])
def test_proof_age_and_hotspots_use_the_selected_display_languages(proof, ui):
    i18n.install("fr")
    terms.install("fr")
    row = explanation_row()
    row["overlaps"][0]["proof"] = proof
    before = deepcopy(row)
    legacy = present.candidate_row(row, NOW)
    actual = present.candidate_row(row, NOW, lang=i18n.lang(ui, strict=True), terms_code="en")
    index = present.COLUMN_INDEX["overlap"]
    observed = present.COLUMN_INDEX["observed"]
    hotspots = present.COLUMN_INDEX["hotspots"]
    assert all(
        a == b for n, (a, b) in enumerate(zip(legacy, actual, strict=True)) if n not in (index, observed, hotspots)
    )
    assert actual[hotspots] == "Platinum ×2" and legacy[hotspots] == "Platine ×2"
    assert actual[observed] == ("3 d" if ui == "en" else "3 j")
    shown = "note" if proof == "mesuré" else proof
    expected = i18n.lang(ui).tr(present.PROOF_LABELS[shown]) if shown in present.PROOF_LABELS else "?"
    assert f"({expected})" in actual[index] and actual[index].endswith("+1" if proof == "mesuré" else "+2")
    assert row == before


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [
        (0, "à l'instant"),
        (1, "il y a 1 min"),
        (89, "il y a 89 min"),
        (90, "il y a 2 h"),
        (2879, "il y a 48 h"),
        (2880, "il y a 2 j"),
    ],
)
def test_explicit_age_keeps_the_existing_raw_thresholds_and_rounding(minutes, expected):
    i18n.install("en")
    stamp = iso_utc(NOW - timedelta(minutes=minutes))
    assert present.fmt_ago(NOW, stamp, lang=i18n.lang("fr")) == expected


def test_canonical_defaults_keep_french_shells_global_terms_and_unknown_markers():
    i18n.install("en")
    terms.install("fr")
    row, rules = explanation_row(), load_rules()
    tips = present.candidate_tooltips(row, rules, NOW)
    assert tips == present.candidate_tooltips(row, rules, NOW, lang=None, terms_code="en")
    assert tips[present.COLUMN_INDEX["copy"]] == "Copier le nom du système"
    assert "Part mesurée indisponible" in tips[present.COLUMN_INDEX["share"]]
    assert tips[present.COLUMN_INDEX["population"]] == "5\u202f400\u202f000 habitants"
    assert tips[present.COLUMN_INDEX["notes"]] == "raison non précisée ; <Opaque & reason>"
    assert "Opaque verification" in tips[present.COLUMN_INDEX["verif"]]


@pytest.mark.parametrize("count", [0, 1, 2, None, "Opaque count", True])
@pytest.mark.parametrize("ui", ["fr", "en"])
def test_proof_share_and_inferred_penalties_use_only_received_integer_counts(count, ui):
    lang, rules = i18n.lang(ui, strict=True), load_rules()
    row = explanation_row(prospected=count, ssp=None, bfp=None, ssp_estimated="high", penalty_readings=count)
    overlap = row["overlaps"][0]
    overlap["asteroids"] = count
    before = deepcopy(row)
    proof = present.proof_text(overlap, lang=lang)
    tips = present.candidate_tooltips(row, rules, NOW, lang=lang, terms_code="fr")
    share = tips[present.COLUMN_INDEX["share"]]
    penalties = tips[present.COLUMN_INDEX["penalties"]]
    assert "⟦" not in proof + share + penalties
    assert (f"20/{count}" if ui == "fr" else f"20 of {count}") in proof
    assert str(count or 0) in penalties
    assert ("Measured share unavailable" if ui == "en" else "Part mesurée indisponible") in share
    if type(count) is int:
        if ui == "en":
            assert ("system recorded" if count == 1 else "systems recorded") in penalties
        else:
            assert ("système relevé" if count <= 1 else "systèmes relevés") in penalties
    assert row == before


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_out_of_scope_penalty_effect_is_consistent_in_both_mentions(ui, client):
    lang = i18n.lang(ui, strict=True)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    row, rules = explanation_row(pp_activity="reinforcement", penalties_apply=False), load_rules()
    before = deepcopy(row)
    legacy = present.candidate_tooltips(row, rules, NOW)
    effect = present.effect_word("undermining", terms_code=client)
    here = present.effect_word("reinforcement", terms_code=client)
    tip = present.candidate_tooltips(row, rules, NOW, lang=lang, terms_code=client)[present.COLUMN_INDEX["penalties"]]
    assert tip.startswith(lang.tr("Pénalités de {0} : sans objet ici ({1})").format(effect, here))
    assert tip.count(effect) >= 2
    assert "⟦" not in tip and row == before
    assert legacy == present.candidate_tooltips(row, rules, NOW)
