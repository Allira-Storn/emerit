# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check bilingual mining terminology in views and tooltips."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, date, datetime
from importlib import resources
from typing import Any

import pytest

from emerit import activities, catalog, contribution, loops, rules, terms
from emerit import candidates as engine
from emerit.app import present, views
from emerit.config import Settings
from emerit.journal.market_snapshot import items_from_market_json
from emerit.sheet import plain
from emerit.storage import repo
from tests.test_candidates import NOW, RULES
from tests.test_verdict import _twin

B2_FAMILIES = (
    "commodity",
    "ring_class",
    "reserve",
    "body_class",
    "site",
    "mining_tool",
    "effect",
    "activity",
    "squadron_advantage",
    "item",
    "material",
    "limpet",
)
# les biens peu chers du marché inondé que l'écran nommait (l'eau est aussi minable)
CHEAP_GOODS = {"biowaste", "foodcartridges", "mineraloil", "water", "fruitandvegetables", "grain", "scrap", "algae"}


# --- 1. couverture --------------------------------------------------------------------------------------------------


def test_every_key_of_the_b2_families_has_a_term_in_each_client_or_says_what_it_is() -> None:
    commodities = set(terms.keys("commodity"))
    assert len(catalog.MINEABLE_COMMODITIES) == 61 and catalog.MINEABLE_COMMODITIES <= commodities
    assert CHEAP_GOODS <= commodities
    assert set(terms.keys("ring_class")) == set(rules.RING_CLASSES)
    assert set(terms.keys("reserve")) == set(rules.RESERVE_ALIASES.values())
    assert set(terms.keys("body_class")) == set(rules.BODY_CLASS_ALIASES.values())
    assert set(terms.keys("site")) == set(catalog.DROP_SITE_CLASSES.values()) | catalog.LOCAL_COMBAT_SITES | {
        "PlanetaryMiningLocation"
    }
    tools = {family for _token, family in catalog.MINING_TOOL_FAMILIES}
    assert set(terms.keys("mining_tool")) == tools == set(RULES.tools)
    assert set(terms.keys("effect")) == {"undermining", "reinforcement", "acquisition", "focused_undermining"}
    assert set(contribution.CP_KINDS) | set(RULES.score.penalties_effects) <= set(terms.keys("effect"))
    assert len(RULES.activities) == 22 and set(terms.keys("activity")) == set(RULES.activities) | {
        loops.COMBINED,
        "powerplay_cz",
        "combat_operations",
    }
    assert set(engine.SCOREABLE_ACTIVITIES) <= set(terms.keys("activity"))
    assert len(RULES.squadron) == 17 and set(terms.keys("squadron_advantage")) == set(RULES.squadron)
    assert set(terms.keys("item")) == {"drones", "stronghold_carrier"}
    # les matériaux d'une synthèse de drones et les sortes de drones que le journal écrit (`LaunchDrone`, 04/10/2026)
    assert set(RULES.drones.synthesis_materials) <= set(terms.keys("material"))
    assert set(terms.keys("limpet")) == {"Prospector", "Collection"}
    for family in B2_FAMILIES:
        for key in terms.keys(family):
            entry = terms.entry(family, key)
            assert entry is not None
            for lang in terms.LANGS:
                status = entry.statuses[lang]
                assert (status == "missing") == (lang not in entry.words), (family, key, lang)
                if status in terms.PROVEN:  # une preuve, et sa date : aucun terme n'est donné pour celui d'un client
                    assert entry.source and date.fromisoformat(entry.read_on) <= date.fromisoformat(
                        terms.lexicon().reference_date
                    ), (family, key)


def test_an_unproven_french_term_keeps_emerit_s_word_and_says_so() -> None:
    """D219 (captures F10 du 5 octobre 2026) : 21 des 22 activités et deux des quatre effets prennent le terme du
    client français, relevé sur le panneau Powerplay (statut « panel »), les anciens mots d'Emerit en alias ; « Tuer
    des agents hostiles », la boucle combinée, l'acquisition et la déstabilisation ciblée gardent ceux d'Emerit, au
    statut « emerit ». Leur anglais est sourcé ; les avantages d'escadron sont ceux du panneau français."""
    unproven = ("kill_hostile_agents", loops.COMBINED, "powerplay_cz", "combat_operations")
    for key in terms.keys("activity"):
        assert terms.status("activity", key, "fr") == ("emerit" if key in unproven else "panel"), key
        expected = "emerit" if key in unproven else "source"
        assert terms.status("activity", key, "en") == expected, key
    for key in terms.keys("effect"):
        expected = "panel" if key in ("undermining", "reinforcement") else "emerit"
        assert terms.status("effect", key, "fr") == expected and terms.status("effect", key, "en") == "source", key
    for key in terms.keys("squadron_advantage"):
        assert terms.status("squadron_advantage", key, "fr") == "panel", key
    assert terms.term("effect", "undermining", "fr") == "déstabilisation"
    assert terms.term("activity", "sell_mined_resources", "fr") == "Vente de ressources minées"
    # les anciens mots d'Emerit restent des écritures de la clé : une recherche les retrouve
    assert (
        terms.canonical("effect", "sape") == "undermining" and terms.canonical("effect", "renfort") == "reinforcement"
    )
    assert terms.match("activity", "minerai extrait") == {"sell_mined_resources"}
    # un mot d'Emerit ne passe jamais pour celui du client : l'infobulle le dit
    assert terms.tip("effect", "focused_undermining", "fr", str).splitlines() == [
        "libellé d'Emerit ; terme du client français à confirmer",
        "client anglais : Focused Undermining",
    ]
    assert terms.tip("effect", "undermining", "fr", str).splitlines() == [
        "terme du client français, relevé sur un panneau du jeu",
        "client anglais : Undermining",
    ]
    assert terms.tip("ring_class", "metallic", "fr", str).startswith("libellé d'Emerit")
    # les formes courtes des colonnes étroites restent celles d'Emerit, le nom entier en infobulle
    assert terms.term("commodity", "lowtemperaturediamond", "fr", short=True) == "LTD"
    assert terms.tip("commodity", "lowtemperaturediamond", "fr", str, short=True).splitlines()[0] == (
        "Diamants basse température"
    )
    assert terms.term("site", "res_hazardous", "fr", short=True) == "[Danger]"
    assert terms.term("site", "res_hazardous", "en", short=True) == "HAZ"
    # plus de « renfort » (D219) : le renforcement n'a pas de forme courte, la colonne dit le terme entier
    assert terms.term("effect", "reinforcement", "fr", short=True) == "renforcement"


def test_the_tools_activities_and_advantages_are_named_by_the_terms_only() -> None:
    """Les noms quittent le fichier de règles (on remplace, on n'ajoute pas) : il garde les clés, le détail, l'effet."""
    import tomllib
    from importlib import resources

    data = tomllib.loads(resources.files("emerit").joinpath("data/game_rules.toml").read_text(encoding="utf-8"))
    assert not any("label" in entry for entry in data["powerplay"]["activities"].values())
    assert not any("label" in entry for entry in data["squadron"]["advantages"].values())
    assert not any({"name", "long_name"} & set(entry) for entry in data["mining"]["tools"].values())
    assert "combined" not in data["powerplay"]["loops"]
    for cls, field in (
        (rules.Activity, "label"),
        (rules.SquadronAdvantage, "label"),
        (rules.MiningTool, "name"),
        (rules.MiningTool, "long_name"),
        (rules.LoopRules, "combined_label"),
    ):
        assert field not in {f.name for f in cls.__dataclass_fields__.values()}, (cls.__name__, field)
    # l'outillage d'une session : le nom du client dans une fiche, la forme courte d'Emerit dans une colonne
    assert RULES.tool_label("laser_medium+abrasion_small") == "Laser minier (moyen) + Surfaceur abrasif (petit)"
    assert RULES.tool_label("laser_medium", short=True) == "laser minier (moyen)"
    assert RULES.tool_label("laser_medium", "en") == "Mining Laser (moyen)"
    assert RULES.tool_conflict("miningtoolv2_large+laser_medium") == (
        "salve combinée à laser minier : perte du bonus de fragments"
    )


# --- 2. le français du client, mot pour mot (Market.json) -----------------------------------------------------------

MARKET_LOCALISED: list[tuple[str, str]] = [
    ("$platinum_name;", "Platine"),
    ("$painite_name;", "Painite"),
    ("$osmium_name;", "Osmium"),
    ("$palladium_name;", "Palladium"),
    ("$gold_name;", "Or"),
    ("$silver_name;", "Argent"),
    ("$praseodymium_name;", "Praséodyme"),
    ("$samarium_name;", "Samarium"),
    ("$bertrandite_name;", "Bertrandite"),
    ("$indite_name;", "Indite"),
    ("$gallite_name;", "Gallite"),
    ("$lepidolite_name;", "Lépidolite"),
    ("$rutile_name;", "Rutile"),
    ("$bauxite_name;", "Bauxite"),
    ("$uraninite_name;", "Uraninite"),
    ("$coltan_name;", "Coltan"),
    ("$cobalt_name;", "Cobalt"),
    ("$lithiumhydroxide_name;", "Hydroxyde de lithium"),
    ("$methanolmonohydratecrystals_name;", "Cristaux de méthanol monohydraté"),
    ("$methaneclathrate_name;", "Hydrate de méthane"),
    ("$hydrogenperoxide_name;", "Peroxyde d'hydrogène"),
    ("$liquidoxygen_name;", "Oxygène liquide"),
    ("$water_name;", "Eau"),
    ("$jadeite_name;", "Jadéite"),
    ("$moissanite_name;", "Carbure de silicium"),
    ("$pyrophyllite_name;", "Pyrophyllite"),
    ("$goslarite_name;", "Goslarite"),
    ("$cryolite_name;", "Cryolite"),
    ("$taaffeite_name;", "Taafféite"),
    ("$bismuth_name;", "Bismuth"),
    ("$haematite_name;", "Hématite"),
    ("$bastnasite_name;", "Bastanäsite"),
    ("$deuterium_name;", "Deutérium"),
    ("$helium3_name;", "Hélium 3"),
    ("$helium_name;", "Hélium"),
    ("$iridium_name;", "Iridium"),
    ("$ruby_name;", "Rubis"),
    ("$sapphire_name;", "Saphir"),
    ("$thortveitite_name;", "Thortveitite"),
    ("$periclasedunite_name;", "Dunite de périclase"),
    ("$quartzpyroxenite_name;", "Pyroxénite de quartz"),
    ("$magnesite_name;", "Magnésite"),
    ("$olivine_name;", "Olivine"),
    ("$diamond_name;", "Diamant"),
    ("$tantalum_name;", "Tantale"),
    ("$thorium_name;", "Thorium"),
    ("$uranium_name;", "Uranium"),
    ("$titanium_name;", "Titane"),
    ("$lithium_name;", "Lithium"),
    ("$copper_name;", "Cuivre"),
    ("$bromellite_name;", "Bromellite"),
    ("$lowtemperaturediamond_name;", "Diamants basse température"),
    ("$opal_name;", "Opale du vide"),
    ("$tritium_name;", "Tritium"),
    ("$alexandrite_name;", "Alexandrite"),
    ("$benitoite_name;", "Bénitoïte"),
    ("$grandidierite_name;", "Grandidiérite"),
    ("$monazite_name;", "Monazite"),
    ("$musgravite_name;", "Musgravite"),
    ("$rhodplumsite_name;", "Rhodplumsite"),
    ("$serendibite_name;", "Serendibite"),
    ("$biowaste_name;", "Biodéchets"),
    ("$foodcartridges_name;", "Cartouche(s) alimentaire(s)"),
    ("$mineraloil_name;", "Huile(s) minérale(s)"),
    ("$fruitandvegetables_name;", "Fruits et légumes"),
    ("$grain_name;", "Céréales"),
    ("$scrap_name;", "Ferraille"),
    ("$algae_name;", "Algue(s)"),
    ("$hydrogenfuel_name;", "Carburant à base d'hydrogène"),
    ("$beryllium_name;", "Béryllium"),
    # les marchandises des marchés (D234), même lecture
    ("$advancedcatalysers_name;", "Catalyseurs complexes"),
    ("$advancedmedicines_name;", "Médicaments complexes"),
    ("$advert1_name;", "Prototypes de processeurs ultra-compacts"),
    ("$aerialedenapple_name;", "Pommes d'eden d'Aerial"),
    ("$aganipperush_name;", "Rush d'Aganippe"),
    ("$agriculturalmedicines_name;", "Agri-médicament(s)"),
    ("$agronomictreatment_name;", "Traitement agronomique"),
    ("$alacarakmoskinart_name;", "Art épidermique d'Alacarakmo"),
    ("$albinoquechuamammoth_name;", "Viande de mammouth albino quechuan"),
    ("$alieneggs_name;", "Œufs antiques"),
    ("$altairianskin_name;", "Peau d'Altaïr"),
    ("$aluminium_name;", "Aluminium"),
    ("$alyabodilysoap_name;", "Savon corporel d'Alya"),
    ("$ancientcasket_name;", "Coffret des Guardians"),
    ("$ancientkey_name;", "Clé antique"),
    ("$ancientorb_name;", "Orbe des Guardians"),
    ("$ancientrelic_name;", "Relique des Guardians"),
    ("$ancientrelictg_name;", "Relique non classée"),
    ("$ancienttablet_name;", "Tablette des Guardians"),
    ("$ancienttotem_name;", "Totem des Guardians"),
    ("$ancienturn_name;", "Urne des Guardians"),
    ("$anduligafireworks_name;", "Feux d'artifice d'Anduliga"),
    ("$animaleffigies_name;", "Fesh argenté de Crom"),
    ("$animalmeat_name;", "Viande"),
    ("$animalmonitors_name;", "Sys. surveillance animale"),
    ("$antiquejewellery_name;", "Bijoux antiques"),
    ("$anynacoffee_name;", "Café Any Na"),
    ("$apavietii_name;", "Apa Vietii"),
    ("$aquaponicsystems_name;", "Systèmes aquaponiques"),
    ("$aroucaconventualsweets_name;", "Bonbons monastiques d'Arouca"),
    ("$articulationmotors_name;", "Moteurs à articulation"),
    ("$assaultplans_name;", "Plans d'assaut"),
    ("$atmosphericextractors_name;", "Processeurs atmosphériques"),
    ("$autofabricators_name;", "Dispositifs d'autofabrication"),
    ("$azcancriformula42_name;", "Formule 42 d'AZ Cancri"),
    ("$bakedgreebles_name;", "Greebles cuites"),
    ("$baltahsinevacuumkrill_name;", "Crevettes stellaires de Baltah'sine"),
    ("$bankiamphibiousleather_name;", "Cuir d'amphibien de Banki"),
    ("$basicmedicines_name;", "Médicament(s) simple(s)"),
    ("$basicnarcotics_name;", "Narcotique(s)"),
    ("$bastsnakegin_name;", "Gin de serpent Bast"),
    ("$battleweapons_name;", "Armes militaires"),
    ("$beer_name;", "Bière"),
    ("$belalansrayleather_name;", "Cuir de raie de Belalans"),
    ("$bioreducinglichen_name;", "Lichen bioréducteur"),
    ("$bluemilk_name;", "Lait d'Azure"),
    ("$bootlegliquor_name;", "Liqueur de contrebande"),
    ("$borasetanipathogenetics_name;", "Fléau de Borasetani"),
    ("$buckyballbeermats_name;", "Sous-bocks Buckyball"),
    ("$buildingfabricators_name;", "Auto-bâtisseurs"),
    ("$burnhambiledistillate_name;", "Distillé bileux de Burnham"),
    ("$cd75catcoffee_name;", "Café Kitten CD-75"),
    ("$centaurimegagin_name;", "Gin Centauri Mega"),
    ("$ceramiccomposites_name;", "Composés en céramique"),
    ("$ceremonialheiketea_name;", "Thé de cérémonie de Heike"),
    ("$cetiaepyornisegg_name;", "Œuf d'Aepyornis"),
    ("$cetirabbits_name;", "Lapins de Ceti"),
    ("$chameleoncloth_name;", "Tissu caméléon"),
    ("$chateaudeaegaeon_name;", "Château Aegaeon"),
    ("$chemicalwaste_name;", "Déchets chimiques"),
    ("$cherbonesbloodcrystals_name;", "Cristaux de sang de Cherbones"),
    ("$chieridanimarinepaste_name;", "Pâte marine de Chi Eridani"),
    ("$classifiedexperimentalequipment_name;", "Équipement expérimental top secret"),
    ("$clothing_name;", "Vêtements"),
    ("$cmmcomposite_name;", "Composite MMC"),
    ("$coffee_name;", "Café(s)"),
    ("$combatstabilisers_name;", "Stabilisateurs de combat"),
    ("$comercialsamples_name;", "Échantillons commerciaux"),
    ("$computercomponents_name;", "Composants d'ordinateur"),
    ("$conductivefabrics_name;", "Tissus conducteurs"),
    ("$consumertechnology_name;", "Électronique grand public"),
    ("$coolinghoses_name;", "Tuyaux de refroidissement"),
    ("$coquimspongiformvictuals_name;", "Rations spongiformes de Coquim"),
    ("$coralsap_name;", "Sève corallienne"),
    ("$cropharvesters_name;", "Moissonneuses"),
    ("$crystallinespheres_name;", "Sphères cristallines"),
    ("$curatedcommodity_name;", "Sélection de marchandises"),
    ("$damnacarapaces_name;", "Carapaces de Damna"),
    ("$datacore_name;", "Centre de données"),
    ("$deltaphoenicispalms_name;", "Palmiers de Delta Phoenicis"),
    ("$deuringastruffles_name;", "Truffes de Deuringas"),
    ("$diagnosticsensor_name;", "Capteur diagnostic d'équipement"),
    ("$diplomaticbag_name;", "Mallette(s) diplomatique(s)"),
    ("$disomacorn_name;", "Ma Corn de Diso"),
    ("$domesticappliances_name;", "Équipement ménager"),
    ("$duradrives_name;", "Duradrives"),
    ("$earthrelics_name;", "Reliques de la Terre"),
    ("$eleuthermals_name;", "Sous-vêtements thermiques d'Eleu"),
    ("$emergencypowercells_name;", "Cellules d'énergie de secours"),
    ("$encripteddatastorage_name;", "Périphérique de stockage crypté"),
    ("$encryptedcorrespondence_name;", "Correspondance cryptée"),
    ("$eraninpearlwhisky_name;", "Whisky Eranin Pearl"),
    ("$eshuumbrellas_name;", "Ombrelles eshu"),
    ("$esusekucaviar_name;", "Caviar d'Esuseku"),
    ("$ethgrezeteabuds_name;", "Bourgeons de thé d'Ethgreze"),
    ("$evacuationshelter_name;", "Abri d'urgence"),
    ("$exhaustmanifold_name;", "Collecteur d'échappement"),
    ("$explosives_name;", "Explosif(s)"),
    ("$fish_name;", "Poisson(s)"),
    ("$fossilremnants_name;", "Fossiles"),
    ("$fujintea_name;", "Thé de Fujin"),
    ("$galactictravelguide_name;", "Guide de voyage galactique"),
    ("$gallium_name;", "Gallium"),
    ("$geawendancedust_name;", "Poussière de danse Geawen"),
    ("$genebank_name;", "Banque de gènes"),
    ("$geologicalequipment_name;", "Équipement géologique"),
    ("$geologicalsamples_name;", "Échantillons géologiques"),
    ("$gerasiangueuzebeer_name;", "Gueuze gerasianne"),
    ("$giantirukamasnails_name;", "Escargots géants d'Irukama"),
    ("$giantverrix_name;", "Verrix géant"),
    ("$gilyasignatureweapons_name;", "Armes personnalisées Gilyanes"),
    ("$gomanyauponcoffee_name;", "Café Goman Yaupon"),
    ("$haidneblackbrew_name;", "Tisane noire de Haiden"),
    ("$harmasilversearum_name;", "Rhum marin Harma Silver"),
    ("$havasupaidreamcatcher_name;", "Attrape-rêves Havasupai"),
    ("$hazardousenvironmentsuits_name;", "Combinaisons de protection"),
    ("$heatsinkinterlink_name;", "Interconnexion dissipateur therm."),
    ("$heliostaticfurnaces_name;", "Hauts fourneaux microbiens"),
    ("$helvetitjpearls_name;", "Perles de Helvetitj"),
    ("$hip10175bushmeat_name;", "Viande de gibier de HIP 10175"),
    ("$hip118311swarm_name;", "Essaim de HIP 118311"),
    ("$hip41181squid_name;", "Proto-calamar de HIP"),
    ("$hiporganophosphates_name;", "Organophosphates de Hip"),
    ("$hnshockmount_name;", "Protection antichocs HP"),
    ("$holvaduellingblades_name;", "Lame de duel de Holva"),
    ("$honestypills_name;", "Pilules d'honnêteté"),
    ("$hr7221wheat_name;", "Blé de HR 7221"),
    ("$imperialslaves_name;", "Esclaves impériaux"),
    ("$indibourbon_name;", "Bourbon Indi"),
    ("$indium_name;", "Indium"),
    ("$insulatingmembrane_name;", "Membrane isolante"),
    ("$iondistributor_name;", "Distributeurs d'ions"),
    ("$jaquesquinentianstill_name;", "Brûlerie quinentienne de Jaques"),
    ("$jaradharrepuzzlebox_name;", "Boîte de jeux de Jaradharre"),
    ("$jarouarice_name;", "Riz jarouan"),
    ("$jotunmookah_name;", "Mookah de Jotun"),
    ("$kachiriginleaches_name;", "Sangsues de Kachirigin"),
    ("$kamitracigars_name;", "Cigares de Kamitra"),
    ("$kamorinhistoricweapons_name;", "Armes historiques de Kamorin"),
    ("$karetiicouture_name;", "Haute couture karetii"),
    ("$karsukilocusts_name;", "Sauterelles de Karsuki"),
    ("$kinagoinstruments_name;", "Violons de Kinago"),
    ("$konggaale_name;", "Bière de Kongga"),
    ("$korrokungpellets_name;", "Boulettes Korro Kung"),
    ("$landmines_name;", "Mines terrestres"),
    ("$lanthanum_name;", "Lanthane"),
    ("$largeexplorationdatacash_name;", "Important lot de données d'explorations"),
    ("$lavianbrandy_name;", "Brandy lavien"),
    ("$leather_name;", "Cuir"),
    ("$leestianeviljuice_name;", "Leestian Evil Juice"),
    ("$lftvoidextractcoffee_name;", "Café du néant"),
    ("$liquor_name;", "Spiritueux"),
    ("$livehecateseaworms_name;", "Vers marins vivants d'Hecate"),
    ("$ltthypersweet_name;", "Hyper sucre LTT"),
    ("$lyraeweed_name;", "Herbe lyrane"),
    ("$m3_tissuesample_membrane_name;", "Membrane de mollusque"),
    ("$m3_tissuesample_mycelium_name;", "Mycélium de mollusque"),
    ("$m3_tissuesample_spores_name;", "Spores de mollusque"),
    ("$m_tissuesample_fluid_name;", "Fluides de mollusque"),
    ("$m_tissuesample_nerves_name;", "Matière cérébrale de mollusque"),
    ("$m_tissuesample_soft_name;", "Tissu mou de mollusque"),
    ("$magneticemittercoil_name;", "Bobine d'émission magnétique"),
    ("$marinesupplies_name;", "Équipement aquamarin"),
    ("$masterchefs_name;", "Spartan-chefs"),
    ("$mechucoshightea_name;", "Haut thé de Mechucos"),
    ("$medbstarlube_name;", "Lubrifiant stellaire Medb"),
    ("$medicaldiagnosticequipment_name;", "Équipement de diagnostic médical"),
    ("$metaalloys_name;", "Méta-alliages"),
    ("$microcontrollers_name;", "Microcontrôleurs"),
    ("$militarygradefabrics_name;", "Tissus militaires"),
    ("$mineralextractors_name;", "Extracteurs de minerai"),
    ("$modularterminals_name;", "Terminaux modulaires"),
    ("$mokojingbeastfeast_name;", "Céréanimales de Mokojing"),
    ("$momusbogspaniel_name;", "Épagneul fangeux de Momus"),
    ("$motronaexperiencejelly_name;", "Gelée d'expérience de Motrona"),
    ("$mukusubiichitinos_name;", "Os chitineux de Mukusubii"),
    ("$mulachigiantfungus_name;", "Champignons géants de Mulachi"),
    ("$mutomimager_name;", "Dispositif d'imagerie muonique"),
    ("$mysteriousidol_name;", "Idole mystérieuse"),
    ("$nanobreakers_name;", "Nanodestructeurs"),
    ("$nanomedicines_name;", "Nanomédicaments"),
    ("$naturalfabrics_name;", "Fibre(s) textile(s) naturelle(s)"),
    ("$neofabricinsulation_name;", "Isolant en néotextile"),
    ("$neritusberries_name;", "Baies de Neritus"),
    ("$nerveagents_name;", "Agents neurotoxiques"),
    ("$ngadandarifireopals_name;", "Opales de feu de Ngadandari"),
    ("$ngunamodernantiques_name;", "Antiquités modernes de Nguna"),
    ("$njangarisaddles_name;", "Selles de Njangari"),
    ("$noneuclidianexotanks_name;", "Vivariums non euclidiens"),
    ("$nonlethalweapons_name;", "Armes incapacitantes"),
    ("$ochoengchillies_name;", "Piments d'Ochoeng"),
    ("$onionhead_name;", "Tête d'oignon"),
    ("$onionheada_name;", "Variété alpha de tête d'oignon"),
    ("$onionheadb_name;", "Variété bêta de tête d'oignon"),
    ("$onionheadc_name;", "Variété gamma de tête d'oignon"),
    ("$ophiuchiexinoartefacts_name;", "Artefacts Ophiuch Exino"),
    ("$orrerianviciousbrew_name;", "Vicieuse d'Orrere"),
    ("$p_particulatesample_name;", "Particules d'anomalie"),
    ("$pantaaprayersticks_name;", "Bâtonnets d'encens de Panta"),
    ("$pavoniseargrubs_name;", "Larves Oreilles de Pavonis"),
    ("$performanceenhancers_name;", "Produit(s) dopant(s)"),
    ("$personalgifts_name;", "Cadeaux festifs"),
    ("$personalweapons_name;", "Armes de poing"),
    ("$pesticides_name;", "Pesticide(s)"),
    ("$platinumaloy_name;", "Alliage de platine"),
    ("$polymers_name;", "Polymère(s)"),
    ("$powerconverter_name;", "Convertisseur d'énergie"),
    ("$powergenerators_name;", "Générateurs"),
    ("$powergridassembly_name;", "Système de réseau d'alimentation"),
    ("$powertransferconduits_name;", "Conduits de transfert d'énergie"),
    ("$preciousgems_name;", "Pierres précieuses"),
    ("$progenitorcells_name;", "Cellules souches"),
    ("$radiationbaffle_name;", "Écran antiradiation"),
    ("$rajukrustoves_name;", "Réchaud universel de Rajukru"),
    ("$rapabaosnakeskins_name;", "Peau de serpent Rapa Bao"),
    ("$reactivearmour_name;", "Protection réactive"),
    ("$reinforcedmountingplate_name;", "Plaque de montage renforcée"),
    ("$resonatingseparators_name;", "Séparateurs à résonance"),
    ("$robotics_name;", "Robots"),
    ("$rockforthfertiliser_name;", "Engrais Rockforth"),
    ("$rusanioldsmokey_name;", "Rusani Old Smokey"),
    ("$s6_tissuesample_cells_name;", "Tissu extérieur de cosse"),
    ("$s6_tissuesample_coenosarc_name;", "Tissu de coque de cosse"),
    ("$s6_tissuesample_mesoglea_name;", "Mésoglée de cosse"),
    ("$s9_tissuesample_shell_name;", "Tissu de cosse"),
    ("$s_tissuesample_cells_name;", "Tissu de noyau de cosse"),
    ("$s_tissuesample_core_name;", "Tissu de surface de cosse"),
    ("$s_tissuesample_surface_name;", "Tissu mort de cosse"),
    ("$sanumameat_name;", "Viande ornementale de Sanuma"),
    ("$sap8corecontainer_name;", "Conteneur fusion SAP 8"),
    ("$saxonwine_name;", "Vin saxon"),
    ("$scientificresearch_name;", "Recherches scientifiques"),
    ("$scientificsamples_name;", "Échantillons scientifiques"),
    ("$semiconductors_name;", "Semi-conducteur(s)"),
    ("$shanscharisorchid_name;", "Orchidée Shan Charis"),
    ("$skimercomponents_name;", "Composants de protecteurs"),
    ("$slaves_name;", "Esclaves"),
    ("$smallexplorationdatacash_name;", "Petit lot de données d'explorations"),
    ("$soontillrelics_name;", "Reliques de Soontill"),
    ("$sothiscrystallinegold_name;", "Or cristallin de Sothis"),
    ("$spacepioneerrelics_name;", "Reliques des pionniers de l'espace"),
    ("$steel_name;", "Acier"),
    ("$structuralregulators_name;", "Régulateur(s) structurel(s)"),
    ("$superconductors_name;", "Supraconducteur(s)"),
    ("$surfacestabilisers_name;", "Stabilisateurs de surface"),
    ("$survivalequipment_name;", "Équipement de survie"),
    ("$syntheticfabrics_name;", "Tissu(s) synthétique(s)"),
    ("$syntheticmeat_name;", "Viande synthétique"),
    ("$syntheticreagents_name;", "Réactifs synthétiques"),
    ("$tacticaldata_name;", "Données tactiques"),
    ("$tanmarktranquiltea_name;", "Thé de la tranquillité de Tanmark"),
    ("$tarachtorspice_name;", "Épice de Tarash"),
    ("$taurichimes_name;", "Carillons taurins"),
    ("$tea_name;", "Thé(s)"),
    ("$telemetrysuite_name;", "Système de télémétrie"),
    ("$terrainenrichmentsystems_name;", "Sys. enrichissement sols"),
    ("$terramaterbloodbores_name;", "Plasma sanguin de Terra Mater"),
    ("$thallium_name;", "Thallium"),
    ("$thargoidbonefragments_name;", "Fragments d'os"),
    ("$thargoidcystspecimen_name;", "Spécimen de kyste"),
    ("$thargoidgeneratortissuesample_name;", "Échantillon de tissu caustique"),
    ("$thargoidheart_name;", "Cœur thargoid"),
    ("$thargoidorgansample_name;", "Échantillon d'organe"),
    ("$thargoidscouttissuesample_name;", "Échantillon de tissu d'un éclaireur thargoid"),
    ("$thargoidtissuesampletype1_name;", "Échantillon de tissu d'un Cyclops thargoid"),
    ("$thargoidtissuesampletype10a_name;", "Échantillon de tissu profond de gueule - Titan"),
    ("$thargoidtissuesampletype10b_name;", "Échantillon de tissu de gueule - Titan"),
    ("$thargoidtissuesampletype10c_name;", "Échantillon de tissu de gueule partiel - Titan"),
    ("$thargoidtissuesampletype2_name;", "Échantillon de tissu d'un Basilisk thargoid"),
    ("$thargoidtissuesampletype3_name;", "Échantillon de tissu d'un Medusa thargoid"),
    ("$thargoidtissuesampletype4_name;", "Échantillon de tissu d'un Hydra thargoid"),
    ("$thargoidtissuesampletype5_name;", "Échantillon de tissu d'un Orthrus thargoid"),
    ("$thargoidtissuesampletype6_name;", "Échantillon de tissu thargoid - Glaive"),
    ("$thargoidtissuesampletype7_name;", "Échantillon de tissu thargoid - Scythe"),
    ("$thargoidtissuesampletype9a_name;", "Échantillon de tissu profond - Titan"),
    ("$thargoidtissuesampletype9b_name;", "Échantillon de tissu - Titan"),
    ("$thargoidtissuesampletype9c_name;", "Échantillon de tissu partiel - Titan"),
    ("$thargoidtitandrivecomponent_name;", "Composant de réacteur de Titan"),
    ("$thehuttonmug_name;", "La tasse Hutton"),
    ("$thermalcoolingunits_name;", "Unités de refroidissement"),
    ("$thrutiscream_name;", "Crème de Thrutis"),
    ("$tiegfriessynthsilk_name;", "Soie synthétique de Tiegfries"),
    ("$timecapsule_name;", "Capsule temporelle"),
    ("$tiolcewaste2pasteunits_name;", "Pâte 2 Déchets de Tiolce"),
    ("$tobacco_name;", "Tabac"),
    ("$toxandjivirocide_name;", "Virocide Toxandji"),
    ("$transgeniconionhead_name;", "Tête d'oignon lucane"),
    ("$unknownartifact_name;", "Capteur thargoid"),
    ("$unknownartifact2_name;", "Sonde thargoid"),
    ("$unknownartifact3_name;", "Liaison thargoid"),
    ("$unknownbiologicalmatter_name;", "Matière biologique thargoid"),
    ("$unknownmineral_name;", "Minerai de flèche impur"),
    ("$unknownrefinedmineral_name;", "Minerai de flèche à moitié raffiné"),
    ("$unknownresin_name;", "Résine thargoid"),
    ("$unknownsack_name;", "Morceau de membrane protectrice"),
    ("$unknowntechnologysamples_name;", "Échantillons de technologie thargoid"),
    ("$unocuppiedescapepod_name;", "Nacelle d'évacuation inoccupée"),
    ("$unstabledatacore_name;", "Centre de données instable"),
    ("$usscargorareartwork_name;", "Œuvre d'art"),
    ("$uszaiantreegrub_name;", "Larve uszaienne"),
    ("$utgaroarmillenialeggs_name;", "Œufs millénaires d'Utgaroar"),
    ("$uzumokulowgwings_name;", "Ailes à faible gravité Uzumoku"),
    ("$vanayequirhinofur_name;", "Fourrure de cératomorphe de Vanayequi"),
    ("$vegaslimweed_name;", "Algues amincissantes de Vega"),
    ("$vherculisbodyrub_name;", "Lotion de soin V Herculis"),
    ("$vidavantianlace_name;", "Dentelle vidavantienne"),
    ("$volkhabbeedrones_name;", "Drones butineurs Volkhab"),
    ("$waterpurifiers_name;", "Purificateurs d'eau"),
    ("$watersofshintara_name;", "Eau de Shintara"),
    ("$wheemetewheatcakes_name;", "Gâteaux de blé Wheemete"),
    ("$wine_name;", "Vin"),
    ("$witchhaulkobebeef_name;", "Bœuf de Kobe de Witchhaul"),
    ("$wolf1301fesh_name;", "Wolf fesh"),
    ("$wulpahyperboresystems_name;", "Système hyperbore Wulpa"),
    ("$wuthielokufroth_name;", "Mousse de Wuthielo Ku"),
    ("$xihecompanions_name;", "Compagnons biomorphiques de Xihe"),
    ("$yasokondileaf_name;", "Feuille de Yaso Kondi"),
    ("$zeesszeantglue_name;", "Colle de larve de fourmi de Zeessze"),
]


def _market_json() -> dict[str, Any]:
    """Les paires ci-dessus dans un Market.json, comme le client français l'écrit."""
    items = [
        {
            "id": 128049000 + index,
            "Name": raw,
            "Name_Localised": localised,
            "Category": "$MARKET_category_minerals;",
            "Category_Localised": "Minerais",
            "BuyPrice": 0,
            "SellPrice": 1000,
            "MeanPrice": 1000,
            "StockBracket": 0,
            "DemandBracket": 2,
            "Stock": 0,
            "Demand": 100,
            "Consumer": True,
            "Producer": False,
            "Rare": False,
        }
        for index, (raw, localised) in enumerate(MARKET_LOCALISED)
    ]
    return {"timestamp": "2026-09-30T21:28:44Z", "event": "Market", "MarketID": 1, "Items": items}


def _market_mismatches(lexicon: terms.Lexicon, data: dict[str, Any]) -> list[str]:
    """Chaque Name_Localised du Market.json comparé au terme français `client` de son symbole, mot pour mot ; le
    symbole est celui que la collecte range (`items_from_market_json`)."""
    out = []
    symbols = [item.commodity for item in items_from_market_json(data)]
    for symbol, item in zip(symbols, data["Items"], strict=True):
        entry = lexicon.entries["commodity"].get(symbol)
        localised = item["Name_Localised"]
        if entry is None or entry.statuses["fr"] != "client" or entry.words.get("fr") != localised:
            out.append(f"{symbol}: {entry.words.get('fr') if entry else None!r} != {localised!r}")
    return out


def test_the_french_client_commodities_are_the_market_json_words() -> None:
    data = _market_json()
    assert _market_mismatches(terms.lexicon(), data) == []
    # les formes du client, reprises telles quelles, bizarreries comprises
    for symbol, word in (
        ("platinum", "Platine"),
        ("methaneclathrate", "Hydrate de méthane"),
        ("foodcartridges", "Cartouche(s) alimentaire(s)"),
        ("helium3", "Hélium 3"),  # l'espace insécable du client
        ("moissanite", "Carbure de silicium"),
        ("bastnasite", "Bastanäsite"),
    ):
        assert terms.term("commodity", symbol, "fr") == word
    # chaque terme français dit « client » est dans la fixture : aucun n'est donné sans preuve
    proven = {catalog.commodity_symbol(raw) for raw, _word in MARKET_LOCALISED}
    for key in terms.keys("commodity"):
        if terms.status("commodity", key, "fr") == "client":
            assert key in proven, key
    # un ancien nom d'Emerit qui revient est rattrapé
    text = resources.files("emerit").joinpath(terms.FILE).read_text(encoding="utf-8")
    regressed = text.replace('fr = "Opale du vide"', 'fr = "Opales du vide"')
    assert _market_mismatches(terms.parse(regressed), data) == ["opal: 'Opales du vide' != 'Opale du vide'"]


# --- 3. recherche bilingue, accents pliés, et tri -------------------------------------------------------------------


def test_the_search_finds_a_commodity_in_either_client_with_or_without_accents() -> None:
    for code in ("fr", "en"):  # quel que soit le réglage
        terms.install(code)
        # l'alliage de platine des marchés (D234) le contient aussi
        assert (
            terms.match("commodity", "platine") == terms.match("commodity", "PLATINUM") == {"platinum", "platinumaloy"}
        )
        assert terms.match("commodity", "hematite") == terms.match("commodity", "Hématite") == {"haematite"}
        assert terms.match("commodity", "carbure") == {"moissanite"}
        assert "methaneclathrate" in terms.match("commodity", "hydrate") and "gold" in terms.match("commodity", "or")
        assert terms.match("commodity", "Hélium-3") == terms.match("commodity", "helium 3") == {"helium3"}
        # un filtre mémorisé avec un ancien nom d'Emerit reste valable
        for old, key in (
            ("Méthanol", "methanolmonohydratecrystals"),
            ("Opales du vide", "opal"),
            ("LTD", "lowtemperaturediamond"),
            ("Hydrox. Li", "lithiumhydroxide"),
            ("Quartz pyrox.", "quartzpyroxenite"),
        ):
            assert key in terms.match("commodity", old), old
        assert (
            views._commodity_symbols("platine") == ["platinum", "platinumaloy"] == views._commodity_symbols("PLATINUM")
        )
        assert terms.match("ring_class", "métal") == terms.match("ring_class", "metal") == {"metallic", "metal_rich"}
        assert terms.match("ring_class", "Metallic") == {"metallic"} and terms.match("ring_class", "glace") == {"icy"}
        assert views._ring_classes_matching("Metal Rich") == ["metal_rich"]
    terms.install("fr")


def _universe(conn: sqlite3.Connection, settings: Settings) -> None:
    """Quatre lignes, dans l'ordre conseillé Alpha, Beta, Gamma, Delta : platine, diamants basse température, hématite,
    hydrate de méthane ; anneaux métallique, glacé, riche en métaux, rocheux."""
    rows = [
        ("Alpha", "platinum", ["metallic"], "res_high", 900.0, {"hotspot_list": [{"commodity": "platinum"}]}),
        ("Beta", "lowtemperaturediamond", ["icy"], "res_hazardous", 800.0, {}),
        ("Gamma", "haematite", ["metal_rich"], None, 700.0, {"hotspot_list": [{"commodity": "moissanite"}]}),
        ("Delta", "methaneclathrate", ["rocky"], "res", 600.0, {}),
    ]
    found = [
        engine.Candidate(
            system_address=index,
            system_name=name,
            status="à vérifier",
            best_commodity=commodity,
            best_sell_price=1000 * index,
            ring_classes=classes,
            res_level=res,
            merits_per_hour_est=value,
            site_summary=f"{name} 1 A Ring ({terms.term('ring_class', classes[0], short=True)})",
            evidence=evidence,
            alternatives=[{"commodity": "gold", "station": "Port", "dist_ls": 10.0}] if name == "Delta" else [],
        )
        for index, (name, commodity, classes, res, value, evidence) in enumerate(rows, start=1)
    ]
    engine.store(conn, settings, found, {"trigger": "test"})


def test_search_and_sort_agree_in_sql_and_python_in_both_clients(conn: sqlite3.Connection, settings: Settings) -> None:
    _universe(conn, settings)
    rows = views.candidates_view(conn)["rows"]
    F = present.CandidateFilter  # noqa: N806
    for code in ("fr", "en"):
        terms.install(code)
        for spec, expected in (
            (F(commodity="platine"), ["Alpha"]),
            (F(commodity="PLATINUM"), ["Alpha"]),
            (F(commodity="hematite"), ["Gamma"]),
            (F(commodity="hydrate"), ["Delta"]),
            (F(commodity="or"), ["Delta"]),  # l'or d'une autre station évaluée ; le thorium n'y est pas
            (F(commodity="Méthanol"), []),
            (F(hotspot="carbure"), ["Gamma"]),
            (F(hotspot="Platinum"), ["Alpha"]),
            (F(site="métal"), ["Alpha", "Gamma"]),
            (F(site="metallique"), ["Alpha"]),
            (F(site="glace"), ["Beta"]),
            (F(site="Rocky"), ["Delta"]),
        ):
            python = [r["system_name"] for r in present.filter_candidates(rows, spec=spec)]
            sql = [r["system_name"] for r in views.candidates_page(conn, spec, present.DEFAULT_SORT, 100)["rows"]]
            assert python == sql == expected, (code, spec)
        # l'ordre conseillé ne change pas avec les termes ; le tri par nom suit le nom affiché
        default = [r["system_name"] for r in views.candidates_page(conn, F(), present.DEFAULT_SORT, 100)["rows"]]
        assert default == ["Alpha", "Beta", "Gamma", "Delta"]
        by_name = (("commodity", False),)
        sql = [r["system_name"] for r in views.candidates_page(conn, F(), by_name, 100)["rows"]]
        assert sql == [r["system_name"] for r in present.sort_rows(rows, by_name)]
        shown = [present.commodity_text(r) for r in views.candidates_page(conn, F(), by_name, 100)["rows"]]
        assert shown == sorted(shown, key=terms.fold)
    terms.install("fr")
    assert [present.commodity_text(r) for r in views.candidates_page(conn, F(), by_name, 100)["rows"]] == [
        "Clathrate",
        "Hématite",
        "LTD",
        "Platine",
    ]
    terms.install("en")
    assert [present.commodity_text(r) for r in views.candidates_page(conn, F(), by_name, 100)["rows"]] == [
        "Clathrate",
        "Haematite",
        "LTD",
        "Platinum",
    ]
    terms.install("fr")


# --- 4. la prose rangée et la pastille de fraîcheur -----------------------------------------------------------------


def _freshness(run: dict[str, Any] | None, code: str) -> dict[str, str]:
    return present.ranking_freshness(
        run,
        datetime.now(UTC),
        power="Arissa Lavigny-Duval",
        activities=sorted(engine.DEFAULT_ACTIVITIES),
        methods=["laser"],
        pad=None,
        terms_lang=code,
    )


def _last_run(conn: sqlite3.Connection) -> dict[str, Any]:
    run = dict(repo.latest_candidate_run(conn) or {})
    run["parameters"] = json.loads(str(run.get("parameters") or "{}"))
    return run


def test_a_change_of_terms_warns_then_the_ranking_speaks_the_new_terms(
    conn: sqlite3.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit import ranking_admission
    from emerit.app.engine import AppEngine

    _twin(conn)
    engine.store(
        conn,
        settings,
        engine.generate(conn, settings, RULES, now=NOW),
        {
            "trigger": "test",
            ranking_admission.MINING_POLICY_PARAMETER: ranking_admission.MINING_POLICY_VERSION,
            ranking_admission.CARGO_POLICY_PARAMETER: ranking_admission.CARGO_POLICY_VERSION,
            ranking_admission.BGS_PRICE_POLICY_PARAMETER: ranking_admission.BGS_PRICE_POLICY_VERSION,
        },
    )
    run = _last_run(conn)
    assert run["parameters"][engine.TERMS_PARAMETER] == "fr"
    twin = next(c for c in views.candidates_view(conn)["rows"] if c["system_name"] == "Twin")
    assert any("Platine" in line for line in twin["checklist"] + twin["reasons"] + twin["verified"])
    assert "d'autres termes" not in _freshness(run, "fr")["text"]
    app = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    app._job_role_context()
    assert app.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)["ranking_state"] == "unavailable"
    requested: list[tuple[str, str]] = []
    monkeypatch.setattr(app, "_request_safely", lambda name, trigger, delay=None: requested.append((name, trigger)))
    # au lancement, des termes déjà ceux du classement : rien à refaire
    assert app.apply_game_terms() == "fr" and requested == []
    # « client anglais » : le classement est redemandé, la pastille avertit en attendant
    assert app.set_game_terms("en") == "en" and requested == [("candidates", "termes du jeu")]
    fresh = _freshness(run, "en")
    assert (
        fresh["tone"] == "warn" and "classement calculé" in fresh["text"] and "d'autres termes du jeu" in fresh["text"]
    )
    assert "Termes du jeu du classement : client français ; ceux de l'affichage : client anglais" in fresh["tip"]
    # le calcul, tel que le moteur le fait : la prose et le paramètre dans les nouveaux termes, l'ordre inchangé
    before = [c["system_name"] for c in views.candidates_view(conn)["rows"]]
    app._job_candidates()
    assert app.ranking_still_current(app.ranking_epoch())
    run = _last_run(conn)
    assert run["parameters"][engine.TERMS_PARAMETER] == "en"
    twin = next(c for c in views.candidates_view(conn)["rows"] if c["system_name"] == "Twin")
    prose = twin["checklist"] + twin["reasons"] + twin["verified"]
    assert any("Platinum" in line for line in prose) and not any("Platine" in line for line in prose)
    assert any("RES High" in line for line in prose)  # la forme courte du site du client anglais
    assert [c["system_name"] for c in views.candidates_view(conn)["rows"]] == before
    assert "d'autres termes" not in _freshness(run, "en")["text"]
    # une table d'avant les termes du jeu (paramètre absent) : recalculée au lancement, la pastille le dit
    sealed_run_id, sealed_parameters = int(run["run_id"]), dict(run["parameters"])
    with repo.candidate_write_transaction(conn):
        repo.insert_candidate_run(
            conn,
            generated_at=NOW.isoformat(),
            power=settings.power,
            mode="undermining",
            reference_system=settings.reference_system,
            parameters={"trigger": "ancienne"},
            candidate_count=0,
        )
    assert (
        json.loads(
            conn.execute("SELECT parameters FROM candidate_runs WHERE run_id = ?", (sealed_run_id,)).fetchone()[0]
        )
        == sealed_parameters
    )
    assert app.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)["ranking_state"] == "unavailable"
    requested.clear()
    app.apply_game_terms()
    assert requested == [("candidates", "termes du jeu")]
    assert "les libellés d'Emerit d'avant ce réglage" in _freshness(_last_run(conn), "en")["tip"]


def test_a_ranking_composes_in_the_terms_of_its_start_whatever_the_window_installs() -> None:
    """La prose rangée ne mêle jamais deux clients : un calcul pose ses termes pour son fil (`terms.using`), la fenêtre
    garde les siens."""
    seen: dict[str, str] = {}

    def ranking() -> None:
        with terms.using("en"):
            seen["before"] = terms.term("commodity", "platinum")
            terms.install("fr")  # la fenêtre change de réglage pendant le calcul
            seen["after"] = terms.term("commodity", "platinum")

    terms.install("en")
    thread = threading.Thread(target=ranking)
    thread.start()
    thread.join()
    assert seen == {"before": "Platinum", "after": "Platinum"}
    assert terms.current() == "fr" and terms.term("commodity", "platinum") == "Platine"


def test_the_rules_screen_and_the_ranks_follow_the_setting(settings: Settings) -> None:
    """L'écran Règles se compose à l'affichage : ses termes (effets, activités, rangs de combat, sites) suivent le
    réglage, l'autre client en infobulle ; jusqu'à B2, ils restaient français."""

    def flat(doc: Any, key: str) -> str:
        section = next(s for s in doc.sections if s.title == terms.term("activity", key))
        return plain(" ".join(" ".join(row) for kind, table in section.blocks if kind == "table" for row in table.rows))

    doc = activities.rules_document(RULES, settings)
    assert "Maître 6" in flat(doc, "power_kills")
    terms.install("en")
    try:
        doc = activities.rules_document(RULES, settings)
        kills = flat(doc, "power_kills")
        assert "Master 6" in kills and "Maître" not in kills
        assert "Stronghold" in flat(doc, "holoscreen_hacking")
        assert terms.term("activity", "power_kills") == "Power Kills" in [s.title for s in doc.sections]
        bounty = flat(doc, "bounty_hunting")
        assert "RES HAZ" in bounty and "RES Low" in bounty  # le terrain ne change pas le taux
        catalogue = next(s for s in doc.sections if s.title.startswith("Ce qui rapporte"))
        rows = [
            [plain(cell) for cell in row] for kind, table in catalogue.blocks if kind == "table" for row in table.rows
        ]
        assert ["Bounty Hunting", "Acquisition, Reinforcement, Undermining contre Archon Delaine"] == rows[0][:2]
        # la colonne « Où » des modificateurs nomme ses effets par leurs termes, jamais « déstabilisation » écrit à la
        # main
        modifiers = next(s for s in doc.sections if s.title.startswith("Ce qui multiplie"))
        where = [plain(row[1]) for kind, table in modifiers.blocks if kind == "table" for row in table.rows]
        assert "Undermining" in where and "Reinforcement" in where
        assert not {"déstabilisation", "renforcement"} & set(where)
        # les termes d'un client gardent leur forme au milieu d'une phrase ; un libellé d'Emerit prend sa minuscule
        carrier = next(
            row for kind, table in modifiers.blocks if kind == "table" for row in table.rows if "100" in row[2]
        )
        assert "Holoscreen Hacking" in plain(carrier[2]) and "holoscreen hacking" not in plain(carrier[2])
        terms.install("fr")
        doc = activities.rules_document(RULES, settings)
        modifiers = next(s for s in doc.sections if s.title.startswith("Ce qui multiplie"))
        carrier = next(
            row for kind, table in modifiers.blocks if kind == "table" for row in table.rows if "100" in row[2]
        )
        # D219 : le terme du client français garde sa forme au milieu de la phrase ; un libellé d'Emerit, sa minuscule
        assert terms.term("activity", "holoscreen_hacking") in plain(carrier[2])
        assert "Piratage d'écrans holographiques" in plain(carrier[2])
        assert terms.inline("activity", "kill_hostile_agents", "fr") == "tuer des agents hostiles"
        holoscreens = flat(doc, "holoscreen_hacking")
        assert "Défendu" in holoscreens and "Stronghold" not in holoscreens
    finally:
        terms.install("fr")


# --- 5. la prose rangée ne mêle jamais deux clients ------------------------------------------------------------------


def _twin_b(conn: sqlite3.Connection) -> None:
    """Un second système, pour qu'un classement en évalue plusieurs : platine en hotspot sur un anneau métallique."""
    from tests.test_candidates import _ago, _market, _ring, _station, _system

    _system(conn, 1800, "Twin B", "Zemina Torval", "Exploited")
    _ring(conn, 1800, "Twin B", 5, "Twin B 2", [("Twin B 2 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 1800, "Twin B", 6, "Twin B 2 A Ring", {"platinum": 1}, _ago(4), "eddn")
    _station(conn, 18001, 1800, "Twin B Port", "L")
    _market(conn, 18001, "platinum", 200000, 3000, 2)


def _prose(found: list[engine.Candidate]) -> list[str]:
    return [line for c in found for line in (*c.reasons, *c.checklist, *c.verified)]


def test_a_ranking_writes_its_prose_in_its_own_terms_not_the_window_s(
    conn: sqlite3.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`generate(terms_lang=…)` compose dans ces termes-là, l'affichage gardant les siens ; et un calcul sur le fil des
    tâches garde les termes de son début quand la fenêtre change de réglage entre deux systèmes (`pace`)."""
    _twin(conn)
    _twin_b(conn)
    terms.install("fr")
    try:
        found = engine.generate(conn, settings, RULES, now=NOW, terms_lang="en")
        prose = _prose(found)
        assert any("Platinum" in line for line in prose) and not any("Platine" in line for line in prose)
        assert any("RES High" in line for line in prose) and not any("[Riche]" in line for line in prose)
        assert terms.current() == "fr"
        # sur un fil, la fenêtre passe au client français après le premier système évalué
        monkeypatch.setattr(engine, "PACE_EVERY", 1)
        terms.install("en")
        result: dict[str, list[engine.Candidate]] = {}

        def ranking() -> None:
            result["found"] = engine.generate(
                conn_thread := repo_connect(settings), settings, RULES, now=NOW, pace=lambda: terms.install("fr")
            )
            conn_thread.close()

        thread = threading.Thread(target=ranking)
        thread.start()
        thread.join()
        assert len(result["found"]) >= 2 and terms.current() == "fr"
        prose = _prose(result["found"])
        assert any("Platinum" in line for line in prose) and not any("Platine" in line for line in prose)
    finally:
        terms.install("fr")


def repo_connect(settings: Settings) -> sqlite3.Connection:
    """Une connexion à la base du test pour un autre fil (une connexion SQLite ne passe pas d'un fil à l'autre)."""
    from emerit.storage import db

    return db.connect(settings.db_path)


# --- 6. la recherche « site » : noms et clés, jamais la prose -------------------------------------------------------


def _sites_universe(conn: sqlite3.Connection, settings: Settings) -> None:
    """Epsilon : un corps posable à haute teneur en métaux, au nom accentué ; Eta : un anneau glacé à RES [Riche] ;
    Zeta : une ligne d'un classement d'avant (ni noms ni classes de corps), sa prose seule cherchable."""
    rows = [
        engine.Candidate(
            system_address=11,
            system_name="Epsilon",
            best_commodity="platinum",
            merits_per_hour_est=900.0,
            site_kind="body",
            site_label=f"Épi 2 ({terms.term('body_class', 'hmc', 'fr', short=True)})",
            planetary_summary="Épi 2 (à haute teneur en métaux, 3 emplacement(s))",
            site_names=["Épi 2"],
            body_classes=["hmc"],
            site_body_class="hmc",
        ),
        engine.Candidate(
            system_address=12,
            system_name="Eta",
            best_commodity="tritium",
            merits_per_hour_est=800.0,
            ring_classes=["icy"],
            res_level="res_high",
            site_summary=f"Eta 3 B Ring (glace, RES {terms.term('site', 'res_high', 'fr', short=True)}, drop)",
            site_names=["Eta 3 B Ring"],
        ),
        engine.Candidate(
            system_address=13,
            system_name="Zeta",
            best_commodity="gold",
            merits_per_hour_est=700.0,
            ring_classes=["rocky"],
            site_summary="Zêta 1 A Ring (roch, sans RES connu, liste)",
        ),
    ]
    engine.store(conn, settings, rows, {"trigger": "test"})


def test_the_site_search_compares_names_and_keys_never_the_res_of_the_prose(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _sites_universe(conn, settings)
    rows = views.candidates_view(conn)["rows"]
    F = present.CandidateFilter  # noqa: N806
    for code in ("fr", "en"):  # quel que soit le réglage
        terms.install(code)
        for text, expected in (
            ("riche", []),  # la classe « riche », jamais le niveau « RES [Riche] » de la prose
            ("Danger", []),
            ("haute teneur", ["Epsilon"]),  # la classe du corps par le client français…
            ("High metal", ["Epsilon"]),  # … et par l'anglais
            ("HMC", ["Epsilon"]),
            ("epi 2", ["Epsilon"]),  # le nom d'un corps, accents pliés
            ("ÉPI", ["Epsilon"]),
            ("eta 3 b", ["Eta"]),
            ("glace", ["Eta"]),
            ("zeta 1", ["Zeta"]),  # un classement d'avant : sa prose, pliée
            ("ZÊTA", ["Zeta"]),
            ("rocky", ["Zeta"]),
        ):
            spec = F(site=text)
            python = [r["system_name"] for r in present.filter_candidates(rows, spec=spec)]
            sql = [r["system_name"] for r in views.candidates_page(conn, spec, present.DEFAULT_SORT, 100)["rows"]]
            assert python == sql == expected, (code, text, python, sql)
    terms.install("fr")


def test_a_generated_ranking_keeps_its_site_names_and_drops_the_res_from_the_search(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _twin(conn)
    engine.store(conn, settings, engine.generate(conn, settings, RULES, now=NOW), {"trigger": "test"})
    rows = views.candidates_view(conn)["rows"]
    twin = next(r for r in rows if r["system_name"] == "Twin")
    assert "RES [Riche]" in twin["site_summary"] and sorted(twin["site_names"]) == ["Twin 2 A Ring", "Twin 3 B Ring"]
    F = present.CandidateFilter  # noqa: N806
    for text, expected in (("riche", []), ("2 a", ["Twin"]), ("glace", ["Twin"]), ("Metallic", ["Twin"])):
        python = [r["system_name"] for r in present.filter_candidates(rows, spec=F(site=text))]
        sql = [r["system_name"] for r in views.candidates_page(conn, F(site=text), present.DEFAULT_SORT, 100)["rows"]]
        assert python == sql == expected, text


# --- 7. ce que la fenêtre récrit quand les termes changent ----------------------------------------------------------


def test_a_change_of_terms_relabels_the_boxes_the_advantages_and_the_mining_sessions(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """« Appliqué tout de suite » : les cases de « Modifier ▾ », les listes d'avantages d'escadron et l'écran Sessions
    de minage, que la fin d'un recalcul ne redessine pas, suivent le réglage sans redémarrage."""
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt

    from emerit.rules import MINING_ACTIVITY
    from emerit.storage import db
    from tests.test_destinations import _publish_synthetic_ranking
    from tests.test_terms import _window
    from tests.test_verdict import ICY_SUMMARY, _visit_with_session

    window = _window(settings, monkeypatch)
    conn = db.connect(settings.db_path)
    _visit_with_session(conn, 11, 1, "Beta", "Beta 1 A Ring", 10, ICY_SUMMARY)
    conn.execute("UPDATE mining_sessions SET tons = 12, refined = '{\"platinum\": 12}', tools = 'laser_medium'")
    conn.commit()
    conn.close()
    _publish_synthetic_ranking(window.engine, monkeypatch, window._synthetic_test_rows)
    try:
        sessions = window.squad_page.sessions  # l'onglet Sessions de minage du Bilan (lot B, tranche 2)
        sessions.refresh(force=True)
        window.refresh_candidates()
        table = sessions.tables["sessions"]

        def cells() -> list[str]:
            return [table.item(0, column).text() for column in range(table.columnCount())]

        assert "[Danger]" in cells() and "Platine 12" in cells() and "laser minier (moyen)" in cells()
        tool = table.item(0, cells().index("laser minier (moyen)"))
        assert "Laser minier" in tool.toolTip()  # le nom du client, en infobulle de la forme courte
        boxes = window.profile_editor.activity_boxes
        assert boxes[MINING_ACTIVITY].text() == "Minage"
        principal = window.squadron_principal
        mining = principal.findData("mining")
        assert principal.itemText(mining).startswith("Fragments de minage supplémentaires")
        window.terms_box.setCurrentIndex(window.terms_box.findData("en"))
        window.flush_pending()
        window.engine.flush_writes()
        assert terms.current() == "en"
        for key, box in boxes.items():
            assert box.text() == present.activity_box_label(key), key
        assert boxes[MINING_ACTIVITY].text() == "Mining"
        assert boxes["bounty_hunting"].toolTip().splitlines()[:3] == [
            "Bounty Hunting",
            "terme du client anglais, d'après une source citée",
            "client français : Chasse aux primes",
        ]
        boxes[MINING_ACTIVITY].setChecked(False)  # la phrase qui dit de cocher la case la nomme comme elle s'écrit
        assert "coche « Mining »" in window.profile_editor.method_boxes["laser"].toolTip()
        assert principal.itemText(mining).startswith("Additional mining fragments")
        assert principal.itemData(mining) == "mining"
        assert "Fragments de minage supplémentaires" in str(principal.itemData(mining, Qt.ItemDataRole.ToolTipRole))
        assert sessions.stale  # marqué à refaire par le changement de termes, refait à son affichage
        sessions.refresh(force=True)
        assert "HAZ" in cells() and "[Danger]" not in cells() and "Platinum 12" in cells()
        # la liste Effet garde l'infobulle de l'autre client après le rechargement des filtres
        old_page = window.engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)
        assert old_page["ranking_state"] != "current"
        _publish_synthetic_ranking(window.engine, monkeypatch, window._synthetic_test_rows)
        window.refresh_candidates()
        effects = window.activity_filter
        index = effects.findData("undermining")
        assert index > 0 and effects.itemText(index) == "Undermining"
        assert "client français : déstabilisation" in str(effects.itemData(index, Qt.ItemDataRole.ToolTipRole))
        assert "Undermining, Reinforcement, Acquisition" in effects.toolTip()
    finally:
        terms.install("fr")
        window.timer.stop()
        window.close()


# --- 8. les infobulles qui disent ce que vaut un terme -------------------------------------------------------------


def test_the_cells_and_headers_say_what_the_shown_term_is(settings: Settings) -> None:
    """Un libellé d'Emerit n'est jamais donné pour le nom du signal en jeu ; les cellules Site, RES, Effet et Activité
    commencent par le nom entier de leur terme, son statut et l'autre client ; la colonne Effet, étroite, prend la
    forme courte quand le terme en a une (le renforcement n'en a plus depuis D219 : son nom entier, sans redite)."""
    terms.install("en")
    try:
        helps = present.candidate_column_help(RULES)
        res = helps[present.COLUMN_INDEX["res"]]
        assert "libellé d'Emerit, nom du signal en jeu à confirmer : Resource Extraction Site [Hazardous]" in res
        assert "le nom du signal en jeu :" not in res
        state = helps[present.COLUMN_INDEX["state"]]
        assert "Undermining" in state and "d'Undermining" not in state
        assert "Acquisition" in helps[present.COLUMN_INDEX["doing"]]
    finally:
        terms.install("fr")
    res = present.candidate_column_help(RULES)[present.COLUMN_INDEX["res"]]
    assert "le nom du signal en jeu : Site d'extraction de ressources [Danger]" in res
    assert "(cibles en déstabilisation)" in present.candidate_column_help(RULES)[present.COLUMN_INDEX["state"]]
    row = {
        "system_name": "Home",
        "pp_activity": "reinforcement",
        "bonus": -0.35,
        "best_activity": "bounty_hunting",
        "activity_scores": [{"key": "bounty_hunting", "merits_per_hour": 100.0, "detail": "test"}],
        "res_level": "res_high",
        "res_source": "drop",
        "ring_classes": ["metallic", "icy"],
        "site_summary": "Home 1 A Ring",
        "evidence": {},
    }
    assert present.activity_text(row) == "renforcement -35%"
    tips = present.candidate_tooltips(row, RULES)
    effect = tips[present.COLUMN_INDEX["activity"]]
    assert effect.splitlines()[:2] == [
        "terme du client français, relevé sur un panneau du jeu",
        "client anglais : Reinforcement",
    ]
    res_tip = tips[present.COLUMN_INDEX["res"]]
    assert res_tip.splitlines()[0] == "Site d'extraction de ressources [Riche]"
    site = tips[present.COLUMN_INDEX["site"]]
    assert site.startswith("métallique\nlibellé d'Emerit") and "client anglais : Icy" in site
    doing = tips[present.COLUMN_INDEX["doing"]]
    assert doing.startswith("Chasse aux primes\nterme du client français, relevé sur un panneau du jeu")
    assert "client anglais : Bounty Hunting" in doing


def test_the_mining_tools_and_the_effects_of_a_sheet_carry_their_tooltip() -> None:
    from emerit import sheet

    signature = "miningtoolv2_large+laser_medium"
    shown = sheet.tools_text(signature, RULES)
    assert plain(shown) == RULES.tool_label(signature, short=True)
    rendered = sheet.tipped(shown)
    assert 'title="Lanceur de salves de minage' in rendered and 'title="Laser minier' in rendered
    assert plain(sheet.capitalized(sheet.marked_term("effect", "undermining"))) == "Déstabilisation"
    assert sheet.capitalized("acquisition") == "Acquisition"
    terms.install("en")
    try:
        assert plain(sheet.capitalized(sheet.marked_term("effect", "undermining"))) == "Undermining"
        assert engine.carrier_pays_text(RULES, "Aisling Duval", None).startswith("en Undermining, seules")
    finally:
        terms.install("fr")
    # les messages Discord (lang="fr") n'en changent pas
    assert engine.carrier_pays_text(RULES, "Aisling Duval", "fr").startswith("en déstabilisation, seules")


def test_the_display_names_of_the_sources_are_the_aliases_of_the_terms() -> None:
    """Un seul mécanisme : les noms des listes communautaires et du dump reviennent à leur clé par les termes."""
    for name, key in (
        ("Low Temp Diamonds", "lowtemperaturediamond"),
        ("Low Temperature Diamonds", "lowtemperaturediamond"),
        ("Void Opals", "opal"),
        ("Methanol Crystals", "methanolmonohydratecrystals"),
        ("Helium-3", "helium3"),
        ("Bastnäsite", "bastnasite"),
        ("LTD", "lowtemperaturediamond"),
        ("Platinum", "platinum"),
        ("Tea", "tea"),  # le terme du client anglais (D234 : toutes les marchandises des marchés)
        ("Unobtainium Ore", "unobtainiumore"),  # inconnu des termes : normalisé
    ):
        assert catalog.commodity_symbol_from_display(name) == key, name
    assert terms.term("commodity", "$tea_name;", "en") == "Tea"
    assert terms.term("commodity", "$unobtainium_name;") == "Unobtainium"


def test_the_here_routine_and_the_terminal_carry_the_word_never_a_mark_or_a_raw_key() -> None:
    """La zone E de l'écran Ici reprend la routine de la fiche, qui marque ses termes pour son rendu HTML
    (`sheet.marked_term`) : une ligne est un libellé, elle n'en garde que le mot (la vérification finale de B2 lisait
    « la teneur en ␎commodity␟platinum␟fr␞Platine␏ » sous « Prospection ») ; la table du terminal écrit l'état
    Powerplay dans ses termes, jamais la clé brute (« Exploited » dans les deux clients)."""
    from emerit import sheet
    from tests.test_here_coherence import RINGS_EVIDENCE
    from tests.test_here_screen import _candidate

    data = {
        "candidate": _candidate(evidence={"rings": RINGS_EVIDENCE}, best_commodity="platinum"),
        "trials": {},
        "system_address": 42,
    }
    marks = (sheet.TERM_OPEN, sheet.TERM_FIELD, sheet.TERM_WORD, sheet.TERM_CLOSE, sheet.BOLD_OPEN, sheet.BOLD_CLOSE)
    row = engine.Candidate(
        system_address=1, system_name="Twin", controlling_power="Zemina Torval", powerplay_state="Exploited"
    )
    try:
        for code in ("fr", "en"):
            terms.install(code)
            tasks = present.here_tasks(data, None, RULES)
            prospect = next(t for t in tasks if t.kind == "prospect")
            assert prospect.detail == f"prospecter et noter la teneur en {terms.term('commodity', 'platinum')}"
            assert not [t.detail for t in tasks if any(mark in t.detail for mark in marks)]
            assert f"Zemina Torval / {terms.term('pp_state', 'Exploited')}" in engine.render([row], top=1, now=NOW)
    finally:
        terms.install("fr")
    assert terms.term("pp_state", "Exploited", "fr") != "Exploited"  # le test voit bien la différence
