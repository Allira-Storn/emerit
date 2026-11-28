# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Current route quotes keep their dates, source and unknown values."""

from copy import deepcopy

import pytest

from emerit import rare_circuit_present as present
from emerit import rare_ship_plan
from tests.test_rare_history_route_reader import read, seed
from tests.test_rare_ship_plan import AT, fixture


@pytest.mark.parametrize("stock", [0, None, 30])
def test_received_stock_keeps_zero_distinct_from_unknown_without_changing_the_packet(conn, stock):
    fixture(conn, stock=stock)
    route = seed()
    packet = {"history_draft": read(conn, seed=route), "source_mode": "session", "computed_at": AT}
    before = deepcopy(packet)
    view = present.present_history_route(packet, route)
    assert packet == before and len(view.groups) == 5
    assert present._stamp(route.last_sale_at) in view.groups[2]
    assert route.last_sale_at != packet["history_draft"]["lines"][0]["purchase_quote"]["observed_at"]
    assert any(present._stamp(AT) in row and "Cr/t" in row for row in view.details)
    stock_word = "inconnu" if stock is None else str(stock)
    assert any(f"stock relevé {stock_word} t" in row for row in view.details)
    assert {port.market_id for port in view.ports} == {10, 11}
    assert "quantités et rendement non calculés" in view.groups[4]
    assert not any("mérites" in row or "bénéfice" in row for row in (*view.groups, *view.details))


def test_unknown_current_inputs_do_not_acquire_historical_prices_or_configuration():
    route = seed()
    view = present.present_history_route({}, route)
    assert present._stamp(route.last_sale_at) in view.groups[2]
    assert "en attente de réception" in view.groups[3]
    assert view.ports == ()
    assert any("inconnu Cr/t" in row and "date inconnue" in row for row in view.details)


def test_unavailable_future_configuration_keeps_its_own_refusal_and_never_a_session_label():
    route = seed()
    draft = rare_ship_plan.unavailable_history_draft(
        route, reasons=("rare_role_assignment_unavailable",), source_kind="role"
    )
    view = present.present_history_route({"history_draft": draft, "source_mode": "role"}, route)
    assert "non évaluable" in view.groups[1]
    assert "configuration future" in view.groups[3] and "choix de session" not in view.groups[3]
    assert any("Aucune configuration rare reçue" in row for row in view.details)
    assert view.ports == ()


def test_equal_quotes_are_not_deduplicated_across_different_commodity_members(conn):
    fixture(conn)
    route = seed(keys=("syntheticrare", "anotherrare"))
    packet = {"history_draft": read(conn), "source_mode": "session"}
    second = deepcopy(packet["history_draft"]["lines"][0])
    second["commodity"] = "anotherrare"
    packet["history_draft"]["lines"].append(second)
    packet["history_draft"]["seed"] = route.packet()
    view = present.present_history_route(packet, route)
    purchases = [row for row in view.details if "stock relevé" in row]
    assert len(purchases) == 2 and purchases[0] == purchases[1]
