"""Body-level hotspot weighting must not turn an unknown outside rate into zero."""

from __future__ import annotations

from dataclasses import replace

import pytest

from emerit import candidates, i18n, loops, sheet
from emerit.app import present
from tests.test_body_hotspots import _antlia
from tests.test_candidates import NOW, RULES, _ago, _market, _station, _system


def _rules(outside):
    verification = replace(RULES.verification, prior_min_asteroids=200, prospect_min_asteroids=200)
    rules = replace(RULES, verification=verification, frequency={"platinum": {"metallic": 0.103}})
    if outside is not None:
        frequency = dict(rules.frequency)
        frequency["painite"] = {**frequency.get("painite", {}), "metallic": outside}
        rules = replace(rules, frequency=frequency)
    return rules


def _option(conn, settings, rules, path, methods=frozenset({"laser"})):
    if path == "local":
        candidate = candidates.evaluate_one(conn, 3100, "Antlia", settings, rules, now=NOW, methods=methods)
        observation = candidate.evidence["hotspots_by_ring"]["2"]
        assert observation["source"] == "spansh" and observation["observed_at"] == _ago(3)
        return next(option for option in candidate.alternatives if option["commodity"] == "painite")
    place = loops.Place(3100, "Antlia", (0, 0, 0), "Fortified")
    source = candidates._source_evidence(conn, 10.0, place, rules, None)
    observation = source.hotspots_by_ring["2"]
    assert observation["source"] == "spansh" and observation["observed_at"] == _ago(3)
    options, _, _ = candidates._acquisition_options(
        conn,
        candidates._stations(conn, 3200),
        settings,
        rules,
        source,
        NOW,
        None,
        {},
        "Target",
        methods,
        None,
        {},
        None,
    )
    return next(option for option in options if option["commodity"] == "painite")


@pytest.mark.parametrize("path", ["local", "acquisition"])
@pytest.mark.parametrize("outside, expected", [(None, None), (0.0, 0.0175), (0.014, 0.0249)])
def test_mixed_body_requires_known_outside_frequency(conn, settings, path, outside, expected):
    _antlia(conn, "eRingClass_MetalRich")
    _market(conn, 31001, "painite", 200000, 3000, 2)
    _system(conn, 3200, "Target", "Zemina Torval", "Exploited", x=10.0)
    _station(conn, 32001, 3200, "Target Port", "M")
    _market(conn, 32001, "painite", 200000, 3000, 2)
    rules = _rules(outside)
    assert rules.frequency_of("painite", "metallic") == outside
    assert rules.hotspot_prior("metallic", "painite") == 0.037
    option = _option(conn, settings, rules, path)
    assert option["hotspot_share"] == pytest.approx(0.474)
    assert option["prior"] == expected
    if expected is None:
        assert option["prior_index"] is None
    else:
        assert option["prior_index"] == pytest.approx(200000 * expected)
    assert option["site"] == "Antlia 2 A Ring"
    assert option["hotspot"] and option["usable"] and option["method"] == "laser"
    assert option["sell_price"] == 200000 and option["source"] == "ardent"
    assert option["confirmed_at"] == _ago(2)


@pytest.mark.parametrize("path", ["local", "acquisition"])
@pytest.mark.parametrize("outside, expected", [(None, None), (0.0, 0.0), (0.014, 0.014)])
def test_zero_hotspot_class_share_still_requires_outside_frequency(conn, settings, path, outside, expected):
    _antlia(conn, "eRingClass_MetalRich")
    _market(conn, 31001, "painite", 200000, 3000, 2)
    _system(conn, 3200, "Target", "Zemina Torval", "Exploited", x=10.0)
    _station(conn, 32001, 3200, "Target Port", "M")
    _market(conn, 32001, "painite", 200000, 3000, 2)
    rules = _rules(outside)
    mixed = {**rules.hotspot_rings.mixed, "painite": {"metallic": 0, "metal_rich": 200}}
    rules = replace(rules, hotspot_rings=replace(rules.hotspot_rings, mixed=mixed))
    option = _option(conn, settings, rules, path)
    assert option["hotspot_share"] == 0.0
    assert option["prior"] == expected
    if expected is None:
        assert option["prior_index"] is None
    else:
        assert option["prior_index"] == pytest.approx(200000 * expected)


@pytest.mark.parametrize("path", ["local", "acquisition"])
def test_certain_body_location_does_not_require_unknown_outside_frequency(conn, settings, path):
    _antlia(conn, None)
    _market(conn, 31001, "painite", 200000, 3000, 2)
    _system(conn, 3200, "Target", "Zemina Torval", "Exploited", x=10.0)
    _station(conn, 32001, 3200, "Target Port", "M")
    _market(conn, 32001, "painite", 200000, 3000, 2)
    rules = _rules(None)
    assert rules.frequency_of("painite", "metallic") is None
    option = _option(conn, settings, rules, path)
    assert option["hotspot_share"] == 1.0
    assert not option["hotspot_shared"] and option["laser_hotspot_status"] == "unknown"
    assert option["prior"] == 0.037
    assert option["prior_index"] == 7400.0


@pytest.mark.parametrize("path", ["local", "acquisition"])
def test_core_hotspot_keeps_its_separate_price_basis(conn, settings, path):
    _antlia(conn, "eRingClass_MetalRich")
    _market(conn, 31001, "painite", 200000, 3000, 2)
    _system(conn, 3200, "Target", "Zemina Torval", "Exploited", x=10.0)
    _station(conn, 32001, 3200, "Target Port", "M")
    _market(conn, 32001, "painite", 200000, 3000, 2)
    option = _option(conn, settings, _rules(None), path, frozenset({"core"}))
    assert option["hotspot"] and option["method"] == "core"
    assert option["prior"] is None
    assert option["prior_index"] == 200000.0


@pytest.mark.parametrize("terms_code", ["fr", "en"])
@pytest.mark.parametrize("code, observation", [("fr", "14/09, Spansh"), ("en", "14 Sep, Spansh")])
def test_unknown_body_prior_keeps_received_sheet_provenance_and_does_not_invent_tooltip(
    conn, settings, code, observation, terms_code
):
    _antlia(conn, "eRingClass_MetalRich")
    _market(conn, 31001, "painite", 200000, 3000, 2)
    rules = _rules(None)
    candidate = candidates.evaluate_one(
        conn, 3100, "Antlia", settings, rules, now=NOW, methods=frozenset({"laser"}), commodities=frozenset({"painite"})
    )
    assert candidate.best_commodity == "painite" and candidate.best_prior is None
    language = i18n.lang(code, strict=True)
    row = candidate.as_row()
    tip = present.candidate_tooltips(row, rules, NOW, lang=language, terms_code=terms_code)[
        present.COLUMN_INDEX["share"]
    ]
    assert tip is None
    document = sheet.document(
        sheet.build(conn, candidate, NOW, settings=settings, rules=rules),
        settings,
        rules,
        NOW,
        lang=language,
        terms_code=terms_code,
    )
    assert observation in sheet.render_text(document, lang=language)

    # A display model with missing provenance must not fabricate a dated source.
    row["evidence"]["hotspots_by_ring"]["2"].update(observed_at=None, source=None)
    assert (
        present.candidate_tooltips(row, rules, NOW, lang=language, terms_code=terms_code)[present.COLUMN_INDEX["share"]]
        is None
    )


def test_unknown_index_changes_real_order_without_discarding_market_option(conn, settings):
    _antlia(conn, "eRingClass_MetalRich")
    _market(conn, 31001, "painite", 20_000_000, 3000, 2)
    candidate = candidates.evaluate_one(
        conn, 3100, "Antlia", settings, _rules(None), now=NOW, methods=frozenset({"laser"})
    )
    options = [option for option in candidate.alternatives if option["commodity"] in {"painite", "platinum"}]
    assert [option["commodity"] for option in options] == ["platinum", "painite"]
    assert options[0]["prior_index"] == 92941.0
    assert options[1]["prior"] is None and options[1]["prior_index"] is None
    assert options[1]["usable"] and options[1]["sell_price"] == 20_000_000
    assert options[1]["source"] == "ardent" and options[1]["confirmed_at"] == _ago(2)
