"""Exact extraction numerators and explicit uncertainty, without Qt or data files."""

from dataclasses import replace

import pytest

from emerit import sheet
from emerit.app import mineral_search_view as view
from emerit.i18n import interface
from emerit.mineral_search import Context, Reference, Request, SearchFailure, Site, compare
from emerit.rules import load_rules

RULES = load_rules()
STAMP = "2026-10-11T12:00:00Z"
REQUEST = Request("Center", 50, "platinum")
CONTEXT = Context(frozenset({"laser"}), capacity=200, capacity_source="setting", tools="laser_medium")


def site(**changes):
    base = Site(
        1, "Center", 0, "1 a", "ring", "metallic", frozenset({"laser"}), "observed", "historical", STAMP, "synthetic"
    )
    return replace(base, **changes)


def reference(**changes):
    base = Reference(
        1, 1, "1 a", "ring", 10, 3600, "laser_medium", frozenset({"laser"}), "2026-10-11T11:00:00Z", STAMP, True
    )
    return replace(base, **changes)


def result(sites=None, references=None, context=CONTEXT, request=REQUEST):
    return compare(
        request,
        context,
        tuple(sites or [site()]),
        tuple(references or []),
        system_count=3,
        received_at=STAMP,
        data_key="synthetic",
        rules=RULES,
    )


def test_exact_target_numerator_and_weighted_period():
    measured = result(references=[reference(), reference(session_id=2, target_tons=20, duration_s=1800)])
    assert measured.comparable[0].rate == 20
    assert [ref.session_id for ref in measured.comparable[0].references] == [1, 2]
    # No price, merit, market or Powerplay field exists in the comparison contract.
    assert measured.comparable[0].site.system == "Center"


def test_open_projection_with_an_end_timestamp_is_not_a_reference():
    measured = result(references=[reference(complete=False)])
    assert not measured.comparable
    assert measured.leads[0].rate is None
    assert measured.leads[0].reasons == ("no_complete_reference",)


@pytest.mark.parametrize(
    "target,duration", [(True, 3600), (float("nan"), 3600), (10, 0), (10, True), (10, float("inf"))]
)
def test_invalid_measurements_never_turn_into_zero_or_a_rate(target, duration):
    measured = result(references=[reference(target_tons=target, duration_s=duration)])
    assert measured.leads[0].rate is None


def test_capacity_does_not_scale_historical_rate():
    small = result(references=[reference()], context=replace(CONTEXT, capacity=32))
    big = result(references=[reference()], context=replace(CONTEXT, capacity=1000))
    assert small.comparable[0].rate == big.comparable[0].rate == 10


def test_known_zero_needs_explicit_target_intention_not_absent_mineral():
    unknown = result(references=[reference(target_tons=0)])
    assert unknown.leads[0].rate is None
    measured = result(references=[reference(target_tons=0, intent_source="synthetic:target_platinum:complete")])
    assert measured.comparable[0].rate == 0


def test_different_cutting_signature_and_mixed_method_are_not_single_laser_proof():
    measured = result(
        references=[reference(tools="laser_small"), reference(session_id=2, methods=frozenset({"laser", "core"}))]
    )
    assert not measured.comparable
    assert measured.leads[0].rate is None


def test_configured_mixed_tools_keep_their_method_coverage():
    context = replace(CONTEXT, methods=frozenset({"laser", "core"}), tools="laser_medium+core_small")
    option = site(methods=frozenset({"laser", "core"}))
    ref = reference(tools=context.tools, methods=context.methods)
    measured = result([option], [ref], context)
    assert measured.comparable[0].methods == frozenset({"laser", "core"})


def test_unknown_and_compatible_prior_remain_leads_without_a_model():
    options = [
        site(address=3, system="Far", distance=40),
        site(address=2, system="Near", distance=1, availability="possible", exploitation="unknown"),
    ]
    measured = result(options)
    assert [option.site.system for option in measured.leads] == ["Far", "Near"]
    assert all(option.rate is None for option in measured.leads)
    assert not RULES.score.tons_per_hour


def test_no_active_method_refuses_without_changing_context():
    request = replace(REQUEST, method="planetary")
    with pytest.raises(SearchFailure, match="methods_inactive"):
        result(request=request)
    assert CONTEXT.methods == frozenset({"laser"})


@pytest.mark.parametrize("radius", [False, 0, -1, float("inf"), 100001])
def test_radius_rejects_invalid_geometry(radius):
    with pytest.raises(SearchFailure, match="radius_invalid"):
        result(request=replace(REQUEST, radius=radius))


def test_ground_reference_keeps_vehicle_and_actual_rig_count():
    context = Context(frozenset({"planetary"}), vehicle="mev_rhino", rig_limit=6)
    option = site(kind="ground", name="Center 1", class_key="hmc", methods=context.methods)
    ref = reference(
        kind="ground", site="Center 1", tools="mev_rhino", methods=context.methods, vehicle="mev_rhino", rigs=4
    )
    measured = result([option], [ref], context, Request("Center", 50, "iridium"))
    assert measured.comparable[0].rate == 10
    assert measured.comparable[0].references[0].rigs == 4
    unavailable = result(
        [replace(option, availability="possible", exploitation="unknown")],
        [ref],
        context,
        Request("Center", 50, "iridium"),
    )
    assert not unavailable.comparable
    assert unavailable.leads[0].rate is None


def test_all_system_sites_remain_in_detail_including_rejections():
    options = [site(), site(name="1 b", availability="possible"), site(name="2 a", availability="incompatible")]
    measured = result(options, [reference()])
    document = view.detail(measured, 1, interface(), "fr")
    assert len(document.sections) == 3
    assert len(view.table_rows(measured.comparable, interface())) == 1


def test_zero_capacity_and_unknown_source_are_not_a_last_observed_ship_claim():
    measured = result(context=replace(CONTEXT, capacity=0, capacity_source="unknown"))
    label = view.context_label(measured, interface())
    assert "0 t" in label
    assert "source inconnue" in label


def test_system_row_count_and_site_count_are_explicit_and_detail_is_paged():
    options = [site(name=f"{index} a", availability="possible", exploitation="unknown") for index in range(45)]
    measured = result(options)
    rows = view.table_rows(measured.leads, interface())
    assert len(rows) == 1
    assert view.coverage(len(rows), len(measured.leads), interface()) == "1 système · 45 sites"
    first = view.detail(measured, 1, interface(), "fr")
    second = view.detail(measured, 1, interface(), "fr", offset=20)
    assert len(first.sections) == len(second.sections) == 20
    assert first.sections[0].key != second.sections[0].key


def test_rate_is_dated_from_its_reference_not_the_site_scan():
    measured = result([site(observed_at="2026-10-01T00:00:00Z")], [reference()])
    rows = view.table_rows(measured.comparable, interface())
    assert "11/10/2026" in rows[0]["cells"][3][0]
    assert "01/10/2026" not in rows[0]["cells"][3][0]


def test_union_of_configured_minerals_keeps_uranium_and_lithium():
    keys = {key for key, _label in view.minerals(RULES, "fr")}
    assert {"uranium", "lithium"} <= keys


def test_targeted_presence_precedes_distance_without_estimated_speed():
    measured = result(
        [
            site(address=1, system="Near", distance=1, hotspot=None),
            site(address=2, system="Hotspot", distance=40, hotspot=True),
        ]
    )
    assert [option.site.system for option in measured.leads] == ["Hotspot", "Near"]
    assert all(option.rate is None for option in measured.leads)


def test_ground_targeted_proof_is_equal_to_ring_hotspot_and_reserve_has_no_priority():
    context = replace(CONTEXT, methods=frozenset({"laser", "planetary"}))
    options = [
        site(address=1, system="Ring", distance=20, hotspot=True, reserve="pristine"),
        site(address=2, system="Ground", distance=5, kind="ground", class_key="hmc", methods=frozenset({"planetary"})),
    ]
    measured = result(options, context=context)
    assert [option.site.system for option in measured.leads] == ["Ground", "Ring"]
    changed = result([replace(options[0], reserve="depleted"), options[1]], context=context)
    assert [option.site.system for option in changed.leads] == ["Ground", "Ring"]


def test_body_hotspot_is_not_ring_proof_and_empty_scan_is_distinct():
    measured = result(
        [
            site(
                address=1, system="Unassigned", distance=1, hotspot=None, facts=(("body_hotspots_unassigned", STAMP),)
            ),
            site(address=2, system="Own", distance=40, hotspot=True),
            site(address=3, system="Empty", distance=2, hotspot=False),
        ]
    )
    assert [option.site.system for option in measured.leads] == ["Own", "Unassigned", "Empty"]
    empty = view.detail(measured, 3, interface(), "fr")
    unknown = view.detail(measured, 1, interface(), "fr")
    assert "absent du relevé de cet anneau" in sheet.render_text(empty)
    assert "scan propre à l'anneau inconnu" in sheet.render_text(unknown)


def test_summary_plural_and_no_technical_keys_in_player_evidence():
    measured = result(
        [
            site(
                facts=(
                    (
                        "deposit",
                        '{"number":17,"letter":"A","state":"exhausted","latitude":1,"longitude":2,"at":"2026-10-11T12:00:00Z","key":"private-child-key","source":"harvest","first_at":"2026-10-10T12:00:00Z"}',
                    ),
                )
            )
        ],
        [reference()],
    )
    measured = replace(measured, system_count=1)
    text = view.summary(measured, interface(), "fr")
    assert "1 système connu" in text and "1 site avec débit" in text
    detail_text = sheet.render_text(view.detail(measured, 1, interface(), "fr"))
    assert "private-child-key" not in detail_text and "laser_medium" not in detail_text
    assert "ta récolte" in detail_text
    assert "dernière session" in detail_text


def test_missing_duration_and_true_zero_are_separate_player_evidence():
    unknown = result(references=[reference(duration_s=None, complete=False)])
    zero = result(references=[reference(duration_s=0, complete=True)])
    assert "durée inconnue" in sheet.render_text(view.detail(unknown, 1, interface(), "fr"))
    zero_text = sheet.render_text(view.detail(zero, 1, interface(), "fr"))
    assert "durée inconnue" not in zero_text and "0,0 min" in zero_text
    assert not unknown.comparable and not zero.comparable
    assert unknown.leads[0].reasons == ("no_complete_reference",)
