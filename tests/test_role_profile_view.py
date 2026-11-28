# SPDX-License-Identifier: GPL-3.0-or-later
"""Profile provenance and ranking freshness keep current and stored roles apart."""

from dataclasses import replace

import pytest

from emerit import candidates, checks, market_selection, rank_prose, ship_role_reader
from emerit.app import present, ship_role_view
from emerit.i18n import interface
from emerit.rules import load_rules
from tests.test_mineral_roles import document
from tests.test_ship_role_reader import MOMENT, _store


def snapshot(conn, settings, doc=None):
    _store(conn, doc or document())
    return ship_role_reader.load(conn, settings, load_rules(), MOMENT)


def run(fingerprint):
    context = rank_prose.RankProseContext(interface(), "fr")
    return {
        "run_id": 7,
        "generated_at": MOMENT.isoformat(),
        "power": "Synthetic Power",
        "candidate_count": 0,
        "parameters": {
            "activities": [present.MINING_ACTIVITY],
            "mining_methods": [],
            "required_pad": "L",
            "ship_role_fingerprint": fingerprint,
            candidates.TERMS_PARAMETER: "fr",
            rank_prose.PROSE_LANGUAGE_PARAMETER: context.lang.code,
            rank_prose.PROSE_VERSION_PARAMETER: context.version,
            checks.PARAMETER: checks.SIGNATURE,
            market_selection.PARAMETER: "synthetic-selection",
        },
    }


def freshness(data, profile, structured):
    return present.ranking_freshness(
        data,
        MOMENT,
        power="Synthetic Power",
        activities=frozenset({present.MINING_ACTIVITY}),
        methods=frozenset({"core"}),
        pad="S",
        terms_lang="fr",
        selection_stamp="synthetic-selection",
        prose=rank_prose.RankProseContext(interface(), "fr") if structured else None,
        job_state={"available": True, "jobs_enabled": True},
        role_profile=profile,
    )


def test_only_a_genuinely_absent_document_keeps_the_legacy_summary(conn, settings):
    assert present.role_profile(None).status == "pending"
    absent = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    arguments = dict(
        power="Synthetic Power",
        activities=frozenset({present.MINING_ACTIVITY}),
        methods=frozenset({"laser"}),
        capacity=0,
        pad="L",
        reference=None,
        mining_ship={"capacity": 999, "name": "Synthetic Carrier"},
    )
    previous = present.profile_summary(**arguments)
    assert present.profile_summary(**arguments, role_profile=present.role_profile(absent)) == previous
    assert "999" in previous
    pending = present.profile_summary(**arguments, role_profile=present.role_profile(None))
    assert "en préparation" in pending and "999" not in pending
    active = present.profile_summary(**arguments, role_profile=present.role_profile(snapshot(conn, settings)))
    assert "Minage en anneau" in active and "80 t" in active and "200 t" in active
    assert "999" not in active and "Synthetic Carrier" not in active and "pad L" not in active


def test_profile_fingerprint_tracks_only_the_four_consumed_assignments(conn, settings):
    doc = document()
    previous = present.role_profile(snapshot(conn, settings, doc))
    assignments = dict(doc.assignments)
    assignments["rare_goods"] = "medium_cargo"
    changed = present.role_profile(snapshot(conn, settings, replace(doc, assignments=tuple(assignments.items()))))
    assert previous.fingerprint == changed.fingerprint
    assignments["flood"] = "medium_cargo"
    relevant = present.role_profile(snapshot(conn, settings, replace(doc, assignments=tuple(assignments.items()))))
    assert relevant.fingerprint != previous.fingerprint


def test_a_fleet_compared_without_an_assignment_keeps_its_ranking_current(conn, settings):
    from tests.test_fleet_mining_options import three_ships

    three_ships(conn)
    received = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    assert received.document.status == "absent"
    profile = present.role_profile(received)
    assert profile.status == "current" and profile.fingerprint
    assert "3" in dict(profile.by_assignment)["ring_mining"]
    assert ship_role_view.freshness_difference(run(profile.fingerprint)["parameters"], profile) is None
    assert ship_role_view.freshness_difference(run("previous")["parameters"], profile)


@pytest.mark.parametrize(
    ("activities", "owners"),
    [
        (("bounty_hunting",), ()),
        (("power_kills", "commit_crimes"), ()),
        (("sell_mined_resources",), ("ring_mining", "planetary_mining")),
        ((present.TRANSPORT,), ("power_transport",)),
        ((present.FLOOD,), ("flood",)),
        ((present.TRANSPORT, present.FLOOD), ("power_transport", "flood")),
        (("sell_mined_resources", present.TRANSPORT), ("ring_mining", "planetary_mining", "power_transport")),
    ],
)
def test_profile_summary_uses_only_assignments_consumed_by_the_chosen_activities(conn, settings, activities, owners):
    received = present.role_profile(snapshot(conn, settings))
    before = received.fingerprint
    assert {key for key, _text in received.by_assignment} == set(ship_role_view.ASSIGNMENTS)
    summary = present.profile_summary(
        power="Synthetic Power",
        activities=activities,
        methods=(),
        capacity=999,
        pad="L",
        reference=None,
        role_profile=received,
    )
    expected = tuple(dict.fromkeys(text for key, text in received.by_assignment if key in owners))
    for text in expected:
        assert text in summary
    for key, text in received.by_assignment:
        if key not in owners and text not in expected:
            assert text not in summary
    assert received.fingerprint == before
    assert "999" not in summary
    assert ("configurations par activité" in summary) == bool(owners)
    if not owners:
        assert "soute" not in summary and "Minage" not in summary
    if present.TRANSPORT in activities and present.FLOOD in activities:
        assert all(summary.count(text) == 1 for text in expected)


@pytest.mark.parametrize("status", ["pending", "invalid"])
def test_an_activity_without_a_p1_role_does_not_claim_a_pending_ship_configuration(status):
    arguments = dict(power="Synthetic Power", methods=(), capacity=999, pad="L", reference=None)
    profile = ship_role_view.RoleProfile(status)
    only_bounties = present.profile_summary(**arguments, activities=("bounty_hunting",), role_profile=profile)
    assert "configurations" not in only_bounties and "soute" not in only_bounties
    assert "primes" in only_bounties and "Synthetic Power" in only_bounties
    mining = present.profile_summary(**arguments, activities=("sell_mined_resources",), role_profile=profile)
    assert "configurations" in mining and "999" not in mining


@pytest.mark.parametrize("structured", [False, True])
def test_a_received_role_fingerprint_does_not_compare_global_pad_or_methods(structured):
    current = ship_role_view.RoleProfile("current", "received")
    fresh = freshness(run("received"), current, structured)
    assert fresh["tone"] == "muted"
    assert "autres méthodes" not in fresh["text"] and "profil différent" not in fresh["text"]
    changed = freshness(run("old"), current, structured)
    assert changed["tone"] == "warn" and "avant le choix des vaisseaux" in changed["text"]


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("status", ["pending", "invalid"])
def test_pending_and_invalid_roles_qualify_old_rows_but_do_not_invent_a_ranking(structured, status):
    profile = ship_role_view.RoleProfile(status)
    old = freshness(run("old"), profile, structured)
    assert old["tone"] == "warn" and "configurations" in old["text"]
    empty = freshness(None, profile, structured)
    assert "aucun classement" in empty["text"] and "avant le choix" not in empty["text"]


@pytest.mark.parametrize("structured", [False, True])
def test_removing_the_role_document_cannot_make_a_previous_role_ranking_current(structured):
    found = freshness(run("old"), ship_role_view.RoleProfile("absent"), structured)
    assert found["tone"] == "warn" and "avant le choix des vaisseaux" in found["text"]


def test_option_description_uses_its_stored_context_only(conn, settings):
    received = snapshot(conn, settings)
    metadata = candidates._role_metadata(received.context("ring_mining"))
    option = {"role_context": metadata}
    original = present.option_role_text(option)
    assert "Minage en anneau" in original and "80 t" in original
    # A different current role never replaces provenance attached to an old row.
    changed = snapshot(conn, settings, document(laser_mining={"capacity": 500, "reserves": 0}))
    assert present.role_profile(changed).fingerprint != present.role_profile(received).fingerprint
    assert present.option_role_text(option) == original and "500 t" not in original


def test_activity_result_displays_its_own_configuration_in_the_existing_detail(conn, settings):
    received = snapshot(conn, settings)
    metadata = candidates._role_metadata(received.context("ring_mining"))
    activity = {
        "key": present.MINING_ACTIVITY,
        "label": "Synthetic activity",
        "merits_per_hour": 25,
        "confidence": "C",
        "detail": "Synthetic conditional history",
        "role_context": metadata,
    }
    section = present.activities_section({"activity_scores": [activity]})
    table = next(value for kind, value in section.blocks if kind == "table")
    detail = table.rows[0][3]
    assert "Configuration du calcul" in detail and "Minage en anneau" in detail and "80 t" in detail
