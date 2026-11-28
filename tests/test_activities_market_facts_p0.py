# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Independent commercial axes, identity, nullable gains and journal-owner replay."""

from __future__ import annotations

import json
import sys
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta

import pytest

from emerit import activities, contribution, i18n, score, terms, trials
from emerit import market_facts as facts
from emerit.config import Settings
from emerit.journal.events import JournalContext, build_row
from emerit.journal.market_snapshot import snapshot_ops
from emerit.rules import load_rules
from emerit.sheet import plain, render_text
from emerit.storage import repo


@pytest.fixture(autouse=True)
def frozen_p0(monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 2, 17, 12, tzinfo=UTC).astimezone(tz) if tz else cls(2026, 2, 17, 12)

    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit") and module is not None:
            if getattr(module, "datetime", None) is datetime:
                monkeypatch.setattr(module, "datetime", Frozen)
            if callable(getattr(module, "now_iso", None)):
                monkeypatch.setattr(module, "now_iso", lambda: "2026-02-17T12:00:00Z")


@pytest.fixture
def settings(tmp_path, frozen_p0):
    return Settings(
        journal_dir=tmp_path / "synthetic_journals",
        data_dir=tmp_path / "synthetic_data",
        power="Arissa Lavigny-Duval",
        eddn_enabled=False,
        offline_mode=True,
        update_check=False,
        jobs_enabled=False,
        journal_backfill=False,
    )


def sale(
    identity=1,
    *,
    commodity="tea",
    merits=13,
    value=True,
    status="explicit",
    relation="at_or_before",
    margin=0.04,
    price=1040,
    expected=None,
):
    evidence = facts.MarketRarityEvidence(
        value if status == "explicit" else None,
        "2026-02-17T09:00:02Z" if relation == "at_or_before" else "2026-02-17T09:00:09Z",
        31000001,
        (91,),
        ("a" * 64,),
        relation,
        status,
    )
    return facts.MarketSaleFact(
        identity,
        "2026-02-17T09:00:07Z",
        31000001,
        11000001,
        commodity,
        "Invented System",
        "reinforcement",
        7,
        7 * price,
        1000,
        margin,
        merits,
        101 if merits is not None else None,
        expected,
        evidence,
    )


def text(rows):
    return plain("\n".join(" | ".join(row) for row in rows))


def test_rarity_survives_above_margin_and_under_flood_ceiling():
    rules = load_rules()
    high = sale(11, commodity="gold", margin=5, price=6000)
    low = sale(12, commodity="water", margin=-0.9, price=100, merits=29)
    calibration = score.Calibration(market_sale_facts=(high, low))
    rare = text(activities._rare_goods_rows(rules, calibration))
    rich = text(activities._high_profit_rows(rules, calibration))
    flood = text(activities._flood_rows(rules, calibration))
    assert "Référence de la vente : 11" in rare and "Référence de la vente : 12" in rare
    assert "Référence de la vente : 11" in rich and "Référence de la vente : 12" in flood
    assert "Indiqué rare" in rare and "La même vente peut figurer" in rare
    # Margin and flooding can overlap too; the native path has no exclusive gate.
    overlap = replace(low, event_id=13, margin=5)
    calibration = replace(calibration, market_sale_facts=(overlap,))
    assert "Référence de la vente : 13" in text(activities._high_profit_rows(rules, calibration))
    assert "Référence de la vente : 13" in text(activities._flood_rows(rules, calibration))


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_rare_identity_crosses_ports_dates_and_price_bands_without_moving_sale_merits(ui, client):
    rules = load_rules()
    lang = i18n.lang(ui)
    key = "aganipperush"
    earlier = replace(
        sale(1, commodity=key, margin=3.0, price=4000, merits=17), market_id=501, rarity=facts.MarketRarityEvidence()
    )
    when = "2026-02-19T18:00:00Z"
    contrary = facts.RarityObservation(199, "b" * 64, when, "after", False, "explicit")
    lower = replace(
        sale(2, commodity=key, margin=-0.7, price=300, merits=0),
        market_id=502,
        rarity=facts.MarketRarityEvidence(False, when, 502, (199,), ("b" * 64,), "after", "explicit", (contrary,)),
    )
    missing = replace(earlier, event_id=3, market_id=503, merits=None, merits_event_id=None)
    samples = (earlier, lower, missing)
    with terms.using(client):
        context = activities._market_context(score.Calibration(market_sale_facts=samples), language=lang)
        rows = activities._native_market_rows(rules, context, "sell_rare_goods", details=True)
        assert len(rows) == 3
        for row in rows:
            assert lang.tr("Marchandise rare du catalogue EDCD/EDDI.") in row[1]
            assert lang.tr("Rareté inconnue") not in row[1]
            assert lang.tr("Relevé contraire au marché {0}, le {1}.").format(502, when) in row[1]
        assert {row[2] for row in rows} == {
            lang.tr("Mérites mesurés : {0}").format(17),
            lang.tr("Mérites mesurés : {0}").format(0),
            lang.tr("Mérites de cette vente inconnus"),
        }
        assert len(activities._native_market_rows(rules, context, "flood_markets", details=True)) == 1
        assert len(activities._native_market_rows(rules, context, "sell_high_profit", details=True)) == 2

        # A later capture at a different port also identifies a good outside the shipped catalogue.
        good = "synthetic_rare_cargo"
        observed = replace(contrary, value=True)
        witness = replace(lower, commodity=good, rarity=replace(lower.rarity, value=True, observations=(observed,)))
        other = replace(earlier, commodity=good)
        context = activities._market_context(score.Calibration(market_sale_facts=(witness, other)), language=lang)
        rows = activities._native_market_rows(rules, context, "sell_rare_goods", details=True)
        assert len(rows) == 2 and all(
            lang.tr("Marchandise indiquée rare au marché {0}, le {1}.").format(502, when) in row[1] for row in rows
        )
        assert any(lang.tr("Relevé après cette vente") in row[1] for row in rows)
        assert all(lang.tr("Marchandise rare du catalogue EDCD/EDDI.") not in row[1] for row in rows)
        other_only = activities._market_context(score.Calibration(market_sale_facts=(other,)), language=lang)
        assert activities._native_market_rows(rules, other_only, "sell_rare_goods", details=True) == []


def test_each_card_filters_individual_sales_inside_one_normal_group_without_resorting():
    rules = load_rules()
    high = sale(42, margin=5, price=6000, merits=19)
    low = sale(43, margin=-0.9, price=100, merits=29)
    context = activities._MarketContext(i18n.lang("fr"), "fr", facts.group_market_sales((high, low, high)))
    assert len(context.groups) == 1 and context.groups[0].sales == (high, low)
    for kind, identities, gain in (
        ("sell_high_profit", (42,), 19),
        ("flood_markets", (43,), 29),
        ("sell_rare_goods", (42, 43), 48),
    ):
        selected = activities._commercial_groups(rules, context, kind)
        assert tuple(item.event_id for group in selected for item in group.sales) == identities
        summary = activities._native_market_rows(rules, context, kind)
        detail = activities._native_market_rows(rules, context, kind, details=True)
        assert len(summary) == 2 and len(detail) == len(identities)
        assert f"Mérites mesurés : {gain}" in summary[0][2]
        assert f"Mérites mesurés : {gain}" in summary[-1][2]
        expected_count = (
            i18n.lang("fr").ntr("{0} vente observée", "{0} ventes observées", len(identities)).format(len(identities))
        )
        assert expected_count in summary[-1][1]
        assert [row[0] for row in detail] == [
            f"Vente du {high.sold_at} · Référence de la vente : {identity}" for identity in identities
        ]
    assert context.groups[0].sales == (high, low)
    third = sale(44, commodity="gold", margin=5, price=6000, merits=30)
    ordered = activities._MarketContext(i18n.lang("fr"), "fr", facts.group_market_sales((high, low, third)))
    assert [group.measured_merits for group in ordered.groups] == [48, 30]
    rich = activities._commercial_groups(rules, ordered, "sell_high_profit")
    assert [tuple(item.event_id for item in group.sales) for group in rich] == [(42,), (44,)]
    assert [group.measured_merits for group in rich] == [19, 30]


def test_card_filter_keeps_all_ambiguous_variants_and_never_claims_a_complete_total():
    rules = load_rules()
    high = sale(42, margin=5, price=6000, merits=19)
    low = replace(high, margin=-0.9, total_sale=high.tons * 100, merits=999)
    context = activities._MarketContext(i18n.lang("fr"), "fr", facts.group_market_sales((high, low)))
    for kind in ("sell_high_profit", "flood_markets", "sell_rare_goods"):
        selected = activities._commercial_groups(rules, context, kind)
        assert len(selected) == 1 and selected[0].ambiguous and selected[0].sales == (high, low)
        summary = activities._native_market_rows(rules, context, kind)
        assert "Ventes ambiguës : total complet non établi" in summary[-1][1]
        assert "vente observée" not in summary[-1][1]
        assert "Mérites mesurés :" not in summary[-1][2]
        detail = activities._native_market_rows(rules, context, kind, details=True)
        assert len(detail) == 2
        assert "Mérites mesurés : 19" in detail[0][2] and "Mérites mesurés : 999" in detail[1][2]
        assert all("Ventes ambiguës : total complet non établi" in row[2] for row in detail)


def test_false_unknown_after_and_conflict_never_assert_payment_cause():
    rules = load_rules()
    samples = (
        sale(1, value=False),
        sale(2, status="missing"),
        sale(3, relation="after"),
        sale(4, status="conflict"),
        sale(5, status="budget_exhausted"),
    )
    context = activities._MarketContext(i18n.lang("fr"), "fr", facts.group_market_sales(samples))
    summary = activities._rare_goods_rows(rules, score.Calibration(market_sale_facts=samples), _context=context)
    rendered = text(activities._native_market_rows(rules, context, "sell_rare_goods", details=True))
    for expected in [
        "Indiqué non rare",
        "Rareté inconnue",
        "Relevé après cette vente",
        "Relevés contradictoires",
        "Limite de lecture atteinte",
    ]:
        assert expected in rendered
    assert rendered.count("Mérites mesurés : 13") == 5
    assert "c'est la rareté qui compte" not in rendered and "une marchandise rare paie" not in rendered
    assert len(summary) == 5 and "4 sur 5 ; 1 dans le détail" in summary[-1][0]
    assert "Mérites mesurés : 65" in summary[-1][2]


def test_native_none_zero_mixed_groups_and_expected_zero_are_distinct():
    rules = load_rules()
    samples = (sale(1, merits=None), sale(2, merits=0, expected=0.0), sale(3, merits=17))
    groups = facts.group_market_sales(samples)
    assert len(groups) == 1 and groups[0].measured_merits == 17 and groups[0].missing_merits == 1
    rendered = text(activities._rare_goods_rows(rules, score.Calibration(market_sale_facts=samples)))
    assert "sous-total partiel) : 17" in rendered and "Mérites inconnus pour 1 vente" in rendered
    assert "la tonne" not in rendered
    assert "Mérites mesurés : 0" in text(
        activities._rare_goods_rows(rules, score.Calibration(market_sale_facts=(samples[1],)))
    )
    assert "Mérites attendus : 0" in text(
        activities._rare_goods_rows(rules, score.Calibration(market_sale_facts=(samples[1],)))
    )
    unknown = text(activities._rare_goods_rows(rules, score.Calibration(market_sale_facts=(samples[0],))))
    assert "Mérites de cette vente inconnus" in unknown and "Mérites mesurés : 0" not in unknown


def test_all_unknown_group_uses_raw_plural_once_and_filtered_empty_is_scoped():
    rules = load_rules()
    calibration = score.Calibration(market_sale_facts=(sale(1, merits=None), sale(2, merits=None)))
    rows = activities._rare_goods_rows(rules, calibration)
    rendered = text(rows)
    assert len(rows) == 2
    assert rows[0][2].count("Mérites inconnus pour 2 ventes") == 1
    assert rows[1][2].count("Mérites inconnus pour 2 ventes") == 1
    assert "Mérites de cette vente inconnus" not in rendered
    filtered = text(activities._high_profit_rows(rules, calibration))
    assert "Aucune vente correspondant à cette fiche" in filtered
    assert "Aucune vente observée sur cette période" not in filtered
    context = activities._MarketContext(i18n.lang("fr"), "fr", ())
    assert "Aucune vente observée sur cette période" in text(
        activities._native_market_rows(rules, context, "sell_rare_goods")
    )


def test_conflicting_identity_detail_retains_actual_variants_without_complete_total():
    samples = (sale(1, merits=13), sale(1, merits=999))
    context = activities._MarketContext(i18n.lang("fr"), "fr", facts.group_market_sales(samples))
    rendered = text(activities._native_market_rows(load_rules(), context, "sell_rare_goods", details=True))
    assert "Mérites mesurés : 13" in rendered and "Mérites mesurés : 999" in rendered
    assert rendered.count("Ventes ambiguës : total complet non établi") == 2


def test_unique_sale_allocations_overlap_and_identity_conflicts():
    first, second = sale(1, merits=11), sale(2, merits=19)
    assert first.merits_event_id == second.merits_event_id
    groups = facts.group_market_sales((first, first, second))
    assert sum(group.measured_merits for group in groups) == 30
    assert sum(len(group.sales) for group in groups) == 2
    collision = replace(first, merits=999)
    groups = facts.group_market_sales((first, collision, second))
    assert any(group.ambiguous and len(group.sales) == 2 for group in groups)
    assert sum(group.measured_merits for group in groups) == 19
    rendered = text(activities._rare_goods_rows(load_rules(), score.Calibration(market_sale_facts=(first, collision))))
    assert "Ventes ambiguës : total complet non établi" in rendered and "Mérites mesurés : 1" not in rendered


def test_legacy_no_proof_no_native_identity_and_protected_zero():
    rules = load_rules()
    tuples = [("2026-02-17", "Opaque localized tea", "Invented System", "reinforcement", 7, 7280, 0.04, 13, None)]
    calibration = score.Calibration(market_sales=tuples)
    rendered = activities._rare_goods_rows(rules, calibration)
    assert rendered[0][0] == "Observations sans preuve de rareté"
    assert "Opaque localized tea" in rendered[0][1] and rendered[0][2] == "Mérites enregistrés : 13"
    assert "Référence de la vente" not in text(rendered) and not calibration.market_sale_facts
    assert "Indiqué rare" not in text(rendered)
    zero = score.Calibration(market_sales=[(*tuples[0][:7], 0, None)])
    assert "Mérites mesurés : 0" not in text(activities._rare_goods_rows(rules, zero))
    assert fields(score.Calibration)[-1].name == "market_sale_facts"
    assert replace(calibration, market_sale_facts=(sale(),)).market_sales == tuples
    assert "market_sale_facts" not in calibration.as_dict() and "market_sales" not in calibration.as_dict()
    assert score.Calibration({}, {}).market_sale_facts == ()


@pytest.mark.parametrize("ui,game", [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")])
def test_explicit_language_and_terms_contexts_do_not_change_group_identity(ui, game, monkeypatch):
    samples = (sale(1, commodity="tea", merits=1234), sale(2, commodity="gold", merits=1234))
    context = activities._MarketContext(i18n.lang(ui), game, facts.group_market_sales(samples))
    # Simultaneous identical labels must not merge two technical commodities.
    original = activities.marked_term
    calls = []

    def marked(family, key, **kwargs):
        calls.append((family, key, kwargs.get("lang")))
        return "Identical display" if family == "commodity" else original(family, key, **kwargs)

    monkeypatch.setattr(activities, "marked_term", marked)
    rendered = activities._rare_goods_rows(load_rules(), score.Calibration(market_sale_facts=samples), _context=context)
    assert sum(row[1].count("Identical display") for row in rendered) == 2
    assert all(code == game for _, _, code in calls)
    assert i18n.lang(ui).num(1234) in text(rendered)
    assert len(context.groups) == 2 and {g.sales[0].commodity for g in context.groups} == {"tea", "gold"}


def test_document_detail_keeps_all_sources_after_four_groups_and_full_coverage(settings, monkeypatch):
    rules = load_rules()
    samples = tuple(sale(i, commodity=f"synthetic_key_{i}", merits=i) for i in range(1, 8))
    grouping_calls = []
    original = activities.group_market_sales

    def grouped(samples):
        grouping_calls.append(len(samples))
        return original(samples)

    monkeypatch.setattr(activities, "group_market_sales", grouped)
    document = activities.rules_document(rules, settings, score.Calibration(market_sale_facts=samples))
    assert grouping_calls == [7]
    rare = next(section for section in document.sections if section.title == terms.term("activity", "sell_rare_goods"))
    tables = [block for kind, block in rare.blocks if kind == "table"]
    assert len(tables) == 2 and len(tables[1].rows) == 7
    assert tables[0].columns == ("Règle", "Ce qu'elle dit", "D'où elle vient")
    assert tables[1].columns == ("Vente", "Observations et sources", "Mérites")
    rendered = render_text(document)
    assert "Référence de la vente : 1" in rendered and "Référence de la vente : 7" in rendered
    assert "emerit.app" not in sys.modules
    assert not any(name.startswith(("emerit.app.", "PySide6", "PyQt")) for name in sys.modules)


def test_received_empty_calibration_reaches_one_native_empty_fact_in_each_document_section(settings):
    rules = load_rules()
    calibration = score.Calibration(market_sales=[], market_sale_facts=())
    document = activities.rules_document(rules, settings, calibration)
    builders = {
        "sell_rare_goods": activities._rare_goods_rows,
        "sell_high_profit": activities._high_profit_rows,
        "flood_markets": activities._flood_rows,
    }
    assert not activities._has_native_market_input(None)
    assert activities._has_native_market_input(calibration) is True
    for key, builder in builders.items():
        section = next(section for section in document.sections if section.title == terms.term("activity", key))
        tables = [block for kind, block in section.blocks if kind == "table"]
        assert len(tables) == 1
        rows = tables[0].rows
        empty = [row for row in rows if row[0] == "Aucune vente observée sur cette période"]
        assert len(empty) == 1 and "0 sur 0 ; 0 dans le détail" in empty[0][1] and empty[0][2] == "-"
        rendered = text(rows)
        assert "Aucune vente correspondant à cette fiche" not in rendered
        assert "Mérites mesurés" not in rendered and "La même vente peut figurer" not in rendered
        old_rows = builder(rules, None)
        assert builder(rules, calibration)[:-1] == old_rows[:-1]
        assert "aucune revente" in old_rows[-1][1]
    opaque = score.Calibration(
        market_sales=[("2026-02-17", "Opaque tea", "Invented", "reinforcement", 7, 7280, 0.04, 13, None)]
    )
    assert activities._has_native_market_input(opaque) is False
    assert activities._rare_goods_rows(rules, opaque)[0][0] == "Observations sans preuve de rareté"


def test_dense_group_keeps_one_summary_reference_and_every_dated_sale_source_in_detail():
    samples = []
    start = datetime(2026, 2, 17, 9, tzinfo=UTC)
    for identity in range(1, 74):
        observed = (start + timedelta(seconds=identity * 10)).isoformat().replace("+00:00", "Z")
        sold = (start + timedelta(seconds=identity * 10 + 5)).isoformat().replace("+00:00", "Z")
        sha256 = f"{identity:064x}"
        observation = facts.RarityObservation(4000 + identity, sha256, observed, "at_or_before", True, "explicit")
        item = sale(identity)
        samples.append(
            replace(
                item,
                sold_at=sold,
                rarity=replace(
                    item.rarity,
                    observed_at=observed,
                    snapshot_ids=(4000 + identity,),
                    sha256s=(sha256,),
                    observations=(observation,),
                ),
            )
        )
    groups = facts.group_market_sales((*samples, samples[-1]))
    context = activities._MarketContext(i18n.lang("fr"), "fr", groups)
    summary = activities._native_market_rows(load_rules(), context, "sell_rare_goods")
    detail = activities._native_market_rows(load_rules(), context, "sell_rare_goods", details=True)
    assert len(groups) == 1 and len(summary) == 2 and len(detail) == 73
    assert text(summary).count("Référence de la vente : ") == 1
    assert "Référence de la vente : 1" in summary[0][1]
    assert "73 ventes observées" in summary[0][1] and "73 ventes observées" in summary[-1][1]
    assert "Mérites mesurés : 949" in summary[0][2] and "Mérites mesurés : 949" in summary[-1][2]
    for item, row in zip(samples, detail, strict=True):
        assert row[0] == f"Vente du {item.sold_at} · Référence de la vente : {item.event_id}"
        assert row[1].count("Référence de la vente : ") == 1
        observation = item.rarity.observations[0]
        assert (
            f"Source : relevé du marché du {observation.observed_at} ({observation.snapshot_id} / {observation.sha256})"
            in row[1]
        )


def test_dense_coverage_includes_omitted_groups_native_zero_missing_and_unique_allocations():
    samples = (
        sale(1, commodity="tea", merits=0),
        sale(2, commodity="tea", merits=None),
        sale(3, commodity="coffee", merits=10),
        sale(4, commodity="gold", merits=20),
        sale(5, commodity="water", merits=30),
        sale(6, commodity="silver", merits=40),
        sale(7, commodity="fruitandvegetables", merits=50),
    )
    groups = facts.group_market_sales((*samples, samples[-1]))
    context = activities._MarketContext(i18n.lang("fr"), "fr", groups)
    summary = activities._native_market_rows(load_rules(), context, "sell_rare_goods")
    detail = activities._native_market_rows(load_rules(), context, "sell_rare_goods", details=True)
    assert len(groups) == 6 and len(summary) == 5 and len(detail) == 7
    assert "4 sur 6 ; 2 dans le détail uniquement" in summary[-1][0]
    assert "7 ventes observées" in summary[-1][1]
    assert "sous-total partiel) : 150" in summary[-1][2]
    assert "Mérites inconnus pour 1 vente" in summary[-1][2]
    assert "La même vente peut figurer" in summary[-1][1]
    assert "Ces observations n'établissent pas" in summary[-1][2]
    assert all("La même vente peut figurer" not in row[1] for row in summary[:-1])
    assert "Mérites mesurés : 0" in text(detail)
    assert "Mérites de cette vente inconnus" in text(detail)
    assert {s.merits_event_id for s in samples if s.merits is not None} == {101}


@pytest.mark.parametrize("groups", [0, 1, 3, 6])
def test_summary_fact_budget_counts_entire_composition_including_qualified_coverage(groups):
    samples = tuple(sale(i, commodity=f"synthetic_group_{i}") for i in range(groups))
    context = activities._MarketContext(i18n.lang("fr"), "fr", facts.group_market_sales(samples))
    rows = activities._native_market_rows(load_rules(), context, "sell_rare_goods")
    assert len(rows) == (1 if not groups else min(groups, 4) + 1)
    assert f"{min(groups, 4)} sur {groups} ; {max(groups - 4, 0)} dans le détail" in text(rows)
    if not groups:
        assert rows[0][0] == "Aucune vente observée sur cette période"
        assert "Mérites mesurés" not in text(rows) and "La même vente" not in text(rows)


def test_filtered_empty_is_one_fact_with_zero_coverage_and_ambiguous_coverage_has_no_unique_count():
    context = activities._MarketContext(
        i18n.lang("fr"), "fr", facts.group_market_sales((sale(value=False, margin=5, price=6000),))
    )
    rows = activities._native_market_rows(load_rules(), context, "sell_rare_goods")
    assert len(rows) == 1 and rows[0][0] == "Aucune vente correspondant à cette fiche"
    assert "0 sur 0 ; 0 dans le détail" in rows[0][1]
    assert "Mérites mesurés" not in text(rows) and "La même vente" not in text(rows)
    samples = (sale(1, merits=13), sale(1, merits=999), sale(2, merits=17))
    context = activities._MarketContext(i18n.lang("fr"), "fr", facts.group_market_sales(samples))
    rows = activities._native_market_rows(load_rules(), context, "sell_rare_goods")
    assert "Ventes ambiguës : total complet non établi" in rows[-1][1]
    assert "vente observée" not in rows[-1][1] and "Mérites mesurés :" not in rows[-1][2]
    detail = text(activities._native_market_rows(load_rules(), context, "sell_rare_goods", details=True))
    for value in (13, 999, 17):
        assert f"Mérites mesurés : {value}" in detail


def test_new_detail_headers_margin_and_sources_use_explicit_context_language(settings, monkeypatch):
    class RecordingLanguage(i18n.Lang):
        def tr(self, message):
            return f"explicit<{message}>"

    language = RecordingLanguage("en", None)
    calibration = score.Calibration(market_sale_facts=(sale(margin=5, price=6000),))
    context = activities._MarketContext(language, "en", facts.group_market_sales(calibration.market_sale_facts))

    def no_global_language():
        raise AssertionError("Explicit commercial context must not recapture the interface language")

    monkeypatch.setattr(i18n, "interface", no_global_language)
    rules = load_rules()
    section = activities._activity_section(
        rules.activities["sell_high_profit"], rules, settings, calibration, None, _market=context
    )
    tables = [block for kind, block in section.blocks if kind == "table"]
    assert tables[0].columns == ("Règle", "Ce qu'elle dit", "D'où elle vient")
    assert tables[1].columns == ("explicit<Vente>", "explicit<Observations et sources>", "explicit<Mérites>")
    rendered = text(tables[0].rows)
    assert "explicit<Revends au moins 40 % au-dessus du prix d’achat moyen.>" in rendered
    assert "explicit<fil « Powerplay 2.0 Activities »>" in rendered


def test_native_raw_none_zero_before_unchanged_legacy_projection():
    common = dict(
        sold_at="2026-02-17T09:00:07Z",
        commodity="tea",
        star_system="Invented System",
        pp_activity="reinforcement",
        tons=7,
        total_sale=7280,
        avg_price_paid=1000,
        expected_merits=None,
        market_id=31000001,
        system_address=11000001,
        merits_event_id=None,
    )
    rows = [{**common, "event_id": 1, "merits": None}, {**common, "event_id": 2, "merits": 0}]
    native, legacy = score._native_market_sales(rows), score._project_market_sales(rows)
    assert [fact.merits for fact in native] == [None, 0]
    assert [tuple_[7] for tuple_ in legacy] == [0, 0] and all(len(tuple_) == 9 for tuple_ in legacy)
    assert native[0].commodity == "tea" and native[0].sold_at.endswith("07Z") and legacy[0][0] == "2026-02-17"


def test_actual_owner_ingest_pairing_calibration_recap_and_rebuild(conn, settings):
    rules = load_rules()
    cases = [
        ("tea", 7, 1000, 1040, 13, False),
        ("coffee", 11, 1000, 1080, 17, None),
        ("gold", 4, 1200, 6000, 19, True),
        ("water", 23, 200, 100, 29, True),
        ("tea", 3, 1400, 1440, None, None),
    ]
    power = settings.power
    events = [
        {"timestamp": "2026-02-17T08:58:00Z", "event": "LoadGame", "Ship": "adder", "ShipID": 41},
        {"timestamp": "2026-02-17T08:58:01Z", "event": "Powerplay", "Power": power, "Merits": 0},
    ]
    snapshots = []
    gained = 0
    for index, (commodity, count, avg, price, gain, rare) in enumerate(cases):

        def stamp(second, index=index):
            return f"2026-02-17T09:{index * 12:02}:{second:02}Z"

        market = 31000001 + index
        location = dict(
            StarSystem=f"Invented System {index}",
            SystemAddress=11000001 + index,
            StarPos=[float(index), 0, 0],
            ControllingPower=power,
            Powers=[power],
            PowerplayState="Stronghold",
            StationName=f"Invented Port {index}",
            StationType="Coriolis",
            MarketID=market,
        )
        events.extend(
            [
                dict(timestamp=stamp(0), event="Location", Docked=True, **location),
                dict(timestamp=stamp(1), event="Docked", **location),
                dict(
                    timestamp=stamp(3),
                    event="MarketBuy",
                    MarketID=market,
                    Type=commodity,
                    Count=count,
                    BuyPrice=avg,
                    TotalCost=avg * count,
                ),
                dict(
                    timestamp=stamp(7),
                    event="MarketSell",
                    MarketID=market,
                    Type=commodity,
                    Count=count,
                    SellPrice=price,
                    TotalSale=price * count,
                    AvgPricePaid=avg,
                ),
            ]
        )
        if gain is not None:
            gained += gain
            events.append(
                dict(timestamp=stamp(8), event="PowerplayMerits", Power=power, MeritsGained=gain, TotalMerits=gained)
            )
        item = {"Name": commodity}
        if rare is not None:
            item["Rare"] = rare
        snapshots.append({"timestamp": stamp(2), "MarketID": market, "Items": [item]})
    context, rows = JournalContext(), []
    for line, event in enumerate(events, 1):
        context.update(event)
        rows.append(build_row(event, line, line * 100, context))
    conn.execute("BEGIN IMMEDIATE")
    assert (
        repo.ingest_journal_batch(
            conn, "P0.invented.log", rows, 4000, 4000, len(rows), {"part": 1, "language": "French/FR"}
        )
        == 26
    )
    for data in snapshots:
        raw = json.dumps(data).encode()
        for operation, arguments in snapshot_ops(raw, data, "synthetic:P0", None):
            operation(conn, *arguments)
    conn.execute("COMMIT")
    assert trials.rebuild(conn, settings, rules)["sales"] == 5
    calibration = score.calibrate(conn, rules)
    native = calibration.market_sale_facts
    assert len(native) == 5 and sum(f.merits or 0 for f in native) == 78
    actual = {
        row["timestamp"]: (row["event_id"], row["event"])
        for row in conn.execute(
            "SELECT event_id,timestamp,event FROM journal_events WHERE event IN ('MarketSell','PowerplayMerits')"
        )
    }
    assert len(actual) == 9 and len({f.event_id for f in native}) == 5
    for fact in native:
        assert actual[fact.sold_at] == (fact.event_id, "MarketSell")
        if fact.merits is not None:
            payment = fact.sold_at.replace(":07Z", ":08Z")
            assert actual[payment] == (fact.merits_event_id, "PowerplayMerits")
        else:
            assert fact.merits_event_id is None
    columns = repo.market_sales(conn)[0].keys()
    assert columns[:9] == [
        "sold_at",
        "commodity",
        "star_system",
        "pp_activity",
        "tons",
        "total_sale",
        "avg_price_paid",
        "merits",
        "expected_merits",
    ]
    assert columns[9:] == ["event_id", "market_id", "system_address", "merits_event_id"]
    assert calibration.market_sales == score._market_sales(conn)
    start, end = datetime(2026, 2, 17, tzinfo=UTC), datetime(2026, 2, 18, tzinfo=UTC)
    recap = contribution.summarize(conn, rules, power=power, faction=None, squad=(), start=start, end=end)
    assert recap["totals"]["total_merits"] == contribution.merits_between(conn, start, end) == 78
    before = conn.total_changes
    activities.rules_document(rules, settings, calibration)
    assert conn.total_changes == before
    assert trials.rebuild(conn, settings, rules)["sales"] == 5
    assert score.calibrate(conn, rules).market_sale_facts == native
    assert contribution.summarize(conn, rules, power=power, faction=None, squad=(), start=start, end=end) == recap
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
