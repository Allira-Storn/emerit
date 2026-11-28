# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""The combined Recap screen.

Deux onglets : « Mérites et faction » (la période du bilan, trois tuiles, le tableau et le rapport à côté, d'un seul
calcul) et « Sessions de minage » (l'ancien écran, en tuiles et tableaux triables, avec sa période à lui, « tout
l'historique » par défaut) ; les invitations de la décision 15 ; le retour d'une fiche sur la ligne d'où elle a été
ouverte ; rien de l'ancien document des sessions n'est perdu."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit.app import sessions_view
from emerit.config import Settings
from emerit.powerplay import iso_utc

pytest.importorskip("PySide6")
NOW = datetime(2026, 10, 5, 12, 0, tzinfo=UTC)
APPUI, AUTRE = 4242, 4343


def _session(conn: sqlite3.Connection, number: int, address: int, system: str, started: datetime) -> None:
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " res_classes, docked, first_event_id, last_event_id) VALUES (?, ?, ?, ?, ?, 'FSDJump', '[]', '[]', 1, 1)",
        (number, address, system, iso_utc(started), iso_utc(started + timedelta(hours=1))),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_name, res_class,"
        " started_at, ended_at, end_reason, duration_s, tons, refined, prospect_summary, tons_per_hour, tools)"
        " VALUES (?, ?, ?, ?, ?, 'res_hazardous', ?, ?, 'supercroisière', 1800, 60, ?, '', 120.0, 'laser_medium')",
        (
            number,
            number,
            address,
            system,
            f"{system} 2 A Ring",
            iso_utc(started),
            iso_utc(started + timedelta(minutes=30)),
            json.dumps({"platinum": 60}),
        ),
    )
    conn.execute(
        "INSERT INTO sales (sale_id, event_id, session_id, visit_id, sold_at, station_name, system_address,"
        " star_system, commodity, tons, sell_price, mined, merits, merits_per_ton, loop_s, pp_activity)"
        " VALUES (?, ?, ?, ?, ?, 'Port', ?, ?, 'platinum', 60, 200000, 1, 3000, 50.0, 3600, 'undermining')",
        (number, number, number, number, iso_utc(started + timedelta(hours=1)), address, system),
    )


@pytest.fixture
def window(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Any:
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.collector import prepare_database
    from emerit.storage import db

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    # 35 sessions récentes à Appui, une session vieille de 40 jours ailleurs
    for number in range(1, 36):
        _session(conn, number, APPUI, "Appui", NOW - timedelta(hours=number * 6))
    _session(conn, 99, AUTRE, "Autre", NOW - timedelta(days=40))
    conn.commit()
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    main = MainWindow(engine, settings)
    yield main
    main.timer.stop()
    engine.unsubscribe(main.listener)
    main.close()
    engine.stop()
    app.processEvents()


def _systems(table: Any) -> set[str]:
    return {table.item(row, 1).text() for row in range(table.rowCount())}


def test_the_mining_sessions_are_a_tab_of_the_recap_with_a_period_of_their_own(window: Any) -> None:
    squad = window.squad_page
    window.show_recap("sessions")
    sessions = squad.sessions
    assert squad.current_tab() == "sessions" and window.tabs.currentWidget() is squad
    sessions.refresh(force=True)
    table = sessions.tables["sessions"]
    # tout l'historique par défaut : la session vieille de 40 jours est atteignable ; 30 lignes, puis « Afficher plus »
    assert sessions.period == "all" and sessions.period_box.currentData() == "all"
    assert table.rowCount() == 30 and not sessions.more_button.isHidden()
    sessions.show_more()
    assert table.rowCount() == 36 and "Autre" in _systems(table)
    assert window.engine.ui_state("sessions_limit") == "100"
    # 30 derniers jours : elle sort ; la période du bilan n'a pas bougé
    sessions.period_box.setCurrentIndex(sessions.period_box.findData("30d"))
    assert "Autre" not in _systems(table) and table.rowCount() == 35
    assert window.engine.ui_state("sessions_period") == "30d" and squad.period() == "tick"
    # un système : ses seules sessions, et les tuiles le suivent
    sessions.period_box.setCurrentIndex(sessions.period_box.findData("all"))
    sessions.system_edit.setText("autre")
    sessions._system_changed()
    assert _systems(table) == {"Autre"} and window.engine.ui_state("sessions_system") == str(AUTRE)
    sessions.system_edit.setText("Unknown Example")
    sessions._system_changed()
    assert sessions.system_edit.text() == "Autre" and sessions.address == AUTRE
    tiles = {card.title.text(): card.value.text() for card in sessions.cards if not card.isHidden()}
    assert tiles["Sessions"] == "1" and tiles["Ventes"] == "1"
    sessions.system_edit.setText("")
    sessions._system_changed()
    # à ton heure, l'UTC en infobulle ; la colonne se trie sur l'horodatage
    first = table.item(0, 0)
    assert first.toolTip().endswith(" UTC") and first.key.endswith("Z")
    # les quatre tableaux, et la marchandise ne s'offre qu'aux ventes
    for index, key in enumerate(sessions.view_keys):
        sessions.selector.setCurrentIndex(index)
        assert sessions.stack.currentIndex() == index
        assert sessions.commodity_box.isHidden() == (key != "sales")
    assert window.engine.ui_state("sessions_view") == "ledger"


def test_a_session_opens_its_system_and_comes_back_to_its_row(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[int, str | None]] = []
    original = window.open_system

    def spy(address: int, name: str | None, *, facet: str | None = None) -> None:
        opened.append((int(address), facet))
        original(address, name, facet=facet)

    monkeypatch.setattr(window, "open_system", spy)
    window.show_recap("sessions")
    sessions = window.squad_page.sessions
    sessions.refresh(force=True)
    table = sessions.tables["sessions"]
    table.selectRow(3)
    table.open_row(3)
    assert opened == [(APPUI, "measures")] and window.tabs.currentWidget() is window.consulted
    # coupé par une police large, le libellé ouvre son infobulle ; la dernière ligne dit où il mène
    assert (
        window.consulted.here_origin.toolTip()
        .splitlines()[-1]
        .startswith("Revient à la page Sessions de minage de l'écran Bilan")
    )
    window.consulted.here_origin.click()
    assert window.tabs.currentWidget() is window.squad_page and window.squad_page.current_tab() == "sessions"
    assert table.currentRow() == 3


def test_a_result_of_another_period_is_never_shown(window: Any) -> None:
    squad = window.squad_page
    squad.refresh(force=True)
    assert squad.data is not None
    shown = squad.data
    squad.apply({"period": "7d", "activity": {"start": "x"}, "report": None})  # un calcul d'avant le dernier choix
    assert squad.data is shown


def test_the_invitations_say_what_is_missing_and_where_to_fix_it(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    squad = window.squad_page
    # ni escadron ni faction : une invitation à la place des tuiles de la faction et des cibles (décision 15)
    monkeypatch.setattr(window.engine, "squadron", lambda: None)
    squad.refresh(force=True)
    assert not squad.invitation.isHidden() and not squad.card_faction.isHidden() and squad.card_targets.isHidden()
    assert squad.invitation_text.text().startswith("Ton bilan BGS couvre aussi les factions")
    squad.invitation_button.click()
    assert window.tabs.currentWidget() is window.settings_page
    monkeypatch.setattr(window.engine, "squadron", lambda: {"name": "", "declared_absent_at": "2026-10-04T12:00:00Z"})
    squad.refresh(force=True)
    assert not squad.invitation.isHidden() and squad.invitation_button.isHidden()
    assert squad.invitation.title.text() == "Sans escadron"
    assert not squad.card_merits.isHidden() and not squad.card_faction.isHidden()
    squad._show_invitations(None, True)
    assert squad.invitation.isHidden() and not squad.card_targets.isHidden() and squad.target_button.isHidden()
    # un escadron sans cible : la tuile le dit, et un bouton mène au ciblage
    monkeypatch.setattr(window.engine, "squadron", lambda: {"name": "VALE SURVEY", "faction": None})
    squad.refresh(force=True)
    assert squad.invitation.isHidden() and squad.card_targets.value.text() == "-"
    assert squad.card_targets.lines.text() == "aucune cible d'escadron" and not squad.target_button.isHidden()
    squad.target_button.click()
    assert window.tabs.currentWidget() is window.strategy_page
    # le minage hors de tes activités, des sessions passées : elles restent, une ligne le dit
    monkeypatch.setattr(window, "_mining", lambda: False)
    sessions = squad.sessions
    sessions.refresh(force=True)
    assert not sessions.mining_line.isHidden() and sessions.invitation.isHidden()


def test_without_any_session_the_tab_invites_to_mine(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.collector import prepare_database

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    prepare_database(settings)
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    window = MainWindow(engine, settings)
    try:
        sessions = window.squad_page.sessions
        monkeypatch.setattr(window, "_mining", lambda: True)
        sessions.refresh(force=True)
        assert not sessions.invitation.isHidden() and sessions.stack.isHidden()
        assert "une tonne de minerai raffinée" in sessions.invitation_text.text()
        assert sessions.invitation_button.text() == "Voir où miner"
        sessions.invitation_button.click()
        assert window.tabs.currentWidget() is window.candidates_page
        monkeypatch.setattr(window, "_mining", lambda: False)
        monkeypatch.setattr(window, "open_profile_editor", lambda: None)
        sessions.refresh(force=True)
        assert sessions.invitation_text.text() == "Le minage n'est pas dans tes activités."
        assert sessions.invitation_button.text() == "Modifier mes activités"
        from emerit import trials
        from emerit.collector import run_backfill
        from emerit.storage import db
        from tests.conftest import write_journal

        write_journal(
            settings.journal_dir,
            "Journal.2026-10-03T123000.01.log",
            [
                {"timestamp": "2026-10-03T12:31:00Z", "event": "MiningRefined", "Type": "platinum"},
                {"timestamp": "2026-10-03T12:33:00Z", "event": "Shutdown"},
            ],
        )
        assert run_backfill(settings) == 0
        conn = db.connect(settings.db_path)
        try:
            trials.rebuild(conn, settings, window.rules)
        finally:
            conn.close()
        sessions.refresh(force=True)
        assert not sessions.data["systems"] and not sessions.data["sales"]
        assert sessions.tables["sessions"].rowCount() == 1 and not sessions.stack.isHidden()
        assert sessions.invitation.isHidden() and not sessions.mining_line.isHidden()
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_sessions_keep_only_the_last_result_for_the_selected_filters(window, monkeypatch):
    window.show_recap("sessions")
    sessions = window.squad_page.sessions
    sessions.refresh(force=True)
    old = sessions.data
    assert old and sessions.tables["sessions"].rowCount() == 30
    pending = []
    monkeypatch.setattr(window, "_request_view", lambda name, compute, apply: pending.append((name, compute, apply)))
    sessions.refresh(force=True)
    assert sessions.data is old and "dernier résultat" in sessions.info.text()
    sessions.apply((sessions._ticket, ValueError("A")))
    assert "dernier résultat" in sessions.info.text() and sessions.tables["sessions"].rowCount() == 30
    sessions.period_box.setCurrentIndex(sessions.period_box.findData("7d"))
    assert sessions.stack.isHidden() and sessions.data is None
    assert all(table.rowCount() == 0 for table in sessions.tables.values())
    assert all(card.isHidden() for card in sessions.cards)
    assert sessions.shown_label.isHidden() and sessions.more_button.isHidden()
    pending[0][2](pending[0][1]())
    assert sessions.data is None
    sessions.apply((sessions._ticket, ValueError("B")))
    assert "B" in sessions.info.text() and "dernier résultat" not in sessions.info.text()
    pending[-1][2](pending[-1][1]())
    assert sessions.data is not None and not sessions.stack.isHidden()
    assert 0 < sessions.tables["sessions"].rowCount() < 30
    sessions.address = 8765
    sessions.commodity = "tritium"
    sessions.refresh(force=True)
    pending[-1][2](pending[-1][1]())
    assert sessions.system_edit.text() == "8765" and sessions.commodity_box.currentData() == "tritium"
    assert sessions.tables["sessions"].rowCount() == 0 and sessions.invitation.isHidden()


def test_nothing_of_the_old_sessions_document_is_lost() -> None:
    old_facts = ["Sessions", "Ventes", "Boucles", "Meilleure vente"]
    old_columns = {
        "sessions": ["Début (UTC)", "Système", "Site", "RES", "Vaisseau", "Outil", "Durée", "t", "t/h", "Prosp.",
                     "Raffiné", "Fin"],
        "sales": ["Vente (UTC)", "Système", "Station", "Marchandise", "t", "cr/t", "Mérites", "Mérites/t", "Effet",
                  "Boucle", "Contrôle"],
        # D216 : « Soute pleine de drones » devient « Soute pleine », la reprise d'une boucle au Rhino (arrêtée au
        # vaisseau plein) y vient aussi ; la reprise soute pleine de drones d'un anneau y reste (inventaire, ES-I-12)
        "loops": ["Début (UTC)", "Minage → vente", "t", "Drones", "Drones/t", "Temps compté", "Exclu", "Mérites",
                  "Soute pleine"],
        "ledger": ["Début (UTC)", "Système", "Anneau", "Prévu (mérites/h)", "Boucle (mérites/h)",
                   "Minage (mérites/h)", "Rapport"],
    }  # fmt: skip
    assert [sessions_view.VIEWS[key] for key in ("sessions", "sales", "loops", "ledger")] == [
        "Sessions",
        "Ventes",
        "Boucles",
        "Prévu contre réel",
    ]
    assert [
        sessions_view.SESSIONS_TITLE,
        sessions_view.SALES_TITLE,
        sessions_view.LOOPS_TITLE,
        sessions_view.BEST_TITLE,
    ] == old_facts
    for key, columns in old_columns.items():
        assert list(sessions_view.COLUMNS[key]) == [column.removesuffix(" (UTC)") for column in columns], key
    # les notes du document : celle des ventes et celle des boucles, avec la recette des drones
    assert "PowerplayMerits qui suit la vente" in sessions_view.SALES_NOTE
    assert "ne se remplit pas sans synthèse{0}" in sessions_view.LOOPS_NOTE and "{0}" in sessions_view.RECIPE_WORDS


def test_the_recap_speaks_english(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.collector import prepare_database
    from emerit.storage import db

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    _session(conn, 1, APPUI, "Appui", NOW - timedelta(hours=6))
    conn.commit()
    conn.close()
    i18n.install("en")
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    window = MainWindow(engine, settings)
    french = ("Sessions de minage", "Ventes", "Boucles", "Meilleure vente", "Début", "Durée", "Raffiné", "Période")
    try:
        squad = window.squad_page
        assert [squad.subtabs.tabText(i) for i in range(2)] == ["Merits and factions", "Mining sessions"]
        window.show_recap("sessions")
        sessions = squad.sessions
        sessions.refresh(force=True)
        texts = [card.title.text() for card in sessions.cards if not card.isHidden()]
        texts += [sessions.selector.tabText(i) for i in range(sessions.selector.count())]
        for table in sessions.tables.values():
            texts += [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]
        texts += [note.text() for note in sessions.notes.values()]
        assert "Sessions" in texts and "Predicted vs actual" in texts and "Start" in texts
        assert not any(word in text for text in texts for word in french), texts
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()
        i18n.install("fr")
