# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Partage sur Discord (décision D153) : webhooks saisis dans les réglages et chiffrés, messages lisibles qui tiennent
les limites de Discord et ne portent que des données publiques, envoi seulement à la demande, jeton jamais montré.
"""

from __future__ import annotations

import json
import re
import urllib.error
from dataclasses import replace
from typing import Any

import pytest

from emerit import net, share, strategy, terms, vault
from emerit.cli import cmd_share
from emerit.config import Settings
from emerit.net import HttpError, NotAllowed
from emerit.storage import db, repo
from tests.test_net import FakeResponse, ScriptedOpener, _client
from tests.test_strategy import FAR, NOW, RULES, TARGET, VALE, _history, _prefs, _universe

HOOK = "https://discord.com/api/webhooks/123456789012345678/Secret-Token_abc"
TOKEN = "Secret-Token_abc"


class Capture:
    """Remplace l'ouverture réseau : garde chaque requête (méthode, adresse, corps) et répond 204."""

    def __init__(self, status: int = 204) -> None:
        self.status = status
        self.requests: list[tuple[str, str, Any]] = []

    def __call__(self, request: Any, timeout: float) -> FakeResponse:
        body = json.loads(request.data.decode("utf-8")) if request.data else None
        self.requests.append((request.get_method(), request.full_url, body))
        if self.status >= 400:
            raise urllib.error.HTTPError(request.full_url, self.status, "refusé", {}, None)  # type: ignore[arg-type]
        if self.status == 204 and getattr(request, "_emerit_manual_no_redirect", False):
            return FakeResponse(200, b'{"id":"42"}')
        return FakeResponse(self.status, b"")


def test_webhook_addresses_are_checked_and_their_token_never_shown() -> None:
    assert share.normalize_webhook(HOOK) == HOOK
    assert (
        share.normalize_webhook("https://discordapp.com/api/webhooks/1/abc") == "https://discord.com/api/webhooks/1/abc"
    )
    assert share.normalize_webhook(" https://ptb.discord.com/api/webhooks/1/a-b?thread_id=42 ").endswith(
        "?thread_id=42"
    )
    for wrong in ("", "http://discord.com/api/webhooks/1/abc", "https://evil.com/api/webhooks/1/abc", "discord.com"):
        with pytest.raises(ValueError):
            share.normalize_webhook(wrong)
    assert share.webhook_hint(HOOK) == "webhook n° 123456789012345678"
    assert TOKEN not in share.webhook_hint(HOOK)


def test_the_vault_keeps_the_address_unreadable_in_the_database(settings: Settings) -> None:
    from emerit.app.engine import AppEngine

    conn = _universe(settings)
    conn.close()
    stored = vault.protect(HOOK)
    assert TOKEN not in stored and vault.unprotect(stored) == HOOK
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    with pytest.raises(ValueError):
        engine.set_webhook("bgs", "https://example.com/hook")
    assert engine.set_webhook("bgs", HOOK) == "webhook n° 123456789012345678"
    conn = db.connect_readonly(settings.db_path)
    raw = repo.get_meta(conn, share.WEBHOOK_META_KEYS["bgs"]) or ""
    conn.close()
    assert raw and TOKEN not in raw and "123456789012345678" not in raw  # rien de lisible en base
    states = engine.webhooks()
    # relié, sa langue ne se fixe pas (D226) : celle de ton jeu, inconnue ici (aucun journal), sinon de l'interface
    assert states["bgs"] == {
        "configured": True,
        "hint": "webhook n° 123456789012345678",
        "error": None,
        "language": "fr",
        "language_set": False,
        "game_language": None,
    }
    assert not states["powerplay"]["configured"] and not states["powerplay"]["language_set"]
    engine.set_webhook("bgs", None)
    assert not engine.webhooks()["bgs"]["configured"] and not engine.webhooks()["bgs"]["language_set"]
    engine.stop()


def _view(settings: Settings) -> tuple[Any, dict[str, Any]]:
    conn = _universe(settings)
    _history(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_strategy_target(conn, "perso", str(FAR), "Lointain", "2026-09-29T10:00:00Z", system_address=FAR)
    conn.execute("COMMIT")
    prefs = _prefs(conn, target_systems=frozenset({FAR}))
    return conn, strategy.build(conn, RULES, prefs, NOW)


def test_digests_fit_discord_and_keep_private_data_home(settings: Settings) -> None:
    conn, view = _view(settings)
    for kind in share.KINDS:
        payload = share.digest(view, kind, NOW, lang=share.FRENCH)
        text = json.dumps(payload, ensure_ascii=False)
        assert payload["username"] == f"Emerit · {share.KIND_LABELS[kind]}"
        assert payload["allowed_mentions"] == {"parse": []}  # jamais de @everyone
        assert 2 <= len(payload["embeds"]) <= 10 and share._size(payload) <= 6000
        assert all(isinstance(embed["color"], int) for embed in payload["embeds"])
        for private in ("Effort", "★", "Cible épinglée", "distance"):
            assert private not in text
        # ni ta position ni tes distances : aucune distance de carte ne part
        for section in view["sections"]:
            for card in section["cards"]:
                if card.get("distance_ly") is not None:
                    assert not re.search(rf"(?<![\d,]){card['distance_ly']:.0f} al", text)
    powerplay = share.digest(view, "powerplay", NOW, lang=share.FRENCH)
    header = powerplay["embeds"][0]
    assert header["title"].startswith("Arissa Lavigny-Duval · cycle")
    assert "<t:1790838000:R>" in header["description"]  # le tick, dans le fuseau de chaque lecteur
    defend = next(e for e in powerplay["embeds"] if e["title"].startswith("À défendre"))
    assert defend["fields"][0]["name"].startswith("Sous-Plancher")  # le plus pressant d'abord
    assert "[Inara](https://inara.cz/elite/starsystem/?search=" in defend["fields"][0]["value"]
    bgs = share.digest(view, "bgs", NOW, lang=share.FRENCH)
    # Discord : les termes du client français, quel que soit le réglage (« Corporation », plus « Corporatiste »)
    who = f"{terms.term('allegiance', 'Independent', 'fr')}, {terms.term('government', 'Corporate', 'fr')}"
    assert bgs["embeds"][0]["title"] == f"{VALE} · {who}"
    urgent = next(e for e in bgs["embeds"] if e["title"].startswith("Urgences BGS"))
    assert {field["name"].split(" · ")[0] for field in urgent["fields"]} >= {"Maison", "Front", "Minuscule"}
    with pytest.raises(ValueError):
        share.digest(view, "autre", NOW, lang=share.FRENCH)
    conn.close()


def test_a_card_carries_its_influence_table_and_local_tick(settings: Settings) -> None:
    conn, view = _view(settings)
    card = next(c for s in view["sections"] for c in s["cards"] if c["kind"] == "bgs" and c["name"] == "Maison")
    detail = strategy.detail(conn, RULES, _prefs(conn), card["address"], NOW, view=view)
    payload = share.card_message({**card, "bgs_tick": "14:20"}, detail, NOW, lang=share.FRENCH)
    embed = payload["embeds"][0]
    assert embed["title"] == "Maison · −3,0 pt infl. au dernier tick"
    assert embed["url"] == "https://inara.cz/elite/starsystem/?search=Maison"
    fields = {field["name"]: field["value"] for field in embed["fields"]}
    table = fields["Factions · influence (%) / variation au tick (pt infl.)"]
    assert table.startswith("```") and "›M.A. Faction Corp." in table and "Emp." in table and "-3,0" in table
    assert fields["Tick BGS local"] == "vers <t:1790691600:t>"  # 14:20 UTC, le jour même
    assert fields["Pourquoi"].startswith("• ")
    assert share.card_kind(card) == "bgs"
    attack = next(c for s in view["sections"] for c in s["cards"] if c["name"] == "Cible")
    assert share.card_kind(attack) == "powerplay"
    assert "Effort" not in json.dumps(share.card_message(attack, lang=share.FRENCH), ensure_ascii=False)
    text = share.to_markdown(payload, lang=share.FRENCH)
    assert len(text) <= 2000 and text.startswith("**[Maison · −3,0 pt infl.") and text.endswith(share.FOOTER)
    assert "<b>Maison · −3,0 pt infl. au dernier tick</b>" in share.preview_html(payload, NOW, lang=share.FRENCH)
    conn.close()


@pytest.mark.parametrize(
    "language, heading, positive, negative",
    [
        ("fr", "Factions · influence (%) / variation au tick (pt infl.)", "+1,0", "-2,0"),
        ("en", "Factions · influence (%) / tick change (inf. pts)", "+1.0", "-2.0"),
    ],
)
def test_faction_table_legend_reaches_card_alert_preview_and_copy(
    settings: Settings, language: str, heading: str, positive: str, negative: str
) -> None:
    from emerit import i18n
    from tests.test_alerts import approach_data

    conn, view = _view(settings)
    try:
        lang = i18n.lang(language)
        card = next(c for s in view["sections"] for c in s["cards"] if c["kind"] == "bgs" and c["name"] == "Maison")
        detail = strategy.detail(conn, RULES, _prefs(conn), card["address"], NOW, view=view)
        factions = [
            {"faction": "Positive", "influence": 0.4, "delta_tick": 0.01},
            {"faction": "Negative", "influence": 0.3, "delta_tick": -0.02},
            {"faction": "Unknown", "influence": 0.2, "delta_tick": None},
        ]
        approach = {**approach_data(conn), "factions": factions}
        payloads = [
            share.card_message(card, {**detail, "factions": factions}, NOW, lang=lang),
            share.approach_alert([approach], NOW, lang=lang),
        ]
        for payload in payloads:
            field = next(field for field in payload["embeds"][0]["fields"] if field["name"] == heading)
            rows = field["value"].splitlines()
            assert positive in next(row for row in rows if "Positive" in row)
            assert negative in next(row for row in rows if "Negative" in row)
            assert next(row for row in rows if "Unknown" in row).rstrip().endswith("-")
            assert heading in share.preview_html(payload, NOW, lang=lang)
            assert heading in share.to_markdown(payload, limit=None, lang=lang)
        empty = share.card_message(card, {**detail, "factions": []}, NOW, lang=lang)
        assert not any(field["name"] == heading for field in empty["embeds"][0]["fields"])
        empty_alert = share.approach_alert([{**approach, "factions": []}], NOW, lang=lang)
        assert not any(field["name"] == heading for field in empty_alert["embeds"][0]["fields"])
    finally:
        conn.close()


@pytest.mark.parametrize("language,unit", [("fr", "pt infl."), ("en", "inf. pts")])
@pytest.mark.parametrize("rival_length,shortened", [(270, False), (300, True)])
def test_bgs_digest_marks_a_reason_shortened_by_the_discord_limit(language, unit, rival_length, shortened):
    from emerit import i18n
    from emerit.msg import Msg, Pts

    rival = "R" * rival_length
    reason = Msg("{0}: {1} {2}", "Faction", Pts(0.031), rival)
    card = {"name": "Synthetic system", "kind": "bgs", "headline": "Status", "reasons": [("other", reason)]}
    field = share._bgs_field(card, NOW, i18n.lang(language))
    rendered = field["value"].splitlines()[-2]
    assert field["name"] == "Synthetic system" and "Faction" in rendered and unit in rendered
    assert rendered.endswith("…") is shortened
    assert (rival in rendered) is not shortened
    assert "[Inara]" in field["value"]


@pytest.mark.parametrize(
    "language, positive, negative, zero",
    [
        ("fr", "+3,1 pt infl.", "−3,1 pt infl.", "0,0 pt infl."),
        ("en", "+3.1 inf. pts", "−3.1 inf. pts", "0.0 inf. pts"),
    ],
)
def test_bgs_approach_alert_names_influence_points(language: str, positive: str, negative: str, zero: str):
    from emerit import i18n

    lang = i18n.lang(language)
    alert = {"rival": "Synthetic rival", "gap": 0.031, "gap_before": -0.031, "days": 1}
    text = share.approach_line(alert, lang)
    assert positive in text and negative in text
    alert["gap"] = 0.0
    assert zero in share.approach_line(alert, lang)


@pytest.mark.parametrize("language, notice", [("fr", "omises"), ("en", "omitted")])
def test_overfull_weekly_bgs_report_explains_any_discord_truncation(settings: Settings, language: str, notice: str):
    from emerit import i18n
    from tests.test_alerts import approach_data

    conn, view = _view(settings)
    try:
        approach = approach_data(conn)
        many = [
            dict(
                approach,
                address=1000 + group,
                name=f"Synthetic system {group} " + "S" * 100,
                key=f"{group}-{rival}",
                rival=f"Synthetic rival {rival} " + "R" * 100,
                rival_label=f"Synthetic rival {rival} " + "R" * 100,
            )
            for group in range(5)
            for rival in range(5)
        ]
        payload = share.bgs_report(view, approaches=many, now=NOW, lang=i18n.lang(language))
        assert share._size(payload) <= share.LIMITS["total"]
        urgent = next(embed for embed in payload["embeds"] if "(3)" in embed.get("title", ""))
        assert len(urgent.get("fields", [])) < 3
        assert notice in payload["embeds"][0]["description"]
    finally:
        conn.close()


@pytest.mark.parametrize("language, notice", [("fr", "raccourcies"), ("en", "shortened")])
def test_weekly_bgs_report_keeps_truncation_notice_when_header_is_too_long(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, language: str, notice: str
):
    from emerit import i18n

    conn, view = _view(settings)
    try:
        monkeypatch.setattr(share, "_faction_lines", lambda *_args: ("Synthetic " * 600, ""))
        payload = share.bgs_report(view, now=NOW, lang=i18n.lang(language))
        assert payload["embeds"][0]["description"].startswith("Certaines" if language == "fr" else "Some")
        assert notice in payload["embeds"][0]["description"]
        assert len(payload["embeds"][0]["description"]) <= share.LIMITS["description"]
        assert share._size(payload) <= share.LIMITS["total"]
    finally:
        conn.close()


def test_reports_carry_the_tick_times(settings: Settings) -> None:
    conn, view = _view(settings)
    assert share.digest(view, "powerplay", NOW, lang=share.FRENCH)["embeds"][0]["description"].startswith(
        "Tick Powerplay <t:1790838000:R>"
    )
    rows = [
        {
            "name": "Maison",
            "influence": 0.40,
            "controlling": True,
            "gap": 0.03,
            "delta_week": -0.05,
            "tick": ("23:30", 1.0),
        },
        {"name": "Front", "influence": 0.44, "controlling": False, "gap": -0.01, "delta_week": 0.0, "tick": None},
        {
            "name": "Minuscule",
            "influence": 0.02,
            "controlling": False,
            "gap": -0.58,
            "delta_week": None,
            "tick": ("12:10", 0.2),
        },
    ]
    table = share.faction_table(rows)
    assert table.splitlines()[1] == "  Inf.  Écart   7 j  Tick  Système"
    assert "22:30  Maison" in table and "    -  Front" in table  # le début de la fenêtre : rendre avant
    # à midi UTC : la fenêtre de Minuscule, étroite, est en cours ; celle de Maison passe minuit
    embed = share.ticks_embed([("Maison", "23:30", 1.0), ("Minuscule", "12:10", 0.2)], NOW, total=3)
    assert embed["title"] == "Prochains ticks BGS (2 sur 3 systèmes)"
    assert embed["description"].splitlines()[:2] == [
        "• <t:1790683080:t> · **Minuscule**",
        "• <t:1790721000:t> – <t:1790728200:t> · **Maison**",
    ]
    assert share.tick_text("23:30", 1.0, NOW) == "entre <t:1790721000:t> et <t:1790728200:t>"
    assert share.tick_text("14:20", None, NOW) == "vers <t:1790691600:t>" and share.tick_text(None, None, NOW) == ""
    report = share.bgs_report(view, rows, [], NOW, lang=share.FRENCH)
    titles = [embed["title"] for embed in report["embeds"]]
    assert "Prochains ticks BGS (2 sur 3 systèmes)" in titles
    description = report["embeds"][1]["description"]
    assert "Écart avec la rivale en points (+ en avance, − en retard)" in description
    assert "Début de la fenêtre estimée du tick BGS en UTC" in description
    from emerit import i18n

    english = share.bgs_report(view, rows, [], NOW, lang=i18n.lang("en", strict=True))["embeds"][1]["description"]
    assert "Influence gap in points (+ ahead, − behind)" in english
    assert "Estimated start of the BGS tick window in UTC" in english
    empty = share.ticks_embed([], NOW, total=3)
    assert empty["title"] == "Prochains ticks BGS" and empty["description"].startswith("Aucune heure de tick connue")
    assert strategy.tick_bounds(("00:14", 2.8)) == ("21:26", "03:02")
    conn.close()


def test_the_copied_message_stops_between_blocks() -> None:
    long = {"embeds": [{"title": "T", "fields": [{"name": f"N{i}", "value": "x" * 300} for i in range(20)]}]}
    text = share.to_markdown(long, lang=share.FRENCH)
    assert len(text) <= 2000 and "… (la suite dans Emerit)" in text and "x" * 300 in text


def test_the_network_only_posts_to_webhooks_and_hides_the_token(settings: Settings, tmp_path: Any) -> None:
    log: list[dict[str, Any]] = []
    opener = ScriptedOpener([("ok", 204, b""), ("http", 404)])
    client, _sleeps = _client(settings, opener, log)
    assert client.post_webhook(HOOK, {"content": "essai"}) == 204
    assert log[0]["path"] == "/api/webhooks/123456789012345678/…" and log[0]["host"] == "discord.com"
    with pytest.raises(HttpError) as failure:
        client.post_webhook(HOOK, {"content": "essai"})
    assert TOKEN not in str(failure.value) and "/api/webhooks/123456789012345678/…" in str(failure.value)
    for method, url in (("GET", HOOK), ("POST", "https://discord.com/api/v10/channels/1/messages")):
        with pytest.raises(NotAllowed):
            client.request(method, url)
    with pytest.raises(NotAllowed):
        client.download(HOOK, tmp_path / "x")
    assert all(TOKEN not in json.dumps(entry) for entry in log)


def test_the_engine_sends_only_what_it_is_asked(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit.app.engine import AppEngine

    conn = _universe(settings)
    conn.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    with pytest.raises(share.ShareError, match="aucun webhook Powerplay"):
        engine.share_send("powerplay", share.hello_message("powerplay", lang=share.FRENCH))
    engine.set_webhook("powerplay", HOOK)
    capture = Capture()
    monkeypatch.setattr(net, "_default_opener", capture)
    assert engine.share_hello("powerplay") == "message publié sur le webhook Powerplay"
    method, url, body = capture.requests[0]
    assert (method, url) == ("POST", HOOK + "?wait=true") and body["embeds"][0]["title"].startswith("Emerit est relié")
    conn = db.connect_readonly(settings.db_path)
    logged = conn.execute("SELECT host, path, status FROM source_requests").fetchall()
    conn.close()
    assert [tuple(row) for row in logged] == [("discord.com", "/api/webhooks/123456789012345678/…", 200)]
    monkeypatch.setattr(net, "_default_opener", Capture(status=404))
    with pytest.raises(share.ShareError, match="webhook refusé"):
        engine.share_hello("powerplay")
    offline = AppEngine(replace(settings, offline_mode=True), enable_journal=False, enable_eddn=False)
    with pytest.raises(share.ShareError, match="hors ligne"):
        offline.share_hello("powerplay")
    engine.stop()
    offline.stop()


def test_the_command_previews_and_asks_before_sending(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    conn = _universe(settings)
    conn.close()
    capture = Capture()
    monkeypatch.setattr(net, "_default_opener", capture)
    assert cmd_share(settings, "system", "Cible", dry_run=True, now=NOW) == 0
    assert "**[Cible · tombe au tick pour ≈ 211 pts de déstabilisation nette]" in capsys.readouterr().out
    assert cmd_share(settings, "bgs", now=NOW) == 3 and "aucun webhook BGS" in capsys.readouterr().out
    conn = db.connect(settings.db_path)
    repo.set_meta(conn, share.WEBHOOK_META_KEYS["bgs"], vault.protect(HOOK))
    conn.close()
    assert cmd_share(settings, "bgs", ask=lambda _question: "n", now=NOW) == 0 and capture.requests == []
    assert cmd_share(settings, "bgs", ask=lambda _question: "o", now=NOW) == 0
    assert len(capture.requests) == 1 and capture.requests[0][2]["username"] == "Emerit · BGS"
    assert cmd_share(settings, "system", "Inconnu", dry_run=True, now=NOW) == 3


def test_the_window_saves_webhooks_and_previews_before_sending(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _universe(settings)
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(
        replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False, clock=lambda: NOW
    )
    window = MainWindow(engine, engine.settings)
    capture = Capture()
    monkeypatch.setattr(net, "_default_opener", capture)
    try:
        window.webhook_edits["bgs"].setText("https://example.com/pas-un-webhook")
        window.save_webhook("bgs")
        assert window.webhook_states["bgs"].text() == (
            "Salon non relié · Adresse saisie, non enregistrée. · Modification non enregistrée. Réessaie."
        )
        window.webhook_edits["bgs"].setText(HOOK)
        window.save_webhook("bgs")
        assert window.webhook_states["bgs"].text().endswith("webhook n° …5678")
        assert window.webhook_edits["bgs"].text() == ""  # l'adresse n'est plus affichée
        page = window.strategy_page
        page.refresh(force=True)
        page.share_digest("powerplay")
        dialog = page.share_dialog
        assert not dialog.configured
        dialog.send()
        assert capture.requests == [] and "Aucun webhook" in dialog.status.text()
        dialog.copy()
        assert QApplication.clipboard().text().startswith("**Arissa Lavigny-Duval · cycle")
        dialog.reject()
        page.share_digest("bgs")
        page.share_dialog.send()
        assert len(capture.requests) == 1 and capture.requests[0][2]["username"] == "Emerit · BGS"
        assert window.statusBar().currentMessage() == "Discord a confirmé l’envoi depuis l’aperçu « Bot BGS »."
        card = next(c for s in page.view["sections"] for c in s["cards"] if c["address"] == TARGET)
        page.share_card(card)
        assert page.share_dialog.kind == "powerplay"
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_only_the_latest_public_preview_opens_and_supplies_its_own_channel(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QApplication

    from tests.test_share_report import _window

    with _window(settings, monkeypatch) as window:
        engine, page = window.engine, window.strategy_page
        capture = Capture()
        monkeypatch.setattr(net, "_default_opener", capture)
        engine.set_webhook("powerplay", HOOK)
        engine.set_webhook("bgs", HOOK.replace("5678/", "5679/"))
        engine.set_webhook_language("powerplay", "fr")
        pending = []
        request_view = window._request_view

        def defer_preview(name, compute, apply):
            if name != "public_preview":
                return request_view(name, compute, apply)
            window._appliers[name] = apply
            pending.append((f"view:{name}", compute()))

        monkeypatch.setattr(window, "_request_view", defer_preview)
        page.share_digest("powerplay")
        page.share_digest("bgs")
        page.share_digest("powerplay")
        status = window.statusBar().currentMessage()
        expected = engine.digest_payload("powerplay")
        engine.set_webhook_language("powerplay", "en")
        for message in pending[:2]:
            window.on_engine_event(*message)
            assert page.share_dialog is None and window.statusBar().currentMessage() == status
        window.on_engine_event(*pending[-1])
        dialog = page.share_dialog
        window.on_engine_event(*pending[-1])
        assert page.share_dialog is dialog and dialog.kind == "powerplay" and dialog.lang.code == "fr"
        assert dialog.payload == expected
        dialog.copy()
        assert QApplication.clipboard().text() == share.to_markdown(expected, lang=dialog.lang)
        assert not capture.requests
        dialog.send()
        assert not capture.requests and not dialog.send_button.isEnabled() and dialog.copy_button.isEnabled()
        assert "Rouvre l’aperçu" in dialog.note.text()
        dialog.reject()

        window.preview_auto("bgs")
        window.preview_auto("powerplay")
        page.share_digest("bgs")
        for message in pending[-3:-1]:
            window.on_engine_event(*message)
        assert page.share_dialog is dialog and window.auto_dialog is None
        window.on_engine_event(*pending[-1])
        assert page.share_dialog.kind == "bgs" and page.share_dialog.payload == engine.digest_payload("bgs")
        page.share_dialog.reject()

        window.preview_auto("bgs")
        window.preview_auto("powerplay")
        window.on_engine_event(*pending[-2])
        assert window.auto_dialog is None
        window.on_engine_event(*pending[-1])
        auto = window.auto_dialog
        assert auto.kind == "powerplay" and auto.data["report"] == engine.auto_preview("powerplay")["report"]
        auto.copy()
        assert QApplication.clipboard().text() == share.to_markdown(auto.data["report"], lang=auto.lang)
        auto.reject()


def test_a_delayed_public_preview_error_cannot_replace_a_later_choice(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_share_report import _window

    with _window(settings, monkeypatch) as window:
        page = window.strategy_page
        responses = []

        def keep(name, read, apply):
            window._appliers[name] = apply
            responses.append((f"view:{name}", read()))

        def fail(kind, *, language):
            raise ValueError(f"read failed ({kind})")

        monkeypatch.setattr(window, "_request_view", keep)
        monkeypatch.setattr(window.engine, "digest_preview", fail)
        page.share_digest("bgs")
        page.share_digest("powerplay")
        pending = window.statusBar().currentMessage()
        window.on_engine_event(*responses[0])
        assert window.statusBar().currentMessage() == pending
        window.on_engine_event(*responses[1])
        assert "read failed (powerplay)" in window.statusBar().currentMessage() and page.share_dialog is None
        window.on_engine_event(*responses[0])
        assert "read failed (powerplay)" in window.statusBar().currentMessage()

        monkeypatch.setattr(window.engine, "auto_preview", lambda _kind: {"scope": {"kind": "bgs"}})
        window.preview_auto("powerplay")
        window.on_engine_event(*responses[-1])
        assert window.auto_dialog is None and "salon choisi" in window.statusBar().currentMessage()
