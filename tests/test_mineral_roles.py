# SPDX-License-Identifier: GPL-3.0-or-later
"""Each mineral site uses its own received role, never the current carrier."""

from dataclasses import replace

import pytest

from emerit import mineral_role_context, mineral_search, mineral_search_reader, ship_role_reader, ship_roles
from emerit.app import mineral_search_view as view
from emerit.i18n import interface
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.test_mineral_search import reference, result, site
from tests.test_mineral_search_reader import STAMP, setup_system
from tests.test_ship_role_reader import MOMENT, _store

RULES = load_rules()


def document(**changes):
    fields = {
        "laser_mining": {"methods": ("laser",), "tools": "laser_medium", "capacity": 90, "reserves": 10},
        "planetary_mining": {"methods": ("planetary",), "vehicle": "mev_rhino", "capacity": 240, "reserves": 40},
    }
    fields.update(changes)
    return replace(
        ship_roles.convert_legacy(),
        roles=tuple(
            ship_roles.RoleConfig(
                key,
                "custom",
                overrides=tuple(
                    (field, ship_roles.EvidenceValue(value, "user", at=STAMP))
                    for field, value in fields.get(key, {}).items()
                ),
            )
            for key in ship_roles.ROLE_KEYS
        ),
    )


def context(conn, settings, doc=None):
    _store(conn, doc or document())
    snapshot = ship_role_reader.load(conn, settings, RULES, MOMENT)
    return mineral_role_context.from_snapshot(snapshot, methods=frozenset({"core"}), capacity=999, rules=RULES)


def test_pending_invalid_and_absent_inputs_are_separate(conn, settings):
    with pytest.raises(mineral_search.SearchFailure, match="roles_pending"):
        mineral_role_context.from_snapshot(None, methods=frozenset({"laser"}), capacity=None, rules=RULES)
    absent = ship_role_reader.load(conn, settings, RULES, MOMENT)
    previous = mineral_role_context.from_snapshot(absent, methods=frozenset({"laser"}), capacity=120, rules=RULES)
    assert previous == mineral_search.Context(frozenset({"laser"}), 120, "setting")
    assert previous.key == mineral_search.Context(frozenset({"laser"}), 120, "setting").key
    with pytest.raises(mineral_search.SearchFailure, match="role_profile_unavailable"):
        mineral_role_context.from_snapshot(absent, methods=None, capacity=None, rules=RULES)
    conn.execute("INSERT INTO meta (key,value) VALUES (?,?)", (ship_role_reader.META_KEY, "{broken"))
    invalid = ship_role_reader.load(conn, settings, RULES, MOMENT)
    with pytest.raises(mineral_search.SearchFailure, match="role_document_unavailable"):
        mineral_role_context.from_snapshot(invalid, methods=frozenset({"laser"}), capacity=999, rules=RULES)


def test_distinct_mining_roles_keep_their_own_usable_holds_and_equipment(conn, settings):
    received = context(conn, settings)
    assert received.methods == {"laser", "planetary"}
    ring, ground = received.for_kind("ring"), received.for_kind("ground")
    assert ring.capacity == 80 and ground.capacity == 200
    assert ring.tools == "laser_medium" and ring.vehicle is None
    assert ground.tools is None and ground.vehicle == "mev_rhino"
    assert ground.vehicle_at == STAMP and ground.rig_limit == RULES.rhino.max_rigs
    assert ring.role_key == "laser_mining" and ground.role_key == "planetary_mining"


def test_ring_and_ground_references_use_only_the_site_role(conn, settings):
    received = context(conn, settings)
    ground = site(kind="ground", name="Center 1", class_key="hmc", methods=frozenset({"planetary"}))
    refs = [reference(), reference(kind="ground", site="Center 1", methods=ground.methods, vehicle="mev_rhino", rigs=4)]
    measured = result([site(), ground], refs, received)
    assert len(measured.comparable) == 2 and all(option.rate == 10 for option in measured.comparable)
    # The parent deliberately carries neither tool nor vehicle; both rates
    # therefore prove that the matching site selected its own child context.
    assert received.tools is None and received.vehicle is None
    changed = context(conn, settings, document(laser_mining={"methods": ("laser",), "tools": "laser_small"}))
    different = result([site(), ground], refs, changed)
    assert [option.site.kind for option in different.comparable] == ["ground"]
    assert different.leads[0].site.kind == "ring"


def test_unknown_methods_keep_geological_leads_without_borrowing_a_rate(conn, settings):
    received = context(conn, settings, document(laser_mining={"methods": None, "tools": "laser_medium"}))
    measured = result([site()], [reference()], received)
    assert not measured.comparable and measured.leads[0].rate is None
    assert measured.leads[0].reasons == ("role_methods_unknown",)


def test_declared_no_methods_is_not_unknown_equipment(conn, settings):
    received = context(conn, settings, document(laser_mining={"methods": ()}, planetary_mining={"methods": ()}))
    assert not received.methods and received.ring_context.methods_known
    with pytest.raises(mineral_search.SearchFailure, match="role_methods_inactive"):
        result([site()], [reference()], received)


@pytest.mark.parametrize("capacity", [None, 0])
def test_reader_does_not_replace_an_explicit_unknown_or_zero_with_carrier_metadata(conn, settings, capacity):
    received = context(
        conn,
        settings,
        document(laser_mining={"methods": ("laser",), "capacity": capacity, "reserves": 0}),
    )
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "999")
    repo.set_meta(conn, repo.TOOLS_META_KEY, "laser_medium")
    repo.set_meta(conn, repo.SHIP_META_KEY, "anaconda")
    conn.execute("COMMIT")
    connection = db.connect_readonly(settings.db_path)
    try:
        measured = mineral_search_reader.read(
            connection, mineral_search.Request("Center", 50, "platinum"), received, RULES, received_at=STAMP
        )
    finally:
        connection.close()
    assert measured.context.key == received.key
    assert measured.context.ring_context.capacity is capacity
    assert measured.context.ring_context.tools is None and measured.context.ring_context.ship is None


def test_an_unrelated_cargo_assignment_does_not_invalidate_a_mineral_result(conn, settings):
    doc = document()
    previous = context(conn, settings, doc)
    assignments = dict(doc.assignments)
    assignments["flood"] = "medium_cargo"
    changed = context(conn, settings, replace(doc, assignments=tuple(assignments.items())))
    assert previous.key == changed.key
    other = context(conn, settings, document(laser_mining={"methods": ("laser",), "tools": "laser_small"}))
    assert previous.key != other.key


def test_role_context_label_qualifies_its_source_and_both_holds(conn, settings):
    measured = result(context=context(conn, settings))
    label = view.context_label(measured, interface())
    assert "Minage en anneau" in label and "Minage planétaire" in label
    assert "80 t" in label and "200 t" in label
    assert "déclarée" in label and "Équipement de référence" in label
