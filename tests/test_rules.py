# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
from pathlib import Path

import pytest

from emerit import terms
from emerit.rules import (
    ASTEROID_METHODS,
    METHODS,
    VerificationRules,
    load_rules,
    normalize_body_class,
    normalize_reserve,
    normalize_ring_class,
    parse_methods,
    parse_rules,
)


def test_default_rules_load_and_answer() -> None:
    rules = load_rules()
    assert rules.schema_version == 1 and rules.reference_date
    assert rules.hostile_states == ("Exploited", "Fortified", "Stronghold")
    assert rules.hq_power("Kamadhenu") == "Arissa Lavigny-Duval"
    assert rules.hq_power(" lembava ") == "Li Yong-Rui"
    assert rules.hq_power("HIP 28122") is None
    assert rules.compatible("platinum", "metallic") is True
    assert rules.compatible("platinum", "rocky") is False
    assert rules.compatible("platinum", None) is None
    assert rules.compatible("unobtainium", "metallic") is None
    assert rules.compatible("bertrandite", "rocky") is False and rules.compatible("bertrandite", "metal_rich")
    assert rules.compatible("palladium", "metal_rich") is False and rules.compatible("gallite", "rocky")
    assert "platinum" in rules.hotspots and "bertrandite" not in rules.hotspots
    assert rules.verification.prospect_min_asteroids == 10
    assert rules.res_class("Hazardous") == "res_hazardous" and rules.res_class("Haz") == "res_hazardous"
    assert rules.res_class("") == "" and rules.res_class("Inconnu") == ""
    assert rules.exclude_stronghold_carrier is True


def test_asteroid_table_separates_confirmed_tools_from_grouped_deposits() -> None:
    rules = load_rules()
    assert rules.asteroid["platinum"] == {
        "metal_rich": ("core",),
        "metallic": ("laser", "abrasion", "subsurface", "core"),
    }
    assert rules.confirmed_methods("platinum", "metallic") == ("laser", "abrasion", "core")
    assert rules.confirmed_methods("tritium", "icy") == ("laser", "abrasion", "subsurface")
    assert rules.methods_of("rhodplumsite") == ("core",)
    assert rules.confirmed_methods("rhodplumsite", "rocky") == ()
    assert rules.confirmed_methods("haematite", "rocky") == ("laser",)
    assert rules.asteroid["lowtemperaturediamond"] == {"icy": ("laser", "abrasion", "subsurface", "core")}
    assert rules.frequency == {} and rules.gal_avg == {}
    for mineral, ring in (("bertrandite", "metallic"), ("lowtemperaturediamond", "icy")):
        measured = rules.measured_priors.frequency[mineral][ring]
        assert rules.frequency_of(mineral, ring) == measured[1]
        assert rules.frequency_of(mineral, ring, "subsurface") is None
    assert rules.frequency_of("bertrandite", "rocky") is None and rules.frequency_of("unobtainium", "rocky") is None


def test_planetary_table_and_body_classes() -> None:
    rules = load_rules()
    assert normalize_body_class("High metal content body") == "hmc"
    assert normalize_body_class("Rocky Ice world") == "rocky_ice"
    assert normalize_body_class("Sudarsky class I gas giant") is None and normalize_body_class(None) is None
    assert rules.planetary["bastnasite"] == ("rocky",)
    assert rules.planetary["lowtemperaturediamond"] == ("rocky", "rocky_ice", "icy")
    assert rules.planetary_compatible("sapphire", "hmc") is True
    assert rules.planetary_compatible("sapphire", "icy") is False
    assert rules.planetary_compatible("sapphire", None) is None
    assert rules.planetary_compatible("unobtainium", "icy") is None
    assert "planetary" not in ASTEROID_METHODS and METHODS[-1] == "planetary"
    assert rules.entries(frozenset({"planetary"})) == {}  # la famille planétaire ne passe pas par les anneaux


def test_normalisation_of_ring_classes_and_reserves() -> None:
    assert normalize_ring_class("eRingClass_Metalic") == "metallic"
    assert normalize_ring_class("Metal Rich") == "metal_rich"
    assert normalize_ring_class("eRingClass_Icy") == "icy"
    assert normalize_ring_class("Rocky") == "rocky"
    assert normalize_ring_class("bizarre") is None
    assert normalize_reserve("PristineResources") == "pristine"
    assert normalize_reserve("Major") == "major"
    assert normalize_reserve(None) is None


def test_custom_rules_file_overrides_defaults(tmp_path: Path) -> None:
    custom = tmp_path / "rules.toml"
    custom.write_text(
        'schema_version = 1\nreference_date = "2026-10-01"\n[powerplay]\nhostile_states = ["Stronghold"]\n'
        '[powerplay.headquarters]\n"A. Lavigny-Duval" = "Kamadhenu"\n[stronghold_carrier]\nexclude_when_present = false\n'
        '[mining.asteroid.platinum]\nrocky = ["laser"]\n[mining.asteroid.platinum.frequency]\nrocky = 0.5\n'
        '[mining.planetary]\nplatinum = ["Icy body"]\n',
        encoding="utf-8",
    )
    rules = load_rules(custom)
    assert rules.hostile_states == ("Stronghold",)
    assert rules.hq_power("Kamadhenu") == "Arissa Lavigny-Duval"  # alias résolu
    assert rules.exclude_stronghold_carrier is False
    assert rules.asteroid["platinum"] == {"rocky": ("laser",)} and rules.frequency_of("platinum", "rocky") == 0.5
    assert rules.laser["platinum"] == ("rocky",) and rules.asteroid["painite"]  # la table générée reste chargée
    assert rules.planetary == {"platinum": ("icy",)}
    assert parse_rules({}).hostile_states == ("Exploited", "Fortified", "Stronghold")


def test_unobserved_rig_placements_stay_within_the_configured_vehicle_limit() -> None:
    default = load_rules().rhino
    assert (default.placement_low_rigs, default.placement_rank_rigs, default.placement_high_rigs) == (1, 2.5, 3)
    custom = parse_rules({"mining": {"rhino": {"max_rigs": 2, "placement_rank_rigs": 1.5}}}).rhino
    assert (custom.placement_low_rigs, custom.placement_rank_rigs, custom.placement_high_rigs) == (1, 1.5, 2)


def test_verification_rules_defaults_and_overrides() -> None:
    rules = load_rules()
    assert rules.verification == VerificationRules()  # le fichier embarqué reprend les valeurs par défaut
    custom = parse_rules(
        {"verification": {"carrier_absence_min_dwell_seconds": 60, "carrier_absence_requires_honk": False}}
    )
    assert custom.verification.carrier_absence_min_dwell_seconds == 60
    assert custom.verification.carrier_absence_requires_honk is False
    assert custom.verification.res_drop_valid_days == 3650  # RES permanents : dix ans par défaut


def test_mining_methods_and_ltd_at_the_laser() -> None:
    rules = load_rules()
    # laser seul (la salve du Type-11 compte comme lui) : les LTD d'un anneau glacé en sont, comme le dit la table
    assert rules.compatible("lowtemperaturediamond", "icy") is True
    assert rules.compatible("lowtemperaturediamond", "rocky") is False
    assert rules.compatible("lowtemperaturediamond", "icy", frozenset({"subsurface"})) is True
    assert rules.compatible("lowtemperaturediamond", "icy", frozenset({"core"})) is True
    assert rules.compatible("tritium", "icy", frozenset({"core"})) is None
    assert rules.entries(frozenset({"laser", "core"}))["platinum"] == (("metal_rich", "metallic"), "laser")
    assert rules.entries(frozenset({"core"}))["opal"] == (("icy",), "core")
    assert rules.methods_of("lowtemperaturediamond") == ("laser", "abrasion", "subsurface", "core")
    assert rules.methods_of("painite") == ("laser", "abrasion", "subsurface", "core")
    assert rules.methods_of("bertrandite") == ("laser", "abrasion", "subsurface")
    assert parse_methods("laser, cœur") == frozenset({"laser", "core"}) and parse_methods("") == frozenset({"laser"})
    assert parse_methods("rhino, sd") == frozenset({"planetary", "abrasion"})
    assert rules.verification.prospect_min_core_rate == 0.02


def test_score_rules_are_sourced_defaults() -> None:
    rules = load_rules()
    assert rules.score.merits_formula == "linear" and rules.score.merits_coefficient == 0.6768
    assert rules.score.merits_coefficient_penalties == "standard:standard"
    assert rules.score.merits_coefficient * rules.score.penalties["bfp"]["very_high"] == 0.3384
    # la bande d'appariement est en fraction de cette loi : la même qu'avant (0,2 à 3,0 de la loi à 0,3384)
    assert (rules.verification.merits_pairing_ratio_low, rules.verification.merits_pairing_ratio_high) == (0.1, 1.5)
    # une pénalité inconnue n'est pas « aucune pénalité » : le niveau supposé, celui où la loi était livrée
    assert rules.score.penalties_unknown == "standard:very_high"
    assert parse_rules({"score": {"penalties": {"unknown": "Std:VH"}}}).score.penalties_unknown == "standard:very_high"
    assert parse_rules({"score": {"penalties": {"ssp": {"high": 0.5}}}}).score.penalties_unknown is None
    with pytest.raises(ValueError):
        parse_rules({"score": {"penalties": {"unknown": "standard"}}})
    assert rules.verification.flood_merits_at_zero == 1.8635
    assert rules.score.merits_rounding == 1 and rules.score.sale_lot_tons == 2.0
    assert rules.score.tons_per_hour == {} and "ventes" in rules.score.source
    custom = parse_rules(
        {"score": {"merits_formula": "linear", "merits_coefficient": 1.5, "tons_per_hour": {"asteroid": 80}}}
    )
    assert custom.score.merits_formula == "linear" and custom.score.tons_per_hour == {"asteroid": 80.0}
    assert parse_rules({}).score.merits_coefficient is None
    assert parse_rules({"score": {"merits_coefficient_penalties": "Std:VH"}}).score.merits_coefficient_penalties == (
        "standard:very_high"
    )
    with pytest.raises(ValueError):
        parse_rules({"score": {"merits_coefficient_penalties": "standard:x"}})


def test_bonuses_and_indicative_penalties() -> None:
    from emerit.powerplay import activity_for
    from emerit.rules import PENALTY_LEVELS, normalize_penalty

    rules = load_rules()
    assert rules.bonus("Arissa Lavigny-Duval", "undermining") == 0.15
    assert rules.bonus("A. Lavigny-Duval", "undermining") == 0.15  # alias résolu
    # bonus communs à toutes les puissances (clé « * ») : +15 % en sape, +25 % ciblé, -35 % en renforcement
    assert (
        rules.bonus("Zemina Torval", "undermining") == 0.15
        and rules.bonus("Nakato Kaine", "focused_undermining") == 0.25
    )
    assert rules.bonus("Arissa Lavigny-Duval", "reinforcement") == -0.35 and rules.bonus(None, "undermining") == 0.0
    assert rules.bonus("Arissa Lavigny-Duval", "acquisition") == 0.0
    # une puissance peut surcharger une activité dans sa propre section, les autres restent communes
    custom = parse_rules({"powerplay": {"bonuses": {"*": {"undermining": 0.15}, "Yuri Grom": {"undermining": 0.3}}}})
    assert custom.bonus("Yuri Grom", "undermining") == 0.3 and custom.bonus("Li Yong-Rui", "undermining") == 0.15
    # tes mesures du 18/09/2026 : SSP High = 2/3 de Standard, BFP Very High au plus 0,70 ; le reste inconnu seul
    # tes mesures (SSP High, BFP Very High) et ce qu'elles permettent de déduire des niveaux intermédiaires
    assert rules.score.penalties["ssp"] == {"standard": 1.0, "moderate": 0.84, "high": 0.667, "very_high": 0.62}
    assert rules.score.penalties["bfp"] == {"standard": 1.0, "moderate": 0.88, "high": 0.65, "very_high": 0.5}
    assert "ventes" in rules.score.penalties_source and "dons" in rules.score.penalties_source
    assert normalize_penalty("Very High") == "very_high" == normalize_penalty("VH") and normalize_penalty("x") is None
    assert PENALTY_LEVELS == ("standard", "moderate", "high", "very_high")
    assert activity_for("Edmund Mahon", "Fortified", "Arissa Lavigny-Duval", rules.hostile_states) == "undermining"
    assert (
        activity_for("Arissa Lavigny-Duval", "Exploited", "Arissa Lavigny-Duval", rules.hostile_states)
        == "reinforcement"
    )
    assert activity_for(None, "Unoccupied", "Arissa Lavigny-Duval", rules.hostile_states) == "acquisition"
    assert activity_for("Edmund Mahon", None, "Arissa Lavigny-Duval", rules.hostile_states) is None


def test_only_zemina_torval_is_vulnerable_to_mining() -> None:
    """Apply the mining vulnerability only to the power listed in the rules."""
    rules = load_rules()
    assert rules.vulnerability_multiplier == 1.5
    assert len(rules.vulnerabilities) == 12 and all(len(v) == 2 for v in rules.vulnerabilities.values())
    miners = [power for power in rules.vulnerabilities if rules.vulnerable(power)]
    assert miners == ["Zemina Torval"]
    assert rules.vulnerability("Zemina Torval") == 1.5
    assert rules.vulnerability("Nakato Kaine") == 1.0 and rules.vulnerability(None) == 1.0
    assert rules.vulnerable("Nakato Kaine", "flood_markets") and not rules.vulnerable("Nakato Kaine")
    assert parse_rules({}).vulnerability("Zemina Torval") == 1.0  # sans liste, aucune vulnérabilité
    with pytest.raises(ValueError):
        parse_rules({"powerplay": {"vulnerabilities": {"multiplier": 0}}})


def test_mining_ethos_of_your_power() -> None:
    """Éthos (liste communautaire) : la vente de minerai n'est favorisée en déstabilisation par aucune puissance ; en
    renforcement par Zemina Torval, Edmund Mahon et Felicia Winters ; en acquisition, plus Nakato Kaine."""
    rules = load_rules()
    assert rules.ethos_multiplier == 1.5
    assert all(rules.ethos(power, "undermining") == 1.0 for power in rules.vulnerabilities)
    assert (
        rules.ethos("Zemina Torval", "reinforcement") == 1.5
        and rules.ethos("Arissa Lavigny-Duval", "reinforcement") == 1.0
    )
    assert rules.ethos("Nakato Kaine", "acquisition") == 1.5 and rules.ethos("Nakato Kaine", "reinforcement") == 1.0
    assert rules.ethos(None, "reinforcement") == 1.0 and parse_rules({}).ethos("Zemina Torval", "reinforcement") == 1.0


def test_mining_tools_are_named_and_checked_by_the_rules_file() -> None:
    from emerit.catalog import mining_tool_signature

    rules = load_rules()
    # signature : seuls les outils de coupe comptent, la raffinerie et les armes non
    assert (
        mining_tool_signature(
            [
                "hpt_miningtoolv2_fixed_large",
                "int_refinery_size2_class5",
                "hpt_slugshot_gimbal_medium",
                "int_multidronecontrol_miningv2_size5_class5",
            ]
        )
        == "miningtoolv2_large"
    )
    assert (
        mining_tool_signature(["hpt_mininglaser_turret_medium", "hpt_mining_subsurfdispmisle_fixed_small"])
        == "laser_medium+subsurface_small"
    )
    assert mining_tool_signature([None, "hpt_beamlaser_fixed_small"]) == ""
    # la salve : bonus forfaitaire de fragments, exclusive au Type-11, incompatible avec un laser minier
    salvo = rules.tools["miningtoolv2"]
    assert salvo.bonus_tons == 10.0 and salvo.compatible_ships == ("lakonminer", "anacondamkii")
    assert salvo.conflicts == ("laser",)
    assert salvo.fragments_per_minute == 46.0 and rules.tools["laser"].fragments_per_minute == 25.1
    # le nom de l'outil est un terme du jeu (celui du client dans les fiches, la forme courte dans les colonnes)
    volley, laser, abrasion = (terms.term("mining_tool", key) for key in ("miningtoolv2", "laser", "abrasion"))
    assert rules.tool_label("miningtoolv2_large") == f"{volley} (grand)"
    assert rules.tool_label("laser_medium+abrasion_small") == f"{laser} (moyen) + {abrasion} (petit)"
    assert rules.tool_label("laser_medium", short=True) == f"{terms.term('mining_tool', 'laser', short=True)} (moyen)"
    assert rules.tool_label(None) == "outil inconnu"
    assert rules.tool_conflict("miningtoolv2_large") is None
    assert rules.tool_conflict("miningtoolv2_large+laser_medium") == (
        f"{terms.term('mining_tool', 'miningtoolv2', short=True)} combinée à"
        f" {terms.term('mining_tool', 'laser', short=True)} : perte du bonus de fragments"
    )
