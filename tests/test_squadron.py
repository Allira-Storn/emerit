# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Squadron membership, dated advantage selections and their effects on locally measured rates."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from emerit import i18n, terms
from emerit.candidates import squadron_effects
from emerit.config import Settings
from emerit.rules import load_rules
from emerit.storage import repo

RULES = load_rules()
VALE = {
    "name": "MA Agents",
    "faction": "MA Faction Corp",
    "principal": "powerplay_merits",
    "faction_advantage": "mining",
    "changed_at": "2026-09-21T08:00:00Z",
}


def test_settings_confirm_only_a_committed_membership_change_without_an_assigned_power(settings, conn, monkeypatch):
    from dataclasses import replace

    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    local = replace(settings, power="", offline_mode=True, jobs_enabled=False)
    engine = AppEngine(
        local,
        enable_journal=False,
        enable_eddn=False,
        background_writes=True,
        clock=lambda: datetime(2026, 12, 5, 12, tzinfo=UTC),
    )
    app = QApplication.instance() or QApplication([])
    window = MainWindow(engine, local)
    window.timer.stop()
    window.show()
    window.show_settings("squadron")
    declare = repo.declare_no_squadron
    before = engine.squadron()

    def fail_after_writing(writer, now):
        declare(writer, now)
        raise sqlite3.OperationalError("Synthetic transaction failure")

    def click_and_settle():
        window.squadron_membership_button.click()
        assert engine.flush_writes()
        app.processEvents()
        window._finish_squadron_membership()
        app.processEvents()
        assert window.squadron_membership_button.isEnabled() and window.squadron_membership_status.isVisible()

    try:
        with monkeypatch.context() as patch:
            patch.setattr(repo, "declare_no_squadron", fail_after_writing)
            click_and_settle()
        assert engine.squadron() == before and window.squadron_fields.isVisible()
        assert "réessayer" in window.squadron_membership_status.text()
        click_and_settle()
        assert engine.squadron().get("declared_absent_at") and not window.squadron_fields.isVisible()
        click_and_settle()
        assert not engine.squadron().get("declared_absent_at") and window.squadron_fields.isVisible()
        assert window.squadron_membership_status.text() == i18n.tr("Déclaration enregistrée.")
        assert repo.get_meta(conn, "ui:power") is None
    finally:
        window.quitting = True
        window.close()
        window.stop_views()
        engine.unsubscribe(window.listener)
        engine.stop()
        window.deleteLater()


def test_no_squadron_changes_nothing() -> None:
    effect = squadron_effects(None, RULES, system_faction="MA Faction Corp")
    assert (effect.fragments, effect.merits, effect.notes) == (0.0, 0.0, ())
    empty = squadron_effects({}, RULES, system_faction="MA Faction Corp")
    assert (empty.fragments, empty.merits) == (0.0, 0.0)


def test_the_principal_advantage_counts_everywhere_and_the_faction_one_only_at_home() -> None:
    home = squadron_effects(VALE, RULES, system_faction="MA Faction Corp")
    assert home.merits == pytest.approx(0.10) and home.fragments == pytest.approx(0.20)
    # chaque avantage explique le facteur qu'il multiplie : les fragments le débit, les mérites le paiement
    # le terme tel que le panneau l'écrit, jamais mis en minuscules
    advantage = terms.term("squadron_advantage", "mining")
    assert home.label == f"avantage de faction (MA Faction Corp) : {advantage} +20%"
    assert home.merit_label.startswith("avantage principal :") and "+10%" in home.merit_label
    # ailleurs, seul le principal vaut : les fragments tombent, les mérites restent
    away = squadron_effects(VALE, RULES, system_faction="Croft Republic Auxiliary Fleet")
    assert away.merits == pytest.approx(0.10) and away.fragments == 0.0
    assert away.label == "" and "avantage principal" in away.merit_label
    # la casse et les espaces du nom de faction ne doivent pas faire perdre l'avantage
    assert squadron_effects(VALE, RULES, system_faction=" ma faction corp ").fragments == pytest.approx(0.20)
    # faction inconnue du système (jamais relevée) : pas d'avantage de faction supposé
    assert squadron_effects(VALE, RULES, system_faction=None).fragments == 0.0


def test_the_fragments_count_where_you_extract_and_the_merits_where_you_earn() -> None:
    """Attribute fragments to the mining location and merit bonuses to the sale location."""
    swapped = {**VALE, "principal": "mining", "faction_advantage": "powerplay_merits"}
    away_mine = squadron_effects(VALE, RULES, system_faction="MA Faction Corp", mining_faction="Eurybia Blue Mafia")
    assert away_mine.fragments == 0.0 and away_mine.merits == pytest.approx(0.10)
    # fragments en principal : ils valent à l'appui ; mérites en faction : ils valent à la vente, chez la faction
    swapped_effect = squadron_effects(
        swapped, RULES, system_faction="MA Faction Corp", mining_faction="Eurybia Blue Mafia"
    )
    assert swapped_effect.fragments == pytest.approx(0.20) and swapped_effect.merits == pytest.approx(0.10)
    assert swapped_effect.label.startswith("avantage principal :")
    assert swapped_effect.merit_label.startswith("avantage de faction (MA Faction Corp) :")
    # chaque avantage s'ajoute toujours : les mesures en sont retirées là et quand il valait, plus jamais « déjà compris »
    assert not any("déjà compris" in note for note in swapped_effect.notes)


def test_each_period_keeps_its_advantages_and_a_change_never_rewrites_the_past() -> None:
    """A newly selected advantage starts its own period and preserves the old one."""
    from emerit.rules import squadron_at, squadron_history_with, squadron_periods

    entered = {**VALE, "changed_at": "2026-09-21T16:45:00Z", "joined_at": "2026-09-21T15:25:00Z"}
    # sans historique : une seule période, la configuration du moment depuis ton entrée (la lecture d'avant)
    assert [p.since for p in squadron_periods(entered)] == ["2026-09-21T15:25:00Z"]
    history = squadron_history_with(entered, "2026-10-02T14:00:00Z", "mining", "powerplay_merits", "MA Faction Corp")
    state = {**entered, "principal": "mining", "faction_advantage": "powerplay_merits", "history": json.dumps(history)}
    assert [p.since for p in squadron_periods(state)] == ["2026-09-21T15:25:00Z", "2026-10-02T14:00:00Z"]
    # un gain de sape hors de la faction, avant et après le changement
    before, after = "2026-09-22T10:00:00Z", "2026-10-02T15:00:00Z"
    assert RULES.merit_advantage(state, before, system_faction="Imperial Navy Australia") == pytest.approx(0.10)
    assert RULES.merit_advantage(state, after, system_faction="Imperial Navy Australia") == 0.0
    # chez la faction, les mérites valent dans les deux périodes ; les fragments n'y valaient qu'en faction, puis partout
    assert RULES.merit_advantage(state, after, system_faction="MA Faction Corp") == pytest.approx(0.10)
    assert RULES.fragments_advantage(state, before, system_faction="Eurybia Blue Mafia") == 0.0
    assert RULES.fragments_advantage(state, after, system_faction="Eurybia Blue Mafia") == pytest.approx(0.20)
    assert RULES.fragments_advantage(state, before, system_faction="MA Faction Corp") == pytest.approx(0.20)
    # avant ton entrée, aucune période : aucun avantage
    assert squadron_at(state, "2026-09-21T13:00:00Z") is None
    assert RULES.merit_advantage(state, "2026-09-21T13:00:00Z", system_faction="MA Faction Corp") == 0.0
    # un changement saisi avant le dernier le remplace : ton dernier choix vaut depuis sa date
    again = squadron_history_with(state, "2026-10-01T00:00:00Z", "wing_combat", "mining", "MA Faction Corp")
    assert [p["since"] for p in again] == ["2026-09-21T15:25:00Z", "2026-10-01T00:00:00Z"]
    assert again[-1]["principal"] == "wing_combat"


def test_advantages_without_measured_effect_stay_out_of_the_score() -> None:
    """Unquantified advantages remain visible without contributing an inferred multiplier."""
    state = {**VALE, "principal": "cargo_insurance", "faction_advantage": "mapping"}
    effect = squadron_effects(state, RULES, system_faction="MA Faction Corp")
    assert (effect.fragments, effect.merits) == (0.0, 0.0)
    assert len(effect.notes) == 2 and all(note.endswith("non compté (aucun effet modélisé)") for note in effect.notes)
    assert not effect.merit_notes and not effect.fragment_notes
    # hors des systèmes de la faction, seul le principal est actif
    elsewhere = squadron_effects(state, RULES, system_faction="Autre")
    assert len(elsewhere.notes) == 1 and elsewhere.notes[0].startswith("avantage principal")
    assert {key for key, advantage in RULES.squadron.items() if advantage.effect} == {"mining", "powerplay_merits"}


def test_the_fragments_advantage_lifts_the_rate_of_asteroid_mining_only() -> None:
    """+20 % de fragments par astéroïde : le débit monte, d'où qu'il vienne. Le planétaire n'en extrait pas."""
    from emerit import score
    from emerit.trials import TrialSummary

    here = TrialSummary(sessions=1, tons=50, mining_seconds=3600)
    yours = score.Calibration(
        tons_per_hour={"asteroid": 40.0, "subsurface": 25.0, "planetary": 30.0},
        session_samples={"asteroid": 3, "subsurface": 3, "planetary": 3},
    )
    plain = score.score_candidate(250_000, "laser", here, yours, RULES)
    lifted = score.score_candidate(
        250_000, "laser", here, yours, RULES, fragments_bonus=0.20, fragments_label="avantage principal"
    )
    assert plain.tons_per_hour.value == 50.0 and lifted.tons_per_hour.value == 60.0
    assert lifted.tons_per_hour.source == "site" and "avantage principal" in lifted.tons_per_hour.detail
    assert lifted.merits_per_hour == pytest.approx(plain.merits_per_hour * 1.2, rel=1e-3)
    # débit de tes mesures ailleurs : même effet, la mesure ne porte pas encore l'avantage
    elsewhere = score.score_candidate(250_000, "subsurface", TrialSummary(), yours, RULES, fragments_bonus=0.20)
    assert elsewhere.tons_per_hour.value == 30.0 and elsewhere.tons_per_hour.source == "toi"
    # le cœur a sa famille (D200) : mesurée sur tes sessions qui en ouvrent, l'avantage y vaut aussi
    cores = score.Calibration(tons_per_hour={"core": 20.0}, session_samples={"core": 3})
    opened = score.score_candidate(250_000, "core", TrialSummary(), cores, RULES, fragments_bonus=0.20)
    assert opened.tons_per_hour.value == 24.0 and "au cœur" in opened.tons_per_hour.detail
    # planétaire : aucun astéroïde, aucun fragment en plus
    ground = score.score_candidate(250_000, "planetary", TrialSummary(), yours, RULES, fragments_bonus=0.20)
    assert ground.tons_per_hour.value == 30.0


def test_the_squadron_is_remembered_between_sessions(conn: sqlite3.Connection) -> None:
    assert not any(repo.squadron_state(conn).values())
    repo.set_squadron_state(conn, VALE)
    assert {key: value for key, value in repo.squadron_state(conn).items() if value} == VALE
    repo.set_squadron_state(conn, {"principal": "mapping"})  # réglage partiel : le reste est conservé
    assert repo.squadron_state(conn)["principal"] == "mapping"
    assert repo.squadron_state(conn)["faction"] == "MA Faction Corp"


def test_the_journal_fills_the_squadron_and_dates_your_entry(conn: sqlite3.Connection, settings: Settings) -> None:
    """Le jeu n'écrit aucun avantage, mais il écrit l'escadron et ton entrée : autant les prendre."""
    from emerit.observations import ops_from_journal_event

    def apply(event: dict[str, object]) -> list[str]:
        ops = ops_from_journal_event(event, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
        repo.apply_many(conn, ops)
        return [fn.__name__ for fn, _ in ops]

    joined = {
        "timestamp": "2026-09-21T15:25:00Z",
        "event": "JoinedSquadron",
        "SquadronID": 8140,
        "SquadronName": "VALE SURVEY",
    }
    assert apply(joined) == ["observe_squadron_membership"]
    state = repo.squadron_state(conn)
    assert state["name"] == "VALE SURVEY" and state["id"] == "8140" and state["source"] == "journal"
    assert state["joined_at"] == "2026-09-21T15:25:00Z"
    # à chaque lancement du jeu : le nom se confirme, la date d'entrée ne bouge pas
    apply({**joined, "event": "SquadronStartup", "CurrentRank": 4, "timestamp": "2026-09-21T22:17:03Z"})
    assert repo.squadron_state(conn)["joined_at"] == "2026-09-21T15:25:00Z"
    # tes avantages, eux, restent à saisir : le journal n'y touche pas
    repo.set_squadron_state(conn, {"principal": "powerplay_merits", "changed_at": "2026-09-21T12:00:00Z"})
    apply({**joined, "event": "SquadronStartup", "timestamp": "2026-09-22T09:00:00Z"})
    assert repo.squadron_state(conn)["principal"] == "powerplay_merits"
    # quitter l'escadron efface la configuration, avantages compris : ils ne valent plus rien ; l'historique, lui, garde
    # le passé (aucune période ici : les avantages saisis à la main n'en ont pas ouvert)
    assert apply({"timestamp": "2026-09-22T10:00:00Z", "event": "LeftSquadron", "SquadronName": "VALE SURVEY"}) == [
        "observe_squadron_membership",
    ]
    assert not any(value for key, value in repo.squadron_state(conn).items() if key != "history")


def test_the_calibration_removes_the_fragments_advantage_where_and_when_it_counted(conn: sqlite3.Connection) -> None:
    """Normalize only the sessions covered by the dated faction advantage at the extraction site."""
    from emerit import candidates, score

    state = {**VALE, "joined_at": "2026-09-21T15:25:00Z"}
    repo.set_squadron_state(conn, state)
    repo.upsert_system(conn, 1, "Chez Vale", 0.0, 0.0, 0.0, "2026-09-20T00:00:00Z")
    repo.upsert_system(conn, 2, "Ailleurs", 10.0, 0.0, 0.0, "2026-09-20T00:00:00Z")
    conn.execute("UPDATE systems SET controlling_faction = 'MA Faction Corp' WHERE system_address = 1")
    conn.execute("UPDATE systems SET controlling_faction = 'Autre Faction' WHERE system_address = 2")
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (1, 1, 'Chez Vale', '2026-09-20T09:00:00Z', '2026-09-26T12:00:00Z', 'FSDJump', 1, '[]', 0, '[]',"
        " NULL, '[]', 1, 1)"
    )
    for session_id, address, name, started in (
        (1, 1, "Chez Vale", "2026-09-20T10:00:00Z"),  # avant ton entrée : aucun avantage
        (2, 1, "Chez Vale", "2026-09-25T10:00:00Z"),  # chez la faction, après : +20 %
        (3, 2, "Ailleurs", "2026-09-26T10:00:00Z"),  # ailleurs : l'avantage de faction ne jouait pas
    ):
        conn.execute(
            "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_name, started_at,"
            " ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, prospectors, collectors, tools)"
            " VALUES (?, 1, ?, ?, ?, ?, ?, 'saut', 3600, 240, '{\"tritium\": 240}', 0, '{}', 0, 0, 'laser_medium')",
            (session_id, address, name, f"{name} 1 A Ring", started, started),
        )
    calibration = score.calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    assert calibration.fragments_sessions == 1
    assert sorted(calibration.tons_per_hour.values()) == [240.0]  # médiane de 240, 200 et 240
    # le débit mesuré sur un site : la part de l'avantage qu'il portait en moyenne, retirée avant d'être rendue
    assert candidates.site_fragments(conn, 1, state, RULES) == pytest.approx(480 / 440 - 1.0, abs=1e-4)
    assert candidates.site_fragments(conn, 2, state, RULES) == 0.0
    # rendue là où elle vaut : le débit d'un site chez la faction ne bouge pas, celui d'ailleurs ne la reçoit pas
    from emerit.trials import TrialSummary

    here = TrialSummary(sessions=2, tons=480, mining_seconds=7200)
    lifted = score.score_candidate(
        250_000, "laser", here, calibration, RULES, site_fragments=0.2, fragments_bonus=0.2, fragments_label="faction"
    )
    plain = score.score_candidate(250_000, "laser", here, calibration, RULES, site_fragments=0.2)
    assert lifted.tons_per_hour.value == pytest.approx(240.0) and plain.tons_per_hour.value == pytest.approx(200.0)
    assert "retiré (+20% en moyenne)" in plain.tons_per_hour.detail


def test_a_change_applies_from_its_date_and_the_migration_keeps_today(settings: Settings) -> None:
    """La migration du schéma 40 pose la configuration déclarée depuis ton entrée (rien ne change au premier
    lancement) ; un changement saisi ouvre une période à sa date, jamais avant ton entrée ; les mêmes avantages à une
    autre date corrigent le début de la période en cours ; quitter l'escadron la ferme sans effacer le passé."""
    from emerit.observations import ops_from_journal_event
    from emerit.rules import squadron_periods
    from emerit.storage import db, schema

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    for target in range(1, 40):  # une base au schéma 39, celle d'avant l'historique
        step = schema.MIGRATIONS[target]
        step(conn) if callable(step) else conn.executescript(step)
        conn.execute(f"PRAGMA user_version = {target}")
    repo.set_squadron_state(conn, {**VALE, "joined_at": "2026-09-21T15:25:00Z", "changed_at": "2026-09-21T16:45:00Z"})
    conn.commit()
    gain = "2026-09-25T10:00:00Z"
    before = RULES.merit_advantage(repo.squadron_state(conn), gain, system_faction="Autre")
    schema.initialize(conn)
    state = repo.squadron_state(conn)
    periods = squadron_periods(state)
    assert [(p.since, p.principal, p.faction_advantage) for p in periods] == [
        ("2026-09-21T15:25:00Z", "powerplay_merits", "mining")
    ]
    assert RULES.merit_advantage(state, gain, system_faction="Autre") == before == pytest.approx(0.10)
    raw = state["history"]
    schema.migrate_v40(conn)  # rejouée : rien ne bouge
    assert repo.squadron_state(conn)["history"] == raw
    conn.close()

    from emerit.app.engine import AppEngine

    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    try:
        engine.set_squadron(
            {**{k: v for k, v in VALE.items() if k != "changed_at"}, "principal": "mining",
             "faction_advantage": "powerplay_merits", "changed_at": "2026-10-02T14:00:00Z"}
        )  # fmt: skip
        state = engine.squadron()
        assert [p.since for p in squadron_periods(state)] == ["2026-09-21T15:25:00Z", "2026-10-02T14:00:00Z"]
        assert RULES.merit_advantage(state, gain, system_faction="Autre") == pytest.approx(0.10)  # le passé reste
        assert RULES.merit_advantage(state, "2026-10-02T15:00:00Z", system_faction="Autre") == 0.0
        # les mêmes avantages, une autre date : la période en cours commence plus tôt
        engine.set_squadron({"changed_at": "2026-10-02T12:00:00Z"})
        assert [p.since for p in squadron_periods(engine.squadron())][-1] == "2026-10-02T12:00:00Z"
        # une date saisie avant ton entrée : ton entrée fait plancher
        engine.set_squadron({"principal": "wing_combat", "changed_at": "2026-09-01T00:00:00Z"})
        assert [p.since for p in squadron_periods(engine.squadron())] == ["2026-09-21T15:25:00Z"]
    finally:
        engine.stop()

    conn = db.connect(settings.db_path)
    left = {"timestamp": "2026-10-03T10:00:00Z", "event": "LeftSquadron", "SquadronName": "MA Agents"}
    ops = ops_from_journal_event(left, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
    repo.apply_many(conn, ops)
    state = repo.squadron_state(conn)
    assert not state["principal"] and not state["faction_advantage"]  # plus rien ne vaut aujourd'hui
    periods = squadron_periods(state)
    assert periods[-1].since == "2026-10-03T10:00:00Z" and not periods[-1].principal
    # la période d'avant le départ garde ses avantages (mérites en faction depuis la dernière saisie), celle d'après
    # n'en a plus
    assert RULES.merit_advantage(state, "2026-09-25T10:00:00Z", system_faction="MA Faction Corp") == pytest.approx(0.10)
    assert RULES.merit_advantage(state, "2026-10-04T10:00:00Z", system_faction="MA Faction Corp") == 0.0
    # un autre escadron rejoint plus tard, ses avantages saisis ; une relecture des journaux rejoue le départ : la
    # période fermée reste, la suivante aussi
    repo.record_squadron_period(conn, "2026-10-05T10:00:00Z", "powerplay_merits", "", "Autre Faction")
    repo.apply_many(conn, ops)
    periods = squadron_periods(repo.squadron_state(conn))
    assert [p.since for p in periods][-2:] == ["2026-10-03T10:00:00Z", "2026-10-05T10:00:00Z"]
    conn.close()


def test_the_settings_line_says_what_counts_and_where() -> None:
    from emerit.app import present

    assert "Aucun escadron" in present.squadron_text({}, RULES)
    text = present.squadron_text(VALE, RULES)
    assert "partout" in text and "dans les systèmes de MA Faction Corp" in text
    assert text.count("compté dans le score") == 2 and "actifs depuis le 21/09 08:00" in text


def test_the_dropdowns_write_the_squadron_and_refuse_the_same_advantage_twice(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.storage import db, schema

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    base = db.connect(settings.db_path)  # comme au lancement : la base est prête avant la fenêtre
    schema.initialize(base)
    base.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    now = datetime(2026, 10, 7, 12, tzinfo=UTC)
    engine.clock = lambda: now
    window = MainWindow(engine, settings)
    try:
        # la liste de faction n'offre que les avantages qui existent dans cet emplacement
        assert window.squadron_principal.count() == len(RULES.squadron) + 1
        faction_keys = {key for key, advantage in RULES.squadron.items() if advantage.faction}
        assert window.squadron_faction_advantage.count() == len(faction_keys) + 1
        assert window.squadron_principal.itemData(0) == "" and window.squadron_principal.currentData() == ""

        window.squadron_name.setText("MA Agents")
        window.squadron_faction.setText("MA Faction Corp")
        window.squadron_principal.setCurrentIndex(window.squadron_principal.findData("powerplay_merits"))
        window.squadron_faction_advantage.setCurrentIndex(window.squadron_faction_advantage.findData("mining"))
        window.save_squadron()
        state = engine.squadron()
        assert state["name"] == "MA Agents" and state["faction"] == "MA Faction Corp"
        assert state["principal"] == "powerplay_merits" and state["faction_advantage"] == "mining"
        assert state["changed_at"]  # daté : le score sait si tes mesures portent déjà l'avantage
        assert "MA Faction Corp" in window.squadron_info.text()

        # le jeu interdit le même avantage des deux côtés : rien n'est écrit
        window.squadron_principal.setCurrentIndex(window.squadron_principal.findData("mining"))
        window.save_squadron()
        assert engine.squadron()["principal"] == "powerplay_merits"
        assert "les deux emplacements" in window.statusBar().currentMessage()

        # renommer l'escadron sans toucher aux avantages ne redate pas le choix
        window.squadron_principal.setCurrentIndex(window.squadron_principal.findData("powerplay_merits"))
        window.squadron_name.setText("MA Agents 2")
        window.save_squadron()
        assert engine.squadron()["changed_at"] == state["changed_at"]

        # le jeu n'écrit nulle part depuis quand les avantages valent : la date est à toi, et elle est retenue
        from PySide6.QtCore import QDateTime

        joined = datetime(2026, 9, 21, 15, 25, 0, tzinfo=UTC)
        window.squadron_changed.setDateTime(QDateTime.fromSecsSinceEpoch(int(joined.timestamp())))
        window.save_squadron()
        # (le champ se tape à la minute : les secondes ne partent pas)
        assert engine.squadron()["changed_at"] == "2026-09-21T15:25:00Z"
        assert "actifs depuis le 21/09 15:25" in window.squadron_info.text()
        # une date choisie par toi tient : changer ensuite un avantage ne la ramène pas à maintenant (sans choix, un
        # avantage changé vaut à partir de maintenant, la date proposée le suit)
        window.squadron_principal.setCurrentIndex(window.squadron_principal.findData("wing_combat"))
        assert window.squadron_changed.dateTime().toSecsSinceEpoch() == int(joined.timestamp())
        window.squadron_principal.setCurrentIndex(window.squadron_principal.findData("powerplay_merits"))
        window._squadron_date_set = False
        window.squadron_principal.setCurrentIndex(window.squadron_principal.findData("wing_combat"))
        assert window.squadron_changed.dateTime().toSecsSinceEpoch() == int(now.timestamp())
        window.squadron_principal.setCurrentIndex(window.squadron_principal.findData("powerplay_merits"))

        # la relecture des journaux arrive après l'ouverture : le nom se remplit seul et n'est plus à saisir,
        # et ta date d'entrée devient le plancher des avantages
        engine.set_squadron(
            {"name": "VALE SURVEY", "id": "8140", "joined_at": "2026-09-21T15:25:00Z", "source": "journal"}
        )
        window.refresh_squadron()
        assert window.squadron_name.text() == "VALE SURVEY" and window.squadron_name.isReadOnly()
        assert window.squadron_changed.minimumDateTime().toSecsSinceEpoch() == int(joined.timestamp())
        assert "dans l'escadron depuis le 21/09 15:25 UTC (tes journaux)" in window.squadron_info.text()

        typed = datetime(2026, 10, 2, 16, 10, 53, tzinfo=UTC)
        window.squadron_changed.setDateTime(QDateTime.fromSecsSinceEpoch(int(typed.timestamp())))
        window.save_squadron()
        assert engine.squadron()["changed_at"] == "2026-10-02T16:10:00Z"
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


@pytest.mark.parametrize("language", ["fr", "en"])
def test_the_date_is_typed_in_utc_and_a_plain_save_never_redates_the_period(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    """Edit the effective date in UTC and retain the original membership date on an unchanged save."""
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QDate, QDateTime, QTime, QTimeZone
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.rules import squadron_periods
    from emerit.storage import db, schema

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    base = db.connect(settings.db_path)
    schema.initialize(base)
    repo.set_squadron_state(
        base, {**VALE, "joined_at": "2026-09-21T15:25:00Z", "changed_at": "2026-09-21T16:45:00Z", "source": "journal"}
    )
    repo.record_squadron_period(base, "2026-09-21T15:25:00Z", "powerplay_merits", "mining", "MA Faction Corp")
    base.commit()
    base.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    previous_language = i18n.current()
    i18n.install(language)
    window = MainWindow(engine, settings)
    try:
        history = engine.squadron()["history"]
        # la date proposée : le début de la période en cours, en UTC, comme la ligne de résumé
        assert window.squadron_changed.timeZone() == QTimeZone.utc()
        assert window.squadron_changed.dateTime().toSecsSinceEpoch() == int(
            datetime(2026, 9, 21, 15, 25, 0, tzinfo=UTC).timestamp()
        )
        assert window.squadron_changed.text() == (
            "21/09/2026 15:25 UTC" if language == "fr" else "21 Sep 2026 15:25 UTC"
        )
        assert ("21/09 15:25 UTC" if language == "fr" else "21 Sep 15:25 UTC") in window.squadron_info.text()
        window.save_squadron()  # rien de changé : rien ne se redate
        assert engine.squadron()["history"] == history
        assert [p.since for p in squadron_periods(engine.squadron())] == ["2026-09-21T15:25:00Z"]
        window.squadron_changed.setDateTime(QDateTime(QDate(2026, 10, 2), QTime(16, 12), QTimeZone.utc()))
        window.squadron_principal.setCurrentIndex(window.squadron_principal.findData("mining"))
        window.squadron_faction_advantage.setCurrentIndex(window.squadron_faction_advantage.findData("wing_combat"))
        window.save_squadron()
        periods = squadron_periods(engine.squadron())
        assert [(p.since, p.principal, p.faction_advantage) for p in periods] == [
            ("2026-09-21T15:25:00Z", "powerplay_merits", "mining"),
            ("2026-10-02T16:12:00Z", "mining", "wing_combat"),
        ]
        assert ("02/10 16:12 UTC" if language == "fr" else "2 Oct 16:12 UTC") in window.squadron_info.text()
        assert ("21/09 15:25" if language == "fr" else "21 Sep 15:25") in window.squadron_info.text()
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()
        i18n.install(previous_language)


def test_a_change_dated_before_a_sale_it_contradicts_is_reported(settings: Settings) -> None:
    """Warn only when the recorded award still carries the previous squadron bonus."""
    from emerit.app.engine import AppEngine
    from emerit.storage import db, schema

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    repo.set_squadron_state(conn, {**VALE, "joined_at": "2026-09-21T15:25:00Z"})
    repo.record_squadron_period(conn, "2026-09-21T15:25:00Z", "powerplay_merits", "mining", "MA Faction Corp")
    conn.execute("PRAGMA foreign_keys = OFF")  # une vente dérivée seule, sans son événement ni son passage
    conn.execute(
        "INSERT INTO sales (sale_id, event_id, visit_id, sold_at, market_id, station_name, system_address, star_system,"
        " pp_activity, commodity, tons, sell_price, total_sale, mined, merits, expected_merits)"
        " VALUES (1, 1, 1, '2026-10-02T16:11:00Z', 1, 'Linden Exchange', 9, 'Cible', 'acquisition', 'bromellite',"
        " 84, 82000, 6888000, 1, 5300, 5300)"
    )
    conn.commit()
    conn.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    try:
        change = {"principal": "mining", "faction_advantage": "wing_combat"}
        early = engine.squadron_date_warning(engine.squadron(), {**engine.squadron(), **change}, "2026-10-02T16:10:00Z")
        assert early is not None and "02/10 16:11:00 UTC à Linden Exchange" in early
        assert "porte encore l'avantage d'avant" in early
        late = engine.squadron_date_warning(engine.squadron(), {**engine.squadron(), **change}, "2026-10-02T16:12:00Z")
        assert late is None
        # les mêmes avantages de mérites des deux côtés : le gain ne dit rien de la date
        same = {"principal": "powerplay_merits", "faction_advantage": "wing_combat"}
        assert (
            engine.squadron_date_warning(engine.squadron(), {**engine.squadron(), **same}, "2026-10-02T16:10:00Z")
            is None
        )
        from emerit.rules import squadron_periods

        assert engine.set_squadron({**change, "changed_at": "2026-10-02T16:12:00Z"}) is None
        redated = engine.set_squadron({**change, "changed_at": "2026-10-02T16:10:00Z"})
        assert redated is not None and "02/10 16:11:00 UTC à Linden Exchange" in redated
        assert [p.since for p in squadron_periods(engine.squadron())] == [
            "2026-09-21T15:25:00Z",
            "2026-10-02T16:10:00Z",
        ]
        # recalé plus tard, après la vente : rien à dire
        assert engine.set_squadron({**change, "changed_at": "2026-10-02T16:12:00Z"}) is None
    finally:
        engine.stop()
