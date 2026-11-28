# SPDX-License-Identifier: GPL-3.0-or-later
"""A hypothetical origin cannot assert the observed ship's initial load."""

import pytest

from emerit import market_selection, rare_remote_search
from emerit.storage import repo
from tests.test_rare_buyer_discovery import POWER
from tests.test_rare_buyer_discovery import buyer_db as buyer_db
from tests.test_rare_catalogue_plan import AT, NOW, RULES, SHIP


def run(conn, address, hypothetical):
    return rare_remote_search.read(
        conn,
        RULES,
        now=NOW,
        power=POWER,
        departure_address=address,
        selected=SHIP,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        hypothetical_departure=hypothetical,
    )


def test_hypothetical_departure_keeps_repeat_but_refuses_initial_load_match(buyer_db):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Synthetic departure", 100, 0, 0, AT)
    ordinary = run(conn, 3, False)["best"]
    hypothetical = run(conn, 3, True)["best"]
    assert ordinary and hypothetical
    assert ordinary["trips"]["first_sale"]["duration_seconds"] is not None
    first = hypothetical["trips"]["first_sale"]
    assert first["duration_seconds"] is None
    assert first["reasons"] == ["departure_load_unqualified"]
    assert hypothetical["trips"]["repeat"] == ordinary["trips"]["repeat"]
    assert hypothetical["forecast"]["rule_projection"] == ordinary["forecast"]["rule_projection"]


def test_same_system_purchase_keeps_the_central_first_sale_branch(buyer_db):
    conn, _ = buyer_db
    ordinary = run(conn, 2, False)["best"]
    hypothetical = run(conn, 2, True)["best"]
    assert ordinary and hypothetical
    assert hypothetical["circuit"]["buy_port"]["system_address"] == 2
    assert hypothetical["trips"]["first_sale"] == ordinary["trips"]["first_sale"]
    assert hypothetical["trips"]["first_sale"]["duration_seconds"] is not None


@pytest.mark.parametrize("mode", [None, 0, 1, "true"])
def test_hypothetical_departure_requires_an_actual_boolean(buyer_db, mode):
    conn, _ = buyer_db
    with pytest.raises(ValueError, match="Invalid hypothetical departure option"):
        run(conn, 1, mode)
