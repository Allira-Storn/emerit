# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
from emerit.catalog import (
    MINEABLE_COMMODITIES,
    classify_signal,
    classify_station,
    commodity_symbol,
    commodity_symbol_from_display,
    is_fleet_carrier_name,
    is_player_carrier_name,
    is_stronghold_carrier_name,
)


def test_commodity_symbol_normalises_journal_market_and_eddn_forms() -> None:
    assert commodity_symbol("$platinum_name;") == "platinum"
    assert commodity_symbol("platinum") == "platinum"
    assert commodity_symbol("Low Temperature Diamonds") == "lowtemperaturediamonds"
    assert commodity_symbol("LowTemperatureDiamond") == "lowtemperaturediamond"
    assert "platinum" in MINEABLE_COMMODITIES and "lowtemperaturediamond" in MINEABLE_COMMODITIES
    assert commodity_symbol_from_display("Helium-3") == "helium3"
    assert commodity_symbol_from_display("Bastnäsite") == "bastnasite"
    assert commodity_symbol_from_display("Low Temp Diamonds") == "lowtemperaturediamond"
    assert commodity_symbol_from_display("Methanol Crystals") == "methanolmonohydratecrystals"
    assert {"bastnasite", "helium3", "thortveitite", "sapphire", "deuterium"} <= MINEABLE_COMMODITIES


def test_res_signals_are_classified_by_scenario_id() -> None:
    assert classify_signal("$MULTIPLAYER_SCENARIO79_TITLE;", "ResourceExtraction", None) == "res_hazardous"
    assert classify_signal("$MULTIPLAYER_SCENARIO78_TITLE;", "ResourceExtraction", None) == "res_high"
    assert classify_signal("$MULTIPLAYER_SCENARIO77_TITLE;", "ResourceExtraction", None) == "res_low"
    assert classify_signal("$MULTIPLAYER_SCENARIO14_TITLE;", "ResourceExtraction", None) == "res"
    assert classify_signal("$MULTIPLAYER_SCENARIO42_TITLE;", "NavBeacon", None) is None
    assert classify_signal("$MULTIPLAYER_SCENARIO80_TITLE;", "NavBeacon", None) == "compromised_nav_beacon"
    assert classify_signal("$Warzone_PointRace_High:#index=3;", "Combat", None) == "bgs_cz_high"
    assert classify_signal("$Warzone_Powerplay_Med:#index=1;", "Combat", None) is None
    assert classify_signal("$Warzone_PointRace_High:#index=bad;", "Combat", None) is None


def test_stronghold_carrier_is_recognised_in_french_and_english() -> None:
    assert classify_signal("Porte-vaisseaux de forteresse", "StationMegaShip", True) == "stronghold_carrier"
    assert classify_signal("Stronghold Carrier", "StationMegaShip", True) == "stronghold_carrier"
    assert classify_signal("Tobias's Gift", "StationMegaShip", True) is None
    assert classify_signal("ABC-123", "FleetCarrier", True) is None
    assert is_stronghold_carrier_name("Festungsträger", ("Festungsträger",))


def test_station_classification() -> None:
    assert classify_station("FleetCarrier", "K7T-9XZ") == (True, False)
    assert classify_station("Outpost", "K7T-9XZ") == (True, False)
    assert classify_station("SurfaceStation", "Stronghold Carrier") == (False, True)
    assert classify_station("Outpost", "Henry Terminal") == (False, False)
    assert is_fleet_carrier_name("Q1Q-2W2") and not is_fleet_carrier_name("Henry Terminal")


def test_player_and_squadron_carriers_are_never_stronghold_carriers() -> None:
    """D179 : les porte-vaisseaux des joueurs (classe Drake) et d'escadron ne sont pas des carriers forteresse, même
    nommés ainsi ; relevés dans les journaux et par EDDN en septembre 2026."""
    assert classify_signal("Stronghold Carrier VFW-N9Y", "FleetCarrier", True) is None
    assert classify_signal("STRONGHOLD CARRIER VBN-2QH", "FleetCarrier", True) is None
    assert classify_signal("COCHISE STRONGHOLD | AVG1", "SquadronCarrier", True) is None
    assert classify_signal("Stronghold Carrier", "SquadronCarrier", True) is None
    assert classify_signal("Stronghold Carrier", "", True) == "stronghold_carrier"
    assert is_player_carrier_name("SYNTHETIC SURVEY | QAFC") and is_player_carrier_name("SURVEY RESEARCH TST-321")
    assert not is_player_carrier_name("Stronghold Carrier") and not is_player_carrier_name("Носитель-база")
    assert not is_stronghold_carrier_name("Stronghold Carrier VFW-N9Y")
    assert classify_station("SquadronCarrier", "SYNTHETIC SURVEY") == (True, False)
    assert classify_station("FleetCarrier", "Stronghold Carrier") == (True, False)


def test_a_stronghold_carrier_is_named_exactly() -> None:
    """De vraies stations s'appellent « Forteresse » (un Orbis, un Dodec) : seul le nom exact du jeu compte, dans
    les langues relevées."""
    assert classify_station("Orbis", "Forteresse") == (False, False)
    assert classify_station("Dodec Starport", "Forteresse Eugen") == (False, False)
    for name in ("Hochburg-Carrier", "Носитель-база", "Portanaves bastión", "porte-vaisseaux de forteresse"):
        assert classify_station("SurfaceStation", name) == (False, True), name
        assert classify_signal(name, "StationMegaShip", True) == "stronghold_carrier", name
