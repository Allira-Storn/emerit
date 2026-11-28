# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Captured loop prose preserves measured facts and the exact canonical export."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import i18n, rank_prose, terms, trials
from emerit import mining_loops as loops
from emerit.app import views
from emerit.rules import load_rules


@pytest.fixture(autouse=True)
def isolated_context():
    root = Path(__file__).resolve().parents[1] / "src"
    assert Path(loops.__file__).resolve().is_relative_to(root)
    assert Path(views.__file__).resolve().is_relative_to(root)
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def context(ui, client):
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    return rank_prose.RankProseContext(i18n.lang(ui, strict=True), client)


def loop(**changes):
    sale = loops.Stop("Sale A", 21, 2, "Target", "2026-10-19T12:00:00Z", 60, tons_sold=10, role="sale")
    extra = loops.Stop("Sale B", 22, 2, "Target", "2026-10-19T12:01:00Z", 60, tons_sold=10, role="extra")
    search = loops.Stop("Search", 23, 2, "Target", "2026-10-19T12:02:00Z", 120, market=True, role="search")
    values = dict(
        started_at="2026-10-19T11:00:00Z",
        ended_at="2026-10-19T12:10:00Z",
        first_of_chain=False,
        source=1,
        source_name="Support",
        rings=("Support A Ring",),
        target=2,
        target_name="Target",
        origin=2,
        sessions=(11,),
        tons=20,
        refined={"tritium": 20},
        sold_tons=20,
        merits=120,
        points=30.0,
        effect="acquisition",
        capacity=32,
        ship="Synthetic ship",
        drones=loops.Drones(10, 1, 2, 1, 4, {"iron": 10, "nickel": 20}, 1, 2, 1, 1, 1, -1),
        reconnects=(
            loops.Reconnect("2026-10-19T11:03:00Z", 90, 1, 1),
            loops.Reconnect("2026-10-19T11:04:00Z", 60, 2, -2),
        ),
        phases={
            **dict.fromkeys(loops.PHASES, 0.0),
            "return": 120,
            "mining": 600,
            "between": 60,
            "transit": 150,
            "sale": 120,
            "start": 30,
            "reconnect": 90,
            "search": 120,
        },
        stops=(sale, extra, search),
        sale_stop=sale,
        broken=False,
    )
    values.update(changes)
    return loops.MiningLoop(**values)


def projection(**changes):
    values = dict(
        hold=loops.HoldPlan(32, 2.0, 32, 1, 16.0, 18.0, 8, {"iron": 80}, 4),
        mining_seconds=600,
        trip_seconds=120,
        seconds=720,
        merits=120,
        points=30,
        back_measured=True,
        detour_seconds=0,
    )
    values.update(changes)
    return loops.Projection(**values)


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_complete_phase_and_exclusion_projections_keep_order_and_known_stops(ui, client):
    item, prose = loop(), context(ui, client)
    before, globals_before = deepcopy(item), (i18n.current(), terms.current())
    expected = {
        "fr": (
            "retour à l'anneau 2,0 min, minage 10 min, entre sessions 1,0 min, "
            "trajet jusqu'à la vente 2,5 min, vente 2,0 min (2 escales)",
            "début de partie 0,5 min, reconnexion 1,5 min, recherche des prix 2,0 min (3 marchés)",
        ),
        "en": (
            "return to the ring 2.0 min, mining 10 min, between sessions 1.0 min, "
            "travel to the sale 2.5 min, sale 2.0 min (2 stops)",
            "game session start 0.5 min, reconnection 1.5 min, price search 2.0 min (3 markets)",
        ),
    }[ui]
    assert (loops.phases_text(item, prose_context=prose), loops.excluded_text(item, prose_context=prose)) == expected
    assert item == before and (i18n.current(), terms.current()) == globals_before
    empty = replace(item, phases=dict.fromkeys(loops.PHASES, 0.0))
    assert loops.phases_text(empty, prose_context=prose) == "-"
    assert loops.excluded_text(empty, prose_context=prose) == "-"


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_whole_limpet_account_keeps_explicit_terms_and_source_material_order(ui, client):
    item, prose = loop(), context(ui, client)
    prospector, collector, iron = (
        ("Prospecteur", "Collecteur", "Fer") if client == "fr" else ("Prospector", "Collector", "Iron")
    )
    expected = (
        f"10 en soute au départ, 1 acheté, 2 revendus, 1 synthèse (4 drones, {iron} 10, Nickel 20), "
        f"4 lancés ({prospector} 1, {collector} 2, autres 1), 1 largué"
        " ; soute relue par le jeu : 1 de moins que ce compte (perdus)"
        if ui == "fr"
        else f"10 in the hold at the start, 1 bought, 2 resold, 1 synthesis (4 limpets, {iron} 10, Nickel 20), "
        f"4 launched ({prospector} 1, {collector} 2, other 1), 1 jettisoned"
        "; hold reread by the game: 1 fewer than this count (lost)"
    )
    before = deepcopy(item)
    assert loops.drones_text(item, prose_context=prose) == expected
    assert item == before


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("count", [0, 1, 2])
def test_limpet_grammar_uses_real_zero_one_two_without_changing_guards(ui, count):
    prose = context(ui, "en")
    item = loop(drones=loops.Drones(None, count, count, count, count, {}, count, 0, 0, count, None, 0))
    if ui == "fr":
        prefix = (
            (
                f"{count} acheté{'' if count == 1 else 's'}, "
                f"{count} revendu{'' if count == 1 else 's'}, "
                f"{count} synthèse{'' if count == 1 else 's'} ({count} drone{'' if count == 1 else 's'}), "
            )
            if count
            else ""
        )
        tail = f"{count} lancé{'' if count <= 1 else 's'} (Prospector {count}, Collector 0)"
        if count:
            tail += f", {count} largué{'' if count == 1 else 's'}"
    else:
        prefix = (
            (
                f"{count} bought, {count} resold, {count} {'synthesis' if count == 1 else 'syntheses'} "
                f"({count} {'limpet' if count == 1 else 'limpets'}), "
            )
            if count
            else ""
        )
        tail = f"{count} launched (Prospector {count}, Collector 0)"
        if count:
            tail += f", {count} jettisoned"
    assert loops.drones_text(item, prose_context=prose) == prefix + tail
    if count == 0:
        assert loops.drones_text(replace(item, vehicle=True), prose_context=prose) == (
            "aucun : minage au Rhino" if ui == "fr" else "none: Rhino mining"
        )


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_whole_reconnect_projection_keeps_times_signs_and_flight_window(ui, client):
    item, prose = loop(), context(ui, client)
    collector = "Collecteur" if client == "fr" else "Collector"
    expected = (
        f"reconnexion à 11:03 : temps perdu 1,5 min, {collector} : 1 lancement dans les 5,0 min d'avant "
        "(en vol, choix d'Emerit), soute relue : 1 drone de plus que le compte ; "
        f"reconnexion à 11:04 : temps perdu 1,0 min, {collector} : 2 lancements dans les 5,0 min d'avant "
        "(en vol, choix d'Emerit), soute relue : 2 drones de moins que le compte"
        if ui == "fr"
        else f"reconnection at 11:03: 1.5 min lost, {collector}: 1 launched in the preceding 5.0 min "
        "(in flight, Emerit's assumption), hold reread: 1 more limpet than the count; "
        f"reconnection at 11:04: 1.0 min lost, {collector}: 2 launched in the preceding 5.0 min "
        "(in flight, Emerit's assumption), hold reread: 2 fewer limpets than the count"
    )
    assert loops.reconnect_text(item, 300, prose_context=prose) == expected
    no_flight = replace(item, reconnects=(loops.Reconnect("2026-10-19T11:05:00Z", 0, 0, None),))
    assert loops.reconnect_text(no_flight, 0, prose_context=prose) == (
        "reconnexion à 11:05 : temps perdu 0,0 min" if ui == "fr" else "reconnection at 11:05: 0.0 min lost"
    )
    assert loops.reconnect_text(replace(item, reconnects=()), prose_context=prose) == ""


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_whole_projection_keeps_hold_plan_rate_rounding_and_unknown(ui):
    prose, value = context(ui, "en"), projection()
    assert loops.projection_text(value, prose_context=prose) == (
        "32 drones au départ : 16 t sans synthèse, 18 t avec tes 1 (8 pour la remplir)"
        " ; ≈ 12 min, 150 points/h (600 mérites/h)"
        if ui == "fr"
        else "32 limpets at the start: 16 t without synthesis, 18 t with your 1 (8 to fill it)"
        "; ≈ 12 min, 150 points/h (600 merits/h)"
    )
    assert loops.projection_text(None, prose_context=prose) == "-"
    for count in (0, 1, 2):
        plan = replace(value.hold, drones_per_ton=1.0, start_drones=count)
        expected = (
            f"{count} drone{'s' if count > 1 else ''} {'suffisent' if count > 1 else 'suffit'} pour 32 t ; ≈ 0,0 min"
            if ui == "fr"
            else f"{count} {'limpet is' if count == 1 else 'limpets are'} enough for 32 t; ≈ 0.0 min"
        )
        assert (
            loops.projection_text(replace(value, hold=plan, seconds=0, points=0, merits=0), prose_context=prose)
            == expected
        )


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_stopped_ui_uses_the_received_result_without_another_calculation(monkeypatch, ui):
    prose = context(ui, "en")
    item = loop(vehicle=True, hold_full_at="2026-10-19T11:08:00Z", over_seconds=120, ejected={"tritium": 3})
    found = loops.Stopped(600, 100, 25)

    def forbidden(_loop):
        raise AssertionError("The UI must use the received full-hold result")

    monkeypatch.setattr(loops, "stopped", forbidden)
    assert loops._stopped_ui_text(item, found, prose) == (
        "arrêtée au plein, à 11:08 UTC : ≈ 10 min, 150 points/h (600 mérites/h)"
        " ; au-delà, 2,0 min de minage et 3 t larguées"
        if ui == "fr"
        else "stopped at full hold, at 11:08 UTC: ≈ 10 min, 150 points/h (600 merits/h)"
        "; beyond that, 2.0 min of mining and 3 t jettisoned"
    )
    assert loops._stopped_ui_text(item, None, prose) == "-"
    assert loops._stopped_ui_text(replace(item, hold_full_at=None), found, prose) == "-"


def test_none_retains_the_complete_legacy_synthesis_and_reconnect_phrases():
    i18n.install("en")
    terms.install("en")
    item = loop()
    assert loops.drones_text(item) == (
        "10 en soute au départ, 1 achetés, 2 revendus, 1 synthèse(s) (4 drones, Iron 10, Nickel 20), "
        "4 lancés (Prospector 1, Collector 2, autres 1), 1 largués"
        " ; soute relue par le jeu : 1 de moins que ce compte (perdus)"
    )
    assert loops.reconnect_text(item, 300) == (
        "reconnexion à 11:03 : 1,5 min perdue(s), Collector : 1 lancé(s) dans les 5,0 min d'avant "
        "(en vol, choix d'Emerit), soute relue : 1 drone(s) de plus que le compte ; "
        "reconnexion à 11:04 : 1,0 min perdue(s), Collector : 2 lancé(s) dans les 5,0 min d'avant "
        "(en vol, choix d'Emerit), soute relue : 2 drone(s) de moins que le compte"
    )


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_rows_keep_all_facts_and_the_five_canonical_strings_with_one_projection(monkeypatch, ui, client):
    prose = context(ui, client)
    rules = load_rules()
    ship = loop()
    vehicle = replace(
        ship,
        started_at="2026-10-19T12:00:00Z",
        vehicle=True,
        hold_full_at="2026-10-19T12:08:00Z",
        over_seconds=120,
        ejected={"tritium": 3},
    )
    measured = loops.MiningLoopMeasures(loops=(ship, vehicle))
    before = deepcopy(measured)
    counts = {"project": 0, "stopped": 0}
    original_project, original_stopped = loops.project, loops.stopped

    def project(*args, **kwargs):
        counts["project"] += 1
        return original_project(*args, **kwargs)

    def stopped(*args, **kwargs):
        counts["stopped"] += 1
        return original_stopped(*args, **kwargs)

    monkeypatch.setattr(loops, "project", project)
    monkeypatch.setattr(loops, "stopped", stopped)
    with terms.using(client):
        canonical = loops.rows(measured, rules, limit=0)
    assert counts == {"project": 2, "stopped": 3}
    counts.update(project=0, stopped=0)
    shown = loops.rows(measured, rules, limit=0, prose_context=prose)
    assert counts == {"project": 2, "stopped": 3}
    fields = {"drones_text", "phases_text", "excluded_text", "reconnect_text", "projection_text"}
    for old, new in zip(canonical, shown, strict=True):
        packet = new.pop("_canonical_texts")
        assert set(packet) == fields
        assert packet == {key: old[key] for key in fields}
        assert all(type(value) is str for value in packet.values())
        assert {key: value for key, value in new.items() if key not in fields} == {
            key: value for key, value in old.items() if key not in fields
        }
        assert all(type(new[key]) is str for key in fields)
    assert measured == before
    assert "_canonical_texts" not in json.dumps(canonical)


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_view_exports_canonical_text_but_ui_loops_and_never_leaks_the_companion(monkeypatch, ui, client):
    prose, rules = context(ui, client), load_rules()
    measured = loops.MiningLoopMeasures(loops=(loop(drones=replace(loop().drones, syntheses=15, synthesized=60)),))
    summary = trials.TrialSummary()
    monkeypatch.setattr(trials, "list_sessions", lambda *_a, **_kw: [])
    monkeypatch.setattr(trials, "list_sales", lambda *_a, **_kw: [])
    monkeypatch.setattr(trials, "summarize", lambda *_a, **_kw: summary)
    monkeypatch.setattr(trials, "prediction_ledger", lambda *_a, **_kw: [])
    # These unchanged owners are opaque export inputs, not the loop prose under test.
    monkeypatch.setattr(trials, "render", lambda *_a: "Opaque trial export <&>")
    counts = {"measure": 0, "rows": 0, "project": 0}
    original_rows, original_project = loops.rows, loops.project

    def measure(*_args):
        counts["measure"] += 1
        return measured

    def rows(*args, **kwargs):
        counts["rows"] += 1
        return original_rows(*args, **kwargs)

    def project(*args, **kwargs):
        counts["project"] += 1
        return original_project(*args, **kwargs)

    monkeypatch.setattr(loops, "measure", measure)
    monkeypatch.setattr(loops, "rows", rows)
    monkeypatch.setattr(loops, "project", project)
    with terms.using(client):
        canonical = views.trials_view(None, 1, rules=rules, limit=0)
    assert counts == {"measure": 1, "rows": 1, "project": 1}
    counts.update(measure=0, rows=0, project=0)
    globals_before = i18n.current(), terms.current()
    shown = views.trials_view(None, 1, rules=rules, limit=0, prose=prose)
    assert counts == {"measure": 1, "rows": 1, "project": 1}
    assert shown["text"] == canonical["text"]
    assert "15 synthèse(s) (60 drones" in shown["text"]
    assert "15 synthèse(s)" not in shown["loops"][0]["drones_text"]
    assert {key: value for key, value in shown.items() if key != "loops"} == {
        key: value for key, value in canonical.items() if key != "loops"
    }
    assert "_canonical_texts" not in json.dumps(shown)
    assert (i18n.current(), terms.current()) == globals_before
