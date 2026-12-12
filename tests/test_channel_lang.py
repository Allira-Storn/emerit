# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check independent language selection for each Discord channel."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import urllib.parse
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from emerit import alerts, i18n, net, share
from emerit.config import Settings
from emerit.powerplay import cycle_id
from emerit.storage import db, repo, schema
from tests import discord_samples
from tests.test_alerts import HOOK_BGS, TICK, Discord, _engine
from tests.test_message_lang import french_left
from tests.test_share import HOOK
from tests.test_strategy import ALD, NOW, _history, _universe

ENGLISH = i18n.lang("en", strict=True)
MARKS = re.compile("[\x0e\x0f\x1e\x1f]")  # les balises d'infobulle de la fiche (`sheet.marked_term`)


@pytest.fixture(autouse=True)
def _french_after() -> Any:
    yield
    i18n.install("fr")


def _strict(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le salon anglais rend en `Lang` strict : une traduction manquante se voit (« ⟦msgid⟧ »)."""
    original = share.channel_lang

    def strict(kind: str, language: str | None) -> i18n.Lang:
        found = original(kind, language)
        return ENGLISH if found.code == "en" else found

    monkeypatch.setattr(share, "channel_lang", strict)


def _fixture_names(root: Path) -> set[str]:
    """Les noms propres des univers d'essai, lus dans leurs bases : systèmes, factions, enjeux, puissances."""
    names = {ALD, "Jerome Archer", "Aisling Duval", "Yuri Grom", "CMDR Test", "Arissa", "Système", "Lointain"}
    for path in root.rglob("*.sqlite3"):
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            for query in (
                "SELECT name FROM systems",
                "SELECT faction FROM system_factions",
                "SELECT stake1 FROM conflict_history",
                "SELECT stake2 FROM conflict_history",
                "SELECT faction1 FROM conflict_history",
                "SELECT faction2 FROM conflict_history",
                "SELECT DISTINCT controlling_power FROM systems",
            ):
                try:
                    names |= {str(row[0]) for row in conn.execute(query) if row[0]}
                except sqlite3.OperationalError:
                    continue
        finally:
            conn.close()
    return names


def _french_in_text(text: str, names: set[str]) -> list[str]:
    from tests.test_message_lang import ACCENTED, DECIMAL_COMMA, FRENCH_WORDS

    text = re.sub(r"<t:\d+:[A-Za-z]>", "", text)
    text = re.sub(r"\]\(https://[^)\s]+\)", "]", text)
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)  # l'aperçu HTML de la fenêtre
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(name, "Name")
    found = [m.group(0) for p in (ACCENTED, FRENCH_WORDS, DECIMAL_COMMA) for m in p.finditer(text)]
    return found + ["U+202F"] * ("\u202f" in text) + re.findall(r"⟦[^⟧]*⟧", text)


# --- 1 et 2. aucun français dans un salon anglais ; les termes de son client -------------------------------------


def test_an_english_channel_receives_no_french_and_its_clients_terms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chaque sorte de message de C1 (synthèses, cartes et tableaux d'influence, messages d'essai, alertes de défense
    et d'approche dans toutes leurs variantes, rapports, rapport final, texte copié, aperçu), pour un salon anglais :
    pas un mot de français, une `Lang` stricte ; les termes du client anglais (« Stronghold »), jamais ceux du français
    (« Défendu ») ; aucune balise d'infobulle."""
    _strict(monkeypatch)
    english = discord_samples.c1_samples(tmp_path / "en", monkeypatch, ENGLISH)
    names = _fixture_names(tmp_path / "en")
    leftovers: dict[str, list[str]] = {}
    for key, message in english.items():
        if isinstance(message, dict):
            found = french_left(message, names)
        else:
            found = _french_in_text(str(message), names)
        if found:
            leftovers[key] = found
    assert leftovers == {}
    text = json.dumps(english, ensure_ascii=False)
    assert "Stronghold" in text and "Défendu" not in text and "Consolidé" not in text
    assert not MARKS.search(text)
    # en miroir, le même univers en français : les termes du client français
    french = json.dumps(discord_samples.c1_samples(tmp_path / "fr", monkeypatch), ensure_ascii=False)
    assert "Défendu" in french and "Stronghold" not in french and not MARKS.search(french)
    # et le catalogue est complet (`tools/messages.py check`)
    import messages  # tools/messages.py

    assert messages.main(["check"]) == 0


# --- 3. le réglage : gardé, par défaut, migré, effacé avec le webhook ------------------------------------------


def _game_in(settings: Settings, header: str, minute: int = 0) -> None:
    conn = db.connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO journal_files (file_name, first_seen_at, language) VALUES (?, ?, ?)",
            (f"Journal.2026-10-06T20{minute:02d}00.01.log", "2026-10-06T20:00:00Z", header),
        )
        conn.commit()
    finally:
        conn.close()


def test_the_channel_language_is_kept_defaulted_and_erased_with_the_webhook(settings: Settings) -> None:
    conn = _universe(settings)
    conn.close()
    engine = _engine(settings, [NOW])
    try:
        # pas encore relié, aucun journal lu : la langue de l'interface, rien de gardé, rien à régler
        assert engine.webhook_language("powerplay") == "fr" and not engine.webhooks()["powerplay"]["language_set"]
        with pytest.raises(i18n.Refusal):
            engine.set_webhook_language("powerplay", "en")
        # relié : rien de gardé (D226), il parle la langue de ton jeu dès que tes journaux la disent
        engine.set_webhook("powerplay", HOOK)
        assert not engine.webhooks()["powerplay"]["language_set"] and engine.webhook_language("powerplay") == "fr"
        _game_in(settings, "English/UK")
        state = engine.webhooks()["powerplay"]
        assert state["language"] == "en" and not state["language_set"] and state["game_language"] == "en"
        assert engine.webhook_language("powerplay") == "en" and engine.channel_lang("powerplay").code == "en"
        # une langue du jeu qu'Emerit ne parle pas : celle de l'interface
        _game_in(settings, "German/DE", 1)
        assert engine.webhooks()["powerplay"]["game_language"] is None
        assert engine.webhook_language("powerplay") == "fr"
        _game_in(settings, "English/UK", 2)
        # choisie à la main, elle tient, même quand l'interface change ; relié de nouveau, elle ne bouge pas
        engine.set_webhook_language("powerplay", "fr")
        i18n.install("en")
        assert engine.webhook_language("powerplay") == "fr" and engine.webhooks()["powerplay"]["language_set"]
        i18n.install("fr")
        engine.set_webhook("powerplay", HOOK.replace("Jeton", "Autre"))
        assert engine.webhook_language("powerplay") == "fr"
        # le choix « Celle de ton jeu » (vide) l'efface : la langue du jeu revient ; une langue inconnue est refusée
        engine.set_webhook_language("powerplay", "")
        assert engine.webhook_language("powerplay") == "en" and not engine.webhooks()["powerplay"]["language_set"]
        engine.set_webhook_language("powerplay", "fr")
        with pytest.raises(i18n.Refusal):
            engine.set_webhook_language("powerplay", "de")
        # effacé : sa langue s'en va avec lui
        engine.set_webhook("powerplay", None)
        reader = db.connect_readonly(settings.db_path)
        try:
            assert repo.get_meta(reader, share.LANGUAGE_META_KEYS["powerplay"]) is None
            assert alerts.stored_language(reader, "powerplay") is None
        finally:
            reader.close()
    finally:
        engine.stop()


def test_schema_42_gives_linked_channels_the_language_of_what_they_received(tmp_path: Path) -> None:
    """Powerplay et BGS déjà reliés : le français, celui de tout ce qu'ils ont reçu ; le Bilan : la langue de
    l'interface (celle que son rapport suit depuis C1) ; un salon sans webhook, rien ; une langue déjà là, gardée."""
    path = tmp_path / "v41.sqlite3"
    conn = db.connect(path)
    for version in range(1, 42):
        step = schema.MIGRATIONS[version]
        if callable(step):
            step(conn)
        else:
            conn.executescript(step)
        conn.execute(f"PRAGMA user_version = {version}")
    for key, value in (
        (share.WEBHOOK_META_KEYS["powerplay"], "chiffré-1"),
        (share.WEBHOOK_META_KEYS["activity"], "chiffré-3"),
        ("ui:language", "en"),
    ):
        conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    schema.migrate_v42(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 42
    languages = {kind: repo.get_meta(conn, key) for kind, key in share.LANGUAGE_META_KEYS.items()}
    assert languages == {
        "powerplay": "fr",
        "bgs": None,
        "activity": "en",
        "activity_powerplay": None,
        "activity_bgs": None,
    }
    # rejouée (une base déjà migrée), elle ne touche à rien
    conn.execute("UPDATE meta SET value = 'en' WHERE key = ?", (share.LANGUAGE_META_KEYS["powerplay"],))
    conn.commit()
    schema.migrate_v42(conn)
    assert repo.get_meta(conn, share.LANGUAGE_META_KEYS["powerplay"]) == "en"
    # jusqu'au schéma d'aujourd'hui : la migration 46 efface ces langues fixées, chaque salon suit ton jeu (D226) ;
    # rejouée, elle ne fait rien de plus
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION >= 46
    assert all(repo.get_meta(conn, key) is None for key in share.LANGUAGE_META_KEYS.values())
    assert repo.get_meta(conn, share.WEBHOOK_META_KEYS["powerplay"]) == "chiffré-1"  # les webhooks restent
    schema.migrate_v46(conn)
    assert all(repo.get_meta(conn, key) is None for key in share.LANGUAGE_META_KEYS.values())
    conn.close()


# --- 4. le rapport : réécrit dans la nouvelle langue, le rapport final dans celle de sa semaine --------------------


def test_a_new_language_rewrites_the_same_report_and_the_week_keeps_its_own(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _universe(settings)
    _history(conn)
    conn.close()
    clock = [NOW]
    engine = _engine(settings, clock)
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        engine._job_discord()
        first = discord.since(0)
        assert [m for m, _u, _b in first] == ["POST"]
        assert first[0][2]["embeds"][0]["title"].endswith(f"rapport du cycle {cycle_id(NOW)}")
        # l'anglais pour ce salon : le même message, réécrit tout de suite (pas un nouveau, l'épingle reste)
        clock[0] = NOW + timedelta(minutes=10)
        assert engine.set_webhook_language("powerplay", "en") is True
        summary = engine._job_discord()
        assert summary == "rapport Powerplay : réécrit"  # un texte d'état, dans la langue de la fenêtre
        rewrite = discord.since(1)
        assert [(m, urllib.parse.urlsplit(u).path.rsplit("/", 1)[1]) for m, u, _b in rewrite] == [("PATCH", "1001")]
        assert rewrite[0][2]["embeds"][0]["title"].endswith(f"cycle {cycle_id(NOW)} report")
        assert engine.auto_share()["reports"]["powerplay"]["language"] == "en"
        # un quart d'heure plus tard, rien ne repart : la langue du message est celle du salon
        clock[0] = NOW + timedelta(minutes=25)
        assert engine._job_discord() == "rien à envoyer"
        # la semaine finie en anglais, son rapport final aussi, même si le salon repasse en français juste avant
        engine.set_webhook_language("powerplay", "fr")
        engine._job_discord()  # réécrit en français : la dernière version de la semaine
        engine.set_webhook_language("powerplay", "en")
        engine._job_discord()  # et de nouveau en anglais
        before = len(discord.requests)
        clock[0] = TICK + timedelta(hours=1)
        engine._job_discord()
        after = discord.since(before)
        assert [m for m, _u, _b in after] == ["POST", "PATCH"]
        assert after[0][2]["content"].startswith(f"📊 **Final report of the week** (cycle {cycle_id(NOW)}")
        assert after[1][2]["embeds"][0]["title"].endswith(f"cycle {cycle_id(NOW) + 1} report")
    finally:
        engine.stop()


def test_an_old_report_state_without_a_language_was_french(settings: Settings) -> None:
    conn = _universe(settings)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, alerts.REPORT_META_KEYS["powerplay"], json.dumps({"message_id": "7", "webhook": "x"}))
    conn.execute("COMMIT")
    state = alerts.load_report(conn, "powerplay")
    conn.close()
    assert state.language == "fr" and state.message_id == "7"
    config = alerts.PowerplayAuto(report=True, controlled_only=False)
    assert alerts.report_due(state, config, NOW, "x", "fr") in ("nouvelle semaine", "mise à jour", None)
    state.cycle, state.updated_at = cycle_id(NOW), "2026-09-29T11:50:00Z"
    assert alerts.report_due(state, config, NOW, "x", "fr") is None
    assert alerts.report_due(state, config, NOW, "x", "en") == "mise à jour"


# --- 5. la ligne de commande ---------------------------------------------------------------------------------------


def test_the_command_line_follows_lang_then_the_channel(settings: Settings, capsys: Any) -> None:
    from emerit.cli import cmd_share

    conn = _universe(settings)
    _history(conn)
    conn.close()
    assert cmd_share(settings, "powerplay", dry_run=True, now=NOW) == 0
    assert "Tick Powerplay" in capsys.readouterr().out  # aucun salon, aucune interface enregistrée : le français
    assert cmd_share(settings, "powerplay", dry_run=True, now=NOW, language="en") == 0
    shown = capsys.readouterr().out
    assert "Powerplay tick" in shown and "Tick Powerplay" not in shown
    # la langue du salon, sans `--lang`
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, share.LANGUAGE_META_KEYS["powerplay"], "en")
    conn.execute("COMMIT")
    conn.close()
    assert cmd_share(settings, "powerplay", dry_run=True, now=NOW) == 0
    assert "Powerplay tick" in capsys.readouterr().out
    assert cmd_share(settings, "powerplay", dry_run=True, now=NOW, language="fr") == 0
    assert "Tick Powerplay" in capsys.readouterr().out


# --- 6. un fil, deux langues, l'interface intacte ------------------------------------------------------------------


def test_both_languages_go_out_in_one_pass_without_touching_the_interface(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _universe(settings)
    _history(conn)
    conn.close()
    engine = _engine(settings, [NOW])
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    seen: dict[str, Any] = {}
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_webhook("bgs", HOOK_BGS)
        engine.set_webhook_language("powerplay", "en")
        engine.set_auto_share("powerplay", {"controlled_only": False, "alerts": True, "report": True})
        engine.set_auto_share("bgs", {"alerts": True, "report": True})

        def job() -> None:
            seen["summary"] = engine._job_discord()
            seen["language"] = i18n.current()

        worker = threading.Thread(target=job)
        worker.start()
        worker.join()
        bodies = {url: [] for url in (HOOK, HOOK_BGS)}
        for _method, url, body in discord.requests:
            bodies[url.split("?")[0]].append(json.dumps(body, ensure_ascii=False))
        powerplay, bgs = " ".join(bodies[HOOK]), " ".join(bodies[HOOK_BGS])
        assert "To defend" in powerplay and "Margin" in powerplay and "À défendre" not in powerplay
        assert "rapport de la semaine" in bgs and "weekly report" not in bgs
        assert seen["language"] == "fr" and i18n.current() == "fr" and i18n.tr("Rafraîchir") == "Rafraîchir"
        assert seen["summary"].startswith("alerte Powerplay")  # l'état du passage, dans la langue de la fenêtre
    finally:
        engine.stop()


# --- la fenêtre : « Langue des messages » sur chaque carte de webhook, et les aperçus qui la disent ------------------


def test_each_webhook_card_has_its_language_and_the_previews_say_it(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("PySide6")
    from dataclasses import replace

    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.app.strategy_qt import SharePreview

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _universe(settings)
    _history(conn)
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(
        replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False, clock=lambda: NOW
    )
    window = MainWindow(engine, engine.settings)
    try:
        boxes = window.webhook_languages
        assert set(boxes) == {"powerplay", "bgs", "activity_powerplay", "activity_bgs"}
        # pas encore relié : grisée, l'infobulle dit pourquoi
        assert not boxes["powerplay"].isEnabled() and boxes["powerplay"].toolTip().startswith("Relie d'abord ce salon")
        window.webhook_edits["powerplay"].setText(HOOK)
        window.save_webhook("powerplay")
        # relié : « Celle de ton jeu », la langue de ton client inconnue ici (aucun journal) : celle de l'interface
        assert boxes["powerplay"].isEnabled() and boxes["powerplay"].currentData() == ""
        assert boxes["powerplay"].currentText() == "Celle de ton jeu (inconnue : Français)"
        assert boxes["powerplay"].toolTip().startswith("Tout ce qui part sur ce salon")
        boxes["powerplay"].setCurrentIndex(boxes["powerplay"].findData("en"))
        assert engine.webhook_language("powerplay") == "en"
        assert window.statusBar().currentMessage() == "messages Bot Powerplay : en anglais"  # rapport inactif
        engine.set_auto_share("powerplay", {"report": True})
        boxes["powerplay"].setCurrentIndex(boxes["powerplay"].findData("fr"))
        assert window.statusBar().currentMessage() == (
            "rapport Bot Powerplay : réécriture en français demandée au prochain passage ; demande oubliée si Emerit ferme avant"
        )
        # l'aperçu d'un partage dit la langue du salon, et se compose dans elle
        engine.set_webhook_language("powerplay", "en")
        dialog = SharePreview(window.strategy_page, "powerplay", engine.digest_payload("powerplay"), True)
        assert "Aperçu en anglais" in dialog.language.text() and dialog.lang.code == "en"
        assert "Powerplay tick" in dialog.preview.toPlainText()
        dialog.deleteLater()
        # « Celle de ton jeu », choisie de nouveau : la langue de ton client, nommée dès que tes journaux la disent
        _game_in(settings, "English/UK")
        window.refresh_webhooks()
        assert boxes["powerplay"].itemText(0) == "Celle de ton jeu (English)"
        boxes["powerplay"].setCurrentIndex(boxes["powerplay"].findData(""))
        assert engine.webhook_language("powerplay") == "en" and not engine.webhooks()["powerplay"]["language_set"]
        assert window.statusBar().currentMessage() == (
            "rapport Bot Powerplay : réécriture en anglais demandée au prochain passage ; demande oubliée si Emerit ferme avant"
        )
        # effacé : sa langue s'efface, la liste se grise
        window.clear_webhook("powerplay")
        assert not boxes["powerplay"].isEnabled() and not engine.webhooks()["powerplay"]["language_set"]
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()
