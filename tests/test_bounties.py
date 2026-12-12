# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Chasse aux primes : ce que tes kills ont payé, et ce qu'Emerit en fait pour classer les systèmes.

Règles du jeu appliquées ici (voir `docs/activites_powerplay.md`) : les mérites d'une prime tombent à la
destruction, pas à l'encaissement ; ils ne paient qu'en acquisition et en renforcement, jamais en déstabilisation — sauf
contre Archon Delaine, qui y est vulnérable.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import terms, trials
from emerit.config import Settings
from emerit.rules import load_rules
from emerit.score import calibrate, fmt_merits
from emerit.sheet import plain
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_trials import _ev

RULES = load_rules()
NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UTC)


def _hunt() -> list[dict[str, Any]]:
    """Une chasse chez toi, une chasse en système neutre, et des mérites d'ailleurs au milieu."""
    return [
        _ev("17:59:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("17:59:10", "LoadGame", Commander="Secret", FID="F1", Ship="Type11", Credits=1, Loan=0),
        _ev(
            "18:00:00",
            "Location",
            StarSystem="Chez Nous",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="A. Lavigny-Duval",
            Powers=["A. Lavigny-Duval"],
            PowerplayState="Fortified",
        ),
        _ev("18:09:00", "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO79_TITLE;", Threat=4),
        # deux kills primés, chacun payé dans la seconde : 500 000 cr pour 100 mérites, soit 5 000 cr par mérite
        _ev("18:10:00", "Bounty", TotalReward=500_000, VictimFaction="Pirates", Target_Localised="Python"),
        _ev("18:10:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=100, TotalMerits=100),
        _ev("18:20:00", "Bounty", TotalReward=250_000, VictimFaction="Pirates", Target_Localised="Anaconda"),
        _ev("18:20:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=50, TotalMerits=150),
        _ev("18:25:00", "Bounty", TotalReward=500_000, VictimFaction="Pirates", Target_Localised="Python"),
        _ev("18:25:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=100, TotalMerits=250),
        # une affectation rendue juste après un petit kill : ses 1 500 mérites ne sont pas ceux de la prime (D195)
        _ev("18:30:00", "Bounty", TotalReward=1_000, VictimFaction="Pirates", Target_Localised="Sidewinder"),
        _ev("18:30:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=1500, TotalMerits=1750),
        # système neutre : l'acquisition paie mieux, 500 000 cr pour 200 mérites
        _ev(
            "19:00:00",
            "FSDJump",
            StarSystem="Neutre",
            SystemAddress=901,
            StarPos=[5.0, 0.0, 0.0],
            PowerplayState="Unoccupied",
        ),
        _ev("19:04:00", "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO42_TITLE;"),
        _ev("19:05:00", "Bounty", TotalReward=500_000, VictimFaction="Pirates", Target_Localised="Krait"),
        _ev("19:05:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=200, TotalMerits=1950),
        _ev("19:12:00", "Bounty", TotalReward=500_000, VictimFaction="Pirates", Target_Localised="Krait"),
        _ev("19:12:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=200, TotalMerits=2150),
        _ev("19:18:00", "Bounty", TotalReward=500_000, VictimFaction="Pirates", Target_Localised="Krait"),
        _ev("19:18:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=200, TotalMerits=2350),
        # système ennemi : le kill est primé en crédits, mais la sape ne paie pas de mérites aux primes
        _ev(
            "19:30:00",
            "FSDJump",
            StarSystem="Ennemi",
            SystemAddress=902,
            StarPos=[9.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Exploited",
        ),
        _ev("19:35:00", "Bounty", TotalReward=800_000, VictimFaction="Pirates", Target_Localised="Python"),
        # retour chez soi : les merites d'une remise arrivent AVANT l'evenement de vente, un par systeme
        _ev(
            "20:00:00",
            "FSDJump",
            StarSystem="Chez Nous",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="A. Lavigny-Duval",
            Powers=["A. Lavigny-Duval"],
            PowerplayState="Fortified",
        ),
        # un vaisseau engagé auprès d'une autre puissance : 400 cr de prime, mais 207 mérites
        _ev("20:04:00", "Bounty", TotalReward=400, VictimFaction="Zemina Torval", Target_Localised="Eagle"),
        _ev("20:04:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=207, TotalMerits=2557),
        _ev(
            "20:05:00",
            "Docked",
            StationName="Port",
            StationType="Coriolis",
            MarketID=700,
            StarSystem="Chez Nous",
            SystemAddress=900,
        ),
        _ev("20:06:00", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=120, TotalMerits=2677),
        _ev("20:06:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=80, TotalMerits=2757),
        _ev(
            "20:06:02",
            "MultiSellExplorationData",
            Discovered=[{"SystemName": "A", "NumBodies": 4}, {"SystemName": "B", "NumBodies": 7}],
            BaseValue=1_000_000,  # les mérites suivent le brut ; la station en retient 5 %
            TotalEarnings=950_000,
        ),
        _ev("20:07:00", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=50, TotalMerits=2807),
        # scans : les mérites suivent l'action d'une seconde ; un scan sur deux ne paie rien
        _ev("20:08:00", "ShipTargeted", ScanStage=3, PilotRank="Expert", Ship="anaconda"),
        _ev("20:08:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=12, TotalMerits=2819),
        _ev("20:08:30", "ShipTargeted", ScanStage=3, PilotRank="Novice", Ship="sidewinder"),
        _ev("20:09:00", "DataScanned", Type="$Datascan_ShipUplink;"),
        _ev("20:09:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=800, TotalMerits=3619),
        # une livraison de marchandises Powerplay : elle se compte à l'unité livrée
        _ev("20:10:00", "PowerplayDeliver", Type="lavignystrategicdata", Type_Localised="Rapports", Count=10),
        _ev("20:10:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=60, TotalMerits=3679),
        # trois holo-écrans repiratés : valeur fixe, deux secondes après le piratage
        _ev("20:11:00", "HoloscreenHacked", PowerBefore="Li Yong-Rui", PowerAfter="A. Lavigny-Duval"),
        _ev("20:11:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=43, TotalMerits=3722),
        _ev("20:12:30", "HoloscreenHacked", PowerBefore="Yuri Grom", PowerAfter="A. Lavigny-Duval"),
        _ev("20:12:32", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=43, TotalMerits=3765),
        _ev("20:14:00", "HoloscreenHacked", PowerBefore="Nakato Kaine", PowerAfter="A. Lavigny-Duval"),
        _ev("20:14:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=43, TotalMerits=3808),
        # une revente à forte marge : 100 t achetées 1 000, revendues 2 000 la tonne (100 % de marge)
        _ev(
            "20:15:00",
            "MarketSell",
            MarketID=700,
            Type="silver",
            Count=100,
            SellPrice=2000,
            TotalSale=200_000,
            AvgPricePaid=1000,
        ),
        _ev("20:15:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=7, TotalMerits=3815),
        _ev(
            "20:07:01",
            "SellOrganicData",
            BioData=[{"Genus": "$Codex_Ent_Bacterial_Genus_Name;", "Value": 4_000_000, "Bonus": 1_000_000}],
        ),
        _ev("19:40:00", "Shutdown"),
    ]


def _prepare(settings: Settings) -> sqlite3.Connection:
    from emerit.collector import run_backfill

    write_journal(settings.journal_dir, "Journal.2026-09-22T175900.01.log", _hunt())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    trials.rebuild(conn, settings, RULES)
    return conn


def test_the_journal_says_what_each_kill_paid(settings: Settings) -> None:
    conn = _prepare(settings)
    rows = conn.execute("SELECT star_system, pp_activity, amount, merits FROM bounties ORDER BY killed_at").fetchall()
    assert [(r["star_system"], r["amount"], r["merits"]) for r in rows] == [
        ("Chez Nous", 500_000, 100),
        ("Chez Nous", 250_000, 50),
        ("Chez Nous", 500_000, 100),
        ("Chez Nous", 1_000, None),  # les 1 500 mérites de l'assignation ne sont pas ceux de cette prime
        ("Neutre", 500_000, 200),
        ("Neutre", 500_000, 200),
        ("Neutre", 500_000, 200),
        ("Ennemi", 800_000, None),  # la sape ne paie pas les primes, sauf chez Archon Delaine
        ("Chez Nous", 400, 207),  # un vaisseau de puissance : la prime en crédits n'explique rien
    ]
    assert [r["pp_activity"] for r in rows] == (
        ["reinforcement"] * 4 + ["acquisition"] * 3 + ["undermining", "reinforcement"]
    )
    conn.close()


def test_your_rates_come_out_of_your_own_kills(settings: Settings) -> None:
    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    assert cal.bounty_rate_by_target == {"reinforcement": 5000.0, "acquisition": 2500.0}
    assert cal.bounty_target_samples == {"reinforcement": 3, "acquisition": 3}
    # par système ET par effet (D195) : la mesure faite chez toi ne dit rien d'un autre effet
    assert cal.bounty_rates[(900, "reinforcement")] == 5000.0 and cal.bounty_samples[(900, "reinforcement")] == 3
    # ton débit : la chasse de Chez Nous a duré vingt minutes pour 751 000 cr, celle de Neutre sept pour 1 M
    assert cal.bounty_credits_per_hour and cal.bounty_hour_samples == 2
    conn.close()


def test_bounties_pay_at_home_and_in_neutral_space_but_not_in_enemy_systems(settings: Settings) -> None:
    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    here = engine.Candidate(system_address=900, system_name="Chez Nous", pp_activity="reinforcement")
    here.res_level = "res_high"
    score = engine.bounty_score(here, RULES, cal, address=900)
    assert score is not None and score.confidence == "A"
    assert score.merits_per_hour == pytest.approx(cal.bounty_credits_per_hour / 5000.0, rel=1e-3)
    assert f"{fmt_merits(5000)} cr par mérite" in score.detail and "mesuré ici" in score.detail
    # système ennemi : les primes n'y sapent rien, donc aucune estimation
    enemy = engine.Candidate(
        system_address=902, system_name="Ennemi", pp_activity="undermining", controlling_power="Zemina Torval"
    )
    enemy.res_level = "res_hazardous"
    assert engine.bounty_score(enemy, RULES, cal, address=902) is None
    # sauf chez Archon Delaine, qui y est vulnérable
    delaine = engine.Candidate(
        system_address=903, system_name="Kumo", pp_activity="undermining", controlling_power="Archon Delaine"
    )
    delaine.res_level = "res_hazardous"
    assert engine.bounty_score(delaine, RULES, cal, address=903) is not None
    # sans RES relevé ni prime touchée sur place, rien à estimer : on ne sait pas où chasser
    blind = engine.Candidate(system_address=904, system_name="Inconnu", pp_activity="reinforcement")
    assert engine.bounty_score(blind, RULES, cal, address=904) is None
    conn.close()


def test_the_table_says_which_activity_pays_best_here(settings: Settings) -> None:
    from emerit.app import present

    row = {
        "best_activity": "bounty_hunting",
        "best_activity_label": "Chasse aux primes",
        "activity_scores": [
            {
                "key": "bounty_hunting",
                "label": "Chasse aux primes",
                "merits_per_hour": 4232.3,
                "confidence": "A",
                "detail": "10 M cr/h de primes, 2 377 cr par mérite",
            },
            {
                "key": "sell_mined_resources",
                "label": "Vendre du minerai extrait",
                "merits_per_hour": 477.0,
                "confidence": "C",
                "detail": "chaîne complète du minage",
            },
        ],
    }
    assert present.doing_text(row) == "primes"
    assert present.doing_text({"best_activity": "sell_mined_resources"}) == "minage"
    assert present.doing_text({}) == "-"
    tip = present.doing_tooltip(row)
    # chaque activité nommée par sa clé, dans les termes du client (D219), jamais par le libellé rangé avec la ligne
    assert (
        tip.startswith(f"Chasse aux primes : {fmt_merits(4232.3)} mérites/h (A)")
        and "Vente de ressources minées" in tip
    )
    assert present.sort_value("doing", row) == "bounty_hunting"
    assert present.CANDIDATE_COLUMNS[present.COLUMN_INDEX["doing"]] == "Activité"


def test_the_table_keeps_the_activity_it_retained(settings: Settings) -> None:
    """La colonne « À faire » et l'infobulle du score lisent l'activité retenue DANS la ligne enregistrée.

    Relevé par l'utilisateur le 22 septembre 2026 : la colonne restait vide parce que le décodeur d'une ligne
    de candidat ne recopiait pas `best_activity` hors de l'évidence."""
    from emerit.app import present, views

    conn = _prepare(settings)
    candidate = engine.evaluate_one(
        conn, 900, "Chez Nous", settings, RULES, activities=frozenset(engine.SCOREABLE_ACTIVITIES)
    )
    engine.store(conn, settings, [candidate], {"activities": sorted(engine.SCOREABLE_ACTIVITIES)})
    conn.commit()
    row = views.candidates_view(conn)["rows"][0]
    assert row["best_activity"] and row["activity_scores"]
    assert present.doing_text(row) != "-"
    assert "mérites/h" in present.doing_tooltip(row)
    conn.close()


def test_changing_the_ticks_reranks_the_table_instead_of_recomputing_it(settings: Settings) -> None:
    """Legacy reranking stays distinct from a newly calculated, sealed and admitted Engine ranking."""
    from emerit.app.engine import AppEngine
    from tests.test_candidates import _res

    conn = _prepare(settings)
    _res(conn, 900, "res_high", "journal", 5)  # Include the synthetic site in the evaluator's real universe.
    conn.commit()
    candidate = engine.evaluate_one(
        conn, 900, "Chez Nous", settings, RULES, now=NOW, activities=frozenset({"sell_mined_resources"})
    )
    run_id = engine.store(
        conn,
        settings,
        [candidate],
        {"activities": ["sell_mined_resources"], engine.ALL_ACTIVITIES_KEY: sorted(engine.SCOREABLE_ACTIVITIES)},
    )
    conn.commit()
    row = conn.execute("SELECT evidence FROM candidates WHERE run_id = ?", (run_id,)).fetchone()
    before = json.loads(row["evidence"])
    assert before["best_activity"] is None and before["merits_per_hour_est"] is None
    assert before["chosen_activities"] == ["sell_mined_resources"]
    mining = next(score for score in before["activity_scores"] if score["key"] == "sell_mined_resources")
    assert mining["decision_state"] == "unavailable"
    assert engine.rerank(conn, run_id, frozenset({"bounty_hunting"})) == 1
    conn.commit()
    after = json.loads(
        conn.execute("SELECT evidence FROM candidates WHERE run_id = ?", (run_id,)).fetchone()["evidence"]
    )
    assert after["best_activity"] == "bounty_hunting" and after["merits_per_hour_est"]
    assert after["chosen_activities"] == ["bounty_hunting"]
    assert after["activity_scores"] == before["activity_scores"]  # rien n'a été réévalué
    conn.close()
    # The Engine never mutates the historical run when the selected activities change.
    app_engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        app_engine._job_role_context()
        app_engine.set_activities({"holoscreen_hacking"})
        assert app_engine.flush_writes()
        assert app_engine.activities == frozenset({"holoscreen_hacking"})
        again = db.connect_readonly(settings.db_path)
        try:
            old = json.loads(
                again.execute("SELECT evidence FROM candidates WHERE run_id = ?", (run_id,)).fetchone()["evidence"]
            )
            assert old == after
        finally:
            again.close()
        app_engine._job_candidates()
        acquired = app_engine._ranking_acquire("automatic")
        assert acquired is not None
        stack, current, decision, epoch, publication = acquired
        try:
            assert decision.state == "current" and current.head.run_id != run_id
            result = current.reader.connection.execute(
                "SELECT evidence FROM candidates WHERE run_id = ? AND system_address = ?", (current.head.run_id, 900)
            ).fetchone()
            assert result is not None
            assert json.loads(result["evidence"])["chosen_activities"] == ["holoscreen_hacking"]
            old_after_publication = current.reader.connection.execute(
                "SELECT evidence FROM candidates WHERE run_id = ?", (run_id,)
            ).fetchone()
            assert old_after_publication is not None and json.loads(old_after_publication["evidence"]) == after
            assert app_engine._ranking_finish(current, epoch, publication, "automatic").state == "current"
        finally:
            stack.close()
    finally:
        app_engine.stop()


def test_the_rules_tab_gives_a_range_of_merits_per_hour(settings: Settings) -> None:
    """L'onglet Règles dit ce que chaque activité rapporte sur TA table, de la plus payante à la moins."""
    from emerit import activities as activities_doc
    from emerit.app import views

    conn = _prepare(settings)
    candidate = engine.evaluate_one(
        conn, 900, "Chez Nous", settings, RULES, now=NOW, activities=frozenset(engine.SCOREABLE_ACTIVITIES)
    )
    engine.store(conn, settings, [candidate], {"activities": sorted(engine.SCOREABLE_ACTIVITIES)})
    conn.commit()
    ranges = views.activity_ranges(conn)
    assert "bounty_hunting" in ranges and ranges["bounty_hunting"][3] == 1
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    doc = activities_doc.rules_document(RULES, settings, cal, {900: "Chez Nous"}, ranges)
    section = next(s for s in doc.sections if s.title.startswith("Ce que chaque activité rapporte"))
    rows = next(payload for kind, payload in section.blocks if kind == "table").rows
    assert rows and all("mérites/h" in row[1] for row in rows)
    # les médianes descendent : la première ligne est la plus payante
    values = [float(row[1].replace(" ", "").split()[0]) for row in rows]
    assert values == sorted(values, reverse=True)
    # et le catalogue porte la fourchette en colonne
    catalogue = next(s for s in doc.sections if s.title.startswith("Ce qui rapporte"))
    table = next(payload for kind, payload in catalogue.blocks if kind == "table")
    assert "Mérites/h sur ta table" in table.columns
    conn.close()


def test_every_offered_activity_can_be_ticked(settings: Settings) -> None:
    """La barre propose `SCOREABLE_ACTIVITIES` : le moteur doit les accepter toutes, et chacune seule.

    Relevé par l'utilisateur le 22 septembre 2026 : cocher les six autres activités donnait « activités
    invalides », le moteur ne connaissant encore que les deux cochées par défaut."""
    from emerit.app.engine import AppEngine

    conn = _prepare(settings)
    conn.close()
    app_engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    assert engine.DEFAULT_ACTIVITIES <= frozenset(engine.SCOREABLE_ACTIVITIES)
    for key in engine.SCOREABLE_ACTIVITIES:
        app_engine.set_activities({key})
        assert app_engine.activities == frozenset({key})
    app_engine.set_activities(frozenset(engine.SCOREABLE_ACTIVITIES))
    assert app_engine.activities == frozenset(engine.SCOREABLE_ACTIVITIES)
    with pytest.raises(ValueError):
        app_engine.set_activities(frozenset())
    with pytest.raises(ValueError):
        app_engine.set_activities({"sell_rare_goods"})  # au catalogue, mais pas encore chiffrée


def test_the_window_remembers_the_activities_you_ticked(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app import present
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _prepare(settings)
    conn.close()
    app = QApplication.instance() or QApplication([])
    app_engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    window = MainWindow(app_engine, settings)
    try:
        # la barre propose toutes les activités qu'Emerit sait chiffrer, deux cochées par défaut
        # la barre d'état dit ce qui tourne, et ce qui vient de finir
        window.on_engine_event("job", {"label": "table des destinations", "status": "en cours", "running": True})
        assert window.statusBar().currentMessage() == "table des destinations en cours…"
        window.on_engine_event("candidates", {"reranked": True})
        assert window.statusBar().currentMessage() == "classement mis à jour pour ces activités"
        # l'encart de « Ce que j'évalue » propose toutes les activités qu'Emerit sait chiffrer, deux cochées par défaut
        editor = window.profile_editor
        boxes = editor.activity_boxes
        window.open_profile_editor()
        assert set(boxes) == set(engine.SCOREABLE_ACTIVITIES)
        assert {k for k, box in boxes.items() if box.isChecked()} == engine.DEFAULT_ACTIVITIES
        boxes["bounty_hunting"].setChecked(False)
        assert app_engine.activities == engine.DEFAULT_ACTIVITIES  # rien ne part avant « Appliquer »
        editor.apply()
        assert app_engine.activities == frozenset({"sell_mined_resources"})
        again = db.connect(settings.db_path)
        assert repo.chosen_activities(again, engine.DEFAULT_ACTIVITIES) == frozenset({"sell_mined_resources"})
        again.close()
        # tout décocher n'a pas de sens : le score n'aurait plus d'origine ; « Appliquer » attend une activité
        window.open_profile_editor()
        boxes["sell_mined_resources"].setChecked(False)
        assert not editor.apply_button.isEnabled() and "au moins une activité" in editor.message.text()
        editor.apply()
        assert app_engine.activities == frozenset({"sell_mined_resources"})
        # sans le minage, ce qui ne parle que de vente est grisé ; le RES reste, on y chasse aussi
        boxes["bounty_hunting"].setChecked(True)
        assert editor.apply_button.isEnabled() and editor.activity_choices.problem() == ""
        assert editor._roles_context["fleet_status"] == "received"
        assert editor._roles_context["fleet_complete"] is False
        assert editor.message.isVisible()
        assert editor.message.text() == "La liste des vaisseaux reçue peut être incomplète."
        assert not editor.roles_retry_button.isVisible()
        assert not editor.capacity_box.isEnabled() and "coche « Minage »" in editor.capacity_box.toolTip()
        assert not any(box.isEnabled() for box in editor.method_boxes.values())
        window.commodity_filter.setText("platine")  # un filtre de vente posé avant de ne plus miner
        window.bgs_filter.addItem("Boom", "Boom")  # et un état BGS, qui ne parle pas que de vente
        window.bgs_filter.setCurrentIndex(window.bgs_filter.findData("Boom"))
        assert [chip.text() for chip in window.filter_chips] == [
            "Marchandise : platine  ✕",
            "État BGS : Essor économique  ✕",  # le terme du client français (D219), la clé pour donnée
        ]
        editor.apply()
        assert app_engine.activities == frozenset({"bounty_hunting"})
        # les champs du minage se masquent avec la mention (tout le groupe Site ; marchandise, prix et demande de
        # Vente ; le pad ; la vulnérabilité au minage) ; leurs valeurs restent sans filtrer (plus de puce), la mention
        # le dit. L'âge des prix et l'état BGS filtrent toujours : ils restent à l'écran, avec leur puce
        assert window.filter_groups["site"].isHidden() and not window.filter_groups["sale"].isHidden()
        for widget in (window.commodity_filter, window.price_min, window.price_max, window.demand_filter):
            assert widget.isHidden()
        assert not window.age_filter.isHidden() and not window.bgs_filter.isHidden()
        assert window._pad_pair.isHidden() and window.vulnerable_filter.isHidden()
        assert not window.mining_note.isHidden() and not window.filter_groups["powerplay"].isHidden()
        assert not window.mining_hidden.isHidden()
        assert window.mining_hidden.text() == "filtres de minage masqués (minage non pratiqué)"
        assert "Marchandise : platine" in window.mining_hidden.toolTip()
        assert [chip.text() for chip in window.filter_chips] == ["État BGS : Essor économique  ✕"]
        assert window._current_filter().bgs_state == "Boom"
        # la grille du groupe Powerplay se refait sans trou : « PV forteresse » prend la place de la vulnérabilité
        grid = window.filter_groups["powerplay"].grid
        assert grid.getItemPosition(grid.indexOf(window.carrier_filter))[:2] == (3, 2)
        # panneau ouvert, sa note porte la mention : elle ne se répète pas en zone C
        window._show_filters_panel(True)
        assert window.mining_hidden.isHidden() and not window.mining_note.isHidden()
        window._show_filters_panel(False)
        assert not window.mining_hidden.isHidden()
        window.bgs_filter.setCurrentIndex(0)
        assert window._current_filter().commodity == "" and window._ui_filter().commodity == "platine"
        assert window.res_filter.isEnabled() and window.power_filter.isEnabled()
        assert "minage (" not in window.profile_summary.text() and "soute" not in window.profile_summary.text()
        # les colonnes qui ne parlent que de vente disparaissent : elles laisseraient croire qu'elles comptent ; le
        # masquage s'ajoute au choix de colonnes (lot B, tranche 8) : ici toutes, pour voir celles qui restent
        window.set_columns(present.COLUMN_KEYS)
        table = window.candidates_table
        for key in ("per_ton", "bgs", "rate", "commodity", "price", "demand", "station", "site", "hotspots"):
            assert table.isColumnHidden(present.COLUMN_INDEX[key]), key
        for key in ("score", "doing", "res", "power", "penalties"):  # le taux, lui, est un taux de minage
            assert not table.isColumnHidden(present.COLUMN_INDEX[key]), key
        # le minage revient : tout se rallume, avec ses infobulles d'origine
        window.open_profile_editor()
        boxes["sell_mined_resources"].setChecked(True)
        assert editor.capacity_box.isEnabled() and "soute" in editor.capacity_box.toolTip().lower()
        editor.apply()
        assert not table.isColumnHidden(present.COLUMN_INDEX["per_ton"])
        # ils reviennent tels qu'ils étaient
        assert not window.filter_groups["sale"].isHidden() and window.mining_hidden.isHidden()
        assert window.commodity_filter.text() == "platine" and window._current_filter().commodity == "platine"
        assert [chip.text() for chip in window.filter_chips] == ["Marchandise : platine  ✕"]
        assert not window.commodity_filter.isHidden() and not window.vulnerable_filter.isHidden()
        assert grid.getItemPosition(grid.indexOf(window.carrier_filter))[:2] == (3, 3)
    finally:
        window.timer.stop()
        app_engine.unsubscribe(window.listener)
        window.close()
        app_engine.stop()
        app.processEvents()


def test_a_hunting_ground_without_a_market_still_gets_a_score(settings: Settings) -> None:
    """Sans marché il n'y a rien à miner, mais les primes se paient à la destruction : le système reste évalué.

    Le système du test n'a ni station ni RES relevé ; ce sont tes propres primes sur place qui prouvent qu'on y
    chasse (le journal ne dit pas où le kill a eu lieu, seulement dans quel système).
    """
    conn = _prepare(settings)
    here = engine.evaluate_one(conn, 900, "Chez Nous", settings, RULES, now=NOW)
    assert here.status != "exclu"
    assert here.best_activity == "bounty_hunting" and here.merits_per_hour_est
    # toutes les activités sont chiffrées d'avance, cochées ou non : changer les cases ne demande plus
    # qu'un nouveau classement des lignes, pas une nouvelle évaluation
    ticked = here.chosen_activities
    assert {s["key"] for s in here.activity_scores} - set(ticked)
    assert [s["key"] for s in here.activity_scores if s["key"] in ticked][0] == "bounty_hunting"
    # sans les primes cochées, il ne reste que le minage, qui n'a rien à vendre ici : plus de score
    without = engine.evaluate_one(
        conn, 900, "Chez Nous", settings, RULES, now=NOW, activities=frozenset({"sell_mined_resources"})
    )
    assert without.merits_per_hour_est is None and without.best_activity is None
    assert without.chosen_activities == ["sell_mined_resources"]
    mining = next(score for score in without.activity_scores if score["key"] == "sell_mined_resources")
    assert mining["decision_state"] == "unavailable"
    conn.close()


def test_the_sheet_compares_the_activities_you_ticked(settings: Settings) -> None:
    """La fiche dit ce que vaut chaque activité cochée, et prévient quand les facteurs affichés sont ceux du minage."""
    from emerit import sheet

    conn = _prepare(settings)
    candidate = engine.evaluate_one(conn, 900, "Chez Nous", settings, RULES, now=NOW)
    doc = sheet.document(sheet.build(conn, candidate, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    score = next(s for s in doc.sections if s.title.startswith("Score"))
    table = next(payload for kind, payload in score.blocks if kind == "table")
    assert table.columns[0] == "Activité" and plain(table.rows[0][0]) == terms.term("activity", "bounty_hunting")
    assert table.rows[0][1].endswith("mérites/h") and table.rows[0][2] == "A"
    notes = [payload for kind, payload in score.blocks if kind == "note"]
    assert any("ceux du minage" in note for note in notes)
    conn.close()


def test_a_nav_beacon_is_a_hunting_ground_too(settings: Settings) -> None:
    """Les pirates ne sont pas qu'en RES : toute balise de navigation en attire, la version endommagée surtout."""
    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    peopled = engine.Candidate(system_address=905, system_name="Peuplé", pp_activity="reinforcement")
    peopled.population = 120_000
    score = engine.bounty_score(peopled, RULES, cal, address=905)
    assert score is not None and score.merits_per_hour
    beacon = terms.term("site", "nav_beacon")
    assert f"{beacon}, sans RES relevé" in score.detail and "mesurée(s) sur ce terrain" in score.detail
    # ni RES, ni population, ni prime touchée : rien ne dit où chasser
    empty = engine.Candidate(system_address=906, system_name="Désert", pp_activity="reinforcement")
    assert engine.bounty_score(empty, RULES, cal, address=906) is None
    conn.close()


def test_a_system_where_nothing_ticked_pays_says_so(settings: Settings) -> None:
    """Primes seules dans un système ennemi : pas de score, et la raison écrite noir sur blanc."""
    conn = _prepare(settings)
    enemy = engine.evaluate_one(conn, 902, "Ennemi", settings, RULES, now=NOW, activities=frozenset({"bounty_hunting"}))
    assert enemy.merits_per_hour_est is None
    assert any("aucune activité cochée ne paie" in reason for reason in enemy.reasons)
    conn.close()


def test_the_banner_says_what_was_evaluated() -> None:
    from emerit.app import present

    assert present.evaluated_text({"activities": ["bounty_hunting"]}, RULES) == "primes"
    both = present.evaluated_text(
        {"activities": ["bounty_hunting", "sell_mined_resources"], "mining_methods": ["laser", "core"]}, RULES
    )
    assert both == "primes + minage laser, cœur"
    # une table d'avant les activités ne dit rien d'elles : c'est du minage
    assert present.evaluated_text({"mining_methods": ["laser"]}, RULES) == "minage laser"


def test_the_ground_you_hunt_on_changes_the_rate(settings: Settings) -> None:
    """Un RES Danger n'a rien à voir avec une balise : le débit se mesure par terrain, pas en moyenne."""
    conn = _prepare(settings)
    sites = [r[0] for r in conn.execute("SELECT site FROM bounties ORDER BY killed_at")]
    assert sites[:4] == ["res_hazardous"] * 4 and sites[4:7] == ["nav_beacon"] * 3
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    assert set(cal.bounty_speed_by_site) == {"res_hazardous", "nav_beacon"}
    assert cal.bounty_site_samples == {"res_hazardous": 1, "nav_beacon": 1}
    # le système retient son meilleur RES connu, et c'est ce terrain qui donne le débit
    haz = engine.Candidate(system_address=907, system_name="Danger", pp_activity="reinforcement")
    haz.res_level = "res_hazardous"
    score = engine.bounty_score(haz, RULES, cal, address=907)
    assert score is not None and f"{engine.res_text('res_hazardous')} (1 chasse(s) mesurée(s)" in score.detail
    assert score.merits_per_hour == pytest.approx(cal.bounty_speed_by_site["res_hazardous"] / 5000.0, rel=1e-3)
    # un terrain jamais chassé retombe sur la médiane de toutes tes chasses, et le dit
    plain = engine.Candidate(system_address=908, system_name="Pauvre", pp_activity="reinforcement")
    plain.res_level = "res_low"
    fallback = engine.bounty_score(plain, RULES, cal, address=908)
    assert fallback is not None and "pas de ce terrain" in fallback.detail
    conn.close()


def test_compromised_beacon_speed_uses_the_whole_visit_and_skips_an_interrupted_one(settings: Settings) -> None:
    from emerit.collector import run_backfill

    events = [
        *_hunt()[:3],
        _ev("18:01:00", "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO80_TITLE;"),
        _ev("18:02:00", "Bounty", TotalReward=200_000),
        _ev("18:03:00", "Bounty", TotalReward=100_000),
        _ev("18:11:00", "SupercruiseEntry"),
        _ev("18:11:30", "Bounty", TotalReward=35_000),
        _ev("18:12:00", "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO80_TITLE;"),
        _ev("18:13:00", "Bounty", TotalReward=5_000_000),
        _ev("18:19:00", "Bounty", TotalReward=2_000_000),
        _ev("18:20:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-22T175900.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        sites = [row[0] for row in conn.execute("SELECT site FROM bounties ORDER BY killed_at")]
        beacon = "compromised_nav_beacon"
        assert sites == [beacon, beacon, None, beacon, beacon]
        cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
        assert cal.bounty_speed_by_site == {beacon: 1_800_000}
        assert cal.bounty_site_samples == {beacon: 1}
    finally:
        conn.close()


def test_the_rules_are_readable_in_the_app(settings: Settings) -> None:
    """L'onglet « Règles » dit ce qui paie, où, et ce qu'Emerit compte ou non, avec tes mesures."""
    from emerit import activities as activities_doc
    from emerit import sheet
    from emerit.score import calibrate

    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    doc = activities_doc.rules_document(RULES, settings, cal)
    text = sheet.render_text(doc)
    assert "Chasse aux primes" in text and "déstabilisation contre Archon Delaine" in text
    assert "cr/mérite en acquisition" in text  # le taux mesuré sur tes primes, pas celui des règles
    assert "Sur-renforcement" in text and "non" in text  # les modificateurs non comptés sont dits
    catalogue = next(s for s in doc.sections if s.title.startswith("Ce qui rapporte"))
    table = next(payload for kind, payload in catalogue.blocks if kind == "table")
    assert len(table.rows) == len(RULES.activities) and table.highlight  # les activités chiffrées ressortent
    conn.close()


def test_the_sheet_lists_the_rules_it_applied(settings: Settings) -> None:
    """Une ligne doit pouvoir se vérifier : la fiche dit quelle règle a donné quoi, et d'où elle vient."""
    from emerit import sheet

    conn = _prepare(settings)
    candidate = engine.evaluate_one(conn, 900, "Chez Nous", settings, RULES, now=NOW)
    doc = sheet.document(sheet.build(conn, candidate, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    applied = next(s for s in doc.sections if s.title == "Règles retenues ici")
    table = next(payload for kind, payload in applied.blocks if kind == "table")
    rules_used = {row[0]: [plain(cell) for cell in row] for row in table.rows}
    assert rules_used["Activité retenue"][1].startswith(terms.term("activity", "bounty_hunting"))
    assert terms.term("effect", "reinforcement") in rules_used["Effet Powerplay"][1]
    assert "jamais mesuré" in rules_used["Effet Powerplay"][2]
    assert "destruction" in rules_used["Primes"][1]
    conn.close()


def test_what_you_hand_in_pays_only_at_home(settings: Settings) -> None:
    """Cartographie et exobiologie : les mérites précèdent la vente, et rien ne paie hors de chez toi."""
    conn = _prepare(settings)
    rows = conn.execute("SELECT kind, credits, items, merits, pp_activity FROM handins ORDER BY handed_at").fetchall()
    # les 1 500 mérites tombés après une prime de 1 000 cr : une affectation, sans activité (D195)
    assert [(r["kind"], r["merits"], r["pp_activity"]) for r in rows if r["kind"] == "assignment"] == [
        ("assignment", 1500, None)
    ]
    rows = [r for r in rows if r["kind"] != "assignment"]
    kinds = {r["kind"]: r for r in rows}
    assert kinds["cartography"]["merits"] == 200 and kinds["cartography"]["credits"] == 1_000_000
    assert kinds["cartography"]["items"] == 2  # deux systèmes vendus
    assert kinds["exobiology"]["merits"] == 50 and kinds["exobiology"]["credits"] == 5_000_000
    assert all(r["pp_activity"] == "reinforcement" for r in rows)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    assert cal.handin_rate_by_kind == {"cartography": 5000, "exobiology": 100_000}
    assert cal.handin_rates["cartography"][900] == 5000 and cal.handin_kind_samples["cartography"] == 1
    conn.close()


def test_the_rules_tab_says_where_to_hand_in(settings: Settings) -> None:
    from emerit import activities as activities_doc

    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    doc = activities_doc.rules_document(RULES, settings, cal, {900: "Chez Nous"})
    section = next(s for s in doc.sections if s.title.startswith("Où rendre"))
    table = next(payload for kind, payload in section.blocks if kind == "table")
    flat = " ".join(" ".join(row) for row in table.rows)
    assert "Données cartographiques" in flat and "Chez Nous" in flat
    assert "cr/mérite" in flat
    # le catalogue dit aussi ce que ces activités paient chez toi
    catalogue = next(s for s in doc.sections if s.title.startswith("Ce qui rapporte"))
    rows = next(payload for kind, payload in catalogue.blocks if kind == "table").rows
    carto = next(row for row in rows if plain(row[0]) == terms.term("activity", "cartography"))
    assert "remise(s), chez toi seulement" in carto[-1]
    conn.close()


def test_the_rules_page_states_the_law_of_exploration_data(settings: Settings) -> None:
    """La cartographie a sa loi : la valeur brute, l'arrondi système par système, et rien hors de chez toi."""
    from emerit import activities as activities_doc

    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    doc = activities_doc.rules_document(RULES, settings, cal, {900: "Chez Nous"})
    section = next(s for s in doc.sections if s.title == terms.term("activity", "cartography"))
    rows = next(payload for kind, payload in section.blocks if kind == "table").rows
    flat = " ".join(" ".join(row) for row in rows)
    assert "⌊valeur du système ÷ taux⌋" in flat
    assert "commission de la station" in flat  # ce que la station retient ne change pas les mérites
    assert "système par système" in flat  # l'arrondi, qui fait qu'un petit système ne paie rien
    # et la mesure, faite sur la valeur brute et non sur l'encaissé : 1 000 000 cr pour 200 mérites
    assert "5 000 crédits de valeur brute pour un mérite" in flat
    conn.close()


def test_the_rules_page_states_the_law_of_exobiology(settings: Settings) -> None:
    """L'exobiologie : la prime de premier enregistrement compte, et le lieu change tout."""
    from emerit import activities as activities_doc

    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    doc = activities_doc.rules_document(RULES, settings, cal, {900: "Chez Nous"})
    section = next(s for s in doc.sections if s.title == terms.term("activity", "exobiology"))
    rows = next(payload for kind, payload in section.blocks if kind == "table").rows
    flat = " ".join(" ".join(row) for row in rows)
    assert "prime de premier enregistrement comprise" in flat
    assert "un lot par espèce" in flat  # les mérites encadrent la vente, ils ne la suivent pas
    # la remise du journal vaut 4 M de valeur et 1 M de prime, payés 50 mérites
    assert "100 000 crédits de valeur brute pour un mérite" in flat
    conn.close()


def test_the_rules_page_states_what_a_holoscreen_pays(settings: Settings) -> None:
    """Un écran paie une valeur fixe par système, quelle que soit la puissance affichée avant."""
    from emerit import activities as activities_doc

    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    assert cal.action_yield[("holoscreen", "reinforcement")] == (43.0, 3, 3)
    doc = activities_doc.rules_document(RULES, settings, cal, {900: "Chez Nous"})
    section = next(s for s in doc.sections if s.title.startswith("Piratage d'écrans holographiques"))
    rows = next(payload for kind, payload in section.blocks if kind == "table").rows
    flat = " ".join(" ".join(row) for row in rows)
    assert "drone de reconnaissance" in flat and "1 000 cr d'amende".replace(" ", " ") in flat
    assert "43,0 mérites par écran" in flat
    conn.close()


def test_a_resale_is_not_judged_by_the_law_of_ore(settings: Settings) -> None:
    """A resale keeps its own award when a hand-in follows."""
    conn = _prepare(settings)
    row = conn.execute(
        "SELECT tons, total_sale, avg_price_paid, merits FROM sales WHERE mined = 0 AND avg_price_paid > 0"
    ).fetchone()
    assert (row["tons"], row["total_sale"], row["merits"]) == (100, 200_000, 7)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    silver = terms.term("commodity", "silver")
    assert [(s[1], s[6], s[7]) for s in cal.market_sales] == [(silver, 1.0, 7)]  # 100 % de marge
    assert len(cal.market_sale_facts) == 1
    sale = cal.market_sale_facts[0]
    assert (sale.commodity, sale.tons, sale.total_sale, sale.avg_price_paid, sale.margin, sale.merits) == (
        "silver",
        100,
        200_000,
        1000,
        1.0,
        7,
    )
    payment = conn.execute(
        "SELECT timestamp, event FROM journal_events WHERE event_id = ?", (sale.merits_event_id,)
    ).fetchone()
    assert payment["timestamp"].endswith("20:15:02Z") and payment["event"] == "PowerplayMerits"
    from emerit import activities as activities_doc

    doc = activities_doc.rules_document(RULES, settings, cal, {900: "Chez Nous"})
    section = next(s for s in doc.sections if s.title == terms.term("activity", "sell_high_profit"))
    tables = [p for k, p in section.blocks if k == "table"]
    assert len(tables) == 2
    flat = " ".join(" ".join(r) for r in tables[0].rows)
    assert "au moins 40 % au-dessus du prix d’achat moyen" in flat
    assert "100 %" in flat and "Mérites mesurés : 7" in flat and "1 vente observée" in flat
    assert len(tables[1].rows) == 1
    detail = " ".join(tables[1].rows[0])
    assert f"Référence de la vente : {sale.event_id}" in detail and sale.sold_at in detail
    assert tables[1].rows[0][2] == "Mérites mesurés : 7" and "sous-total partiel" not in flat
    conn.close()


def test_a_power_ship_kill_is_not_a_pirate_bounty(settings: Settings) -> None:
    """400 crédits de prime pour 207 mérites : la bande de vraisemblance des primes rejetait ces kills, et
    leurs mérites partaient ailleurs (mesuré, 20 kills de vaisseaux de puissance)."""
    conn = _prepare(settings)
    row = conn.execute("SELECT amount, merits FROM bounties WHERE victim_faction = 'Zemina Torval'").fetchone()
    assert (row["amount"], row["merits"]) == (400, 207)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    assert cal.power_kill_merits == {"reinforcement": (207.0, 1)}
    # et ils ne polluent pas le taux des primes de pirates
    assert cal.bounty_rate_by_target == {"reinforcement": 5000.0, "acquisition": 2500.0}
    conn.close()


def test_every_measured_activity_gets_its_own_merits_per_hour(settings: Settings) -> None:
    """Chaque activité chiffrable a son estimation ici : ce que paie une action × ta cadence, et la mesure
    faite sur place passe devant la médiane du type de cible."""
    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    # le journal de référence porte trois holo-écrans et une cadence
    assert cal.action_yield[("holoscreen", "reinforcement")] == (43.0, 3, 3)
    assert cal.action_yield_by_system[("holoscreen", 900, "reinforcement")] == (43.0, 3, 3)
    assert "holoscreen" in cal.action_speed
    candidate = engine.evaluate_one(
        conn,
        900,
        "Chez Nous",
        settings,
        RULES,
        activities=frozenset(engine.SCOREABLE_ACTIVITIES),
    )
    scores = {s["key"]: s for s in candidate.activity_scores or []}
    assert "holoscreen_hacking" in scores  # le système a un port orbital dans le journal
    holo = scores["holoscreen_hacking"]
    speed = cal.action_speed["holoscreen"][0]
    assert holo["merits_per_hour"] == round(43.0 * speed, 1)
    assert "mérites par action ici" in holo["detail"]
    # et la meilleure activité cochée devient le score du système
    assert candidate.merits_per_hour_est == max(s["merits_per_hour"] for s in scores.values() if s["merits_per_hour"])
    conn.close()


def test_each_activity_has_its_own_rules_page(settings: Settings) -> None:
    """L'onglet Règles détaille chaque activité, avec l'unité qui parle : l'objet pour le sauvetage."""
    from emerit import activities as activities_doc

    conn = _prepare(settings)
    # une remise de sauvetage : deux boîtes noires payées 300 mérites, la prime d'assignation qui suit ne compte pas
    conn.close()
    from emerit.score import calibrate
    from emerit.storage import db

    conn = db.connect(settings.db_path)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    doc = activities_doc.rules_document(RULES, settings, cal, {900: "Chez Nous"})
    titles = [s.title for s in doc.sections]
    bounty_name = terms.term("activity", "bounty_hunting")
    assert bounty_name in titles and terms.term("activity", "collect_salvage") in titles
    bounty = next(s for s in doc.sections if s.title == bounty_name)
    rows = {
        plain(row[0]): [plain(cell) for cell in row] for row in next(p for k, p in bounty.blocks if k == "table").rows
    }
    acquisition, reinforcement = terms.term("effect", "acquisition"), terms.term("effect", "reinforcement")
    # toutes les règles applicables, pas seulement un taux
    assert "déstabilisation contre Archon Delaine" in rows["Où elle paie"][1]
    assert rows["Quand les mérites tombent"][1].startswith("à la destruction")
    assert "Archon Delaine" in rows["Puissances vulnérables"][1]
    assert f"×1,5 en {acquisition}, {reinforcement}" in rows["Éthos de ta puissance"][1]
    assert f"Taux en {acquisition}" in rows and f"Taux en {reinforcement}" in rows
    assert any(key.startswith("Ton débit en") for key in rows)
    conn.close()


def test_scans_are_counted_by_attempt_not_by_payout(settings: Settings) -> None:
    """Un scan muet compte : ce qui sert, c'est ce que rapportent cent scans, pas ce que paie un scan payé."""
    conn = _prepare(settings)
    rows = conn.execute("SELECT kind, detail, items, credits, merits FROM handins WHERE kind LIKE '%scan'").fetchall()
    kinds = {(r["kind"], r["merits"]) for r in rows}
    assert ("ship_scan", 12) in kinds and ("ship_scan", None) in kinds  # le second scan n'a rien payé
    assert ("datalink_scan", 800) in kinds
    assert all(r["credits"] == 0 and r["items"] == 1 for r in rows)  # un scan ne rend rien et ne vaut rien
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    per_scan, attempts, paid = cal.action_yield[("ship_scan", "reinforcement")]
    assert attempts == 2 and paid == 1 and per_scan == pytest.approx(6.0)  # 12 mérites pour deux scans
    assert cal.action_yield[("datalink_scan", "reinforcement")] == (800.0, 1, 1)
    conn.close()


def test_the_rules_say_what_a_scan_pays(settings: Settings) -> None:
    from emerit import activities as activities_doc

    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    doc = activities_doc.rules_document(RULES, settings, cal, {900: "Chez Nous"})
    section = next(s for s in doc.sections if s.title == terms.term("activity", "scan_ships_wakes"))
    rows = {
        plain(row[0]): [plain(cell) for cell in row] for row in next(p for k, p in section.blocks if k == "table").rows
    }
    reinforcement = terms.term("effect", "reinforcement")
    scan = rows[f"Gain par scan en {reinforcement}"]
    assert scan[1] == "6,0 mérites par scan" and "Quantité : 2. Actions rémunérées : 1." in scan[2]
    assert f"×1,5 en {reinforcement}" in rows["Éthos de ta puissance"][1]
    # les liaisons de données : ta propre puissance y est vulnérable, la fiche le dit
    links = next(s for s in doc.sections if s.title == terms.term("activity", "scan_datalinks"))
    link_rows = {row[0]: row for row in next(p for k, p in links.blocks if k == "table").rows}
    assert "Arissa Lavigny-Duval" in link_rows["Puissances vulnérables"][1]
    conn.close()


def test_a_delivery_is_counted_by_unit_delivered(settings: Settings) -> None:
    """Livrer des marchandises Powerplay : ce qui compte est l'unité livrée, pas la livraison."""
    conn = _prepare(settings)
    row = conn.execute("SELECT items, credits, merits, pp_activity FROM handins WHERE kind='power_delivery'").fetchone()
    assert row["items"] == 10 and row["credits"] == 0 and row["merits"] == 60
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    per_unit, units, paid = cal.action_yield[("power_delivery", row["pp_activity"])]
    assert units == 10 and paid == 1 and per_unit == pytest.approx(6.0)
    # une seule observation : la fiche la montre telle quelle au lieu d'en tirer une moyenne
    samples = cal.action_samples[("power_delivery", row["pp_activity"])]
    assert samples[0][1] == 10 and samples[0][2] == 60
    conn.close()
