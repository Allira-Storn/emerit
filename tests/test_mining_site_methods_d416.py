# SPDX-License-Identifier: GPL-3.0-or-later
"""Method selection and unknown mining sites use synthetic observations."""

from __future__ import annotations

import json
import sqlite3

import pytest

from emerit import candidates, i18n, score, sheet, trials
from emerit.config import Settings
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _market, _ring, _site, _station, _system


def test_site_method_intersects_commodity_class_and_enabled_methods() -> None:
    methods = frozenset({"laser", "core"})
    assert candidates._site_method("painite", "metal_rich", methods, RULES) == "core"
    assert candidates._site_method("painite", "metallic", methods, RULES) == "laser"
    assert candidates._site_method("painite", "metal_rich", frozenset({"laser"}), RULES) is None
    assert candidates._site_method("painite", None, methods, RULES) is None


def test_fallback_ring_uses_its_own_method(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 94001, "Synthetic Ring", "Li Yong-Rui", "Fortified")
    _ring(conn, 94001, "Synthetic Ring", 1, "Synthetic Ring 1", [("Synthetic Ring 1 A Ring", "eRingClass_MetalRich")])
    _station(conn, 940011, 94001, "Synthetic Port", "L")
    _market(conn, 940011, "painite", 115940, 3000, 2)
    result = candidates.evaluate_one(
        conn, 94001, "Synthetic Ring", settings, RULES, now=NOW, methods=frozenset({"laser", "core"})
    )
    option = next(o for o in result.alternatives if o["commodity"] == "painite")
    assert option["method"] == "core"
    assert result.best_method == "core"


def test_missing_ring_keeps_market_fact_without_a_guessed_rate(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 94002, "Synthetic Unknown", "Li Yong-Rui", "Fortified")
    _station(conn, 940021, 94002, "Synthetic Port", "L")
    _market(conn, 940021, "painite", 115940, 3000, 2)
    result = candidates.evaluate_one(
        conn, 94002, "Synthetic Unknown", settings, RULES, now=NOW, methods=frozenset({"laser", "core"})
    )
    option = next(o for o in result.alternatives if o["commodity"] == "painite")
    assert option["market_usable"] and option["method_unknown"] and not option["usable"]
    assert option["sell_price"] == 115940 and option["method"] is None
    assert option["merits_per_hour"] is None and result.merits_per_hour_est is None
    assert result.merit_score["tons_per_hour"]["value"] is None
    assert result.merit_score["penalty"]["value"] is not None
    assert not any("aucun ordre récent" in str(reason) for reason in result.reasons)
    document = sheet.build(conn, result, NOW, settings=settings, rules=RULES)
    rendered = sheet.render(document, settings, RULES, NOW)
    assert "site ou méthode de minage à confirmer" in rendered
    assert "Synthetic Port" in rendered and "115" in rendered
    assert "Aucun ordre d'achat connu ici pour ce qui est présent" not in rendered
    serialized = json.loads(json.dumps(result.as_row()))
    assert serialized["merit_score"]["method_unknown"] is True
    for ui in ("fr", "en"):
        section = sheet._score_section(serialized["merit_score"], lang=i18n.lang(ui))
        opening = str(section.blocks[0][1])
        assert ("site ou méthode" if ui == "fr" else "mining site or method") in opening
        assert "prix retenu" not in opening and "retained price" not in opening
        if ui == "en":
            table = next(payload for kind, payload in section.blocks if kind == "table")
            assert "mining site or method needs confirmation" in str(table.rows)
            assert "site ou méthode de minage à confirmer" not in score.describe(
                serialized["merit_score"], lang=i18n.lang("en")
            )


def test_unknown_res_does_not_prove_all_sites_incompatible(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 94003, "Synthetic Mixed", "Li Yong-Rui", "Fortified")
    _ring(conn, 94003, "Synthetic Mixed", 1, "Synthetic Mixed 1", [("Synthetic Mixed 1 A Ring", "eRingClass_Icy")])
    _site(conn, 94003, "Synthetic Mixed", "Synthetic Mixed 1 A Ring", "res_low")
    _site(conn, 94003, "Synthetic Mixed", "Synthetic Mixed 2 A Ring", "res_high")
    _station(conn, 940031, 94003, "Synthetic Port", "L")
    _market(conn, 940031, "painite", 115940, 3000, 2)
    result = candidates.evaluate_one(
        conn, 94003, "Synthetic Mixed", settings, RULES, now=NOW, methods=frozenset({"laser"})
    )
    option = next(o for o in result.alternatives if o["commodity"] == "painite")
    assert option["method_unknown"] and option["ring_compatible"] is None and option["market_usable"]
    assert option["merits_per_hour"] is None
    assert not any("seules des marchandises incompatibles" in str(reason) for reason in result.reasons)


def test_unknown_belt_is_not_a_possible_planetary_ring(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 94004, "Synthetic Belt", "Li Yong-Rui", "Fortified")
    _ring(conn, 94004, "Synthetic Belt", 1, "Synthetic Belt 1", [("Synthetic Belt 1 A Ring", "eRingClass_Icy")])
    _site(conn, 94004, "Synthetic Belt", "Synthetic Belt 1 A Ring", "res_low")
    _site(conn, 94004, "Synthetic Belt", "Synthetic Belt 2 Belt", "res_high")
    _station(conn, 940041, 94004, "Synthetic Port", "L")
    _market(conn, 940041, "painite", 115940, 3000, 2)
    result = candidates.evaluate_one(
        conn, 94004, "Synthetic Belt", settings, RULES, now=NOW, methods=frozenset({"laser"})
    )
    assert not any(o["commodity"] == "painite" and o.get("method_unknown") for o in result.alternatives)
    assert any(o["commodity"] == "painite" for o in result.evidence["rejected"])


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_hotspot_on_unknown_ring_does_not_borrow_another_rings_method(
    conn: sqlite3.Connection, settings: Settings, ui: str
) -> None:
    _system(conn, 94007, "Synthetic Hotspot", "Li Yong-Rui", "Fortified")
    _ring(
        conn,
        94007,
        "Synthetic Hotspot",
        1,
        "Synthetic Hotspot 1",
        [("Synthetic Hotspot 1 A Ring", "eRingClass_MetalRich")],
    )
    _ring(conn, 94007, "Synthetic Hotspot", 2, "Synthetic Hotspot 2", [("Synthetic Hotspot 2 A Ring", None)])
    repo.upsert_ring_signals(
        conn,
        94007,
        "Synthetic Hotspot",
        2,
        "Synthetic Hotspot 2 A Ring",
        {"painite": 1},
        "2026-09-14T18:00:00Z",
        "synthetic",
    )
    _station(conn, 940071, 94007, "Synthetic Port", "L")
    _market(conn, 940071, "painite", 115940, 3000, 2)
    result = candidates.evaluate_one(
        conn, 94007, "Synthetic Hotspot", settings, RULES, now=NOW, methods=frozenset({"laser"})
    )
    data = sheet.build(conn, result, NOW, settings=settings, rules=RULES)
    candidate = data["candidate"]
    selling = sheet._selling_section(
        data, candidate, candidate["evidence"], "Synthetic Hotspot", NOW, RULES, lang=i18n.lang(ui), terms_code=ui
    )
    tables = [payload for kind, payload in selling.blocks if kind == "table" and payload.key == "selling_commodities"]
    assert tables
    row = next(row for row in tables[0].rows if "Painite" in sheet.plain(row[0]))
    assert "hotspot" in sheet.plain(row[2]).lower()
    assert ("méthode à confirmer" if ui == "fr" else "method needs confirmation") in sheet.plain(row[2])
    assert ("méthode à confirmer" if ui == "fr" else "method needs confirmation") in sheet.plain(row[3])
    hotspot = sheet.plain(row[2]).split(";")[0]
    assert "non activée" not in hotspot and "not enabled" not in hotspot


def test_stale_market_does_not_turn_unknown_method_into_laser_rate(
    conn: sqlite3.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _system(conn, 94005, "Synthetic Stale", "Li Yong-Rui", "Fortified")
    _station(conn, 940051, 94005, "Synthetic Port", "L")
    _market(conn, 940051, "painite", 115940, 3000, 1000)
    calibration = score.Calibration(
        tons_per_hour={"asteroid": 123}, session_samples={"asteroid": RULES.score.min_samples}
    )
    monkeypatch.setattr(candidates.scoring, "calibrate", lambda *args, **kwargs: calibration)
    result = candidates.evaluate_one(
        conn, 94005, "Synthetic Stale", settings, RULES, now=NOW, methods=frozenset({"laser", "core"})
    )
    option = next(o for o in result.alternatives if o["commodity"] == "painite")
    assert option["method_unknown"] and option["market_usable"] and option["old_quote"]
    assert result.merit_score["tons_per_hour"]["value"] is None and result.merits_per_hour_est is None


def test_unqualified_local_core_summary_keeps_history_but_not_its_rate_or_basket() -> None:
    summary = trials.TrialSummary(
        sessions=2,
        tons=1200,
        mining_seconds=3600,
        sales=1,
        sold_tons=50,
        merits=100,
        loop_seconds=3600,
        loop_merits=100,
    )
    calibration = score.Calibration(
        tons_per_hour={"core": 42.0},
        session_samples={"core": RULES.score.min_samples},
        loop_share=0.4,
        loop_samples=4,
        basket_ratio=0.2,
        basket_samples=RULES.score.min_samples,
    )
    flags = dict(local_rate_established=False, loop_established=False, basket_established=False)
    result = score.score_candidate(
        115940, "core", summary, calibration, RULES, score.Context(activity="acquisition"), **flags
    )
    assert result.tons_per_hour.value == 42.0
    assert result.measured is not None and result.measured["sold_tons"] == 50
    assert result.measured["current_rate_attributed"] is False
    assert result.merits_per_hour is None and result.loop_share is None
    assert result.merits_per_hour_mining is not None
    no_basket = score.score_candidate(
        115940,
        "core",
        summary,
        score.Calibration(tons_per_hour={"core": 42.0}, session_samples={"core": RULES.score.min_samples}),
        RULES,
        score.Context(activity="acquisition"),
        **flags,
    )
    assert result.merits_per_ton.value == no_basket.merits_per_ton.value
    for ui in ("fr", "en"):
        language = i18n.lang(ui)
        text = score.describe(result.as_dict(), lang=language)
        section = sheet._score_section(result.as_dict(), lang=language)
        section_text = " ".join(str(payload) for kind, payload in section.blocks if kind in ("strong", "p", "note"))
        assert ("aux prix d'alors" if ui == "fr" else "at the prices at the time") in text
        assert (
            "méthode de ces boucles non établie" if ui == "fr" else "method for these loops not established"
        ) in text
        assert "ton débit et le rendement du système mesurés ici" not in text + section_text
        assert "your mining rate and the system yield measured here" not in text + section_text


def test_no_calibrated_core_rate_does_not_reuse_unqualified_local_rate() -> None:
    summary = trials.TrialSummary(sessions=1, tons=1200, mining_seconds=3600)
    result = score.score_candidate(
        115940,
        "core",
        summary,
        score.Calibration(),
        RULES,
        score.Context(activity="acquisition"),
        local_rate_established=False,
        loop_established=False,
        basket_established=False,
    )
    assert result.tons_per_hour.value != 1200
    assert result.merits_per_hour is None


def test_selected_core_keeps_history_without_borrowing_local_rate(
    conn: sqlite3.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _system(conn, 94006, "Synthetic Core", "Li Yong-Rui", "Fortified")
    _ring(conn, 94006, "Synthetic Core", 1, "Synthetic Core 1", [("Synthetic Core 1 A Ring", "eRingClass_MetalRich")])
    _station(conn, 940061, 94006, "Synthetic Port", "L")
    _market(conn, 940061, "painite", 115940, 3000, 2)
    calibration = score.Calibration(
        tons_per_hour={"core": 42.0},
        session_samples={"core": RULES.score.min_samples},
        loop_share=0.5,
        loop_samples=5,
    )
    summary = trials.TrialSummary(
        sessions=2,
        tons=1200,
        mining_seconds=3600,
        sales=1,
        sold_tons=50,
        loop_seconds=3600,
        loop_merits=100,
    )
    monkeypatch.setattr(candidates.scoring, "calibrate", lambda *args, **kwargs: calibration)
    monkeypatch.setattr(candidates, "_focused_summary", lambda *args, **kwargs: summary)
    result = candidates.evaluate_one(
        conn, 94006, "Synthetic Core", settings, RULES, now=NOW, methods=frozenset({"laser", "core"})
    )
    assert result.best_method == "core"
    assert result.merit_score["tons_per_hour"]["value"] == 42.0
    assert result.merit_score["measured"]["current_rate_attributed"] is False
    assert result.merit_score["loop_share"] is None and result.merits_per_hour_est is None
    assert result.alternatives[0]["merits_per_hour"] is None


def test_core_acquisition_does_not_assume_a_filled_hold_or_unqualified_limpets() -> None:
    # Without a method-qualified loop the function must not access the trip or
    # limpet measurements, even when a core extraction rate is available.
    assert candidates.acquisition_loop(42.0, 100, None, None, None, None, method="core") is None


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_core_prospect_renders_counts_without_fragment_percentage(ui: str) -> None:
    option = {
        "commodity": "painite",
        "sell_price": 115940,
        "station": "Synthetic Port",
        "demand": 3000,
        "usable": True,
        "method": "core",
        "observed_at": "2026-09-14T18:00:00Z",
        "prospect": {"method": "core", "hits": 2, "asteroids": 10, "mean": None},
    }
    line = sheet._option_line(option, NOW, "Synthetic", lang=i18n.lang(ui), terms_code=ui)
    assert (
        "cœurs relevés : 2/10 prospections" if ui == "fr" else "cores recorded in 2 of 10 prospecting events"
    ) in line
    assert "%" not in line
    assert "asteroid" not in line and "astéroïde" not in line


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_unknown_market_quote_retains_station_price_and_unknown_age(ui: str) -> None:
    option = {
        "commodity": "painite",
        "station": "Synthetic Port",
        "sell_price": 115940,
        "method_unknown": True,
        "market_usable": False,
    }
    evidence = {"alternatives": [option], "stations": [{"station_name": "Synthetic Port"}]}
    section = sheet._selling_section({}, {}, evidence, "Synthetic", NOW, RULES, lang=i18n.lang(ui), terms_code=ui)
    text = " ".join(sheet.plain(payload) for kind, payload in section.blocks if kind in ("p", "strong", "note"))
    assert "Synthetic Port" in text and ("115,940" if ui == "en" else "115") in text
    assert ("unknown date" if ui == "en" else "date inconnue") in text
    assert ("outside evaluation criteria" if ui == "en" else "hors critères") in text
    assert "Aucun ordre d'achat connu" not in text and "No known purchase order" not in text
