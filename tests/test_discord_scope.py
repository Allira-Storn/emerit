# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check which data a Discord preview, copy or send can include."""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from emerit import alerts, net, profile, share, strategy
from emerit.app import present
from emerit.cli import build_parser, cmd_share
from emerit.config import Settings
from emerit.storage import db, repo
from tests.test_alerts import HOOK_BGS, Discord, _engine, _targets
from tests.test_share import HOOK
from tests.test_strategy import (
    ALD,
    ARCHER,
    BASE,
    BELOW,
    FAR,
    FRAGILE,
    HOME,
    NOW,
    RULES,
    VALE,
    _at,
    _factions,
    _history,
    _jurisdiction_universe,
    _sample,
    _system,
    _universe,
)

RECENT = BASE + 40  # sapé depuis trois heures : « À défendre » au rythme des 6 dernières heures, pas des 24
ISOLATED = BASE + 41  # un système de la seule faction Tierce, loin de tout
NOWHERE = BASE + 42  # un système connu, sans coordonnées


def _scope(conn: Any, config: Any, departure: tuple[str, str] = ("Maison", "choisi")) -> alerts.Scope:
    return alerts.discord_scope(conn, RULES, ALD, config, departure=departure)


def _config(**powerplay: Any) -> dict[str, alerts.PowerplayAuto | alerts.BgsAuto]:
    return {"powerplay": alerts.PowerplayAuto(controlled_only=False, **powerplay), "bgs": alerts.BgsAuto()}


@pytest.mark.parametrize("pp_limited", [False, True])
@pytest.mark.parametrize("bgs_limited", [False, True])
def test_bot_territories_are_independent_across_alerts_reports_and_digests(settings, pp_limited, bgs_limited):
    with closing(_universe(settings)) as conn:
        _history(conn)
        _targets(conn, ("squad", BELOW, "Sous-Plancher"), ("perso", FRAGILE, "Fragile"))
        with db.write_transaction(conn):
            conn.execute("UPDATE systems SET controlling_faction=? WHERE system_address=?", (VALE, FAR))
        config = {
            "powerplay": alerts.PowerplayAuto(alerts=True, radius_ly=50, controlled_only=pp_limited),
            "bgs": alerts.BgsAuto(alerts=True, conflicts=True, controlled_only=bgs_limited),
        }
        scope = _scope(conn, config)
        snap = alerts.snapshot(conn, RULES, scope, config, NOW, reports=frozenset(share.KINDS))
        assert {a.address for a in snap.defense} == ({BELOW} if pp_limited else {FRAGILE})
        assert len(snap.faction_rows) == (1 if bgs_limited else 4)
        assert bool(snap.conflicts) is not bgs_limited
        assert {a.address for a in snap.approach} == {HOME}
        assert snap.view["faction_summary"]["controlled"] == 1
        if pp_limited:
            assert snap.pp_view["power_summary"]["systems"] == 2  # Home and the distant squadron target.
            assert {row["address"] for row in snap.tick_rows} == {BELOW}
        preview = alerts.preview(conn, RULES, scope, config, "powerplay", NOW)
        digest = alerts.digest_payload(conn, RULES, scope, config, "powerplay", NOW)
        for payload in (preview["alerts"], preview["report"], digest):
            text = json.dumps(payload, ensure_ascii=False)
            assert ("Fragile" not in text) is pp_limited
            if pp_limited:
                assert "Sous-Plancher" in text and "toute la puissance" not in text.casefold()
        assert scope.info()["pp_controlled_only"] == pp_limited
        assert scope.info()["bgs_controlled_only"] == bgs_limited


def test_unresolved_bot_faction_keeps_only_squadron_targets_even_without_a_separate_section(settings):
    with closing(_universe(settings)) as conn:
        _history(conn)
        chosen = {
            "powerplay": alerts.PowerplayAuto(alerts=True, radius_ly=50, squad_section=False),
            "bgs": alerts.BgsAuto(faction="Missing Faction"),
        }
        empty = alerts.snapshot(conn, RULES, _scope(conn, chosen), chosen, NOW)
        assert not empty.defense and empty.pp_view["power_summary"]["systems"] == 0
        _targets(conn, ("squad", BELOW, "Sous-Plancher"), ("perso", FRAGILE, "Fragile"))
        snap = alerts.snapshot(conn, RULES, _scope(conn, chosen), chosen, NOW, reports=frozenset(share.KINDS))
        assert [a.address for a in snap.defense] == [BELOW]
        assert not snap.faction_rows and not snap.approaches and not snap.conflicts
        assert not snap.pp_view["report_targets"]


def test_existing_bots_keep_their_coverage_independently_of_new_bots(settings):
    new = alerts.load_settings(None)
    assert all(bot.controlled_only and not bot.alerts and not bot.report for bot in new.values())
    old = '{"powerplay":{"alerts":false,"radius_ly":null},"bgs":{"alerts":true,"where":"all"}}'
    config = alerts.load_settings(old)
    assert config["powerplay"].controlled_only and not config["bgs"].controlled_only
    assert config["bgs"].where == "all" and config["bgs"].alerts
    assert alerts.load_settings(alerts.dump_settings(config)) == config
    with closing(_universe(settings)) as conn, db.write_transaction(conn):
        repo.set_meta(conn, share.WEBHOOK_META_KEYS["powerplay"], "synthetic-legacy-link")
        # Older installations may only have a channel, without alert settings.
        assert not alerts.read_settings(conn)["powerplay"].controlled_only
        assert alerts.read_settings(conn)["bgs"].controlled_only
        alerts.remember_bot_scope(conn, "bgs")
        repo.set_meta(conn, share.WEBHOOK_META_KEYS["bgs"], "synthetic-new-link")
        assert alerts.read_settings(conn)["bgs"].controlled_only
        assert not alerts.read_settings(conn)["powerplay"].controlled_only
        alerts.remember_bot_scope(conn, "powerplay")
        repo.delete_meta(conn, share.WEBHOOK_META_KEYS["powerplay"])
        assert not alerts.read_settings(conn)["powerplay"].controlled_only
        alerts.remember_bot_scope(conn, "powerplay")
        repo.set_meta(conn, share.WEBHOOK_META_KEYS["powerplay"], "synthetic-relink")
        assert not alerts.read_settings(conn)["powerplay"].controlled_only


def _names(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _recently_undermined(conn: Any) -> None:
    """Récent, à 20 AL : 3 000 points de déstabilisation dans les trois dernières heures, sur 52 500 de marge."""
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, RECENT, "Récent", 20.0, power=ALD, state="Exploited", progress=0.15, undermining=3000)
    _sample(conn, RECENT, _at(30), 0, 0)
    _sample(conn, RECENT, _at(3), 0, 0)
    _sample(conn, RECENT, _at(1), 0, 3000)
    conn.execute("COMMIT")


def _set_meta(settings: Settings, key: str, value: str | None) -> None:
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    if value is None:
        repo.delete_meta(conn, key)
    else:
        repo.set_meta(conn, key, value)
    conn.execute("COMMIT")
    conn.close()


# --- 1. garde-fou ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("center", ["system", "departure"])
def test_no_display_filter_changes_what_goes_out(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, center: str
) -> None:
    """Le garde-fou de la décision 8 : rayon et fenêtre de l'écran Stratégie, sa faction, ses puissances ciblées, une
    cible perso, et ta position quand le centre n'en dépend pas (un système fixe, ou ton point de départ choisi dans
    Destinations, celui de toutes les bases migrées), changent l'écran et jamais ce qui part : l'aperçu des envois,
    l'aperçu de la synthèse partagée à la main et le passage de la tâche (faux Discord) rendent les mêmes messages,
    octet pour octet. L'écran est recalculé entre deux changements : son cache n'y change rien non plus."""
    conn = _universe(settings)
    _history(conn)
    _recently_undermined(conn)
    conn.close()
    engine = _engine(settings, [NOW])
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_webhook("bgs", HOOK_BGS)
        if center == "system":
            engine.set_auto_share(
                "powerplay",
                {
                    "controlled_only": False,
                    "alerts": True,
                    "report": True,
                    "radius_ly": 200.0,
                    "center": "system",
                    "center_system": "Maison",
                },
            )
        else:  # ton point de départ, choisi dans Destinations
            engine.set_reference_system("Maison")
            engine.set_auto_share(
                "powerplay", {"controlled_only": False, "alerts": True, "report": True, "radius_ly": 200.0}
            )
        engine.set_auto_share("bgs", {"alerts": True, "report": True})

        def outgoing() -> str:
            # la mémoire des envois remise à zéro : chaque passage envoie tout ce qui tient
            conn = db.connect(settings.db_path)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM share_alerts")
            conn.execute("DELETE FROM meta WHERE key LIKE 'share:report:%'")
            conn.execute("COMMIT")
            conn.close()
            previews = {kind: engine.auto_preview(kind) for kind in share.KINDS}
            digests = {kind: engine.digest_payload(kind) for kind in share.KINDS}
            digests_shown = {kind: engine.digest_preview(kind) for kind in share.KINDS}
            assert all(digests_shown[kind]["payload"] == digests[kind] for kind in share.KINDS)
            start = len(discord.requests)
            engine._job_discord()
            sent = [(url, body) for _method, url, body in discord.since(start)]
            assert len(sent) == 4  # deux alertes, deux rapports
            return _names([previews, digests, sent])

        def defended() -> list[str]:
            view = engine.strategy()
            return [c["name"] for s in view["sections"] if s["key"] == "defend_now" for c in s["cards"]]

        baseline = outgoing()
        assert "Sous-Plancher" in baseline and "Lointain" not in baseline  # 100 AL de Maison : dedans ; 400 : dehors
        assert "Sous-Plancher" in defended() and "Récent" not in defended()
        engine.set_strategy_filters(50.0, 6)  # l'écran perd Sous-Plancher, gagne Récent
        assert "Sous-Plancher" not in defended() and "Récent" in defended()
        assert outgoing() == baseline
        engine.set_strategy_filters(None, 72)
        engine.strategy()
        assert outgoing() == baseline
        engine.set_strategy_faction("Rivale")
        assert engine.strategy()["faction"] == "Rivale" and outgoing() == baseline
        engine.target_power(ARCHER)
        engine.strategy()
        assert outgoing() == baseline
        engine.target_system("Lointain", "perso")
        engine.strategy()
        assert outgoing() == baseline
        if center == "system":
            engine.set_reference_system("Fragile")  # le départ bouge ; le centre fixe, non
        # ta position bouge : le centre fixe ne la suit pas, le départ choisi non plus
        engine.live.feed_events([{"timestamp": _at(0.5), "event": "FSDJump", "StarSystem": "Lointain"}])
        engine.strategy()
        assert outgoing() == baseline
    finally:
        engine.stop()


# --- 2. rayon propre ---------------------------------------------------------------------------------------------


def test_the_radius_is_the_discord_settings_own(settings: Settings) -> None:
    """Lointain, à 400 AL de Maison, sort des messages avec un rayon de 200 AL et revient sur tout le territoire ; les
    lignes « au tick » du rapport suivent le rayon (Sous-Plancher, à 100 AL, sort à 50 AL)."""
    conn = _universe(settings)
    _history(conn)
    for radius, far, below in ((200.0, False, True), (None, True, True), (50.0, False, False)):
        config = _config(report=True, radius_ly=radius)
        scope = _scope(conn, config)
        assert scope.radius == radius and scope.prefs.radius_ly is None  # le rayon s'applique carte par carte
        digest = alerts.digest_payload(conn, RULES, scope, config, "powerplay", NOW)
        assert ("Lointain" in _names(digest)) is far
        snap = alerts.snapshot(conn, RULES, scope, config, NOW, reports=frozenset({"powerplay"}))
        assert ("Sous-Plancher" in [row["name"] for row in snap.tick_rows]) is below
        report = alerts.report_message("powerplay", snap, config["powerplay"], NOW, lang=share.FRENCH)
        assert ("Sous-Plancher" in _names(report)) is below
    conn.close()


# --- 3. centre -----------------------------------------------------------------------------------------------------


def test_the_center_is_your_starting_point_or_a_fixed_system(settings: Settings) -> None:
    """« Ton point de départ » suit `profile.departure` (le système choisi, sinon ta position, sinon le profil) ; un
    système fixe ne bouge pas avec toi ; inconnu ou sans coordonnées, il est refusé à la saisie ; celui qui a perdu
    ses coordonnées garde toutes les cartes, et la phrase le dit en couleur d'avertissement."""
    from emerit.app.engine import AppEngine

    chosen = replace(settings, reference_system="Kamadhenu")
    assert profile.departure(" Maison ", "Fragile", chosen, RULES) == ("Maison", "choisi")
    assert profile.departure("", "Fragile", chosen, RULES) == ("Fragile", "commandant")
    assert profile.departure(None, None, chosen, RULES) == ("Kamadhenu", "profil")
    assert profile.departure(None, None, replace(chosen, reference_system=""), RULES) == (
        RULES.headquarters[ALD],
        "profil",
    )
    conn = _universe(settings)
    _history(conn)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO systems (system_address, name, first_seen_at, last_seen_at) VALUES (?, 'Sans Coordonnées',"
        " 'x', 'x')",
        (NOWHERE,),
    )
    conn.execute("COMMIT")
    conn.close()
    engine = AppEngine(chosen, enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    try:

        def center() -> tuple[str, str]:
            info = engine.discord_scope_info()
            return info["center"], info["origin"]

        assert center() == ("Kamadhenu", "profil")
        engine.live.feed_events([{"timestamp": _at(0.5), "event": "FSDJump", "StarSystem": "Fragile"}])
        assert center() == ("Fragile", "commandant") == (engine.reference_system, engine.reference_info()["mode"])
        engine.set_reference_system("Maison")
        assert center() == ("Maison", "choisi")
        engine.set_auto_share(
            "powerplay", {"controlled_only": False, "radius_ly": 50.0, "center": "system", "center_system": "Feuille"}
        )
        assert center() == ("Feuille", "fixe")
        engine.set_reference_system(None)
        engine.live.feed_events([{"timestamp": _at(0.2), "event": "FSDJump", "StarSystem": "Lointain"}])
        assert center() == ("Feuille", "fixe") and engine.reference_system == "Lointain"
        for wrong, why in (("Nulle Part", "inconnu localement"), ("Sans Coordonnées", "coordonnées")):
            with pytest.raises(ValueError, match=why):
                engine.set_auto_share("powerplay", {"center": "system", "center_system": wrong})
        assert engine.auto_share()["settings"]["powerplay"]["center_system"] == "Feuille"  # rien n'a bougé
        # le refus se dit dans la langue de la fenêtre, en français ailleurs (ligne de commande, journaux)
        from emerit import i18n

        try:
            i18n.install("en")
            with pytest.raises(i18n.Refusal) as refused:
                engine.set_auto_share("powerplay", {"center": "system", "center_system": "Nulle Part"})
            assert i18n.reason(refused.value) == "system unknown locally: Nulle Part"
            assert str(refused.value) == "système inconnu localement : Nulle Part"
        finally:
            i18n.install("fr")
        # régler autre chose ne contrôle pas de nouveau un centre gardé ; sa saisie en minuscules non plus, et il
        # garde son nom connu (rendu par `set_auto_share`, que la carte reprend)
        kept = engine.set_auto_share(
            "powerplay", {"radius_ly": 50.0, "center": "system", "center_system": "feuille", "alerts": True}
        )
        assert kept["center_system"] == "Feuille" == engine.auto_share()["settings"]["powerplay"]["center_system"]
        assert "Lointain" not in _names(engine.digest_payload("powerplay"))
        # le centre perd ses coordonnées : le rayon ne filtre plus rien, et la phrase le dit
        conn = db.connect(settings.db_path)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET x = NULL, y = NULL, z = NULL WHERE name = 'Feuille'")
        conn.execute("COMMIT")
        conn.close()
        info = engine.discord_scope_info()
        assert not info["known"] and "Lointain" in _names(engine.digest_payload("powerplay"))
        parts = present.discord_scope_parts(info)
        assert parts["warning"] == "Coordonnées de Feuille inconnues : le rayon ne filtre rien"
        assert "<span style='color:#c00'>Coordonnées de Feuille" in present.discord_scope_html(info, warn="#c00")
        assert parts["text"].startswith("Alertes, rapport et synthèse : dans un rayon de 50 AL autour de Feuille")
        # un centre gardé qui a perdu ses coordonnées n'empêche pas de régler le reste, même saisi autrement
        engine.set_auto_share("powerplay", {"radius_ly": 50.0, "center": "system", "center_system": "FEUILLE"})
        assert engine.auto_share()["settings"]["powerplay"]["center_system"] == "Feuille"
    finally:
        engine.stop()


def test_the_scope_says_itself_in_plain_words(settings: Settings) -> None:
    """La phrase en clair des Réglages et des aperçus : le rayon et son centre, d'où vient ce centre, la fenêtre, les
    puissances visées, la faction des avertissements ; sans rayon, « sans limite de distance » (les sections à faire
    tomber gardent leurs systèmes où qu'ils soient : « tout le territoire d'Arissa Lavigny-Duval » le cachait) ; une
    faction saisie mais inconnue, et un centre inconnu, dits comme tels ; en anglais dans l'interface anglaise."""
    from emerit import i18n

    info = {
        "power": ALD,
        "radius_ly": 200.0,
        "center": "Beta Pictoris",
        "origin": "choisi",
        "known": True,
        "window_hours": 24,
        "powers": ["Li Yong-Rui"],
        "faction_typed": "",
        "faction_name": "Survey Union",
        "faction": "Survey Union",
        "where": "lead",
        "trend_days": 3,
    }
    text = present.discord_scope_parts(info)["text"]
    assert text == (
        "Alertes, rapport et synthèse : dans un rayon de 200 AL autour de ton point de départ (Beta Pictoris, choisi"
        " dans Destinations) · rythme de la déstabilisation mesuré sur 24 h · puissances visées : Li Yong-Rui · faction des"
        " avertissements : Survey Union (carte BGS)."
    )
    assert (
        "(ta position : Lumen Vale ; il suit tes sauts)"
        in present.discord_scope_parts({**info, "center": "Lumen Vale", "origin": "commandant"})["text"]
    )
    assert (
        "autour de Sol (système fixe)"
        in present.discord_scope_parts({**info, "center": "Sol", "origin": "fixe"})["text"]
    )
    everywhere = present.discord_scope_parts({**info, "radius_ly": None, "known": False})
    assert everywhere["text"].startswith("Alertes, rapport et synthèse : sans limite de distance · rythme")
    assert everywhere["warning"] == ""  # sans rayon, un centre inconnu ne filtre rien de moins
    lost = present.discord_scope_parts({**info, "center": "", "origin": ""})
    assert "autour de ton point de départ (aucun connu)" in lost["text"]
    assert lost["warning"] == "Aucun centre connu : le rayon ne filtre rien"
    unknown = present.discord_scope_parts({**info, "faction_name": "Rivale Inconnue", "faction": None})["text"]
    assert unknown.endswith("faction des avertissements : « Rivale Inconnue », inconnue localement (carte BGS).")
    nobody = present.discord_scope_parts({**info, "faction_name": "", "faction": None})["text"]
    assert nobody.endswith("faction des avertissements : aucune (carte BGS).")
    # en texte riche, un nombre reste sur la ligne de son unité
    assert "sur 24&nbsp;h" in present.discord_scope_html(info) and "200&nbsp;AL" in present.discord_scope_html(info)
    assert present.discord_scope_parts(info)["foot"] == "Les filtres de l'écran Stratégie n'y changent rien."
    bgs = present.discord_scope_parts(info, "bgs")["text"]
    assert "systèmes contrôlés par Survey Union" in bgs
    assert "3 jours" in bgs and "Powerplay" in bgs
    none = present.discord_scope_parts({**info, "faction_name": "", "faction": None}, "bgs")["text"]
    assert none.startswith("Aucune faction : renseigne celle de ton escadron (Réglages › Escadron)")
    try:
        i18n.install("en")
        assert present.discord_scope_parts(info)["text"].startswith(
            "Alerts, report and digest: within 200 LY of your starting point (Beta Pictoris, chosen in Destinations)"
        )
        assert present.discord_scope_parts({**info, "radius_ly": None})["text"].startswith(
            "Alerts, report and digest: no distance limit · "
        )
        assert present.discord_scope_parts({**info, "known": False})["warning"] == (
            "Coordinates of Beta Pictoris unknown: the radius filters nothing"
        )
    finally:
        i18n.install("fr")


# --- 4. fenêtre propre -------------------------------------------------------------------------------------------


def test_the_measuring_window_is_the_discord_settings_own(settings: Settings) -> None:
    """Récent est « À défendre » au rythme des 6 dernières heures, pas à celui des 24 : l'alerte et le texte « déstabilisés
    sur 6 h » suivent la fenêtre des réglages Discord ; l'écran Stratégie garde la sienne."""
    conn = _universe(settings)
    _recently_undermined(conn)
    for window, defended in ((6, True), (24, False), (None, False)):
        config = _config(alerts=True, report=True, window_hours=window)
        scope = _scope(conn, config)
        assert scope.prefs.window_hours == (window or RULES.strategy.default_window_hours)
        preview = alerts.preview(conn, RULES, scope, config, "powerplay", NOW)
        assert ("Récent" in _names(preview["alerts"])) is defended
        assert f"déstabilisés sur {window or 24} h" in _names(preview["report"])
    # une fenêtre hors des règles (un réglage écrit à la main) : celle par défaut
    stray = _config(window_hours=12)
    assert _scope(conn, stray).prefs.window_hours == RULES.strategy.default_window_hours
    view = strategy.build(conn, RULES, strategy.load_prefs(conn, RULES, ALD, "Maison"), NOW)
    assert view["window_hours"] == 24 and "Récent" not in [
        c["name"] for s in view["sections"] if s["key"] == "defend_now" for c in s["cards"]
    ]
    conn.close()


# --- 5. faction propre -------------------------------------------------------------------------------------------


def test_the_messages_faction_is_the_bgs_card_own(settings: Settings) -> None:
    """Alertes et rapport BGS portent sur la faction saisie dans la carte BGS ; champ vide, sur celle de l'escadron ;
    sans aucune faction, aucune alerte BGS ne part et la phrase le dit. La faction de l'écran Stratégie n'y entre pas."""
    conn = _universe(settings)
    _history(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, strategy.FACTION_META_KEY, "Rivale")  # l'écran Stratégie suit Rivale : rien ne change
    conn.execute("COMMIT")
    config = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(alerts=True, report=True)}
    squadron = _scope(conn, config)
    assert (squadron.faction_typed, squadron.faction_name, squadron.prefs.faction) == ("", "MA Faction Corp", VALE)
    preview = alerts.preview(conn, RULES, squadron, config, "bgs", NOW)
    assert preview["alerts"]["content"].startswith("⚠️ **BGS** · Maison")
    assert preview["report"]["embeds"][0]["title"].startswith(f"📌 {VALE} · rapport de la semaine")
    typed = {**config, "bgs": replace(config["bgs"], faction="Tierce")}
    tierce = alerts.preview(conn, RULES, _scope(conn, typed), typed, "bgs", NOW)
    assert tierce["alerts"] is None and tierce["report"]["embeds"][0]["title"].startswith("📌 Tierce · rapport")
    # ni saisie ni escadron : aucune alerte BGS, et la phrase le dit
    conn.execute("BEGIN IMMEDIATE")
    repo.set_squadron_state(conn, {"faction": ""})
    conn.execute("COMMIT")
    nobody = _scope(conn, config)
    assert nobody.prefs.faction is None
    assert alerts.preview(conn, RULES, nobody, config, "bgs", NOW)["alerts"] is None
    info = {**nobody.info(), "where": "lead", "trend_days": 3}
    assert present.discord_scope_parts(info, "bgs")["text"].endswith("aucune alerte BGS ne part.")
    unknown = {**config, "bgs": replace(config["bgs"], faction="Inconnus Associés")}
    info = {**_scope(conn, unknown).info(), "where": "lead", "trend_days": 3}
    assert "« Inconnus Associés » : faction inconnue localement" in present.discord_scope_parts(info, "bgs")["text"]
    assert present.discord_faction_note(info) == "faction inconnue localement"
    conn.close()


def test_the_jurisdiction_warnings_follow_the_messages_faction(settings: Settings) -> None:
    """Les avertissements de juridiction des cartes Powerplay (décision 6) suivent la faction des messages : chez
    M.A. Faction Corp., la faction de l'escadron, la carte de Cible calculée pour ce qui part avertit ; avec Tierce
    saisie dans la carte BGS, non. La faction de l'écran Stratégie n'y entre pas. (Aucun message automatique n'écrit
    aujourd'hui ce texte : seul le partage d'une carte, qui suit l'écran, le porte.)"""
    conn = _jurisdiction_universe(settings)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, strategy.FACTION_META_KEY, "Tierce")  # l'écran Stratégie suit Tierce : rien ne change
    conn.execute("COMMIT")

    def target_card(config: Any) -> dict[str, Any]:
        snap = alerts.snapshot(conn, RULES, _scope(conn, config), config, NOW, reports=frozenset({"powerplay"}))
        return next(c for s in snap.view["sections"] for c in s["cards"] if c["name"] == "Cible")

    warned = target_card(_config())
    assert warned["jurisdiction"] == VALE
    assert strategy.card_warnings(warned)[0].startswith(f"⚠ {VALE} fait la loi ici")
    other = {**_config(), "bgs": alerts.BgsAuto(faction="Tierce")}
    assert target_card(other).get("jurisdiction") is None and strategy.card_warnings(target_card(other)) == []
    conn.close()


# --- 6. historique -------------------------------------------------------------------------------------------------


def test_the_history_follows_the_messages_faction_too(settings: Settings) -> None:
    """La zone suivie contient les systèmes de la faction des messages, même quand l'écran Stratégie en suit une
    autre : ses approches se jugent sur des données à jour."""
    from emerit import history
    from emerit.app.engine import AppEngine

    conn = _universe(settings)
    history.track(conn, ALD, settings, RULES, NOW)
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, ISOLATED, "Isolé", 900.0, faction="Tierce")
    _factions(conn, ISOLATED, [("Tierce", 0.7, []), ("Rivale", 0.3, [])])
    conn.execute("COMMIT")
    assert ISOLATED not in strategy.zone_extras(conn, VALE)
    assert ISOLATED in strategy.zone_extras(conn, VALE, "Tierce")
    conn.close()
    engine = AppEngine(replace(settings, offline_mode=True), enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    try:
        engine._job_history()
        conn = db.connect_readonly(settings.db_path)
        assert ISOLATED not in repo.zone_addresses(conn, [ALD])
        conn.close()
        engine.set_auto_share("bgs", {"faction": "Tierce"})
        engine._job_history()
        conn = db.connect_readonly(settings.db_path)
        assert ISOLATED in repo.zone_addresses(conn, [ALD])
        conn.close()
    finally:
        engine.stop()


# --- 8. saisies ----------------------------------------------------------------------------------------------------


def test_the_scope_settings_refuse_what_is_not_offered() -> None:
    """Strict (l'écran Réglages) : un rayon de 123, une fenêtre de 12, un système fixe sans nom et une faction de 101
    caractères sont refusés ; lu en tolérant (la base), chacun reprend son défaut ; l'ancienne clé `reach` est
    ignorée."""
    windows = RULES.strategy.windows_hours
    for wrong in (
        {"radius_ly": 123},
        {"window_hours": 12},
        {"center": "system"},
        {"center": "system", "center_system": "  "},
        {"center": "ailleurs"},
        {"center_system": "x" * 101},
    ):
        with pytest.raises(ValueError):
            alerts.parse_kind("powerplay", wrong, strict=True, windows=windows)
    with pytest.raises(ValueError):
        alerts.parse_kind("bgs", {"faction": "x" * 101}, strict=True)
    tolerant = alerts.parse_kind(
        "powerplay",
        {"radius_ly": 123, "window_hours": 12, "center": "system", "reach": "all", "alerts": True},
        windows=windows,
    )
    assert tolerant == alerts.PowerplayAuto(alerts=True)
    assert alerts.parse_kind("bgs", {"faction": "x" * 101}).faction == ""
    chosen = alerts.parse_kind(
        "powerplay",
        {"radius_ly": 200, "center": "system", "center_system": " Beta   Pictoris ", "window_hours": 6},
        strict=True,
        windows=windows,
    )
    assert (chosen.radius_ly, chosen.center, chosen.center_system, chosen.window_hours) == (
        200.0,
        "system",
        "Beta Pictoris",
        6,
    )
    assert alerts.parse_kind("bgs", {"faction": " Survey  Union "}, strict=True).faction == "Survey Union"
    # sans les règles, une fenêtre se garde et se valide à l'usage ; avec elles (le moteur, la ligne de commande), une
    # fenêtre hors des règles se lit comme celle par défaut : la carte montre celle qui s'applique
    assert alerts.parse_kind("powerplay", {"window_hours": 12}).window_hours == 12
    stray = json.dumps({"powerplay": {"window_hours": 12}})
    assert alerts.load_settings(stray)["powerplay"].window_hours == 12
    assert alerts.load_settings(stray, windows=windows)["powerplay"].window_hours is None
    stored = {"powerplay": chosen, "bgs": alerts.BgsAuto(faction="Survey Union")}
    assert alerts.load_settings(alerts.dump_settings(stored)) == stored
    assert "reach" not in alerts.dump_settings(stored)


# --- 9. ligne de commande ------------------------------------------------------------------------------------------


def _jump(settings: Settings, name: str, address: int) -> None:
    """Un saut retenu dans tes journaux en base : la position que la fenêtre rejoue à son ouverture."""
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT OR IGNORE INTO journal_files (file_id, file_name, first_seen_at) VALUES (1, 'Journal.test.log', ?)",
        (_at(2),),
    )
    payload = {"timestamp": _at(1), "event": "FSDJump", "StarSystem": name, "SystemAddress": address}
    conn.execute(
        "INSERT INTO journal_events (file_id, line_no, byte_offset, timestamp, event, system_address, star_system,"
        " payload, ingested_at) VALUES (1, 1, 0, ?, 'FSDJump', ?, ?, ?, ?)",
        (_at(1), address, name, json.dumps(payload), _at(1)),
    )
    conn.execute("COMMIT")
    conn.close()


def test_the_command_line_shows_what_the_window_sends(settings: Settings, capsys: Any) -> None:
    """`share report powerplay`, `share alerts` et `share powerplay --dry-run` ne bougent pas avec les filtres de
    l'écran Stratégie ; sans départ choisi, le centre est celui de la fenêtre, le dernier système de tes journaux, et
    la synthèse est celle de la fenêtre."""
    from emerit.app.engine import AppEngine

    conn = _universe(settings)
    _history(conn)
    conn.close()
    _jump(settings, "Lointain", FAR)
    config = {"powerplay": alerts.PowerplayAuto(controlled_only=False, radius_ly=200.0), "bgs": alerts.BgsAuto()}
    _set_meta(settings, alerts.SETTINGS_META_KEY, alerts.dump_settings(config))

    def printed() -> list[str]:
        out = []
        for what, name, dry_run in (("report", "powerplay", False), ("alerts", None, False), ("powerplay", None, True)):
            assert cmd_share(settings, what, name, dry_run=dry_run, now=NOW) == 0
            out.append(capsys.readouterr().out)
        return out

    baseline = printed()
    assert "ton point de départ (ta position : Lointain ; il suit tes sauts)" in baseline[0]
    assert "Sous-Plancher" not in baseline[2] and "Lointain" in baseline[2]  # 300 AL de Lointain : dehors
    _set_meta(settings, strategy.FILTERS_META_KEY, json.dumps({"radius_ly": 50.0, "window_hours": 6}))
    _set_meta(settings, strategy.FACTION_META_KEY, "Rivale")
    assert printed() == baseline
    # la fenêtre, ouverte sur la même base, voit le même centre et rend la même synthèse
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    try:
        conn = db.connect_readonly(settings.db_path)
        engine.live.seed_from_database(conn)
        conn.close()
        assert (engine.discord_scope_info()["center"], engine.discord_scope_info()["origin"]) == (
            "Lointain",
            "commandant",
        )
        assert share.to_markdown(engine.digest_payload("powerplay"), lang=share.FRENCH) in baseline[2]
    finally:
        engine.stop()
    # un départ choisi dans Destinations l'emporte sur ta position
    _set_meta(settings, "ui:reference_system", "Maison")
    assert cmd_share(settings, "report", "powerplay", now=NOW) == 0
    assert "(Maison, choisi dans Destinations)" in capsys.readouterr().out


# --- 12. décision 7 : `share activity` prend la période du bilan --------------------------------------------------


def test_share_activity_takes_the_recap_period(settings: Settings, capsys: Any) -> None:
    """Sans `--period`, ton rapport personnel prend la période du bilan (`ui:squad_period`, celle de l'écran Bilan),
    à défaut depuis le tick ; `--period` l'emporte."""
    assert build_parser().parse_args(["share", "activity", "--dry-run"]).period is None
    conn = _universe(settings)
    conn.close()
    assert cmd_share(settings, "activity", dry_run=True, now=NOW) == 0
    assert " · depuis le tick" in capsys.readouterr().out
    _set_meta(settings, "ui:squad_period", "yesterday")
    assert cmd_share(settings, "activity", dry_run=True, now=NOW) == 0
    assert " · hier" in capsys.readouterr().out
    assert cmd_share(settings, "activity", period="7d", dry_run=True, now=NOW) == 0
    assert " · 7 derniers jours" in capsys.readouterr().out
    _set_meta(settings, "ui:squad_period", "n'importe quoi")
    assert cmd_share(settings, "activity", dry_run=True, now=NOW + timedelta(minutes=1)) == 0
    assert " · depuis le tick" in capsys.readouterr().out


def test_alerts_keep_their_memory_when_the_scope_changes(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """La mémoire des alertes ne change pas (3.6) : changer le rayon ne renvoie pas une alerte déjà partie ; une alerte
    sortie du périmètre s'éteint comme avant."""
    conn = _universe(settings)
    conn.close()
    engine = _engine(settings, [NOW])
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"controlled_only": False, "alerts": True})
        assert engine._job_discord().startswith("alerte Powerplay") and len(discord.requests) == 1
        engine.set_auto_share("powerplay", {"alerts": True, "radius_ly": 50.0})  # Sous-Plancher, à 100 AL, sort
        assert engine._job_discord() == "rien à envoyer" and len(discord.requests) == 1
        conn = db.connect_readonly(settings.db_path)
        active = {row["label"]: row["active"] for row in repo.share_alerts(conn, "defense")}
        conn.close()
        assert active == {"Fragile": 1, "Sous-Plancher": 0}
        engine.set_auto_share("powerplay", {"alerts": True, "radius_ly": None})  # revenu tout de suite : pas renvoyé
        assert engine._job_discord() == "rien à envoyer" and len(discord.requests) == 1
    finally:
        engine.stop()


# --- relectures : un seul départ, la zone suivie, la faction inconnue -------------------------------------------------


def test_the_strategy_command_starts_where_the_window_does(settings: Settings, capsys: Any) -> None:
    """`emerit strategy` part du point de départ de la fenêtre (`profile.departure`) : le système choisi, sinon le
    dernier de tes journaux, sinon le profil ; il prenait le profil sans jamais regarder ta position."""
    from emerit.cli import cmd_strategy

    conn = _universe(settings)
    _history(conn)
    conn.close()

    def reference() -> str:
        assert cmd_strategy(settings, None, as_json=True, now=NOW) == 0
        return str(json.loads(capsys.readouterr().out)["reference"])

    assert reference() == "Kamadhenu"  # le départ du profil
    _jump(settings, "Lointain", FAR)
    assert reference() == "Lointain"  # ta position, celle que la fenêtre rejoue à son ouverture
    _set_meta(settings, "ui:reference_system", "Maison")
    assert reference() == "Maison"


def test_the_history_command_keeps_what_the_zone_follows(settings: Settings) -> None:
    """`emerit history catch-up`, et `track` de ta puissance, recalculent la zone avec ce que la tâche de la fenêtre
    y met : les systèmes des factions suivies (écran Stratégie, messages Discord) et tes cibles ; ils les retiraient
    de l'historique jusqu'au passage suivant de la tâche."""
    from emerit import history
    from emerit.cli import EXIT_OFFLINE, cmd_history

    conn = _universe(settings)
    history.track(conn, ALD, settings, RULES, NOW)
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, ISOLATED, "Isolé", 900.0, faction="Tierce")
    _factions(conn, ISOLATED, [("Tierce", 0.7, []), ("Rivale", 0.3, [])])
    config = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(faction="Tierce")}
    repo.set_meta(conn, alerts.SETTINGS_META_KEY, alerts.dump_settings(config))
    conn.execute("COMMIT")
    conn.close()
    offline = replace(settings, offline_mode=True)

    def followed() -> bool:
        conn = db.connect_readonly(settings.db_path)
        try:
            return ISOLATED in repo.zone_addresses(conn, [ALD])
        finally:
            conn.close()

    assert not followed()
    assert cmd_history(offline, "catch-up") == EXIT_OFFLINE  # hors ligne : la zone seule, sans archives
    assert followed()
    _set_meta(settings, alerts.SETTINGS_META_KEY, alerts.dump_settings({**config, "bgs": alerts.BgsAuto()}))
    assert cmd_history(offline, "catch-up") == EXIT_OFFLINE
    assert not followed()  # la faction des messages n'est plus Tierce : son système sort
    _set_meta(settings, strategy.FACTION_META_KEY, "Tierce")  # suivie par l'écran Stratégie
    assert cmd_history(offline, "track", ALD) == 0
    assert followed()


def test_an_unknown_faction_is_not_searched_at_every_reading(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing faction is looked up once per reporting context."""
    import time

    from emerit.app import engine as engine_module

    conn = _universe(settings)
    conn.close()
    engine = _offline_engine(settings)
    calls: list[str] = []
    real = engine_module.strategy_engine.resolve_faction

    def counted(conn: Any, text: Any) -> Any:
        calls.append(str(text))
        return real(conn, text)

    monkeypatch.setattr(engine_module.strategy_engine, "resolve_faction", counted)
    try:
        engine.set_auto_share("bgs", {"faction": "Inconnus Associés"})
        calls.clear()
        for _ in range(3):
            assert engine.discord_scope_info()["faction"] is None
        assert calls.count("Inconnus Associés") == 1
        # passé le délai, elle est cherchée de nouveau
        engine._faction_misses["Inconnus Associés"] = time.monotonic() - engine_module.FACTION_MISS_SECONDS - 1
        engine.discord_scope_info()
        assert calls.count("Inconnus Associés") == 2
        # ses systèmes arrivent, puis l'historique passe : le cache se vide, la faction se résout
        conn = db.connect(settings.db_path)
        conn.execute("BEGIN IMMEDIATE")
        _system(conn, ISOLATED, "Isolé", 900.0, faction="Inconnus Associés")
        newcomer = {"name": "Inconnus Associés", "influence": 0.7, "state": "None", "active": []}
        newcomer.update(allegiance="Independent", government="Democracy")
        repo.set_system_factions(conn, ISOLATED, [newcomer], _at(2), "eddn")
        conn.execute("COMMIT")
        conn.close()
        assert engine.discord_scope_info()["faction"] is None  # encore dans le délai
        engine._job_history()
        assert engine.discord_scope_info()["faction"] == "Inconnus Associés"
    finally:
        engine.stop()


def _offline_engine(settings: Settings) -> Any:
    """Un moteur hors ligne, à l'horloge fixe : sa tâche d'historique ne fait que la zone."""
    from emerit.app.engine import AppEngine

    engine = AppEngine(replace(settings, offline_mode=True), enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    return engine


def test_a_window_outside_the_rules_reads_as_the_one_that_applies(settings: Settings) -> None:
    """Une fenêtre gardée hors des règles (la migration la recopie telle quelle de l'écran) : le moteur la rend comme
    celle par défaut, celle qui s'applique ; la carte la montre donc telle quelle et ne la réécrit pas en silence."""
    conn = _universe(settings)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, alerts.SETTINGS_META_KEY, json.dumps({"powerplay": {"window_hours": 12, "radius_ly": None}}))
    conn.execute("COMMIT")
    conn.close()
    engine = _engine(settings, [NOW])
    try:
        assert engine.auto_share()["settings"]["powerplay"]["window_hours"] is None
        assert engine.discord_scope_info()["window_hours"] == RULES.strategy.default_window_hours
    finally:
        engine.stop()


@pytest.mark.parametrize("language", ["fr", "en"])
def test_bgs_influence_scope_names_its_alert_family_in_plain_and_html(language):
    """The influence scope must not claim to filter the independent conflict family."""
    from emerit import i18n

    info = {"faction_name": "Public Faction", "faction": "Public Faction", "where": "lead", "trend_days": 3}
    expected = {
        "fr": ("uniquement les systèmes contrôlés par Public Faction", "alertes de rapprochement", "3 jours"),
        "en": ("only monitors systems controlled by Public Faction", "Rival approach alerts", "3 days"),
    }[language]
    i18n.install(language)
    try:
        for text in (
            present.discord_scope_parts(info, "bgs")["text"],
            present.discord_scope_plain(info, "bgs"),
            present.discord_scope_html(info, "bgs").replace("&nbsp;", " "),
        ):
            assert all(fragment in text for fragment in expected)
    finally:
        i18n.install("fr")


def test_report_keeps_a_single_public_read_while_a_new_powerplay_observation_arrives(settings, monkeypatch):
    from tests.test_strategy import BELOW

    with closing(_universe(settings)) as reader, closing(db.connect(settings.db_path)) as writer:
        _history(reader)
        config = _config(report=True, radius_ly=200.0)
        scope = _scope(reader, config)
        prefs = replace(scope.prefs, radius_ly=scope.radius)
        before = alerts.tick_rows(reader, RULES, prefs, NOW)
        assert "Sous-Plancher" in {row["name"] for row in before}
        original = strategy.build
        load = strategy._load_series
        scans = []

        def count_series(*args, **kwargs):
            scans.append(1)
            return load(*args, **kwargs)

        def correct_after_board(*args, **kwargs):
            board = original(*args, **kwargs)
            assert reader.in_transaction
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE systems SET name='Corrected' WHERE system_address=?", (BELOW,))
            _sample(writer, BELOW, _at(0.25), 0, 12_500)
            writer.commit()
            return board

        with monkeypatch.context() as observed:
            observed.setattr(strategy, "_load_series", count_series)
            observed.setattr(strategy, "build", correct_after_board)
            report = alerts.snapshot(reader, RULES, scope, config, NOW, reports=frozenset({"powerplay"}))
        assert scans == [1]
        assert report.tick_rows == before
        assert not reader.in_transaction
        newer = alerts.snapshot(reader, RULES, scope, config, NOW, reports=frozenset({"powerplay"}))
        assert "Corrected" in {row["name"] for row in newer.tick_rows}
        assert "Lointain" not in {row["name"] for row in newer.tick_rows}

        def interrupt(_ctx, *, pp_watch):
            assert pp_watch is None
            raise RuntimeError("cancelled tick forecast")

        monkeypatch.setattr(strategy, "_tick_table", interrupt)
        with pytest.raises(RuntimeError, match="cancelled tick forecast"):
            alerts.snapshot(reader, RULES, scope, config, NOW, reports=frozenset({"powerplay"}))
        assert not reader.in_transaction
        with repo.fleet_read_snapshot(reader):
            with pytest.raises(RuntimeError, match="cancelled tick forecast"):
                alerts.snapshot(reader, RULES, scope, config, NOW, reports=frozenset({"powerplay"}))
            assert reader.in_transaction


def test_public_preview_and_automatic_report_use_the_corrected_history_and_release_the_writer(settings, monkeypatch):
    from tests.test_strategy import BELOW, CYCLE

    with closing(_universe(settings)) as conn:
        _history(conn)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO pp_observations(system_address,cycle_id,observed_at,source,event,change_kind,reinforcement)"
            " VALUES(?,?,'2026-09-22T10:00:00Z','archive','Location','sample',20)",
            (BELOW, CYCLE - 1),
        )
        conn.commit()
    engine = _engine(settings, [NOW])
    discord = Discord()
    loads = []
    original = strategy._load_past

    def read(*args, **kwargs):
        result = original(*args, **kwargs)
        loads.append(result)
        return result

    def send(request, timeout):
        assert not engine._connection().in_transaction
        return discord(request, timeout)

    monkeypatch.setattr(strategy, "_load_past", read)
    monkeypatch.setattr(net, "_default_opener", send)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "radius_ly": 200.0})
        engine.strategy()
        assert len(loads) == 1
        engine.auto_preview("powerplay")
        assert len(loads) == 1
        with closing(db.connect(settings.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE pp_observations SET reinforcement=21 WHERE system_address=? AND cycle_id=?",
                (BELOW, CYCLE - 1),
            )
            conn.commit()
        preview = engine.auto_preview("powerplay")
        assert len(loads) == 2 and loads[-1][BELOW][CYCLE - 1][1] == 21
        engine._job_discord()
        assert len(loads) == 2
        assert discord.requests and discord.requests[-1][2] == preview["report"]
    finally:
        engine.stop()
