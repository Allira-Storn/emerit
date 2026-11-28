# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit Score prose preserves its received evidence and unrelated tooltip contracts."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from emerit import i18n, loops, rank_prose, score, sheet, terms
from emerit.app import destinations_view, present, ship_role_view
from emerit.combat_present import _stamp
from emerit.rules import load_rules
from tests.test_present_window_formats import _candidate

NOW = datetime(2026, 10, 17, 10, tzinfo=UTC)


@pytest.fixture(autouse=True)
def restore_languages():
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def received_row():
    return _candidate(
        score_confidence="C",
        merit_score={
            "merits_per_hour": 0,
            "confidence": "C",
            "tons_per_hour": {"value": 0, "source": "toi", "detail": "<Opaque & detail>"},
            "merits_per_ton": {"value": 0, "source": "loi"},
            "notes": ["Original historical prose"],
        },
        evidence={"market_selection": {"ids": [1, 2], "names": ["<Opaque port>"], "unknown_count": 1}},
    )


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_score_tooltip_and_detail_share_one_explicit_explanation(ui, client):
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    row = received_row()
    before = deepcopy(row)
    lang = i18n.lang(ui, strict=True)
    rules = load_rules()
    legacy = present.candidate_tooltips(row, rules, NOW)
    explicit = present.candidate_tooltips(row, rules, NOW, lang=lang, terms_code=client)
    index = present.COLUMN_INDEX["score"]
    help_text = present.destination_score_help(row, lang=lang, terms_code=client)
    assert explicit[index] == help_text
    # D321 intentionally opts in every owned E4 explanation. Empty rank/distance slots
    # remain empty; the existing Score owner and all opaque evidence keep their contract.
    assert len(explicit) == len(legacy) == len(present.COLUMN_KEYS)
    assert all(
        explicit[present.COLUMN_INDEX[key]] == legacy[present.COLUMN_INDEX[key]] is None for key in ("rank", "distance")
    )
    assert score.confidence_help("C", lang=lang, terms_code=client) not in help_text
    assert "Fixed measurement" in help_text
    assert "<Opaque & detail>" not in help_text and "Original historical prose" not in help_text
    assert terms.term("activity", "bounty_hunting", lang=client) in help_text
    assert ("merits/h, confidence C" if ui == "en" else "mérites/h, confiance C") in help_text
    assert "⟦" not in help_text
    detail = destinations_view.candidate_detail(row, rules, NOW, lang=lang, terms_code=client)
    basis = detail.groups[0]
    assert basis.key == "basis" and "Fixed measurement" in basis.notes
    assert set(destinations_view.paragraphs(help_text)) <= set(detail.paragraphs())
    rendered = destinations_view.detail_html(detail)
    assert "Fixed measurement" in rendered and "<Opaque & detail>" not in rendered
    assert row == before


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_combined_cargo_winner_owns_its_ship_trip_and_rate_in_the_detail(ui):
    lang = i18n.lang(ui, strict=True)
    row = received_row()
    route = dict(origin_system="Depot", destination_system=row["system_name"], cargo_tons=130, duration_seconds=900)
    route.update(buy_stock=None, origin_pad_status="unknown")
    freight = dict(
        key=loops.COMBINED,
        parts=[loops.TRANSPORT, loops.FLOOD],
        label="Cargo",
        merits_per_hour=9200,
        confidence="B",
        plan=route,
        source="measured",
        detail="Trade payout measured. Travel time estimated.",
    )
    blocked = dict(
        key="sell_mined_resources", blocked="effect_ineligible", detail="Mining is blocked", merits_per_hour=None
    )
    avoided = dict(key="bounty_hunting", avoided="followed_faction", detail="Faction preference", merits_per_hour=1000)
    row.update(
        best_activity=loops.COMBINED,
        chosen_activities=[loops.TRANSPORT, loops.FLOOD, "sell_mined_resources", "bounty_hunting"],
        score_confidence="B",
        merits_per_hour_est=9200,
        activity_scores=[freight, blocked, avoided],
    )
    row["evidence"]["activity_ships"] = {
        loops.COMBINED: {"name": "Cargo Ship", "model": "type9", "pad": "L", "capacity": 130},
        "sell_mined_resources": {"name": "Mining Ship", "model": "type11prospector", "pad": "M", "capacity": 240},
    }
    detail = destinations_view.candidate_detail(row, load_rules(), NOW, lang=lang, terms_code="en")
    basis = next(group for group in detail.groups if group.key == "basis")
    assert len(basis.notes) == 3 and lang.num(9200) in basis.notes[0]
    assert "Cargo Ship" in basis.notes[1] and "Mining Ship" not in str(basis)
    assert all(value in basis.notes[2] for value in ("Depot", row["system_name"], "130", lang.decimal(15)))
    assert lang.tr("stock à confirmer") in basis.notes[2]
    assert lang.tr("pad à confirmer à {0}").format("Depot") in basis.notes[2]
    cancellations = next(group for group in detail.groups if group.key == "blocked")
    assert "Mining is blocked" in str(cancellations) and "Faction preference" not in str(cancellations)
    text = present.destination_score_help(row, lang=lang, terms_code="en")
    assert all(line in text for line in basis.notes) and "<Opaque & detail>" not in text
    assert freight["detail"] in text
    assert lang.tr("Origine du taux · {0}").format(lang.tr("tes mesures")) not in text
    assert "&lt;A &amp; B&gt;" in destinations_view.detail_html(detail)
    row["merits_per_hour_est"] = 2000
    assert not present.destination_score_summary(row, lang=lang, terms_code="en")


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_pending_market_choice_precedes_exclusion_without_duplicate_restrictions(ui):
    lang = i18n.lang(ui, strict=True)
    row = received_row()
    row.update(status="exclu", reasons=["Opaque exclusion reason"], merits_per_hour_est=0)
    row["market_selection_pending"] = True
    text = present.destination_score_help(row, lang=lang, terms_code="fr")
    assert text.startswith(lang.tr("Chiffres calculés avant le choix de marché enregistré."))
    assert "Opaque exclusion reason" in text
    assert "≈ 0" in text
    assert lang.tr("Détail de ce calcul antérieur indisponible.") not in text
    assert "<Opaque port>" not in text
    assert "⟦" not in text


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_activity_details_render_only_owned_nodes_and_keep_origin_deduplication(ui):
    lang = i18n.lang(ui, strict=True)
    i18n.install("fr" if ui == "en" else "en")
    origin = {"role": "origin", "system_address": 42, "ids": [1], "unknown_count": 1}
    option = {"detail": "non chiffré", "market_selections": [origin, deepcopy(origin)]}
    before = deepcopy(option)
    text = sheet.activity_detail(option, lang=lang, terms_code="en")
    assert text.startswith("non chiffré\n")  # Ordinary prose stays opaque, even if it equals a known msgid.
    words = sheet.activity_market_selection_words(option, lang=lang)
    assert words["text"] == lang.ntr("sans {0} marché au départ", "sans {0} marchés au départ", 1).format(1)
    assert option == before
    with rank_prose.structured():
        owned = {"detail": rank_prose.text("non chiffré")}
    assert sheet.activity_detail(owned, lang=lang, terms_code="en") == lang.tr("non chiffré")


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_role_evidence_uses_explicit_language_and_preserves_complete_reference_date(ui):
    i18n.install("fr" if ui == "en" else "en")
    lang = i18n.lang(ui, strict=True)
    role = {
        "role_context": {
            "role": "laser_mining",
            "mode": "custom",
            "legacy": False,
            "ship_key": ("opaque", "opaque", 99, "opaque"),
            "fields": {"useful_capacity": {"value": 0}, "pad": {"value": "L"}},
            "reference": {"timestamp": "2026-10-18T00:00:01.125+02:00"},
            "reasons": ["Opaque unavailable reason"],
        }
    }
    before = deepcopy(role)
    text = ship_role_view.option_role_text(role, lang=lang)
    assert lang.tr("Minage en anneau") in text and "0 t" in text and "99" in text
    assert lang.date(datetime(2026, 10, 17, tzinfo=UTC)) + " 22:00:01.125 UTC" in text
    assert lang.tr("Cette configuration n'est pas disponible pour le calcul.") in text
    assert "⟦" not in text and role == before
    assert _stamp("unparseable", lang=lang) == lang.tr("date inconnue")
    assert _stamp(None, lang=lang) == lang.tr("date inconnue")


def test_legacy_activity_shell_and_shared_defaults_keep_their_existing_contract():
    i18n.install("en")
    terms.install("fr")
    row = _candidate()
    assert present.doing_tooltip(row) == "Chasse aux primes : 1\u202f234 mérites/h (B) — Fixed measurement"
    facts = {"ids": [1], "names": ["Opaque port"]}
    assert sheet.market_selection_words(facts) == sheet.market_selection_words(facts, lang=i18n.interface())
    assert present.candidate_market_selection({"evidence": {"market_selection": facts}})["text"] == "excluding 1 market"


@pytest.mark.parametrize("language", ["fr", "en"])
def test_rig_interval_follows_the_ranked_activity_and_the_documented_surface_route(language):
    lang = i18n.lang(language, strict=True)
    i18n.install(language)
    estimate = dict(low_rigs=1, rank_rigs=2.5, high_rigs=3, low_rate=7904, high_rate=19029)
    merit = dict(merits_per_hour=16665, ground_placement=estimate, confidence="C")
    outfit = {"fingerprint": "medium", "model": "type11prospector", "name": "Freighter"}
    target = dict(
        site="Twin 3 a",
        commodity="serendibite",
        station="Datla",
        merits_per_hour=16665,
        ground_placement=estimate,
        ship_fingerprint="medium",
    )
    evidence = dict(merit_score=merit, ground_routes=[target], mining_ship_options=[outfit])
    row = dict(
        system_name="Twin",
        best_activity="sell_mined_resources",
        merit_score=merit,
        merits_per_hour_est=16665,
        score_confidence="C",
        evidence=evidence,
    )
    score_column = present.COLUMN_INDEX["score"]
    for cell in (present.fmt_score(row, lang=lang), present.historical_candidate_row(row)[score_column]):
        assert all(lang.num(n) in cell for n in (7904, 16665, 19029))
    detail = present.destination_score_help(row, lang=lang, terms_code="en")
    assert lang.decimal(2.5) in detail and "⟦" not in detail
    other = dict(row, best_activity="bounty_hunting", merits_per_hour_est=30000)
    assert lang.num(7904) not in present.fmt_score(other, lang=lang)
    section = present._synthesis_targets_section(other, evidence, load_rules(), None, None, lang=lang, terms_code="en")
    routes = next(table for kind, table in section.blocks if kind == "table" and table.key == "ground_routes")
    displayed = " ".join(sheet.plain(cell) for cell in routes.rows[0])
    assert all(
        part in displayed
        for part in ("Freighter", "3 a", "Datla", lang.decimal(2.5), lang.num(7904), lang.num(16665), lang.num(19029))
    )
    assert "⟦" not in displayed
    routes.rows.extend([[*routes.rows[0][:1], f"Body {i}", *routes.rows[0][2:]] for i in range(5)])
    document = sheet.Document("Twin", "", [], [section])
    html = present.facet_html(document, "mining", lang=lang)
    assert 'href="#other_ground_routes"' in html and 'name="other_ground_routes"' in html and "(2)" in html
    assert all(html.count(f"Body {i}") == 1 for i in range(5))
    assert len(routes.rows) == 6
    assert present.fmt_score(dict(row, merit_score=dict(merit, ground_placement=None)), lang=lang) == (
        lang.num(16665) + " C"
    )
