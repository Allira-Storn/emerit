# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Catalogue des activités Powerplay : ce qui paie, où, et ce que le système doit avoir.

Les données viennent de `docs/activites_powerplay.md` (fil « Powerplay 2.0 Activities » des forums Frontier et
carte de référence d'Ian Doncaster). Ces tests gardent surtout la cohérence du fichier de règles : une faute de
frappe dans une clé d'activité ou un nom de puissance passerait inaperçue autrement.
"""

from __future__ import annotations

import pytest

from emerit import terms
from emerit.rules import load_rules
from emerit.sheet import plain

RULES = load_rules()
POWERS = {
    "Aisling Duval",
    "Archon Delaine",
    "Arissa Lavigny-Duval",
    "Denton Patreus",
    "Edmund Mahon",
    "Felicia Winters",
    "Jerome Archer",
    "Li Yong-Rui",
    "Nakato Kaine",
    "Pranav Antal",
    "Yuri Grom",
    "Zemina Torval",
}
TARGETS = {"acquisition", "reinforcement", "undermining"}
NEEDS = {"res", "megaship", "orbital_port", "settlement", "market", "rings", "station"}


def test_the_catalogue_holds_every_activity_with_its_targets() -> None:
    activities = RULES.activities
    assert len(activities) == 22
    for key, activity in activities.items():
        # son nom est un terme du jeu (data/game_terms.toml), jamais un libellé du fichier de règles
        assert activity.key == key and terms.entry("activity", key) is not None, key
        assert activity.targets or activity.undermining_against, key
        assert set(activity.targets) <= TARGETS, key
        assert set(activity.needs) <= NEEDS, key
        assert set(activity.undermining_against) <= POWERS, key
        assert activity.unit in {"credits", "tonne", "item", "scan", "kill", "mission", "hack"}, key
        assert activity.legality in {"legal", "illegal", "reinforcement_only", "if_not_caught", "power_war"}, key


def test_the_ethos_and_vulnerability_tables_name_real_activities_and_powers() -> None:
    """Une clé mal écrite ferait silencieusement disparaître un bonus : c'est ce que ce test attrape."""
    for activity, by_target in RULES.ethos_powers.items():
        assert activity in RULES.activities, activity
        for target, powers in by_target.items():
            assert target in TARGETS, (activity, target)
            assert set(powers) <= POWERS, (activity, target, set(powers) - POWERS)
    for power, activities in RULES.vulnerabilities.items():
        assert power in POWERS, power
        for key in activities:
            assert key in RULES.activities, (power, key)


def test_bounty_hunting_pays_at_home_and_in_acquisition_but_only_delaine_when_undermining() -> None:
    bounty = RULES.activities["bounty_hunting"]
    assert bounty.targets == ("acquisition", "reinforcement") and bounty.needs == ("res",)
    assert bounty.pays("reinforcement") and bounty.pays("acquisition")
    assert not bounty.pays("undermining")
    # seule exception : Archon Delaine y est vulnérable, porte-vaisseaux forteresse compris
    assert bounty.pays("undermining", "Archon Delaine")
    assert not bounty.pays("undermining", "Zemina Torval")
    assert "bounty_hunting" in RULES.vulnerabilities["Archon Delaine"]
    # taux mesuré sur les primes de l'utilisateur, avec sa source
    assert bounty.rate == 2604.5 and bounty.unit == "credits" and "2026" in bounty.rate_source
    # le taux mesuré de chaque effet, bonus de l'effet compris : la loi floor((1 + avantage) × floor(crédits ÷ R))
    assert bounty.rate_for("acquisition") == 2604.5 and bounty.rate_for("reinforcement") == 5008
    assert bounty.rate_for("undermining") is None


def test_arissa_favours_bounty_hunting_where_it_pays() -> None:
    """L'éthos de ta puissance : +50 % sur ses activités, et le minage n'en fait pas partie."""
    for target in ("acquisition", "reinforcement"):
        assert RULES.ethos("Arissa Lavigny-Duval", target, "bounty_hunting") == RULES.ethos_multiplier
    assert RULES.ethos("Arissa Lavigny-Duval", "undermining", "bounty_hunting") == 1.0
    for target in TARGETS:  # le minage n'est l'éthos d'Arissa nulle part : ses mérites viennent de la cible
        assert RULES.ethos("Arissa Lavigny-Duval", target, "sell_mined_resources") == 1.0
    # la table du minage, elle, n'a pas bougé : c'est elle qui porte les taux mesurés
    assert RULES.ethos("Zemina Torval", "reinforcement", "sell_mined_resources") == RULES.ethos_multiplier
    assert RULES.ethos("Zemina Torval", "undermining", "sell_mined_resources") == 1.0
    assert RULES.vulnerability("Zemina Torval") == RULES.vulnerability_multiplier


def test_activities_for_a_target_list_what_can_be_done_there() -> None:
    reinforcement = {a.key for a in RULES.activities_for("reinforcement")}
    assert {"bounty_hunting", "cartography", "exobiology", "sell_mined_resources"} <= reinforcement
    assert "commit_crimes" not in reinforcement and "upload_malware" not in reinforcement
    undermining = {a.key for a in RULES.activities_for("undermining")}
    assert {"commit_crimes", "upload_malware", "flood_markets", "sell_mined_resources"} <= undermining
    assert "bounty_hunting" not in undermining
    assert "bounty_hunting" in {a.key for a in RULES.activities_for("undermining", "Archon Delaine")}
    # les données industrielles ne comptent pas en renforcement, contrairement aux deux autres types
    assert "transfer_research_industrial_data" not in reinforcement
    assert "transfer_research_industrial_data" in undermining


def test_flooding_sales_are_measured_under_the_price_ceiling_and_kept_out_of_the_margin_rows() -> None:
    """D172 : une revente à 500 cr/t au plus compte pour « Inonder le marché », quelle que soit sa marge, et ne
    passe plus pour une marchandise rare ; au-dessus du plafond, la marge décide comme avant."""
    from emerit import activities, score

    fuel = ("2025-02-03", "Carburant à base d'hydrogène", "Test Alpha", "undermining", 200, 20_000, -0.1, 330, None)
    gold = ("2025-02-01", "Or", "Test Beta", "reinforcement", 12, 600_000, 2.1, 0, None)
    tea = ("2025-02-02", "Thé", "Test Gamma", "acquisition", 25, 50_000, 0.05, 15, None)
    calibration = score.Calibration(market_sales=[fuel, gold, tea])
    flood = activities._flood_rows(RULES, calibration)
    assert flood[0][0] == "Le plafond de prix" and "500 cr" in flood[0][1]
    assert "1,8635 × (1 − prix de revente par tonne ÷ 500)" in flood[1][1]
    assert "hors avantage d'escadron" in flood[1][1]
    assert plain(flood[2][0]) == f"Carburant à base d'hydrogène en {terms.term('effect', 'undermining')}, à Test Alpha"
    assert flood[2][1] == "200 t à 100 cr/t"
    assert flood[2][2] == "330 mérite(s), 1,65 la tonne (la loi en prévoit 298 hors avantage d'escadron)"
    assert len(flood) == 3
    # A sale with a derived award compares with the estimate including local modifiers.
    biowaste = ("2025-02-04", "Biodéchets", "Test Delta", "undermining", 500, 20_000, -0.25, 600, 600.0)
    rows = activities._flood_rows(RULES, score.Calibration(market_sales=[biowaste]))
    assert rows[2][2] == (
        "600 mérite(s), 1,20 la tonne (600 attendus : vulnérabilité, pénalités et avantage d'escadron compris)"
    )
    rare = activities._rare_goods_rows(RULES, calibration)
    assert any(row[0] == "Observations sans preuve de rareté" and "Thé" in row[1] for row in rare) and not any(
        "hydrog" in row[0] for row in rare
    )
    rich = activities._high_profit_rows(RULES, calibration)
    assert any(row[0].startswith("Or") for row in rich) and not any("hydrog" in row[0] for row in rich)
    assert activities._flood_rows(RULES, None)[-1][1] == "aucune revente sous le plafond dans tes journaux"
    assert activities.ACTIVITY_ROWS["flood_markets"] is activities._flood_rows


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_trade_rules_show_the_configured_markup_baseline_and_route_choice(settings, ui, client):
    from dataclasses import replace

    from emerit import activities, i18n, loops, score

    rules = replace(
        RULES,
        verification=replace(
            RULES.verification, flood_price_max=625, flood_merits_at_zero=1.8725, high_profit_margin=0.4275
        ),
        loops=replace(RULES.loops, flood_law_effect="reinforcement", flood_law_power="Example Power"),
    )
    sale = ("2025-01-03", "Sample good", "Sample system", "reinforcement", 1200, 120_000, -0.15, 1600, None)
    measures = loops.LoopMeasures(
        flood_by_effect={"undermining": loops.FloodValue(1.3333, 8, 2400, (("Sample", 0.75),), 2, 1)}
    )
    calibration = score.Calibration(market_sales=[sale], loops=measures)
    language = i18n.lang(ui, strict=True)
    with terms.using(client):
        context = activities._market_context(calibration, language=language)
        rich = activities._high_profit_rows(rules, calibration, _context=context)
        assert language.significant(42.75) in rich[0][1]
        assert ("above the average purchase price" if ui == "en" else "au-dessus du prix d’achat moyen") in rich[0][1]
        rows = activities._flood_rows(rules, calibration, _context=context)
        assert language.significant(1.8725) in rows[1][1] and "625" in rows[1][1]
        assert terms.term("effect", "reinforcement", client) in plain(rows[1][1])
        assert language.num(1600) in rows[2][2] and language.num(1887) in rows[2][2]
        assert language.num(1200) in rows[2][1]
        loop = activities._flood_loop_rows(rules, settings, calibration, lang=language)
        flattened = plain(" ".join(cell for row in loop for cell in row))
        assert "Example Power" in flattened and language.significant(1.3333) in flattened
        assert language.decimal(0.75, 2) in flattened
        assert ("tonnes you can load" if ui == "en" else "tonnes que tu peux charger") in flattened
        assert ("round-trip time" if ui == "en" else "durée de la boucle") in flattened
        assert terms.term("item", "stronghold_carrier", client) in flattened
        alternative = replace(
            rules.activities[loops.FLOOD], stronghold_carrier="works", acquisition_conflict_only=False
        )
        rules = replace(rules, activities={loops.FLOOD: alternative})
        loop = activities._flood_loop_rows(rules, settings, calibration, lang=language)
        assert not any(row[0] == language.tr("Ce qui annule ici") for row in loop)


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_rule_samples_follow_the_window_language_and_keep_the_measured_system(settings, ui, client):
    from emerit import activities, i18n, score, sheet

    calibration = score.Calibration(
        handin_rates={"cartography": {123: 7550.0}}, handin_samples={"cartography": {123: 2}}
    )
    language = i18n.lang(ui, strict=True)
    with terms.using(client):
        doc = activities.rules_document(
            RULES,
            settings,
            calibration,
            {123: "Sample Port System"},
            lang=language,
            activity_links=True,
            navigation=True,
        )
        section = next(
            section for section in doc.sections if section.key == activities.activity_section_key("cartography")
        )
        text = sheet.render_text(sheet.Document("Rules", "", [], [section]), lang=language)
        assert ("Eleven exploration data sales" if ui == "en" else "Onze ventes cartographiques") in text
        assert terms.term("pp_state", "Exploited") in text
        assert language.num(12000) in text and "Sample Port System" in text


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_combat_and_holoscreen_rules_localize_measurements_without_changing_client_terms(settings, ui, client):
    from emerit import activities, i18n, score, sheet

    language = i18n.lang(ui, strict=True)
    calibration = score.Calibration(
        bounty_rate_by_target={"undermining": 2345.0},
        bounty_target_samples={"undermining": 1},
        bounty_speed_by_site={"res_low": 12345.0, "nav_beacon": 1000.0},
        bounty_site_samples={"res_low": 3, "nav_beacon": 2},
        power_kill_units_by_system={(123, "undermining"): (72.5, 1)},
        power_kill_merits={"undermining": (405.5, 3)},
        power_kill_weight=(5.5, 4),
    )
    with terms.using(client):
        document = activities.rules_document(
            RULES, settings, calibration, {123: "Sample System"}, lang=language, activity_links=True, navigation=True
        )

        def section_text(key):
            section = next(part for part in document.sections if part.key == activities.activity_section_key(key))
            return sheet.render_text(sheet.Document("Rules", "", [], [section]), lang=language)

        bounties = section_text("bounty_hunting")
        assert ("When merits are awarded" if ui == "en" else "Quand les mérites tombent") in bounties
        assert language.num(2345) in bounties and language.num(12345) in bounties
        assert language.significant(2604.5) in bounties
        assert ("1 paid bounty" if ui == "en" else "1 prime payée") in bounties
        assert ("no RES recorded" if ui == "en" else "sans RES relevé") in bounties
        kills = section_text("power_kills")
        assert "Sample System" in kills and language.significant(72.5) in kills
        assert terms.term("effect", "reinforcement", client) in kills
        assert ("isolated merit award" if ui == "en" else "gain de mérites isolé") in kills
        assert terms.term("effect", "undermining") in kills
        assert ("3 kills" if ui == "en" else "3 destructions") in kills
        assert ("What earns merits" if ui == "en" else "Ce qui paie") in section_text("commit_crimes")
        assert ("Cost per hack" if ui == "en" else "Ce que ça coûte") in section_text("holoscreen_hacking")


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_mining_rules_use_loaded_eligibility_and_translate_only_bundled_sources(settings, ui, client):
    from dataclasses import replace

    from emerit import activities, i18n, score, sheet

    lang = i18n.lang(ui, strict=True)
    original = RULES.mining_rules
    rules = replace(
        RULES,
        mining_rules=replace(
            original,
            undermining_same_system=False,
            carrier_transfer_keeps_merits=True,
            station_refined_keeps_merits=False,
            full_hold_refined_keeps_merits=True,
            acquisition_range_ly={"Fortified": 16.5},
        ),
        drones=replace(RULES.drones, source="Independent multilingual citation"),
        score=replace(RULES.score, min_samples=7),
    )
    calibration = score.Calibration(
        merits_coefficient=0.812345, merits_samples=7, coefficient_note=score.standard_mining_note(7)
    )
    with terms.using(client):
        rows = [[sheet.plain(cell) for cell in row] for row in activities._mining_rows(rules, calibration, lang=lang)]
        by_title = {first: (value, source) for first, value, source in rows}
        tonne = sheet.mining_tonne_rules(rules, lang)
        for key, fields in tonne.items():
            assert by_title[fields[0]][0] == fields[1]
            assert (by_title[fields[0]][1] == lang.tr("fichier de règles")) == (key != "quay_tons")
        flat = " ".join(cell for row in rows for cell in row)
        assert "Independent multilingual citation" in flat and "⟦" not in flat
        assert lang.significant(16.5) in flat and terms.term("pp_state", "Fortified", client) in flat
        assert (
            lang.decimal(0.812345, 6) in flat
            and ("7 matching sales" if ui == "en" else "7 ventes personnelles") in flat
        )
        assert ("0.752 merits per 1,000 cr" if ui == "en" else "0,752 mérite") in flat
        assert ("7 matched sales" if ui == "en" else "7 ventes appariées") in flat
        assert terms.term("penalty_level", "standard", client) in flat
        assert "Opaque note" in str(
            activities._mining_rows(rules, replace(calibration, coefficient_note="Opaque note"), lang=lang)
        )


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_handed_in_units_retain_the_observed_date_and_effect_in_both_languages(ui, client):
    from emerit import activities, i18n, score

    lang = i18n.lang(ui, strict=True)
    calibration = score.Calibration(
        action_yield={("power_delivery", "reinforcement"): (1.25, 1200, 1)},
        action_samples={("power_delivery", "reinforcement"): [("Sample Port", 1200, 1500, "2025-10-09")]},
    )
    with terms.using(client):
        rows = activities._handin_rows("power_delivery", calibration, None, lang=lang)
    assert terms.term("effect", "reinforcement", client) in plain(rows[0][0])
    assert "Sample Port" in rows[0][1] and lang.quantity(1200) in rows[0][1] and lang.quantity(1500) in rows[0][1]
    assert ("9 Oct" if ui == "en" else "09/10") in rows[0][2] and lang.decimal(1.25, 2) in rows[0][2]


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_donation_and_cartographic_rules_distinguish_reference_and_personal_evidence(settings, ui, client):
    from emerit import activities, i18n, score, sheet

    lang = i18n.lang(ui, strict=True)
    calibration = score.Calibration(donation_yield={"reinforcement": (1234.5, 1), "undermining": (95.0, 3)})
    with terms.using(client):
        doc = activities.rules_document(RULES, settings, calibration, lang=lang, navigation=True, activity_links=True)

        def text(key):
            section = next(s for s in doc.sections if s.key == activities.activity_section_key(key))
            return sheet.render_text(sheet.Document("Rules", "", [], [section]), lang=lang)

        donations = text("aid_humanitarian_missions")
        assert lang.grouped_decimal(1234.5, 1) in donations
        assert (
            "1 donation that earned merits in your journals" if ui == "en" else "1 don rémunéré dans tes journaux"
        ) in donations
        assert (
            "3 donations that earned merits in your journals" if ui == "en" else "3 dons rémunérés dans tes journaux"
        ) in donations
        assert terms.term("effect", "reinforcement", client) in donations
        assert terms.term("activity", "transport_power_commodities", client) in donations
        cartography = text("cartography")
        assert ("⌊system data value ÷ rate⌋" if ui == "en" else "⌊valeur du système ÷ taux⌋") in cartography
        assert lang.num(12000) in cartography and terms.term("pp_state", "Exploited", client) in cartography
        assert ("first discovery bonus" if ui == "en" else "prime de première découverte") in cartography
