# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Écran Destinations, « Destinations : filtres » (proposition, section 4.4) : zone A « Ce que j'évalue » (résumé,
encart « Modifier ▾ » et « Appliquer », fraîcheur du classement, « Recalculer ») et règle du pad (contradiction 2 du
contrôle, tranchée : un filtre d'affichage ne change jamais un calcul) ; « Ce que j'affiche » : filtres rapides dont
la recherche et l'activité en tête, panneau des filtres avancés, puces (contradiction 4), pied de table, filtres du
minage masqués sans minage, états vides, et les filtres mémorisés d'avant relus avec les mêmes effets."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import terms
from emerit.app import present
from emerit.config import Settings
from emerit.powerplay import iso_utc

MOMENT = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
MINING = "sell_mined_resources"


def _run(hours: float, **parameters: Any) -> dict[str, Any]:
    return {
        "run_id": 7,
        "generated_at": iso_utc(MOMENT - timedelta(hours=hours)),
        "power": parameters.pop("power", "Arissa Lavigny-Duval"),
        "candidate_count": 12671,
        "parameters": {
            "activities": [MINING, "bounty_hunting"],
            "mining_methods": ["laser"],
            "required_pad": "M",
            **parameters,
        },
    }


def _fresh(run: dict[str, Any] | None, **kwargs: Any) -> dict[str, str]:
    values: dict[str, Any] = {
        "power": "Arissa Lavigny-Duval",
        "activities": frozenset({MINING, "bounty_hunting"}),
        "methods": frozenset({"laser"}),
        "pad": "M",
    }
    values.update(kwargs)
    return present.ranking_freshness(run, MOMENT, **values)


def test_the_summary_says_what_the_ranking_computes() -> None:
    """Une ligne en lecture : puissance, pad du vaisseau, soute (minage pratiqué seulement), départ, puis les
    activités pratiquées (le minage avec ses méthodes) : la liste longue en dernier, c'est elle que la coupure entame.
    Un départ sans coordonnées, ou aucun départ, se dit à part, en avertissement."""
    chosen = {"reference": None, "power": "Arissa Lavigny-Duval", "pad": "M", "capacity": 192}
    known = {"name": "Beta Pictoris", "mode": "choisi", "known": True}
    text = present.profile_summary(
        activities=frozenset({"bounty_hunting", MINING, "power_kills"}),
        methods=frozenset({"core", "laser", "planetary"}),
        **{**chosen, "reference": known},
    )
    assert text == (
        "Pour Arissa Lavigny-Duval · pad M · soute 192 t · distances depuis Beta Pictoris (choisi)"
        " · minage (laser, cœur, planétaire/Rhino), primes, vaisseaux de puissance"
    )  # jamais « planétaire (Rhino)) », deux parenthèses imbriquées
    assert present.reference_warning(known, ranked=True) == ""
    hunting = present.profile_summary(
        activities=frozenset({"bounty_hunting"}), methods=frozenset({"laser"}), **{**chosen, "capacity": 0}
    )
    assert hunting == "Pour Arissa Lavigny-Duval · pad M · primes"  # ni méthodes ni soute sans minage ; le pad reste
    unknown = {"name": "Kamadhenu", "mode": "profil", "known": False}
    lost = present.profile_summary(
        activities=frozenset({MINING}), methods=frozenset({"laser"}), **{**chosen, "capacity": 0, "reference": unknown}
    )
    assert lost == "Pour Arissa Lavigny-Duval · pad M · soute du vaisseau actuel · minage (laser)"
    assert present.reference_warning(unknown, ranked=True) == (
        "⚠ coordonnées de Kamadhenu (profil) inconnues : distances du dernier classement"
    )
    assert present.reference_warning(unknown, ranked=False).endswith(" : distances inconnues")
    # premier lancement, accueil reporté : ni puissance ni départ ; rien d'un nom vide ni d'une « dernière table »
    nobody = {"name": "", "mode": "profil", "known": False}
    assert present.profile_summary(
        activities=frozenset({"bounty_hunting"}), methods=frozenset(), **{**chosen, "power": "", "reference": nobody}
    ).startswith("puissance à choisir · pad M")
    assert present.reference_warning(nobody, ranked=False) == (
        "⚠ point de départ inconnu : choisis ta puissance ou ton point de départ (« Modifier ▾ »)"
    )


def test_the_freshness_pill_warns_when_old_or_computed_with_something_else() -> None:
    """Neutre sous 24 h ; en avertissement au-delà, ou quand le classement a été calculé pour une autre puissance, avec
    d'autres activités, d'autres méthodes de minage ou un autre pad que ce que tu évalues."""
    fresh = _fresh(_run(3))
    assert fresh["text"] == "classement calculé il y a 3 h" and fresh["tone"] == "muted"
    assert "12 671 systèmes : minage (laser), primes" in fresh["tip"] and "calcul local" in fresh["tip"]
    old = _fresh(_run(43))
    assert old["text"] == "⚠ classement calculé il y a 43 h" and old["tone"] == "warn"
    assert "Plus de 24 h" in old["tip"]
    assert _fresh(_run(100))["text"] == "⚠ classement calculé il y a 4 j"
    assert _fresh(_run(0.2))["text"] == "classement calculé il y a 12 min"
    other = _fresh(_run(3), activities=frozenset({"bounty_hunting"}))
    assert other["text"] == "⚠ classement calculé il y a 3 h avec d'autres activités" and other["tone"] == "warn"
    assert "Activités du classement : minage (laser), primes ; les tiennes : primes." in other["tip"]
    methods = _fresh(_run(3), methods=frozenset({"laser", "core"}))
    assert methods["text"] == "⚠ classement calculé il y a 3 h avec d'autres méthodes de minage"
    # sans minage pratiqué, les méthodes ne comptent pas
    assert (
        _fresh(
            _run(3, activities=["bounty_hunting"]),
            activities=frozenset({"bounty_hunting"}),
            methods=frozenset({"core"}),
        )["tone"]
        == "muted"
    )
    power = _fresh(_run(3, power="Zemina Torval"))
    assert power["text"] == "⚠ classement calculé il y a 3 h pour Zemina Torval"
    pad = _fresh(_run(3), pad="L")
    assert pad["text"] == "⚠ classement calculé il y a 3 h pour un pad M"
    assert "Pad du classement : M ; celui de ton vaisseau : L." in pad["tip"]
    # une table d'avant la tranche, sans ces paramètres : rien n'est affirmé
    bare = _run(3)
    bare["parameters"] = {"trigger": "test"}
    assert _fresh(bare)["tone"] == "muted" and "12 671 systèmes.\n" in _fresh(bare)["tip"]
    running = _fresh(_run(3), running=True)
    assert running["text"] == "classement calculé il y a 3 h · recalcul en cours…"
    assert _fresh(None)["text"] == "aucun classement calculé"
    assert _fresh(None, running=True)["text"] == "premier classement en calcul…"
    failed = _fresh(_run(3), error="base verrouillée")
    assert failed["text"] == "⚠ classement impossible : base verrouillée" and failed["tone"] == "warn"
    # tâches automatiques coupées : l'infobulle ne promet pas un « Recalculer » qui ne peut rien
    off = _fresh(_run(3), jobs=False)
    assert "Recalculer" not in off["tip"] and off["tip"].endswith(present.JOBS_OFF_TEXT)


def test_the_profile_changes_in_one_write_and_one_recompute(settings: Settings) -> None:
    """« Appliquer » : tout ce qui a changé part d'un bloc, une écriture et une demande de recalcul (plus une des
    tables dérivées quand la puissance change) ; un refus ne change rien ; le pad de ton vaisseau est mémorisé et relu
    au lancement suivant."""
    from emerit.app.engine import AppEngine
    from emerit.collector import prepare_database

    prepare_database(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    asked: list[tuple[str, str]] = []
    engine._request_safely = lambda name, trigger, delay=None: asked.append((name, trigger))  # type: ignore[method-assign]
    writes: list[str] = []
    original = engine._write

    def counted(label: str, write: Any, after: Any = None) -> None:
        writes.append(label)
        original(label, write, after)

    engine._write = counted  # type: ignore[method-assign]
    result = engine.set_profile(
        power="Edmund Mahon",
        activities={MINING, "bounty_hunting", "power_kills"},
        methods={"laser", "core"},
        capacity=200,
        pad="L",
        reference="",
    )
    assert result["changed"] == ["activities", "capacity", "methods", "pad", "power"]
    assert writes == ["profil"] and asked == [
        ("role_context", "profil"),
        ("derive", "puissance"),
        ("candidates", "profil"),
    ]
    assert engine.power == "Edmund Mahon" and engine.settings.required_pad == "L" and engine.mining_capacity == 200
    assert engine.live.settings.required_pad == "L"
    assert engine.ui_state("required_pad") == "L" and engine.ui_state("mining_capacity") == "200"
    assert engine.ui_state("mining_methods") == "laser,core" and engine.ui_state("power") == "Edmund Mahon"
    # un refus avant toute écriture : rien ne change, rien ne part
    writes.clear()
    asked.clear()
    with pytest.raises(ValueError):
        engine.set_profile(pad="S", reference="Nulle Part")
    with pytest.raises(ValueError):
        engine.set_profile(activities=set())
    with pytest.raises(ValueError):
        engine.set_profile(pad="XL")
    assert engine.settings.required_pad == "L" and writes == [] and asked == []
    assert engine.set_profile(pad="L", capacity=200)["changed"] == [] and writes == []
    second = AppEngine(settings, enable_journal=False, enable_eddn=False)
    second.start()
    try:
        assert second.settings.required_pad == "L" and second.live.settings.required_pad == "L"
        assert second.mining_capacity == 200 and second.power == "Edmund Mahon"
    finally:
        second.stop()


def test_a_pad_filter_never_changes_the_sheet_or_the_evaluation(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contradiction 2, tranchée : le filtre « pad » des Destinations masque des lignes de la table, sans rien changer à
    l'évaluation ni à la fiche d'un système, qui suivent le pad de ton vaisseau (« Ce que j'évalue ») et le disent ;
    changer ce pad-là, lui, change la fiche."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.storage import db, repo
    from tests.test_candidates import NOW, _ago, _market, _ring, _station, _system

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    rows = _store_destinations(settings)[:3]
    conn = db.connect(settings.db_path)
    _system(conn, 2600, "Fourni", "Li Yong-Rui", "Fortified", 25.0)
    _ring(conn, 2600, "Fourni", 5, "Fourni 2", [("Fourni 2 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, 2600, "Fourni", 6, "Fourni 2 A Ring", {"bromellite": 1}, _ago(3), "eddn")
    for index, pad in enumerate(("L", "L", "M", "S"), start=1):
        _station(conn, 26000 + index, 2600, f"Poste {index}", pad)
        _market(conn, 26000 + index, "bromellite", 80000 - index * 500, 3000, 2)
    conn.commit()
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    _publish_synthetic_ranking(engine, monkeypatch, rows)
    window = MainWindow(engine, settings)
    try:
        window.here.follow_current = False
        window.here.followed = (2600, "Fourni")
        window.refresh_candidates()

        def sheet_now() -> dict[str, Any]:
            return window.here._compute_guide(window.here._guide_key())

        def names() -> list[str]:
            return [row["system_name"] for row in window.visible_rows]

        before = sheet_now()
        assert names() == ["Alpha", "Beta", "Gamma"]
        assert "Pad de ton vaisseau : M (ton profil)." in before["facets_html"]["mining"]
        assert "1 acheteur au pad trop petit pour ton vaisseau (pad ≥ M, ton profil)" in before["facets_html"]["mining"]
        window.pad_filter.setCurrentIndex(window.pad_filter.findText("L"))
        assert names() == ["Alpha"]  # le filtre masque des lignes : Beta (M) et Gamma (sans station) sortent
        after = sheet_now()
        assert after["facets_html"]["mining"] == before["facets_html"]["mining"]  # la fiche ne bouge pas
        for key in ("status", "merits_per_hour_est", "best_station", "best_station_pad", "best_sell_price"):
            assert after["candidate"].get(key) == before["candidate"].get(key), key  # l'évaluation non plus
        assert after["banner"] == before["banner"]
        # le pad de ton vaisseau, lui, est un réglage de ce que tu évalues : la fiche le suit et le dit
        window.open_profile_editor()
        editor = window.profile_editor
        editor.pad_box.setCurrentIndex(editor.pad_box.findData("L"))
        editor.apply()
        assert engine.settings.required_pad == "L" and "pad L" in window.profile_summary.text()
        larger = sheet_now()
        assert "Pad de ton vaisseau : L (ton profil)." in larger["facets_html"]["mining"]
        assert (
            "2 acheteurs au pad trop petit pour ton vaisseau (pad ≥ L, ton profil)" in larger["facets_html"]["mining"]
        )
    finally:
        _close(app, engine, window)


def test_the_editor_applies_everything_at_once_and_says_why_it_refuses(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """« Modifier ▾ » ouvre l'encart rempli de ce que le moteur évalue ; rien ne part avant « Appliquer », qui ne
    fait qu'un enregistrement pour tous les changements ; un départ inconnu est refusé dans l'encart, qui reste ouvert ;
    fermer l'encart oublie ce qui n'a pas été appliqué."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit import fleet, ship_role_reader
    from emerit.app import engine as engine_module
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.storage import db
    from tests.test_app_qt import _store_candidates
    from tests.test_candidates import NOW
    from tests.test_fleet import add

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _store_candidates(settings)
    connection = db.connect(settings.db_path)
    try:
        add(
            connection,
            [
                ("LoadGame", {"FID": "F_PART04_SYNTHETIC"}),
                ("GameModeChange", {"GameMode": "MainGame"}),
                ("StoredShips", {"ShipsHere": [], "ShipsRemote": []}),
            ],
            fid="F_PART04_SYNTHETIC",
            file="Journal.part19.synthetic.01.log",
            start=-60,
        )
        native = fleet.load(connection, engine_module.load_rules(), NOW)
        assert native["status"] == "received"
        assert not native["ships"] and native["ship_count"] == 0
        assert ship_role_reader.read_document(connection).status == "absent"
    finally:
        connection.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    calls: list[dict[str, Any]] = []
    original = engine.set_profile

    def recorded(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return original(**kwargs)

    engine.set_profile = recorded  # type: ignore[method-assign]
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    window = MainWindow(engine, settings)
    try:
        editor = window.profile_editor
        assert window.profile_button.text() == "Modifier ▾" and not editor.isVisible()
        assert window.freshness.text() == "aucun classement calculé"  # rien de relu encore
        window.refresh_candidates()
        assert window.freshness.text() == "Classement indisponible"  # legacy run lacks received provenance
        assert window.visible_rows == []
        window.open_profile_editor()
        assert editor.isVisible()
        assert {k for k, box in editor.activity_boxes.items() if box.isChecked()} == engine.activities
        assert editor.pad_box.currentData() == "M" and editor.reference_edit.text() == ""
        for key in ("power_kills", "holoscreen_hacking", "scan_datalinks"):
            editor.activity_boxes[key].setChecked(True)
        editor.method_boxes["core"].setChecked(True)
        editor.capacity_box.setValue(256)
        assert calls == []  # chaque case ne relance rien
        editor.apply()
        assert len(calls) == 1 and not editor.isVisible()
        assert engine.mining_capacity == 256 and "core" in engine.mining_methods
        assert "holoscreen_hacking" in engine.activities
        summary = window.profile_summary.text()
        assert "configurations de vaisseaux en préparation" in summary and "holo-écrans" in summary
        engine._job_role_context()
        window._show_profile()
        context = engine.role_snapshot().context("ring_mining")
        assert context is not None
        assert ship_role_reader.effective_capacity(context) == 256
        assert ship_role_reader.effective_methods(context, engine.rules) == frozenset({"laser", "core"})
        assert context.role.field("pad").value == "M"
        summary = window.profile_summary.text()
        assert present.role_profile(engine.role_snapshot()).status == "current"
        assert "configurations par activité" in summary and "256 t" in summary and "holo-écrans" in summary
        # un départ inconnu : refusé, dit dans l'encart, qui reste ouvert ; rien n'a changé
        window.open_profile_editor()
        editor.reference_edit.setText("Nulle Part")
        editor.apply()
        assert editor.isVisible() and "inconnu" in editor.message.text()
        assert engine.reference_info()["mode"] == "profil"
        # fermer sans appliquer oublie les changements : l'encart se relit à l'ouverture
        editor.activity_boxes["power_kills"].setChecked(False)
        editor.cancel()
        window.open_profile_editor()
        assert editor.activity_boxes["power_kills"].isChecked() and editor.reference_edit.text() == ""
        editor.hide()
        # A local request is visible before the scheduler actually starts the job.
        requested: list[str] = []
        engine._register_jobs()
        native_request = engine.request

        def recorded_request(name: str, **kwargs: Any) -> None:
            requested.append(name)
            native_request(name, **kwargs)

        engine.request = recorded_request  # type: ignore[method-assign]
        window._show_freshness()
        assert window.recompute_button.isHidden()
        window.recompute_button.click()
        assert not requested
        assert engine.ranking_job_state()["due_at"] is not None
        assert not engine.ranking_job_state()["running"]
        assert window.destinations_empty.view["kind"] == "ranking_unavailable"
        assert "recalcul demandé" in window.freshness.text()
        window.on_engine_event("job", {"name": "candidates", "label": "table", "running": False, "status": "ok"})
        assert "recalcul en cours" not in window.freshness.text()
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.stop_views()
        window.quitting = True
        window.close()
        engine.stop()
        window.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        app.processEvents()


# --- « Ce que j'affiche » : filtres rapides, panneau avancé, puces, pied de table, états vides --------------------------

OLD_FIELDS = tuple(name for name in present.CandidateFilter().as_dict() if name not in ("search", "doing"))
OLD_MINING = ("commodity", "site", "hotspot", "overlap", "vulnerable", "price_min", "price_max", "demand_min")
OLD_MINING += ("pad_min", "method")


def _store_destinations(settings: Settings) -> list[Any]:
    """Six destinations en base, assez variées pour que chaque filtre fasse une différence : Alpha, Beta, Gamma,
    Delta (écartée), Epsilon (à 700 AL, de ta puissance), Zeta (holo-écrans en tête)."""
    from emerit import market_selection
    from emerit.candidates import Candidate, store
    from emerit.storage import db, schema

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)

    def scores(**values: float) -> list[dict[str, Any]]:
        return [{"key": key, "label": key, "merits_per_hour": value} for key, value in values.items()]

    rows = [
        Candidate(
            system_address=2,
            system_name="Alpha",
            status="recommandable",
            controlling_power="Edmund Mahon",
            powerplay_state="Stronghold",
            res_level="res_hazardous",
            res_source="drop",
            best_commodity="lowtemperaturediamond",
            best_sell_price=300,
            best_demand=2000,
            best_station="Alpha Hub",
            best_station_pad="L",
            best_price_observed_at="2026-09-14T10:00:00Z",
            distance_ly=5.0,
            carrier_status="absent",
            ring_classes=["icy"],
            best_prior=0.3,
            merits_per_hour_est=4000.0,
            score_confidence="B",
            best_method="core",
            pp_activity="undermining",
            ssp="high",
            bfp="standard",
            frontline_distance_ly=40.0,
            population=100_000,
            merits_per_ton=5.0,
            best_activity=MINING,
            activity_scores=scores(sell_mined_resources=4000.0, bounty_hunting=1200.0),
        ),
        Candidate(
            system_address=1,
            system_name="Beta",
            status="à vérifier",
            controlling_power="Zemina Torval",
            powerplay_state="Fortified",
            res_level="res_high",
            best_commodity="platinum",
            best_sell_price=100,
            best_demand=500,
            best_station="Beta Port",
            best_station_pad="M",
            best_price_observed_at="2026-09-15T10:00:00Z",
            distance_ly=10.0,
            carrier_status="sans objet",
            ring_classes=["metallic"],
            best_share=0.1,
            merits_per_hour_est=900.0,
            score_confidence="C",
            best_method="laser",
            pp_activity="undermining",
            frontline_distance_ly=12.0,
            population=4_000_000,
            faction_state="Boom",
            vulnerability=1.5,
            alternatives=[{"commodity": "osmium", "station": "Kepler Relay", "dist_ls": 90.0}],
            best_activity=MINING,
            activity_scores=scores(sell_mined_resources=900.0, bounty_hunting=600.0),
        ),
        Candidate(
            system_address=3,
            system_name="Gamma",
            status="à vérifier",
            controlling_power="Edmund Mahon",
            powerplay_state="Exploited",
            carrier_status="présent",
            site_kind="body",
            site_label="2 a (roch)",
            best_method="planetary",
            pp_activity="acquisition",
            locations_seen=3,
            distance_ly=30.0,
            best_activity="bounty_hunting",
            merits_per_hour_est=800.0,
            activity_scores=scores(bounty_hunting=800.0),
        ),
        Candidate(system_address=4, system_name="Delta", status="exclu", controlling_power="Arissa Lavigny-Duval"),
        Candidate(
            system_address=5,
            system_name="Epsilon",
            status="recommandable",
            controlling_power="Arissa Lavigny-Duval",
            powerplay_state="Fortified",
            pp_activity="reinforcement",
            res_level="res_low",
            best_commodity="platinum",
            best_sell_price=250,
            best_station="Epsilon Dock",
            best_station_pad="L",
            distance_ly=700.0,
            best_activity="bounty_hunting",
            merits_per_hour_est=2000.0,
            activity_scores=scores(bounty_hunting=2000.0),
        ),
        Candidate(
            system_address=6,
            system_name="Zeta",
            status="à vérifier",
            controlling_power="Li Yong-Rui",
            powerplay_state="Exploited",
            pp_activity="undermining",
            best_commodity="platinum",
            best_sell_price=150,
            best_demand=3000,
            best_station="Zeta Market",
            best_station_pad="S",
            best_price_observed_at="2026-09-15T06:00:00Z",
            distance_ly=50.0,
            ssp="very_high",
            bfp="very_high",
            frontline_distance_ly=90.0,
            population=2_000_000_000,
            best_activity="holoscreen_hacking",
            merits_per_hour_est=1700.0,
            activity_scores=scores(holoscreen_hacking=1700.0, bounty_hunting=500.0),
        ),
    ]
    store(conn, settings, rows, {"trigger": "test"}, expected_selection_stamp=market_selection.load(conn).stamp)
    conn.close()
    return rows


def _publish_synthetic_ranking(engine: Any, monkeypatch: pytest.MonkeyPatch, rows: list[Any]) -> None:
    """Receive fixed synthetic evaluator output through the real Engine ranking pipeline.

    This tests UI filtering of controlled rows, not the mining/score evaluator.
    Role and market stamps are received from the actual calculation inputs.
    """
    import copy

    from emerit import candidates

    def generate(connection: Any, _settings: Any, _rules: Any, **kwargs: Any) -> list[Any]:
        result = copy.deepcopy(rows)
        selection, roles = kwargs["selection"], kwargs["role_snapshot"]
        fingerprint = candidates.ranking_role_fingerprint(roles)
        for candidate in result:
            candidate.evidence["market_selection"] = selection.facts(connection, candidate.system_address)
            if fingerprint is None:
                candidate.evidence.pop("role_fingerprint", None)
            else:
                candidate.evidence["role_fingerprint"] = fingerprint
        return result

    monkeypatch.setattr(candidates, "generate_messages", generate)
    engine._job_role_context()
    engine._job_candidates()
    publication = engine._ranking_publication
    assert publication is not None and publication.current and publication.proof.count == len(rows)
    assert engine.ranking_still_current(engine.ranking_epoch())


def _old_window_filter(stored: dict[str, Any], power: str, *, mining: bool) -> present.CandidateFilter:
    """Ce que l'ancienne fenêtre filtrait pour un filtre mémorisé (valeurs choisies stables dans ses contrôles) : le
    filtre d'avant (sans recherche ni activité en tête, lettres de vérification telles quelles), « toutes sauf la
    mienne » rapporté à ta puissance, et sans minage les filtres du minage vidés."""
    values = {name: stored.get(name, getattr(present.CandidateFilter(), name)) for name in OLD_FIELDS}
    if values.get("power_not"):
        values["power_not"] = power
    if not mining:
        default = present.CandidateFilter()
        values.update({name: getattr(default, name) for name in OLD_MINING})
    spec = present.CandidateFilter(**values)
    return replace(spec, verif=str(stored.get("verif") or ""))  # sans la mise en ordre d'aujourd'hui


OLD_STORED: list[dict[str, Any]] = [
    # la forme complète d'avant la tranche (sans « search » ni « doing ») : le filtre par défaut de la fenêtre
    {name: value for name, value in present.UI_DEFAULT_FILTER.as_dict().items() if name in OLD_FIELDS},
    {"commodity": "platine", "max_distance": 60.0, "verif": "t "},  # lettre en minuscule, espace
    {"commodity": "platine", "price_min": 120, "max_distance": 60.0},
    {"power_not": "Zemina Torval", "hide_excluded": False, "state": "Fortified"},
    {"res": "any", "pad_min": "L", "carrier": "non présent"},
    {"activity": "undermining", "max_front": 50.0, "ssp_max": "high", "bfp_max": "standard", "bgs_state": "Boom"},
    {"vulnerable": True, "hide_excluded": False},
    {"status": "à vérifier", "method": "planetary", "hotspot": "", "max_population": 5_000_000},
    {"max_age_hours": 100000.0, "demand_min": 1000, "price_max": 200, "verif": "X", "bogus": 1},  # lettre inconnue
    {"verif": "c", "max_distance": 20.0, "overlap": False},
    {"site": "roch", "hide_excluded": False},
]


# ce que l'ANCIENNE fenêtre laisse passer pour chaque filtre d'OLD_STORED, sur `_store_destinations`, minage pratiqué
# puis non : calculé une fois avec le code d'avant la tranche (paquet reconstitué par la relecture de non-perte, le
# 29/09/2026) et figé ici, pour que l'équivalence ne repose pas sur la seule réimplémentation `_old_window_filter`
OLD_ROWS_MINING = [
    ["Alpha", "Beta", "Gamma", "Zeta"],
    ["Beta"],
    ["Zeta"],
    ["Beta"],
    ["Alpha", "Epsilon"],
    ["Beta"],
    ["Beta"],
    ["Gamma"],
    ["Zeta"],
    ["Alpha"],
    ["Gamma"],
]
OLD_ROWS_HUNTING = [
    ["Alpha", "Beta", "Gamma", "Zeta"],
    ["Beta"],
    ["Alpha", "Beta", "Gamma", "Zeta"],
    ["Beta"],
    ["Alpha", "Epsilon", "Beta"],
    ["Beta"],
    ["Alpha", "Epsilon", "Beta", "Gamma", "Zeta", "Delta"],
    ["Beta", "Gamma"],
    ["Alpha", "Beta", "Zeta"],
    ["Alpha"],
    ["Alpha", "Epsilon", "Beta", "Gamma", "Zeta", "Delta"],
]


def test_old_filters_pass_the_same_rows_and_are_read_back(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Les 24 filtres gardent leurs effets : pour chaque filtre mémorisé sous l'ancienne forme, la fenêtre relit
    `ui:candidates_filter` (sans « search » ni « doing », lettres de vérification en désordre ou inconnues) et laisse
    passer les mêmes lignes que l'ancienne fenêtre, minage pratiqué ou non ; elle réécrit la mémoire sous la forme
    d'aujourd'hui, qui laisse passer les mêmes lignes."""
    pytest.importorskip("PySide6")
    import json

    from PySide6.QtWidgets import QApplication

    from emerit.app import views
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.storage import db, repo

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    rows = _store_destinations(settings)
    conn = db.connect(settings.db_path)
    repo.set_meta(conn, "ui:candidates_filter", json.dumps(OLD_STORED[1]))
    conn.commit()
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    _publish_synthetic_ranking(engine, monkeypatch, rows)
    window = MainWindow(engine, settings)
    reader = db.connect_readonly(settings.db_path)
    try:

        def names() -> list[str]:
            return [row["system_name"] for row in window.visible_rows]

        def expected(stored: dict[str, Any], *, mining: bool = True) -> list[str]:
            spec = _old_window_filter(stored, engine.power, mining=mining)
            return [row["system_name"] for row in views.candidates_page(reader, spec, now=MOMENT)["rows"]]

        # au lancement : la mémoire d'avant relue, puis réécrite sous la forme d'aujourd'hui
        window.refresh_candidates()
        assert window.commodity_filter.text() == "platine" and window.distance_filter.value() == 60
        assert [letter for letter, button in window.verif_buttons.items() if button.isChecked()] == ["T"]
        assert names() == expected(OLD_STORED[1]) == ["Beta"]
        rewritten = json.loads(engine.ui_state("candidates_filter") or "{}")
        assert rewritten["search"] == "" and rewritten["doing"] is None and rewritten["verif"] == "T"
        assert present.CandidateFilter.from_dict(rewritten) == window._ui_filter()
        seen: set[tuple[str, ...]] = set()
        for stored, old_rows in zip(OLD_STORED, OLD_ROWS_MINING, strict=True):
            window._restore_filter(present.CandidateFilter.from_dict(stored))
            window.refresh_candidates_table(force=True)
            assert names() == expected(stored) == old_rows, stored
            seen.add(tuple(names()))
            again = json.loads(engine.ui_state("candidates_filter") or "{}")
            spec = present.effective_filter(present.CandidateFilter.from_dict(again), mining=True)
            assert [r["system_name"] for r in views.candidates_page(reader, spec, now=MOMENT)["rows"]] == names()
        assert len(seen) >= 6  # des filtres qui font vraiment une différence
        # minage non pratiqué : les filtres du minage ne filtrent plus, comme avant ; leur valeur reste en mémoire
        engine.set_activities(frozenset({"bounty_hunting"}))
        _publish_synthetic_ranking(engine, monkeypatch, rows)
        window._sync_activity_widgets()
        for stored, old_rows in zip(OLD_STORED, OLD_ROWS_HUNTING, strict=True):
            window._restore_filter(present.CandidateFilter.from_dict(stored))
            window.refresh_candidates_table(force=True)
            assert names() == expected(stored, mining=False) == old_rows, stored
        window._restore_filter(present.CandidateFilter.from_dict(OLD_STORED[1]))
        window.refresh_candidates_table(force=True)
        assert json.loads(engine.ui_state("candidates_filter") or "{}")["commodity"] == "platine"
    finally:
        reader.close()
        _close(app, engine, window)


def test_the_chips_come_from_the_ui_default_and_clear_all_leaves_none() -> None:
    """Contradiction 4 du contrôle : les puces se comptent par différence avec UI_DEFAULT_FILTER (500 AL, non
    écartés), pas avec CandidateFilter() ; les filtres rapides n'en font pas ; sans minage, les filtres du minage n'en
    font pas non plus (ils ne filtrent pas), la mention dit ce qu'ils gardent."""
    assert present.filter_chips(present.UI_DEFAULT_FILTER, mining=True) == []
    quick = replace(present.UI_DEFAULT_FILTER, max_distance=700.0, status="exclu", search="HR", doing="x", res="any")
    assert present.filter_chips(quick, mining=True) == []
    spec = replace(
        present.UI_DEFAULT_FILTER,
        commodity="platine",
        price_min=200_000,
        max_front=80.0,
        overlap=True,
        verif="CE",
        activity="undermining",
        ssp_max="high",
        carrier="non présent",
        max_population=1_500_000,
        max_age_hours=12.0,
    )
    texts = [chip["text"] for chip in present.filter_chips(spec, mining=True)]
    assert texts == [
        "Hotspot + RES",
        "Marchandise : platine",
        "Prix min : 200 000 cr",
        "Âge des prix max : 12 h",
        "Effet : déstabilisation",
        "Distance au front max : 80 AL",
        "Population max : 1,5 M hab.",
        f"SSP max : {terms.term('penalty_level', 'high')}",
        "Stronghold Carrier : non présent",
        "Vérifications exigées : C E",
    ]
    assert present.filter_chips(spec, mining=True)[0]["field"] == "overlap"
    hunting = [chip["text"] for chip in present.filter_chips(spec, mining=False)]
    assert "Marchandise : platine" not in hunting and "Effet : déstabilisation" in hunting
    assert present.hidden_mining_filters(spec, mining=False) == [
        "Hotspot + RES",
        "Marchandise : platine",
        ("Prix min : 200 000 cr"),
    ]
    assert present.hidden_mining_filters(spec, mining=True) == []
    assert (
        present.effective_filter(spec, mining=False).commodity == ""
        and present.effective_filter(spec, mining=True) == spec
    )
    # les lettres de vérification, dans l'ordre de la colonne, sans autre caractère
    assert present.verif_letters("e c x") == "CE" and present.CandidateFilter.from_dict({"verif": "vt"}).verif == "TV"


def test_the_lead_activity_menu_says_what_each_activity_yields() -> None:
    """« Activité en tête » : chaque activité avec sa médiane et son nombre de systèmes (la table « Ce que chaque
    activité rapporte » des Règles), la plus payante d'abord, et où elle est en tête ; en tête nulle part : grisée."""
    items = present.lead_activity_items(
        {
            MINING: {"median": 17255.0, "count": 4659, "lead": 3210},
            "holoscreen_hacking": {"median": 21000.0, "count": 1, "lead": 1},
            "bounty_hunting": {"median": 5000.0, "count": 800, "lead": 0},
        }
    )
    assert [item["key"] for item in items] == ["holoscreen_hacking", MINING, "bounty_hunting"]
    assert items[1]["text"] == "minage · médiane 17 255 mérites/h · 4 659 systèmes · en tête dans 3 210"
    assert items[0]["text"] == "holo-écrans · médiane 21 000 mérites/h · 1 système · en tête dans 1"
    assert items[2]["text"].endswith("en tête nulle part") and not items[2]["enabled"] and items[1]["enabled"]
    # en tête seulement dans des systèmes écartés : choisissable (statut « tous »), et dit tel quel, pas « en tête
    # dans 1 » comme un chiffre inventé
    excluded = present.lead_activity_items({"scan_datalinks": {"median": None, "count": 0, "lead": 0, "rows": 4}})
    assert excluded[0]["enabled"] and excluded[0]["text"] == "liaisons · en tête seulement dans des systèmes écartés"


def test_the_empty_states_say_why_and_what_to_do() -> None:
    """Premier classement en calcul, base presque vide (le seuil des données de départ), aucun classement (tâches
    coupées), aucun résultat avec « Tout effacer » ; rien quand la table a des lignes."""
    run = {"run_id": 1}
    common = {"known_systems": 50_000, "running": False, "jobs": True}
    assert present.destinations_empty(run=run, filtered=3, total=10, **common) is None
    idle = present.destinations_empty(run=None, filtered=0, total=0, **common)
    assert idle["kind"] == "no_run"
    computing = present.destinations_empty(run=None, filtered=0, total=0, **{**common, "running": True})
    assert computing["kind"] == "computing" and computing["title"] == "Premier classement en calcul…"
    none = present.destinations_empty(run=None, filtered=0, total=0, **{**common, "jobs": False})
    assert none["kind"] == "no_run" and none["lines"] == [present.JOBS_OFF_TEXT] and none["action"] is None
    assert "Recalculer" not in none["lines"][0]  # le geste qu'il conseillait menait à un refus
    assert "table" not in computing["lines"][0]  # un mot du moteur, banni de l'écran (proposition, section 6)
    small = present.destinations_empty(run=None, filtered=0, total=0, **{**common, "known_systems": 12})
    assert small["kind"] == "almost_empty" and small["action"] == "settings"
    assert (
        small["title"] == "Emerit ne connaît encore presque aucun système" and "12 systèmes connus" in small["lines"][0]
    )
    nothing = present.destinations_empty(run=run, filtered=0, total=12671, **common)
    assert nothing["title"] == "Aucun système ne passe ces filtres" and nothing["action"] == "clear"
    assert "12 671 destinations classées" in nothing["lines"][0]
    for jobs in (False, True):
        empty = present.destinations_empty(run=run, filtered=0, total=0, **{**common, "jobs": jobs})
        assert empty["kind"] == "no_result" and empty["action"] is None
        assert empty["lines"] == [
            "Vérifie ce que tu évalues (« Modifier ▾ »), puis demande un nouveau calcul si nécessaire."
        ]


def test_first_ranking_uses_actual_job_events_and_keeps_starter_data_access(settings: Settings) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.jobs import Job
    from emerit.app.qt import MainWindow
    from emerit.collector import prepare_database

    prepare_database(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: MOMENT)
    app = QApplication.instance() or QApplication([])
    during = []

    def fail():
        app.processEvents()
        during.append((panel.view["kind"], panel.settings_button.isHidden()))
        raise RuntimeError("synthetic job failure")

    job = engine.scheduler.add(Job("candidates", "ranking", fail, interval=timedelta(hours=6)), run_at_start=True)
    window = MainWindow(engine, settings)
    try:
        window.resize(944, 900)
        window.tabs.setCurrentWidget(window.candidates_page)
        window.show()
        window.refresh_candidates()
        panel = window.destinations_empty
        assert panel.view["kind"] == "scheduled" and not panel.settings_button.isHidden()
        app.processEvents()
        assert panel.text.height() >= panel.text.heightForWidth(panel.text.width())
        assert abs(panel.geometry().center().x() - panel.parentWidget().rect().center().x()) <= 1
        assert panel.collection_button.isHidden()
        assert engine.scheduler.run_job(job) == "erreur"
        app.processEvents()
        assert during == [("computing", False)]
        assert panel.view["kind"] == "calculation_failed" and "Nouvel essai dans" in panel.text.text()
        assert not panel.settings_button.isHidden()
        panel.collection_button.click()
        assert window.tabs.currentWidget() is window.activity_page
        panel.settings_button.click()
        assert window.tabs.currentWidget() is window.settings_page
    finally:
        _close(app, engine, window)


@pytest.mark.parametrize(
    ("job", "kind", "detail"),
    [
        ({"running": False, "available": True, "requested": "market selection"}, "scheduled", "calcul est prévu"),
        ({"last_status": "roles_pending", "available": True}, "waiting", "paramètres des vaisseaux"),
        ({"last_status": "erreur", "inputs_blocked": True}, "calculation_failed", "modification des données"),
        ({"last_status": "erreur", "due_in_seconds": None}, "calculation_failed", "Aucun nouvel essai"),
    ],
)
def test_empty_destinations_keep_the_reason_for_waiting_and_admitted_rows(job, kind, detail) -> None:
    args = dict(known_systems=12, jobs=True, running=False, job_state={"name": "candidates", **job})
    absent = dict(ranking_state="unavailable", ranking_head_presence="absent")
    empty = present.destinations_empty(run=None, total=0, filtered=0, **args, **absent)
    assert empty["kind"] == kind and detail in empty["lines"][0]
    assert "12 systèmes" in empty["lines"][1] and empty["action"] == "settings"
    read_error = present.destinations_empty(run=None, total=0, filtered=0, **args, **absent, read_error=True)
    assert read_error["kind"] == "ranking_unavailable"
    assert present.destinations_empty(run={"run_id": 7}, total=9, filtered=5, ranking_state="dated", **args) is None


def test_quick_filters_panel_chips_footer_and_empty_states(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zones B, C, E : la recherche par nom (Ctrl+F sur l'écran Destinations, elle filtre sans ouvrir de fiche),
    l'activité en tête, le panneau avancé fermé par défaut et mémorisé, les puces (✕ retire, « Tout effacer » ne laisse
    rien, tri compris), « Afficher plus » mémorisé, et l'écran sans résultat."""
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    rows = _store_destinations(settings)
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    _publish_synthetic_ranking(engine, monkeypatch, rows)
    window = MainWindow(engine, settings)
    try:

        def names() -> list[str]:
            return [row["system_name"] for row in window.visible_rows]

        window.refresh_candidates()
        assert names() == ["Alpha", "Beta", "Gamma", "Zeta"]  # 500 AL, non écartés
        assert window.rows_label.text() == "1–4 sur 4 · 6 au total" and not window.next_page_button.isEnabled()
        assert "double-clic : ouvrir la fiche" in window.table_hint.text()
        assert window.filters_panel.isHidden() and window.filters_button.text() == "Filtres ▾"
        assert window.sort_label.text() == "Tri : classement conseillé" and window.sort_chips == []
        assert window.engine_order_button.isHidden() and not window.clear_button.isEnabled()
        assert window.sort_hint_label.isHidden()  # le classement conseillé n'a pas d'avertissement
        # la recherche : le nom du système, la station retenue ou une autre station évaluée ; elle n'ouvre rien
        window.tabs.setCurrentWidget(window.candidates_page)
        window.show()
        app.processEvents()
        assert window.search_shortcut.isEnabled()
        window.search_shortcut.activated.emit()
        app.processEvents()
        assert window.search_filter.hasFocus()
        window.search_filter.setText("alp")
        assert names() == ["Alpha"] and window.tabs.currentWidget() is window.candidates_page
        window.search_filter.setText("kepler")
        assert names() == ["Beta"]
        window.search_filter.setText("")
        window.tabs.setCurrentWidget(window.guide_page)
        assert not window.search_shortcut.isEnabled()  # Ctrl+F n'est à l'écran Destinations que quand il est affiché
        window.tabs.setCurrentWidget(window.candidates_page)
        # l'activité en tête, et son menu qui dit ce que chacune rapporte
        lines = window.doing_filter.actions_text()
        assert lines[0] == "toutes les activités" and any(line.startswith("minage · médiane 2 450") for line in lines)
        window.doing_filter.choose("bounty_hunting")
        assert names() == ["Gamma"] and window.doing_filter.text() == "primes ▾"
        assert window.filter_chips == []  # un filtre rapide : sa valeur est dans son contrôle
        window.doing_filter.choose(None)
        # le panneau avancé : fermé par défaut, son état mémorisé
        window.filters_button.click()
        assert not window.filters_panel.isHidden() and engine.ui_state("candidates_filters_open") == "1"
        window.price_min.setValue(120)
        window.verif_buttons["C"].setChecked(True)
        assert names() == ["Alpha"]
        assert [chip.text() for chip in window.filter_chips] == ["Prix min : 120 cr  ✕", "Vérifications exigées : C  ✕"]
        assert window.filters_button.text() == "Filtres (2) ▴" and window.clear_button.isEnabled()
        window.filter_chips[0].click()  # ✕ : ce filtre-là revient par défaut
        assert window.price_min.value() == 0 and names() == ["Alpha"]
        assert [chip.text() for chip in window.filter_chips] == ["Vérifications exigées : C  ✕"]
        window.filters_button.click()
        assert window.filters_panel.isHidden() and len(window.filter_chips) == 1  # les puces restent panneau fermé
        # le tri en puces, l'avertissement seulement quand il sert
        window.on_header_clicked(present.COLUMN_INDEX["score"], Qt.KeyboardModifier.NoModifier)
        window.on_header_clicked(present.COLUMN_INDEX["rate"], Qt.KeyboardModifier.ShiftModifier)
        # « Taux » n'est pas des 12 colonnes d'une base neuve (lot B, tranche 8) : son tri reste, sa puce le dit
        assert [chip.text() for chip in window.sort_chips] == ["Mérites/h ▼  ✕", "Taux ▼ (masquée)  ✕"]
        assert "Sa colonne est masquée" in window.sort_chips[1].toolTip()
        assert not window.engine_order_button.isHidden()
        window.sort_chips[1].click()
        assert window.sort_spec == (("score", True),)
        # « Tout effacer » : filtres rapides et avancés par défaut, tri conseillé, aucune puce
        window.distance_filter.setValue(1000)
        window.tabs.setCurrentWidget(window.candidates_page)
        window.clear_button.click()
        assert window._current_filter() == present.UI_DEFAULT_FILTER and window.sort_spec == present.DEFAULT_SORT
        assert window.filter_chips == [] and window.sort_chips == [] and window.filters_button.text() == "Filtres ▾"
        # aucun résultat : l'écran le dit et propose « Tout effacer »
        window.search_filter.setText("zzz")
        assert names() == [] and window.candidates_table.isHidden() and window._destinations_empty_holder.isVisible()
        empty = window.destinations_empty
        assert empty.title.text() == "Aucun système ne passe ces filtres" and not empty.clear_button.isHidden()
        empty.clear_button.click()
        assert names() == ["Alpha", "Beta", "Gamma", "Zeta"] and not window.candidates_table.isHidden()
        # La taille de page est bornée et mémorisée indépendamment de l'ancien compteur.
        assert window.row_limit == 25
        window.set_row_limit(100)
        assert window.row_limit == 100 and engine.ui_state(present.PAGE_SIZE_KEY) == "100"
        assert present.more_rows(4990) == 5000 and present.fewer_rows(50) == 20 and present.limit_value("x") == 150
    finally:
        _close(app, engine, window)
    # au lancement suivant : le panneau fermé tel que tu l'as laissé, le nombre de lignes relu
    second = MainWindow(engine, settings)
    try:
        assert second.row_limit == 100 and second.filters_panel.isHidden()
    finally:
        second.timer.stop()
        engine.unsubscribe(second.listener)
        second.stop_views()
        second.quitting = True
        second.close()
        second.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(second, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_an_almost_empty_base_says_so_and_leads_to_the_settings(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Une base neuve : pas de table, presque aucun système connu ; l'écran le dit (le seuil de l'offre des données de
    départ) et « Réglages › Données » mène à l'écran Réglages, au dossier des données."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.collector import prepare_database

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    prepare_database(settings)
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    window = MainWindow(engine, settings)
    history_calls = []
    historical_page = engine.historical_candidates_page

    def observe_history(*args, **kwargs):
        history_calls.append(True)
        return historical_page(*args, **kwargs)

    monkeypatch.setattr(engine, "historical_candidates_page", observe_history)
    try:
        window.refresh_candidates()
        empty = window.destinations_empty
        assert window._ranking_display_state == "unavailable"
        assert window._empty_inputs["ranking_head_presence"] == "absent"
        assert window.rows_label.text() == "" and window.page_number_label.text() == "Page 1"
        assert not window.previous_page_button.isEnabled() and not window.next_page_button.isEnabled()
        assert history_calls == []
        assert not window._destinations_empty_holder.isHidden() and window.candidates_table.isHidden()
        assert empty.title.text() == "Emerit ne connaît encore presque aucun système"
        assert "0 système connu :" in empty.text.text() and not empty.settings_button.isHidden()
        assert empty.clear_button.isHidden()
        empty.settings_button.click()
        assert window.tabs.currentWidget() is window.settings_page
    finally:
        _close(app, engine, window)


def test_the_counts_agree_in_each_language() -> None:
    """Le pied de table et les comptes des états vides : chaque forme traduite à part, zéro au singulier en français,
    au pluriel en anglais ; le tri et ses titres dans la langue de l'interface."""
    from emerit import i18n

    try:
        assert present.rows_footer(0, 0, 3) == "0 affichée sur 0 · 3 au total"
        assert present.rows_footer(150, 819, 12671) == "150 affichées sur 819 · 12 671 au total"
        i18n.install("en")
        assert present.rows_footer(1, 1, 3) == "1 shown of 1 · 3 in all"
        empty = present.destinations_empty(run=None, filtered=0, total=0, known_systems=0, running=False, jobs=True)
        assert empty is not None and empty["lines"][0].startswith("0 known systems: ")
        empty = present.destinations_empty(
            run={"run_id": 1}, filtered=0, total=0, known_systems=50_000, running=False, jobs=True
        )
        assert empty["lines"] == ["Check what you evaluate (“Edit ▾”), then request a new calculation if needed."]
        assert present.header_labels((("price", False),))[present.COLUMN_INDEX["price"]] == "Price ▲"
    finally:
        i18n.install("fr")


# --- réparations après relecture (conformité, rendu, non-perte) ------------------------------------------------------


def _window(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, *, rows: list[Any] | None = None
) -> tuple[Any, Any, Any]:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.collector import prepare_database

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    prepare_database(settings)
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    if rows is not None:
        _publish_synthetic_ranking(engine, monkeypatch, rows)
    return app, engine, MainWindow(engine, settings)


def _close(app: Any, engine: Any, window: Any) -> None:
    window.timer.stop()
    engine.unsubscribe(window.listener)
    window.stop_views()
    window.quitting = True
    window.close()
    engine.stop()
    window.deleteLater()
    from PySide6.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_the_editor_never_imposes_a_power_you_did_not_choose(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Accueil reporté, aucune puissance : l'encart ne propose pas la première de la liste comme si elle était choisie ;
    « Appliquer » un autre changement laisse la puissance vide (relecture de conformité, constat 1)."""
    from emerit.collector import prepare_database

    blank = replace(settings, power="", reference_system="")
    prepare_database(blank)
    app, engine, window = _window(blank, monkeypatch)
    try:
        assert engine.power == ""
        window.open_profile_editor()
        editor = window.profile_editor
        assert editor.power_box.currentIndex() == -1 and editor.power_box.placeholderText() == "à choisir"
        assert editor.values()["power"] is None
        editor.activity_boxes["power_kills"].setChecked(True)
        editor.apply()
        assert engine.power == "" and "power_kills" in engine.activities
        assert window.profile_summary.text().startswith("puissance à choisir")
        # ni nom vide ni « dernière table » : l'avertissement dit quoi faire, à part du résumé
        assert window.profile_warning.text().startswith("⚠ point de départ inconnu")
        assert not window.profile_warning.isHidden()
        # une puissance choisie ensuite : la liste la montre à l'ouverture suivante
        window.open_profile_editor()
        editor.power_box.setCurrentIndex(editor.power_box.findText("Zemina Torval"))
        editor.apply()
        window.open_profile_editor()
        assert engine.power == "Zemina Torval" and editor.power_box.currentText() == "Zemina Torval"
        editor.hide()
    finally:
        _close(app, engine, window)


def test_the_editor_says_where_an_empty_origin_leads_and_marks_its_main_action(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le point de départ vide suit ta position, sinon le départ du profil : le texte d'aide le dit ; « Appliquer »,
    la seule action qui écrit, se distingue d'« Annuler » ; la liste du pad n'a que la largeur d'une lettre."""
    from emerit.app import destinations_qt
    from emerit.collector import prepare_database

    prepare_database(settings)
    app, engine, window = _window(settings, monkeypatch)
    try:
        window.open_profile_editor()
        editor = window.profile_editor
        assert editor.reference_edit.placeholderText() == "vide : ta position, sinon Kamadhenu"
        assert editor.apply_button.isDefault() and "font-weight: 600" in editor.apply_button.styleSheet()
        assert editor.cancel_button.styleSheet() == ""
        assert editor.pad_box.maximumWidth() == destinations_qt.PAD_BOX_MAX_WIDTH
        # le pad compte sans le minage : réglable, dit dans le résumé ; la soute, elle, ne compte pas
        editor.activity_boxes[MINING].setChecked(False)
        editor.activity_boxes["bounty_hunting"].setChecked(True)
        assert editor.pad_box.isEnabled() and not editor.capacity_box.isEnabled()
        editor.hide()
        state = {"reference_info": {"name": "Sol", "mode": "commandant", "known": True}}
        assert destinations_qt.reference_placeholder(state) == "vide : ta position (Sol)"
        assert destinations_qt.reference_placeholder({}) == "vide : ta position"
    finally:
        _close(app, engine, window)


def test_without_mining_price_age_and_bgs_state_stay_on_screen(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Minage non pratiqué : l'âge des prix et l'état BGS filtrent toujours, comme avant la tranche ; ils restent donc
    à l'écran (groupe Vente sans ses champs de minage) et gardent leur effet, au lieu de filtrer sans contrôle visible
    (relectures, constat majeur commun)."""
    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:

        def names() -> list[str]:
            return [row["system_name"] for row in window.visible_rows]

        window.refresh_candidates()
        engine.set_activities(frozenset({"bounty_hunting"}))
        _publish_synthetic_ranking(engine, monkeypatch, rows)
        window._sync_activity_widgets()
        window._show_filters_panel(True)
        sale = window.filter_groups["sale"]
        assert not sale.isHidden() and sale.shown_count() == 2
        assert not window.age_filter.isHidden() and not window.bgs_filter.isHidden()
        assert window.bgs_filter.isEnabled() and window.age_filter.isEnabled()
        assert window.filter_groups["site"].isHidden() and window.commodity_filter.isHidden()
        # l'état BGS se pose sans minage et filtre, sa puce le dit
        window.bgs_filter.setCurrentIndex(window.bgs_filter.findData("Boom"))
        assert names() == ["Beta"] and [chip.text() for chip in window.filter_chips] == [
            "État BGS : Essor économique  ✕"  # le terme du client français (D219)
        ]
        window.filter_chips[0].click()
        assert window.bgs_filter.currentIndex() == 0
        # l'âge des prix aussi : les destinations sans relevé de prix ne passent pas, minage ou non
        window.age_filter.setValue(9000)
        assert sorted(names()) == ["Alpha", "Beta", "Zeta"]
        assert [chip.text() for chip in window.filter_chips] == ["Âge des prix max : 9000 h  ✕"]
        assert window.age_filter.text() == "9000 h"  # le champ écrit comme sa puce
    finally:
        _close(app, engine, window)


def test_page_controls_stay_reachable_when_all_rows_fit(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """A complete first page still lets the user choose a bounded page size."""
    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        assert not window.next_page_button.isEnabled() and window.page_size_combo.isEnabled()
        assert [window.page_size_combo.itemData(i) for i in range(window.page_size_combo.count())] == [25, 50, 100, 150]
        window.page_size_combo.setCurrentIndex(window.page_size_combo.findData(150))
        assert window.row_limit == 150 and engine.ui_state(present.PAGE_SIZE_KEY) == "150"
        assert window.page_size_combo.isEnabled() and not window.previous_page_button.isEnabled()
        # sous un écran vide, pas de « 0 affichée sur 0 » : le pied s'efface avec la table
        window.search_filter.setText("zzz")
        assert window.rows_footer.isHidden() and not window._destinations_empty_holder.isHidden()
        window.search_filter.setText("")
        assert not window.rows_footer.isHidden()
    finally:
        _close(app, engine, window)


def test_legacy_default_stays_in_memory_until_explicit_choice_then_survives_restart(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.app.qt import MainWindow

    app, engine, window = _window(settings, monkeypatch)

    def close_window_only(current):
        current.timer.stop()
        engine.unsubscribe(current.listener)
        current.stop_views()
        current.quitting = True
        current.close()
        current.deleteLater()
        app.processEvents()

    try:
        assert engine.ui_state(present.PAGE_SIZE_KEY) is None
        close_window_only(window)
        engine.set_ui_state(present.LIMIT_KEY, "150")
        assert engine.flush_writes(10)
        window = MainWindow(engine, settings)
        assert window.row_limit == 25
        assert engine.ui_state(present.PAGE_SIZE_KEY) is None
        assert engine.ui_state(present.LIMIT_KEY) == "150"
        window.set_row_limit(150)
        assert engine.flush_writes(10)
        assert engine.ui_state(present.PAGE_SIZE_KEY) == "150"
        close_window_only(window)
        window = MainWindow(engine, settings)
        assert window.row_limit == 150
        assert engine.ui_state(present.LIMIT_KEY) == "150"
    finally:
        _close(app, engine, window)


def test_pages_cover_filtered_ranking_and_reset_for_new_filter(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.candidates import Candidate

    _store_destinations(settings)
    rows = [
        Candidate(
            system_address=10000 + i,
            system_name=f"Synthetic {i:03d}",
            status="recommandable",
            distance_ly=10.0,
            merits_per_hour_est=float(i),
        )
        for i in range(60)
    ]
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        assert engine.flush_writes(10)
        assert engine.ui_state("candidates_filter") is None
        assert engine.ui_state("candidates_columns") is None
        assert window._ranking_display_state == "current"
        # Exercise dated pagination after a real preference write.
        engine.set_ui_state("strategy_tab", "plan")
        assert engine.flush_writes(10)
        window.refresh_candidates_table(force=True)
        first = [row["system_address"] for row in window.visible_rows]
        assert len(first) == 25 and window.page_number_label.text() == "Page 1 sur 3"
        assert window._ranking_display_state == "dated" and window._page_run_identity[3] == "dated"
        old_snapshot = window._ranking_snapshot_at
        actions = []
        monkeypatch.setattr(window, "_copy_name", lambda *args: actions.append(("copy", args)))
        monkeypatch.setattr(window, "open_system", lambda *args, **kwargs: actions.append(("open", args)))
        monkeypatch.setattr(window.strategy_page, "target_address", lambda *args: actions.append(("target", args)))
        menu = window.candidate_menu(0)
        assert menu is not None
        menu_actions = [action for action in menu.actions() if not action.isSeparator()]
        assert len(menu_actions) >= 4
        pending = []
        old_request = window._request_view
        monkeypatch.setattr(window, "_request_view", lambda _name, compute, apply: pending.append((compute, apply)))
        window.set_candidate_page(1)
        assert [row["system_address"] for row in window.visible_rows] == first
        assert not window.candidates_table.isEnabled() and not window.detail_panel.isEnabled()
        assert window.rows_label.text() == "Chargement de la page 2 · page 1 encore affichée"
        window.copy_selected_candidate()
        window.on_candidate_double_clicked(0, 0)
        assert window.candidate_menu(0) is None and window._selected_candidate() is None
        for action in menu_actions[:4]:
            action.trigger()
        assert actions == []
        compute, apply = pending.pop()
        from emerit.app import qt as qt_module

        old_compute, old_reason = window._compute_table, qt_module._table_read_reason

        def fail(*_args, **_kwargs):
            raise RuntimeError("Synthetic failure")

        monkeypatch.setattr(window, "_compute_table", fail)
        monkeypatch.setattr(qt_module, "_table_read_reason", fail)
        failure = compute()
        monkeypatch.setattr(window, "_compute_table", old_compute)
        monkeypatch.setattr(qt_module, "_table_read_reason", old_reason)
        assert failure["error"] == "Lecture impossible" and failure["offset"] == 25
        apply(failure)
        assert window.page_index == 0 and window.candidates_table.isEnabled()
        assert [row["system_address"] for row in window.visible_rows] == first
        assert window._ranking_display_state == "dated" and window._ranking_snapshot_at == old_snapshot
        assert window.rows_label.text() == "Page 2 indisponible · page 1 conservée"
        menu_actions[1].trigger()
        assert actions == [("copy", (window.visible_rows[0]["system_name"],))]
        actions.clear()
        monkeypatch.setattr(window, "_request_view", old_request)
        persisted = []
        old_persist = window._persist
        monkeypatch.setattr(window, "_persist", lambda *args: persisted.append(args))
        window.set_candidate_page(1)
        second = [row["system_address"] for row in window.visible_rows]
        assert len(second) == 25 and not (set(first) & set(second)), (
            window.page_index,
            window.rows_label.text(),
            window._ranking_display_state,
            window._page_run_identity,
            window._table_error,
            window._page_pending_previous,
        )
        for action in menu_actions[:4]:
            action.trigger()
        assert actions == []
        new_menu = window.candidate_menu(0)
        assert new_menu is not None
        new_actions = [action for action in new_menu.actions() if not action.isSeparator()]
        new_actions[1].trigger()
        assert actions == [("copy", (window.visible_rows[0]["system_name"],))]
        actions.clear()
        window.set_candidate_page(2)
        third = [row["system_address"] for row in window.visible_rows]
        assert len(third) == 10 and len(set(first + second + third)) == 60
        assert not window.next_page_button.isEnabled() and window.previous_page_button.isEnabled()
        assert persisted == []
        monkeypatch.setattr(window, "_persist", old_persist)
        window.search_filter.setText("Synthetic 00")
        assert window.page_index == 0 and len(window.visible_rows) == 10
        assert all("Synthetic 00" in row["system_name"] for row in window.visible_rows)
    finally:
        _close(app, engine, window)


def test_sort_selection_is_restored_only_by_the_latest_admitted_page(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import QItemSelectionModel, Qt

    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        row = next(i for i, candidate in enumerate(window.visible_rows) if candidate["system_name"] == "Beta")
        window.candidates_table.selectRow(row)
        selected = window._selected_candidate()["system_address"]
        other = (row + 1) % len(window.visible_rows)
        selection = window.candidates_table.selectionModel()
        selection.setCurrentIndex(
            window.candidates_table.model().index(other, 0), QItemSelectionModel.SelectionFlag.NoUpdate
        )
        assert window.candidates_table.currentRow() == other
        assert window._selected_candidate()["system_address"] == selected
        requests = []
        request = window._request_view

        def hold_table(name, compute, apply):
            if name == "table":
                requests.append((compute, apply))
            else:
                request(name, compute, apply)

        monkeypatch.setattr(window, "_request_view", hold_table)
        window.on_header_clicked(present.COLUMN_INDEX["system"], Qt.KeyboardModifier.NoModifier)
        window.on_header_clicked(present.COLUMN_INDEX["system"], Qt.KeyboardModifier.NoModifier)
        assert len(requests) == 2 and window._selected_candidate() is None
        old, newest = [compute() for compute, _ in requests]
        requests[1][1](newest)
        assert window._selected_candidate()["system_address"] == selected
        names = [candidate["system_name"] for candidate in window.visible_rows]
        requests[0][1](old)
        assert window._selected_candidate()["system_address"] == selected
        assert [candidate["system_name"] for candidate in window.visible_rows] == names
        monkeypatch.setattr(window, "_request_view", request)
        window.search_filter.setText("no matching destination")
        assert not window.visible_rows and window._page_selection_address is None
        window.search_filter.setText("")
        assert window.visible_rows and window._selected_candidate() is None
        window.candidates_table.selectRow(0)
        window.candidates_table.clearSelection()
        window.on_header_clicked(present.COLUMN_INDEX["system"], Qt.KeyboardModifier.NoModifier)
        assert window._selected_candidate() is None
    finally:
        _close(app, engine, window)


def test_historical_fallback_from_second_page_keeps_the_historical_reader(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit import ship_role_reader
    from emerit.candidates import Candidate

    _store_destinations(settings)
    rows = [
        Candidate(system_address=20000 + i, system_name=f"Fallback {i:03d}", status="recommandable") for i in range(60)
    ]
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        _publish_synthetic_ranking(engine, monkeypatch, rows)
        window.refresh_candidates_table(force=True)
        window.set_candidate_page(1)
        assert window.page_index == 1
        history = engine.historical_candidates_page
        offsets = []
        current_calls = []

        def fail_current(*args, **kwargs):
            current_calls.append(True)
            raise ship_role_reader.RoleReadFailure("role_source_changed")

        def record_history(*args, **kwargs):
            offsets.append(kwargs.get("offset", 0))
            return history(*args, **kwargs)

        monkeypatch.setattr(engine, "candidates_page", fail_current)
        monkeypatch.setattr(engine, "historical_candidates_page", record_history)
        monkeypatch.setattr(engine, "reference_info", lambda: pytest.fail("Historical read requested current origin"))
        monkeypatch.setattr(engine, "known_systems", lambda: pytest.fail("Historical read requested current inventory"))
        window.refresh_candidates_table(force=True)
        assert current_calls == [True] and offsets == [25, 0]
        assert window.page_index == 0 and window._ranking_display_state == "historical"
        assert window._page_run_identity[3] == "historical" and len(window.visible_rows) == 25
    finally:
        _close(app, engine, window)


def test_historical_page_that_shrinks_does_not_reopen_current_reader(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit import ship_role_reader
    from emerit.candidates import Candidate

    _store_destinations(settings)
    rows = [
        Candidate(system_address=30000 + i, system_name=f"Shrink {i:03d}", status="recommandable") for i in range(60)
    ]
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        _publish_synthetic_ranking(engine, monkeypatch, rows)
        window.refresh_candidates_table(force=True)
        history = engine.historical_candidates_page
        calls, offsets = [], []
        shrinking = [False]

        def fail_current(*args, **kwargs):
            calls.append(True)
            raise ship_role_reader.RoleReadFailure("role_source_changed")

        def record_history(*args, **kwargs):
            offset = kwargs.get("offset", 0)
            offsets.append(offset)
            page = history(*args, **kwargs)
            if shrinking[0]:
                page = {**page, "filtered": 10, "rows": [] if offset else page["rows"][:10]}
            return page

        monkeypatch.setattr(engine, "candidates_page", fail_current)
        monkeypatch.setattr(engine, "historical_candidates_page", record_history)
        window.refresh_candidates_table(force=True)
        window.set_candidate_page(1)
        assert window.page_index == 1 and window._ranking_display_state == "historical"
        calls.clear()
        offsets.clear()
        shrinking[0] = True
        cleared = []
        clear_page = window._clear_candidate_page

        def observe_clear():
            clear_page()
            cleared.append(
                (window._rows_filtered, window.next_page_button.isEnabled(), window._table_displayed_destination)
            )

        monkeypatch.setattr(window, "_clear_candidate_page", observe_clear)
        window.refresh_candidates_table(force=True)
        assert cleared == [(0, False, None)]
        assert calls == [True] and offsets == [25, 0]
        assert window.page_index == 0 and window._ranking_display_state == "historical"
        assert len(window.visible_rows) == 10
    finally:
        _close(app, engine, window)


def test_current_to_dated_on_second_page_restarts_without_mixing_results(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.candidates import Candidate

    _store_destinations(settings)
    rows = [
        Candidate(
            system_address=20000 + i,
            system_name=f"Transition {i:03d}",
            status="recommandable",
            distance_ly=10.0,
            merits_per_hour_est=float(i),
        )
        for i in range(60)
    ]
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        # Republish after initial UI preferences, so the starting owner is genuinely current.
        _publish_synthetic_ranking(engine, monkeypatch, rows)
        window.refresh_candidates_table(force=True)
        assert window._ranking_display_state == "current" and window._page_run_identity[3] == "current"
        window.set_candidate_page(1)
        assert window.page_index == 1 and len(window.visible_rows) == 25
        engine.set_ui_state("strategy_tab", "plan")
        assert engine.flush_writes(10)
        window.refresh_candidates_table(force=True)
        assert window.page_index == 0 and window._ranking_display_state == "dated"
        assert window._page_run_identity[3] == "dated" and window.page_number_label.text() == "Page 1 sur 3"
        expected = engine.candidates_page(
            window._current_filter(), window.sort_spec, 25, offset=0, filter_at=window._page_filter_time
        )
        assert expected["ranking_state"] == "dated"
        assert [r["system_address"] for r in window.visible_rows] == [r["system_address"] for r in expected["rows"]]
    finally:
        _close(app, engine, window)


def test_recompute_is_off_with_the_jobs_and_says_why(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tâches automatiques coupées : « Recalculer » ne peut rien, il est inactif et dit pourquoi ; l'écran vide ne le
    conseille pas (relectures : l'impasse « Recalculer » → refus)."""
    from emerit.app import engine as engine_module
    from emerit.collector import prepare_database
    from tests.test_ship_roles_engine import Frozen

    monkeypatch.setattr(engine_module, "datetime", Frozen)
    off = replace(settings, jobs_enabled=False)
    prepare_database(off)
    app, engine, window = _window(off, monkeypatch)
    try:
        assert not window.recompute_button.isEnabled()
        assert window.recompute_button.toolTip() == present.JOBS_OFF_TEXT
        assert window.freshness.toolTip().endswith(present.JOBS_OFF_TEXT)
    finally:
        _close(app, engine, window)
    app, engine, window = _window(settings, monkeypatch)
    try:
        assert window.recompute_button.isEnabled() and window.recompute_button.toolTip() == present.LOCAL_RECOMPUTE_HELP
        assert window.recompute_button.text() == "Demander le recalcul global"
        assert window.local_ranking_button.text() == "Calculer autour du départ"
        assert window.ranking_scope_help.wordWrap()
        assert "Le nom recherché ne change pas le départ." in window.ranking_scope_help.text()
    finally:
        _close(app, engine, window)


def test_the_lead_menu_keeps_one_group_and_never_rebuilds_under_the_cursor(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le menu « Activité en tête » : un seul groupe d'actions quel que soit le nombre de tables (il en naissait un
    par reconstruction) ; poser le même choix ne refait rien ; un menu ouvert ne se refait qu'à sa fermeture."""
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint

    from emerit.app import destinations_qt

    app, engine, window = _window(settings, monkeypatch)
    try:
        button = destinations_qt.LeadActivityButton()
        stats = {MINING: {"median": 900.0, "count": 2, "lead": 2, "rows": 2}}
        for round_ in range(50):
            stats[MINING]["median"] = 900.0 + round_
            button.set_items(present.lead_activity_items(stats))
            button.set_value(MINING if round_ % 2 else None)
        assert button.group_count() == 1
        first = button.menu_widget.actions()
        button.set_value(button.value())
        button.set_items(present.lead_activity_items(stats))  # les mêmes lignes : rien ne se refait
        assert button.menu_widget.actions() == first
        button.choose(None)
        assert button.text() == "toutes ▾" and button.menu_widget.actions() == first
        assert button.menu_widget.actions()[0].isChecked()
        # menu ouvert : une nouvelle table attend sa fermeture
        button.menu_widget.popup(QPoint(0, 0))
        app.processEvents()
        stats[MINING]["median"] = 5000.0
        button.set_items(present.lead_activity_items(stats))
        assert button.actions_text()[1].startswith("minage · médiane 949 ")
        button.menu_widget.hide()
        app.processEvents()
        assert button.actions_text()[1].startswith("minage · médiane 5 000 ") and button.group_count() == 1
        # un choix mémorisé absent du dernier classement reste choisi et le dit, puis s'en va quand on en change
        button.set_value("scan_datalinks")
        assert button.value() == "scan_datalinks"
        assert button.text() == "liaisons ▾"
        assert button.actions_text()[-1] == "liaisons · absente du dernier classement"
        button.choose(MINING)
        app.processEvents()
        assert not any("absente" in line for line in button.actions_text())
    finally:
        _close(app, engine, window)


def test_one_pass_gives_the_rules_screen_medians_and_where_each_activity_leads(settings: Settings) -> None:
    """Les listes et le menu « Activité en tête » en une seule lecture de la table (5 à 9 s de moins par nouvelle
    table sur une grande base) : mêmes médianes et mêmes comptes que la table « Ce que chaque activité rapporte » de
    l'écran Règles, systèmes écartés mis de côté ; `rows` compte aussi les écartés."""
    from emerit.app import views
    from emerit.storage import db

    _store_destinations(settings)
    conn = db.connect_readonly(settings.db_path)
    try:
        lead = views.lead_activity_stats(conn)
        ranges = views.activity_ranges(conn)
        assert {key: (data["median"], data["count"]) for key, data in lead.items() if data["count"]} == {
            key: (mid, count) for key, (_low, mid, _high, count) in ranges.items()
        }
        assert lead[MINING]["lead"] == 2 and lead["bounty_hunting"]["lead"] == 2
        assert lead["holoscreen_hacking"]["lead"] == 1 and lead["holoscreen_hacking"]["rows"] == 1
        assert views.candidate_choices(conn)["doing"] == ["bounty_hunting", "holoscreen_hacking", MINING]
    finally:
        conn.close()


def test_the_search_folds_case_in_every_script_in_sql_as_in_python(settings: Settings) -> None:
    """La recherche par nom plie la casse comme Python (`casefold`) en base aussi : le LOWER de SQLite ne plie que
    l'ASCII, « тарас » ne trouvait pas « Тарас Шевченко » en SQL alors que le prédicat Python le trouvait."""
    from emerit.app import views
    from emerit.candidates import Candidate, store
    from emerit.storage import db, schema

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    rows = [
        Candidate(system_address=1, system_name="Évaleée", status="à vérifier", best_station="Тарас Шевченко"),
        Candidate(
            system_address=2,
            system_name="Straße",
            status="à vérifier",
            best_station="ТВОЙ ПРИЮТ",
            alternatives=[{"commodity": "osmium", "station": "Ÿpsilon Hub"}],
        ),
        Candidate(system_address=3, system_name="Alpha", status="à vérifier", best_station="Alpha Port"),
    ]
    store(conn, settings, rows, {"trigger": "test"})
    everything = views.candidates_page(conn, present.CandidateFilter(hide_excluded=False), limit=100)["rows"]
    try:
        for needle in ("тарас", "ТВОЙ", "твой приют", "évaleée", "ÉLY", "strasse", "ÿpsilon", "alpha", "zzz"):
            spec = present.CandidateFilter(search=needle)
            expected = [r["system_name"] for r in present.filter_candidates(everything, spec=spec)]
            got = [r["system_name"] for r in views.candidates_page(conn, spec, limit=100)["rows"]]
            assert sorted(got) == sorted(expected), needle
        assert [r["system_name"] for r in views.candidates_page(conn, present.CandidateFilter(search="тарас"))["rows"]]
    finally:
        conn.close()


def test_ctrl_f_is_the_find_key_and_nothing_else_holds_it(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ctrl+F est bien la séquence « Rechercher » du système et aucun autre raccourci ni action de la fenêtre ne la
    porte ; la recherche posée ne change pas la ligne que « Mieux ailleurs » de l'écran Ici propose."""
    pytest.importorskip("PySide6")
    from PySide6.QtGui import QAction, QKeySequence, QShortcut

    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        find = QKeySequence(QKeySequence.StandardKey.Find)
        assert window.search_shortcut.key() == find and not find.isEmpty()
        others = [
            shortcut
            for shortcut in window.findChildren(QShortcut)
            if shortcut is not window.search_shortcut and shortcut.key() == find
        ]
        actions = [action for action in window.findChildren(QAction) if find in action.shortcuts()]
        assert others == [] and actions == []
        window.refresh_candidates()
        before = window.here._guide_key()
        head = window.here._top_candidate(None, before[2], before[3])
        window.search_filter.setText("Zeta")
        assert [row["system_name"] for row in window.visible_rows] == ["Zeta"]
        after = window.here._guide_key()
        assert after == before and after[2].search == ""
        # A table search is transient. The sheet still recommends the top unfiltered destination.
        assert head is not None and head["system_name"] == "Alpha"
        assert window.here._top_candidate(None, after[2], after[3]) == head
    finally:
        _close(app, engine, window)


def test_chips_speak_the_interface_language_and_number_fields_write_like_them() -> None:
    """Les puces des états PP dans la langue de l'interface (« Consolidé », « Fortified »), comme l'effet et l'état
    BGS ; les champs de nombres du panneau écrivent comme leurs puces (« 200 000 cr », « 12,5 » / « 12.5 ») ; le
    multiplicateur de référence du pied de table traduit en entier."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app import destinations_qt

    app = QApplication.instance() or QApplication([])
    assert app is not None
    spec = replace(present.UI_DEFAULT_FILTER, state="Fortified")
    assert [chip["text"] for chip in present.filter_chips(spec, mining=True)] == ["État PP : Consolidé"]
    row = {
        "system_factor_max": 1.5,
        "system_factor_max_focused": 1.826,
        "system_factor_max_label": "Zemina Torval en SSP et BFP Standard",
    }
    standard = terms.term("penalty_level", "standard")  # le niveau dans les termes affichés
    assert present.rate_reference_line(row) == (
        f"au mieux ×1,50 : Zemina Torval en SSP et BFP {standard} (×1,83 dans la ⌖ cible Powerplay de ta puissance)"
    )
    amount = destinations_qt.AmountBox()
    amount.setRange(0, 100_000_000)
    amount.setSuffix(" cr")
    amount.setSpecialValueText("aucun")
    amount.setValue(200_000)
    assert amount.text() == "200 000 cr"  # l'espace fine insécable de `fmt_merits`, comme la puce
    amount.lineEdit().setText("1 234 cr")  # une espace ordinaire tapée se lit aussi
    amount.interpretText()
    assert amount.value() == 1234
    amount.setValue(0)
    assert amount.text() == "aucun"
    population = destinations_qt.DecimalBox()
    population.setRange(0, 100000)
    population.setDecimals(1)
    population.setSuffix(" M hab.")
    population.setValue(12.5)
    assert population.text() == "12,5 M hab."
    try:
        i18n.install("en")
        terms.install(terms.resolve(None, i18n.current()))  # comme la fenêtre : les termes suivent l'interface
        assert [chip["text"] for chip in present.filter_chips(spec, mining=True)] == ["PP state: Fortified"]
        english = destinations_qt.DecimalBox()
        english.setRange(0, 100000)
        english.setDecimals(1)
        english.setValue(12.5)
        assert english.text() == "12.5"
        english.lineEdit().setText("7.25")
        english.interpretText()
        assert english.value() == 7.2 or english.value() == 7.3
        line = present.rate_reference_line(row)
        assert line == (
            "at best ×1.50: Zemina Torval in SSP and BFP Standard (×1.83 in your power's ⌖ Powerplay target)"
        )
        assert present.filter_chips(present.CandidateFilter(state="Stronghold"), mining=True)[0]["text"] == (
            "PP state: Stronghold"
        )
    finally:
        i18n.install("fr")
        terms.install("fr")
    chips = present.filter_chips(present.CandidateFilter(state="Stronghold"), mining=True)
    assert chips[0]["text"] == f"État PP : {terms.term('pp_state', 'Stronghold')}"


def test_the_search_is_not_remembered_from_one_launch_to_the_next(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relevé du vérificateur, 29/09/2026 : le texte cherché se gardait dans `ui:candidates_filter`, et une relance
    rouvrait une table filtrée par un nom tapé la veille. La recherche ne se mémorise plus ; les autres filtres, si."""
    import json

    from emerit.storage import db, repo

    rows = _store_destinations(settings)
    conn = db.connect(settings.db_path)
    stored = present.CandidateFilter(search="Alpha", commodity="platine").as_dict()
    repo.set_meta(conn, "ui:candidates_filter", json.dumps(stored))
    conn.commit()
    conn.close()
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        assert window.search_filter.text() == "" and window.commodity_filter.text() == "platine"
        window.search_filter.setText("Beta")
        window.refresh_candidates_table(force=True)
        remembered = json.loads(engine.ui_state("candidates_filter") or "{}")
        assert remembered["search"] == "" and remembered["commodity"] == "platine"
    finally:
        _close(app, engine, window)


def test_context_change_retires_old_navigation_and_destination_until_new_admission(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.app import qt as qt_module
    from emerit.candidates import Candidate

    _store_destinations(settings)
    rows = [
        Candidate(system_address=41000 + i, system_name=f"Context {i:03d}", status="recommandable") for i in range(60)
    ]
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        window.refresh_candidates_table(force=True)
        assert len(window.visible_rows) == 25 and window.next_page_button.isEnabled()
        assert window._table_displayed_destination is not None
        requests = []
        original_request = window._request_view
        monkeypatch.setattr(
            window, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply))
        )
        # Hold a real page change, then change context twice back to A.
        window.set_candidate_page(1)
        old_compute, old_apply = requests[-1][1:]
        old_page = old_compute()
        window.search_filter.setText("Context 00")
        assert window.page_index == 0 and window.visible_rows == []
        assert window._rows_filtered == 0 and window._table_displayed_destination is None
        assert not window.previous_page_button.isEnabled() and not window.next_page_button.isEnabled()
        b_compute, b_apply = requests[-1][1:]
        b_page = b_compute()
        window.search_filter.setText("")
        assert window._table_displayed_destination is None and window._rows_filtered == 0
        count = len(requests)
        window.next_page_button.click()
        window.set_candidate_page(1)
        assert len(requests) == count and window.page_index == 0 and window._page_pending_previous is None
        old_apply(old_page)
        b_apply(b_page)
        assert window.visible_rows == [] and window._table_displayed_destination is None
        assert window.page_index == 0 and not window.next_page_button.isEnabled()

        def fail(*_args, **_kwargs):
            raise RuntimeError("Synthetic failure")

        compute, apply = requests[-1][1:]
        with monkeypatch.context() as patch:
            patch.setattr(window, "_compute_table", fail)
            patch.setattr(qt_module, "_table_read_reason", fail)
            failure = compute()
        apply(failure)
        assert window._ranking_display_state == "unavailable"
        assert window.visible_rows == [] and window._table_displayed_destination is None
        assert not window.next_page_button.isEnabled() and window._page_pending_previous is None
        assert "conservée" not in window.rows_label.text()
        monkeypatch.setattr(window, "_request_view", original_request)
        window.refresh_candidates_table(force=True)
        assert len(window.visible_rows) == 25 and window.next_page_button.isEnabled()
        window.next_page_button.click()
        assert window.page_index == 1 and len(window.visible_rows) == 25
    finally:
        _close(app, engine, window)


def test_page_size_change_retires_old_count_until_new_page_is_admitted(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.candidates import Candidate

    _store_destinations(settings)
    rows = [Candidate(system_address=42000 + i, system_name=f"Size {i:03d}", status="recommandable") for i in range(60)]
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        window.refresh_candidates_table(force=True)
        assert window.next_page_button.isEnabled()
        requests = []
        original_request = window._request_view
        monkeypatch.setattr(
            window, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply))
        )
        window.set_row_limit(50)
        assert window.visible_rows == [] and window._rows_filtered == 0
        assert window._table_displayed_destination is None and not window.next_page_button.isEnabled()
        count = len(requests)
        window.set_candidate_page(1)
        assert len(requests) == count and window.page_index == 0
        monkeypatch.setattr(window, "_request_view", original_request)
        window.refresh_candidates_table(force=True)
        assert len(window.visible_rows) == 50 and window.next_page_button.isEnabled()
        window.next_page_button.click()
        assert window.page_index == 1 and len(window.visible_rows) == 10
    finally:
        _close(app, engine, window)


def test_sort_and_columns_keep_the_displayed_ranking_current_and_reopen_with_the_profile(settings, monkeypatch):
    from emerit.app import destinations_view

    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.show_destinations()
        window.refresh_candidates()
        window.on_header_clicked(present.COLUMN_INDEX["system"])
        window.set_columns({"system", "score", "distance"})
        assert engine.flush_writes(5)
        window.refresh_candidates_table(force=True)
        assert window._ranking_display_state == "current"
        names = [row["system_name"] for row in window.visible_rows]
        assert len(names) == 4 and names == sorted(names)
        wanted_sort, wanted_columns = window.sort_spec, window.candidate_columns
        assert present.parse_sort(engine.ui_state("candidates_sort")) == wanted_sort
        assert destinations_view.read_columns(engine.ui_state("candidates_columns")) == wanted_columns
    finally:
        _close(app, engine, window)
    app, engine, window = _window(settings, monkeypatch)
    try:
        assert window.sort_spec == wanted_sort and window.candidate_columns == wanted_columns
    finally:
        _close(app, engine, window)
