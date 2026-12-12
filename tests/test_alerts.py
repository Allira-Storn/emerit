# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Alertes et rapport de la semaine sur Discord (décision D154) : ce qui part tout seul, une seule fois, et ce qui n'en
part jamais ; le message du rapport réécrit plutôt que republié, le rapport final au tick, un message supprimé republié.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import urllib.error
import urllib.parse
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from emerit import alerts, net, share, strategy
from emerit.cli import cmd_share
from emerit.config import Settings
from emerit.net import NotAllowed
from emerit.powerplay import cycle_id, cycle_start, iso_utc
from emerit.storage import db, repo, usage
from tests.test_alert_batch_coverage_20261110 import defense, snapshot
from tests.test_net import FakeResponse, ScriptedOpener, _client
from tests.test_share import HOOK, TOKEN
from tests.test_strategy import (
    ALD,
    ARCHER,
    FAR,
    FORTRESS,
    FRAGILE,
    NOW,
    RULES,
    TARGET,
    VALE,
    _history,
    _prefs,
    _universe,
)

HOOK_BGS = "https://discord.com/api/webhooks/223456789012345678/Autre-Jeton_xyz"
TICK = cycle_start(cycle_id(NOW) + 1)


@pytest.mark.parametrize("failure", [("url", "timeout"), ("http", 503), ("ok", 200, b"{}"), ("ok", 200, b"bad")])
def test_uncertain_automatic_alert_is_not_retried_in_the_same_or_later_pass(
    conn: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch, failure: tuple[Any, ...]
) -> None:
    snap = snapshot()
    snap.defense = [defense(1, long=False)]
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Synthetic faction"))
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kwargs: snap)
    first = ScriptedOpener([failure, ("ok", 200, b'{"id":"1001"}')])
    client, _sleeps = _client(settings, first)
    result = alerts.run(conn, client, object(), scope, config, {"powerplay": HOOK}, NOW)
    assert len(first.requests) == 1
    assert "Discord" in result.errors["powerplay"]
    second = ScriptedOpener([("ok", 200, b'{"id":"1002"}')])
    client, _sleeps = _client(settings, second)
    reopened = db.connect(settings.db_path)
    try:
        again = alerts.run(reopened, client, object(), scope, config, {"powerplay": HOOK_BGS}, NOW)
    finally:
        reopened.close()
    assert not second.requests
    assert "Discord" in again.errors["powerplay"]


@pytest.mark.parametrize("seen", [True, False])
def test_uncertain_alert_can_be_resolved_without_sending(
    conn: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch, seen: bool
) -> None:
    snap = snapshot()
    snap.defense = [defense(1, long=False)]
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Synthetic faction"))
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kwargs: snap)
    opener = ScriptedOpener([("url", "timeout"), ("ok", 200, b'{"id":"1001"}')])
    client, _sleeps = _client(settings, opener)
    alerts.run(conn, client, object(), scope, config, {"powerplay": HOOK}, NOW)
    intent = repo.discord_alert_intents(conn)[0]
    conn.execute("BEGIN IMMEDIATE")
    assert alerts.resolve_uncertain_alert(conn, intent["attempt_id"], seen=seen)
    conn.execute("COMMIT")
    assert len(opener.requests) == 1 and not repo.discord_alert_intents(conn)
    alerts.run(conn, client, object(), scope, config, {"powerplay": HOOK}, NOW)
    assert len(opener.requests) == (1 if seen else 2)
    row = repo.share_alerts(conn, "defense")[0]
    assert row["notified_at"] == iso_utc(NOW)


def test_refused_automatic_alert_may_be_retried_later(
    conn: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap = snapshot()
    snap.defense = [defense(1, long=False)]
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Synthetic faction"))
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kwargs: snap)
    opener = ScriptedOpener([("http", 400), ("ok", 200, b'{"id":"1001"}')])
    client, _sleeps = _client(settings, opener)
    assert alerts.run(conn, client, object(), scope, config, {"powerplay": HOOK}, NOW).errors
    assert not repo.discord_alert_intents(conn)
    assert alerts.run(conn, client, object(), scope, config, {"powerplay": HOOK}, NOW).sent
    assert len(opener.requests) == 2


def test_uncertain_alert_warning_survives_disabling_automation(
    conn: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap = snapshot()
    snap.defense = [defense(1, long=False)]
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Synthetic faction"))
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kwargs: snap)
    opener = ScriptedOpener([("url", "timeout")])
    client, _sleeps = _client(settings, opener)
    enabled = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    alerts.run(conn, client, object(), scope, enabled, {"powerplay": HOOK}, NOW)
    disabled = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto()}
    result = alerts.run(conn, client, object(), scope, disabled, {}, NOW)
    assert not result.idle and "Discord" in result.errors["powerplay"]
    assert len(opener.requests) == 1


def test_uncertain_alert_cannot_be_resolved_during_the_post(
    conn: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap = snapshot()
    snap.defense = [defense(1, long=False)]
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Synthetic faction"))
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kwargs: snap)
    entered, release = threading.Event(), threading.Event()
    errors = []

    def blocked(request: Any, timeout: float) -> FakeResponse:
        entered.set()
        assert release.wait(10)
        return FakeResponse(200, b'{"id":"1001"}')

    def send() -> None:
        other = db.connect(settings.db_path)
        try:
            client = net.HttpClient(settings, opener=blocked)
            alerts.run(other, client, object(), scope, config, {"powerplay": HOOK}, NOW)
        except BaseException as exc:
            errors.append(exc)
        finally:
            other.close()

    worker = threading.Thread(target=send)
    worker.start()
    try:
        assert entered.wait(10)
        attempt = repo.discord_alert_intents(conn)[0]["attempt_id"]
        conn.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(usage.UsageError):
                alerts.resolve_uncertain_alert(conn, attempt, seen=False)
        finally:
            conn.execute("ROLLBACK")
        assert repo.discord_alert_intents(conn)
    finally:
        release.set()
        worker.join(10)
    assert not worker.is_alive() and not errors
    assert not repo.discord_alert_intents(conn)


def test_planned_alert_is_rechecked_after_another_sender_confirms(
    conn: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Synthetic faction"))
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    monkeypatch.setattr(
        alerts, "snapshot", lambda *_args, **_kwargs: replace(snapshot(), defense=[defense(1, long=False)])
    )
    planned, release = threading.Event(), threading.Event()
    original = alerts.alert_batch_plan
    requests = []
    errors = []

    def plan(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        if threading.current_thread().name == "first-sender":
            planned.set()
            assert release.wait(10)
        return result

    def opener(request: Any, timeout: float) -> FakeResponse:
        requests.append(request.get_method())
        return FakeResponse(200, b'{"id":"1001"}')

    def send() -> None:
        other = db.connect(settings.db_path)
        try:
            alerts.run(
                other, net.HttpClient(settings, opener=opener), object(), scope, config, {"powerplay": HOOK}, NOW
            )
        except BaseException as exc:
            errors.append(exc)
        finally:
            other.close()

    monkeypatch.setattr(alerts, "alert_batch_plan", plan)
    worker = threading.Thread(target=send, name="first-sender")
    worker.start()
    try:
        assert planned.wait(10)
        alerts.run(conn, net.HttpClient(settings, opener=opener), object(), scope, config, {"powerplay": HOOK}, NOW)
    finally:
        release.set()
        worker.join(10)
    assert not worker.is_alive() and not errors and requests == ["POST"]


def test_confirmed_uncertain_escalation_is_remembered_at_same_second(conn: Any) -> None:
    moment = iso_utc(NOW)
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_share_alert(
        conn, "defense", "1", system_address=1, label="System", headline="", seen_at=moment, level=1, cycle=7
    )
    repo.reserve_discord_alert(
        conn,
        attempt_id="attempt",
        channel="powerplay",
        webhook_id="123",
        kind="defense",
        key="1",
        address=1,
        label="System",
        headline="",
        level=2,
        cycle=7,
        reason="aggravation",
        attempted_at=moment,
    )
    assert alerts.resolve_uncertain_alert(conn, "attempt", seen=True)
    conn.execute("COMMIT")
    row = repo.share_alerts(conn, "defense")[0]
    assert row["level"] == 2 and row["notified_at"] == moment


def test_confirmed_crash_attempt_does_not_invent_an_extinction(conn: Any) -> None:
    conn.execute("BEGIN IMMEDIATE")
    repo.reserve_discord_alert(
        conn,
        attempt_id="attempt",
        channel="powerplay",
        webhook_id="123",
        kind="defense",
        key="1",
        address=1,
        label="System",
        headline="",
        level=1,
        cycle=7,
        reason="nouvelle",
        attempted_at=iso_utc(NOW),
    )
    assert alerts.resolve_uncertain_alert(conn, "attempt", seen=True)
    conn.execute("COMMIT")
    row = repo.share_alerts(conn, "defense")[0]
    assert row["active"] == 1
    assert (
        alerts.decide(row, _alert(), alerts.policy("powerplay", alerts.PowerplayAuto()), NOW + timedelta(hours=8))
        is None
    )


def test_confirmed_rearmed_attempt_clears_old_extinction(conn: Any) -> None:
    old = iso_utc(NOW - timedelta(days=1))
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_share_alert(
        conn, "defense", "1", system_address=1, label="System", headline="", seen_at=old, level=1, cycle=7
    )
    conn.execute("UPDATE share_alerts SET active = 0, cleared_at = ?", (old,))
    repo.reserve_discord_alert(
        conn,
        attempt_id="attempt",
        channel="powerplay",
        webhook_id="123",
        kind="defense",
        key="1",
        address=1,
        label="System",
        headline="",
        level=1,
        cycle=7,
        reason="nouvelle",
        attempted_at=iso_utc(NOW),
    )
    assert alerts.resolve_uncertain_alert(conn, "attempt", seen=True)
    conn.execute("COMMIT")
    row = repo.share_alerts(conn, "defense")[0]
    assert row["active"] == 1 and row["cleared_at"] is None
    assert (
        alerts.decide(row, _alert(), alerts.policy("powerplay", alerts.PowerplayAuto()), NOW + timedelta(hours=8))
        is None
    )


class Discord:
    """Faux Discord : garde chaque requête (méthode, adresse, corps). Un message publié avec `wait=true` reçoit un
    numéro ; un PATCH rend le message, épinglé ou non ; un message supprimé répond 404."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.next_id = 1000
        self.pinned: set[str] = set()
        self.gone: set[str] = set()

    def __call__(self, request: Any, timeout: float) -> FakeResponse:
        method, url = request.get_method(), request.full_url
        body = json.loads(request.data.decode("utf-8")) if request.data else None
        self.requests.append((method, url, body))
        path = urllib.parse.urlsplit(url).path
        if method == "PATCH":
            message = path.rsplit("/", 1)[1]
            if message in self.gone:
                raise urllib.error.HTTPError(url, 404, "Unknown Message", {}, None)  # type: ignore[arg-type]
            return FakeResponse(200, json.dumps({"id": message, "pinned": message in self.pinned}).encode())
        if "wait=true" in url:
            self.next_id += 1
            return FakeResponse(200, json.dumps({"id": str(self.next_id), "pinned": False}).encode())
        return FakeResponse(204, b"")

    def since(self, count: int) -> list[tuple[str, str, Any]]:
        return self.requests[count:]


def _scope(conn: Any, config: Any = None, departure: tuple[str, str] = ("Maison", "choisi")) -> alerts.Scope:
    """Le périmètre des envois (décision 8) : les seuls réglages Discord et ton point de départ, Maison par défaut."""
    chosen = config if config is not None else alerts.load_settings(None)
    return alerts.discord_scope(conn, RULES, ALD, chosen, departure=departure)


def _row(**values: Any) -> dict[str, Any]:
    base = {"notified_at": None, "level": 0, "cycle_id": None, "active": 1, "cleared_at": None}
    return {**base, **values}


def _alert(level: int = 1, cycle: int | None = 7) -> alerts.Alert:
    return alerts.Alert(key="1", address=1, label="Système", headline="…", level=level, cycle=cycle)


def test_settings_are_off_by_default_and_refuse_foreign_values() -> None:
    config = alerts.load_settings(None)
    assert not any(value.alerts or value.report for value in config.values())  # rien ne part sans ton accord
    assert alerts.load_settings("pas du json") == config
    bgs = alerts.parse_kind("bgs", {"gap_points": 99, "trend_days": 4, "where": "all", "alerts": "oui"})
    assert (bgs.gap_points, bgs.trend_days, bgs.where, bgs.alerts) == (10, 3, "all", False)
    assert alerts.parse_kind("powerplay", {"report_hours": True}).report_hours == 3  # un booléen n'est pas une durée
    with pytest.raises(ValueError):
        alerts.parse_kind("bgs", {"gap_points": 99}, strict=True)
    with pytest.raises(ValueError):
        alerts.parse_kind("autre", {})
    chosen = {
        "powerplay": alerts.PowerplayAuto(alerts=True, min_severity="critique"),
        "bgs": alerts.BgsAuto(gap_points=8),
    }
    assert alerts.load_settings(alerts.dump_settings(chosen)) == chosen
    assert chosen["bgs"].gap == pytest.approx(0.08)  # type: ignore[union-attr]


def test_a_defense_alert_goes_once_per_cycle_and_again_when_it_worsens() -> None:
    rule = alerts.policy("powerplay", alerts.PowerplayAuto())
    sent = iso_utc(NOW - timedelta(hours=10))
    assert alerts.decide(None, _alert(), rule, NOW) == "nouvelle"
    assert alerts.decide(_row(level=0), _alert(), rule, NOW) == "nouvelle"  # vue, jamais partie (webhook en panne)
    assert alerts.decide(_row(notified_at=sent, level=1, cycle_id=7), _alert(), rule, NOW) is None
    assert alerts.decide(_row(notified_at=sent, level=1, cycle_id=7), _alert(level=2), rule, NOW) == "aggravation"
    assert alerts.decide(_row(notified_at=sent, level=2, cycle_id=7), _alert(level=1), rule, NOW) is None
    assert alerts.decide(_row(notified_at=sent, level=2, cycle_id=6), _alert(level=1), rule, NOW) == "nouvelle"
    # éteinte puis revenue : un sursaut de deux heures n'est pas une nouvelle attaque, six heures plus tard si
    back = _row(notified_at=sent, level=1, cycle_id=7, active=0, cleared_at=iso_utc(NOW - timedelta(hours=2)))
    assert alerts.decide(back, _alert(), rule, NOW) is None
    back["cleared_at"] = iso_utc(NOW - timedelta(hours=7))
    assert alerts.decide(back, _alert(), rule, NOW) == "nouvelle"
    # le rappel, seulement si tu le demandes
    remind = alerts.policy("powerplay", alerts.PowerplayAuto(remind_hours=6))
    assert alerts.decide(_row(notified_at=sent, level=1, cycle_id=7), _alert(), remind, NOW) == "rappel"


def test_an_approach_alert_waits_for_the_quiet_delay_unless_it_worsens() -> None:
    rule = alerts.policy("bgs", alerts.BgsAuto(quiet_hours=72))
    recent = iso_utc(NOW - timedelta(hours=10))
    old = iso_utc(NOW - timedelta(hours=80))
    assert alerts.decide(_row(notified_at=recent, level=1), _alert(cycle=None), rule, NOW) is None
    assert alerts.decide(_row(notified_at=old, level=1), _alert(cycle=None), rule, NOW) == "rappel"
    assert alerts.decide(_row(notified_at=recent, level=1), _alert(level=2, cycle=None), rule, NOW) == "aggravation"
    back = _row(notified_at=recent, level=1, active=0, cleared_at=iso_utc(NOW - timedelta(hours=1)))
    assert alerts.decide(back, _alert(cycle=None), rule, NOW) is None  # revenue trop tôt : déjà dit récemment
    back["notified_at"] = old
    assert alerts.decide(back, _alert(cycle=None), rule, NOW) == "nouvelle"


def test_a_rival_closing_in_is_seen_in_trend(settings: Settings) -> None:
    conn = _universe(settings)
    _history(conn)
    found = strategy.approaches(conn, RULES, VALE, NOW, gap=0.10, trend_days=3)
    assert [(a["name"], a["rival"]) for a in found] == [("Maison", "Rivale")]  # Tierce reste à 17 points
    maison = found[0]
    assert maison["gap"] == pytest.approx(0.03) and maison["gap_before"] == pytest.approx(0.11)
    assert maison["closing"] == pytest.approx(0.08) and maison["days"] == pytest.approx(50 / 24)
    assert maison["change"] == pytest.approx(-0.05) and maison["rival_change"] == pytest.approx(0.03)
    assert maison["level"] == 2  # sous cinq points : le conflit approche
    # Corporation contre Société clientéliste : une guerre, dite par sa clé (C2), dans la langue du message
    assert maison["conflict"] == "war" and str(strategy.conflict_msg(maison["conflict"])) == "guerre"
    assert maison["eta_days"] == pytest.approx(0.03 / (0.08 / (50 / 24)))
    assert [row["followed"] for row in maison["factions"]] == [True, False, False]
    assert strategy.approaches(conn, RULES, VALE, NOW, gap=0.02, trend_days=3) == []
    # sur un jour : 43 contre 35, puis 40 contre 37 ; l'écart s'est encore resserré
    assert strategy.approaches(conn, RULES, VALE, NOW, gap=0.10, trend_days=1)[0]["gap_before"] == pytest.approx(0.08)
    # un resserrement de moins d'un point est du bruit
    strict = replace(
        RULES, strategy=replace(RULES.strategy, bgs=replace(RULES.strategy.bgs, approach_min_closing=0.09))
    )
    assert strategy.approaches(conn, strict, VALE, NOW, gap=0.10, trend_days=3) == []
    # au Front, les Pirates étaient déjà devant : ils ne « se rapprochent » pas, et M.A. Faction n'y mène pas
    assert all(
        a["name"] != "Front" for a in strategy.approaches(conn, RULES, VALE, NOW, gap=0.10, trend_days=3, where="all")
    )
    assert strategy.approaches(conn, RULES, None, NOW, gap=0.10, trend_days=3) == []
    conn.close()


def test_pins_never_shape_what_goes_out(settings: Settings) -> None:
    """Une cible perso ne change ni la portée ni l'ordre de ce qui part. Le rayon passe par les réglages Discord
    (décision 8, `PowerplayAuto.radius_ly`) : Lointain, à 400 AL, ciblé perso, reste hors du rayon de 200 AL ; sur tout
    le territoire, il part (le rayon filtre vraiment : le test ne passe pas à vide)."""
    conn = _universe(settings)
    _history(conn)
    config = {
        "powerplay": alerts.PowerplayAuto(controlled_only=False, alerts=True, report=True, radius_ly=200.0),
        "bgs": alerts.BgsAuto(alerts=True, report=True),
    }
    plain = {kind: alerts.preview(conn, RULES, _scope(conn, config), config, kind, NOW) for kind in share.KINDS}
    _targets(conn, ("perso", FAR, "Lointain"))
    for kind in share.KINDS:
        seen = alerts.preview(conn, RULES, _scope(conn, config), config, kind, NOW)
        assert seen == plain[kind]
        text = json.dumps(seen, ensure_ascii=False)
        for private in ("Lointain", "★", "☆", "Effort", "Cible épinglée", "Cible perso"):
            assert private not in text
    # le partage à la main non plus : ciblé hors du rayon, Lointain ne part pas dans la synthèse
    view = strategy.build(conn, RULES, _prefs(conn, radius_ly=200.0), NOW)
    assert any(c["name"] == "Lointain" for s in view["sections"] for c in s["cards"])  # l'onglet le montre
    digest = alerts.digest_payload(conn, RULES, _scope(conn, config), config, "powerplay", NOW)
    assert "Lointain" not in json.dumps(digest, ensure_ascii=False)
    everywhere = {**config, "powerplay": replace(config["powerplay"], radius_ly=None)}
    wide = alerts.digest_payload(conn, RULES, _scope(conn, everywhere), everywhere, "powerplay", NOW)
    assert "Lointain" in json.dumps(wide, ensure_ascii=False) and "☆" not in json.dumps(wide, ensure_ascii=False)
    conn.close()


def test_the_messages_name_the_urgencies_and_group_rivals_by_system(settings: Settings) -> None:
    conn = _universe(settings)
    _history(conn)
    config = {"powerplay": alerts.PowerplayAuto(controlled_only=False, alerts=True), "bgs": alerts.BgsAuto(alerts=True)}
    defense = alerts.preview(conn, RULES, _scope(conn, config), config, "powerplay", NOW)["alerts"]
    assert defense["content"] == "🚨 **À défendre** avant le tick <t:1790838000:R> : Sous-Plancher et Fragile"
    assert [e["title"].split(" · ")[0] for e in defense["embeds"]] == ["Sous-Plancher", "Fragile"]
    assert defense["embeds"][0]["description"].startswith("**Critique** · Consolidé · Arissa Lavigny-Duval")
    assert defense["allowed_mentions"] == {"parse": []} and defense["embeds"][-1]["footer"]["text"] == share.AUTO_FOOTER
    critical = replace(config["powerplay"], min_severity="critique")
    assert len(alerts.defense_alerts(strategy.build(conn, RULES, _prefs(conn), NOW), critical)) == 2
    approach = alerts.preview(conn, RULES, _scope(conn, config), config, "bgs", NOW)["alerts"]
    assert (
        approach["content"] == "⚠️ **BGS** · Maison : Rivale à 3,0 pt infl. de M.A. Faction Corp., et elle se rapproche"
    )
    embed = approach["embeds"][0]
    assert embed["title"] == "Maison · Rivale à 3,0 pt infl." and embed["url"].endswith("search=Maison")
    assert "M.A. Faction Corp. 40,0 % (contrôle), −5,0 pt infl. en 2 j" in embed["description"]
    assert "(+3,0 pt infl. en 2 j) : à 3,0 pt infl." in embed["description"]
    assert embed["fields"][0]["name"] == "Factions · influence (%) / variation au tick (pt infl.)"
    assert "›M.A. Faction Corp." in embed["fields"][0]["value"]
    # plusieurs rivales dans un système : un seul encadré
    twin = [dict(a, rival="Autre", rival_label="Autre", key="x", gap=-0.01) for a in [approach_data(conn)]]
    grouped = share.approach_alert([approach_data(conn), *twin], NOW, lang=share.FRENCH)
    assert len(grouped["embeds"]) == 1
    assert grouped["content"] == "⚠️ **BGS** · Maison : 1 rivale passée devant M.A. Faction Corp., 1 qui se rapproche"
    conn.close()


@pytest.mark.parametrize("language, unit", [("fr", "pt infl."), ("en", "inf. pts")])
def test_large_bgs_alert_keeps_detailed_tables_and_names_the_remaining_systems(
    settings: Settings, language: str, unit: str
):
    from emerit import i18n

    conn = _universe(settings)
    try:
        _history(conn)
        approach = approach_data(conn)
        many = [dict(approach, address=1000 + index, name=f"Lointain {index}") for index in range(11)]
        lang = i18n.lang(language)
        payload = share.approach_alert(many, NOW, lang=lang)
        groups = share.approach_groups(many)
        detailed, summary = payload["embeds"][:-1], payload["embeds"][-1]
        assert 0 < len(detailed) < 9
        assert str(len(groups) - len(detailed)) in summary["title"]
        assert all(group[0]["name"] in summary["description"] for group in groups[len(detailed) :])
        for embed, group in zip(detailed, groups, strict=False):
            expected = share._approach_embed(group, NOW, lang)
            assert embed["title"] == expected["title"]
            assert embed["description"] == expected["description"]
            assert embed["fields"] == expected["fields"]
            assert unit in embed["fields"][0]["name"]
        assert share._size(payload) <= share.LIMITS["total"]
        assert len(payload["embeds"]) <= share.LIMITS["embeds"]
    finally:
        conn.close()


def approach_data(conn: Any) -> dict[str, Any]:
    return {**strategy.approaches(conn, RULES, VALE, NOW, gap=0.10, trend_days=3)[0], "reason": "nouvelle"}


def test_the_network_rewrites_only_the_webhook_own_messages(settings: Settings) -> None:
    log: list[dict[str, Any]] = []
    opener = ScriptedOpener([("ok", 200, b'{"id": "42", "pinned": true}'), ("ok", 200, b'{"id": "43"}')])
    client, _sleeps = _client(settings, opener, log)
    assert client.edit_webhook_message(HOOK, "42", {"content": ""}) == {"id": "42", "pinned": True}
    assert opener.requests[0] == ("PATCH", HOOK + "/messages/42")
    assert log[0]["path"] == "/api/webhooks/123456789012345678/…/messages/42"
    assert client.execute_webhook(HOOK + "?thread_id=7", {"content": "x"}) == {"id": "43"}
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(opener.requests[1][1]).query) == {
        "thread_id": ["7"],
        "wait": ["true"],
    }
    for method, url in (
        ("PATCH", HOOK),
        ("GET", HOOK + "/messages/42"),
        ("DELETE", HOOK + "/messages/42"),
        ("POST", HOOK + "/messages/42"),
        ("PATCH", "https://spansh.co.uk/api/system/1"),
    ):
        with pytest.raises(NotAllowed):
            client.request(method, url, payload={})
    with pytest.raises(NotAllowed):
        client.edit_webhook_message(HOOK, "../../channels/1", {})
    assert all(TOKEN not in json.dumps(entry) for entry in log)
    assert net.shown_path("discord.com", "/api/webhooks/1/abc/messages/9") == "/api/webhooks/1/…/messages/9"


def _engine(settings: Settings, clock: list[datetime]) -> Any:
    from emerit.app.engine import AppEngine

    engine = AppEngine(replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False)
    engine.clock = lambda: clock[0]
    return engine


@pytest.mark.parametrize("change_route", [False, True])
def test_requested_report_waits_for_a_pass_and_keeps_its_original_route(settings, monkeypatch, change_route):
    conn = _universe(settings)
    conn.close()
    engine = _engine(settings, [NOW])
    requests, admitted = [], []
    monkeypatch.setattr(engine, "_request_safely", lambda *args, **kwargs: requests.append(args))
    try:
        engine.set_webhook("powerplay", HOOK)
        requests.clear()
        engine.report_now("powerplay")
        assert engine.report_pending("powerplay") and not requests
        if change_route:
            engine.set_webhook("powerplay", HOOK_BGS)

        def run(_conn, _client, _rules, _scope, _config, _hooks, _now, *, force, refresh, history):
            refresh()
            admitted.append(set(force))
            return SimpleNamespace(errors={}, summary=lambda: "synthetic pass")

        monkeypatch.setattr(alerts, "run", run)
        engine._job_discord()
        assert admitted == [set() if change_route else {"powerplay"}]
        assert not engine.report_pending("powerplay")
    finally:
        engine.stop()


def test_discord_floor_survives_restart_after_a_previous_pass(settings):
    from emerit.app.jobs import NETWORK_FLOORS

    conn = _universe(settings)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, "job:discord:finished_at", iso_utc(NOW))
    conn.execute("COMMIT")
    conn.close()
    engine = _engine(settings, [NOW + timedelta(minutes=1)])
    engine.scheduler.clock = engine.clock
    try:
        engine._register_jobs()
        job = engine.scheduler.get("discord")
        assert job.min_gap == NETWORK_FLOORS["discord"] == timedelta(minutes=15)
        assert job.last_finished_at == NOW
        engine.scheduler.request("discord", trigger="synthetic event")
        assert job.due_at >= NOW + timedelta(minutes=15)
    finally:
        engine.stop()


def test_report_request_survives_a_pass_that_never_acquires_the_alert_guard(settings, monkeypatch):
    _universe(settings).close()
    engine = _engine(settings, [NOW])
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.report_now("powerplay")
        monkeypatch.setattr(
            alerts, "run", lambda *_a, **_kw: SimpleNamespace(errors={"powerplay": "busy"}, summary=lambda: "busy")
        )
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert engine.report_pending("powerplay")
    finally:
        engine.stop()


def test_new_report_request_is_not_consumed_by_an_older_pass(settings, monkeypatch):
    _universe(settings).close()
    engine = _engine(settings, [NOW])
    admitted = []
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.report_now("powerplay")

        def run(_conn, _client, _rules, _scope, _config, _hooks, _now, *, force, refresh, history):
            engine.report_now("powerplay")
            refresh()
            admitted.append(set(force))
            return SimpleNamespace(errors={}, summary=lambda: "synthetic pass")

        monkeypatch.setattr(alerts, "run", run)
        engine._job_discord()
        assert admitted == [set()] and engine.report_pending("powerplay")
    finally:
        engine.stop()


def test_discord_failed_pass_restores_failure_and_previous_success(settings):
    conn = _universe(settings)
    previous = NOW - timedelta(hours=1)
    conn.execute("BEGIN IMMEDIATE")
    repo.record_job_run(conn, "discord", "interval", iso_utc(previous), iso_utc(previous), "ok", "ok")
    repo.record_job_run(conn, "discord", "interval", iso_utc(NOW), iso_utc(NOW), "erreur", "synthetic")
    repo.set_meta(conn, "job:discord:finished_at", iso_utc(NOW))
    conn.execute("COMMIT")
    conn.close()
    engine = _engine(settings, [NOW + timedelta(minutes=1)])
    try:
        engine._register_jobs()
        job = engine.scheduler.get("discord")
        assert job.last_finished_at == NOW and job.last_ok_at == previous and job.last_status == "erreur"
    finally:
        engine.stop()


def test_interrupted_discord_pass_waits_a_full_floor_after_restart(settings, monkeypatch):
    from emerit.app.jobs import NETWORK_FLOORS

    _universe(settings).close()
    clock = [NOW]
    engine = _engine(settings, clock)

    def interrupted(conn, *_args, admit, **_kwargs):
        assert admit()
        assert repo.get_meta(conn, "job:discord:unfinished")
        raise RuntimeError("synthetic interruption")

    monkeypatch.setattr(alerts, "run", interrupted)
    try:
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            engine._job_discord(paced=True)
    finally:
        engine.stop()
    clock[0] = NOW + timedelta(hours=2)
    engine = _engine(settings, clock)
    engine.scheduler.clock = engine.clock
    try:
        engine._register_jobs()
        job = engine.scheduler.get("discord")
        engine.scheduler.request("discord", trigger="synthetic event")
        assert job.due_at >= clock[0] + NETWORK_FLOORS["discord"]
    finally:
        engine.stop()


def test_two_discord_schedulers_recheck_the_shared_floor(settings, monkeypatch):
    from emerit.app.jobs import JobDeferred

    _universe(settings).close()
    clock = [NOW]
    first = _engine(settings, clock)
    second = _engine(settings, clock)
    passes = []

    def run_guarded(*_args, **_kwargs):
        passes.append(clock[0])
        return alerts.Outcome()

    monkeypatch.setattr(alerts, "_run_guarded", run_guarded)
    try:
        first._job_discord(paced=True)
        with pytest.raises(JobDeferred):
            second._job_discord(paced=True)
        assert passes == [NOW]
        clock[0] += timedelta(minutes=15)
        second._job_discord(paced=True)
        assert passes == [NOW, NOW + timedelta(minutes=15)]
    finally:
        first.stop()
        second.stop()


def test_a_new_interrupted_pass_gets_its_own_full_delay(settings, monkeypatch):
    from emerit.app.jobs import NETWORK_FLOORS, JobDeferred

    conn = _universe(settings)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, "job:discord:unfinished", "first synthetic reservation")
    conn.execute("COMMIT")
    conn.close()
    clock = [NOW]
    engine = _engine(settings, clock)

    def attempt(_conn, *_args, admit, **_kwargs):
        admit()
        return alerts.Outcome()

    monkeypatch.setattr(alerts, "run", attempt)
    try:
        with pytest.raises(JobDeferred) as first:
            engine._job_discord(paced=True)
        assert first.value.delay == NETWORK_FLOORS["discord"]
        clock[0] += NETWORK_FLOORS["discord"] + timedelta(seconds=1)
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, "job:discord:unfinished", "second synthetic reservation")
            other.execute("COMMIT")
        finally:
            other.close()
        with pytest.raises(JobDeferred) as second:
            engine._job_discord(paced=True)
        assert second.value.delay == NETWORK_FLOORS["discord"]
    finally:
        engine.stop()


def test_stale_display_does_not_cancel_a_new_report_request(settings):
    _universe(settings).close()
    engine = _engine(settings, [NOW])
    try:
        engine.set_webhook("powerplay", HOOK)
        old = engine.webhooks(include_saved=True)["powerplay"]["revision"]
        engine.set_webhook("powerplay", HOOK_BGS)
        engine.report_now("powerplay")
        assert engine.report_request_state("powerplay", old) == "route_unverified"
        assert engine.report_pending("powerplay")
    finally:
        engine.stop()


def test_the_job_alerts_once_and_keeps_one_report_message_current(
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
        assert engine._job_discord() == alerts.IDLE  # rien d'activé : rien ne part
        engine.set_auto_share("powerplay", {"controlled_only": False, "alerts": True, "report": True})
        engine.set_auto_share("bgs", {"alerts": True, "report": True, "report_hours": 3})
        assert engine._job_discord() == alerts.IDLE  # sans webhook non plus
        engine.set_webhook("powerplay", HOOK)
        engine.set_webhook("bgs", HOOK_BGS)
        summary = engine._job_discord()
        assert summary.startswith("alerte Powerplay : Fragile, Sous-Plancher ; alerte BGS : Maison ; rapport Powerplay")
        first = discord.since(0)
        assert [(m, urllib.parse.urlsplit(u).query) for m, u, _b in first] == [
            ("POST", "wait=true"),
            ("POST", "wait=true"),
            ("POST", "wait=true"),
            ("POST", "wait=true"),
        ]
        assert first[0][1] == HOOK + "?wait=true" and first[1][1] == HOOK_BGS + "?wait=true"
        assert first[2][2]["embeds"][0]["title"] == f"📌 Arissa Lavigny-Duval · rapport du cycle {cycle_id(NOW)}"
        assert first[3][2]["embeds"][0]["title"].startswith(f"📌 {VALE} · rapport de la semaine")
        state = engine.auto_share()
        power_report = state["reports"]["powerplay"]["message_id"]
        bgs_report = state["reports"]["bgs"]["message_id"]
        assert power_report == "1003" and bgs_report == "1004" and state["reports"]["powerplay"]["pinned"] is None
        assert state["alerts"]["powerplay"]["active"] == 2 and state["alerts"]["bgs"]["last_label"] == "Maison · Rivale"
        # un quart d'heure plus tard : rien de neuf, rien ne part
        clock[0] = NOW + timedelta(minutes=15)
        assert engine._job_discord() == "rien à envoyer" and len(discord.requests) == 4
        # trois heures plus tard : les deux rapports réécrits, pas republiés ; l'un a été épinglé dans Discord
        discord.pinned.add(power_report)
        clock[0] = NOW + timedelta(hours=3, minutes=5)
        assert engine._job_discord() == "rapport Powerplay : réécrit ; rapport BGS : réécrit"
        rewrites = discord.since(4)
        assert [(m, urllib.parse.urlsplit(u).path.rsplit("/", 1)[1]) for m, u, _b in rewrites] == [
            ("PATCH", power_report),
            ("PATCH", bgs_report),
        ]
        assert "username" not in rewrites[0][2]  # un message réécrit garde son auteur
        assert engine.auto_share()["reports"]["powerplay"]["pinned"] is True
        # passé le tick : le rapport final de la semaine en nouveau message (pas « bilan », le mot de l'écran Bilan),
        # puis le message épinglé passe à la suivante ; les urgences de l'ancien cycle s'éteignent
        clock[0] = TICK + timedelta(hours=1)
        engine._job_discord()
        after = discord.since(6)
        assert [m for m, _u, _b in after] == ["POST", "PATCH", "POST", "PATCH"]
        assert after[0][2]["content"].startswith(
            f"📊 **Rapport final de la semaine** (cycle {cycle_id(NOW)}, état au <t:"
        )
        assert after[1][2]["embeds"][0]["title"].endswith(f"rapport du cycle {cycle_id(NOW) + 1}")
        assert engine.auto_share()["alerts"]["powerplay"]["active"] == 0
        # le message supprimé dans Discord : « Mettre à jour maintenant » le republie
        discord.gone.add(power_report)
        clock[0] = TICK + timedelta(hours=1, minutes=10)
        engine.report_now("powerplay")
        assert engine._job_discord().startswith("rapport Powerplay : message supprimé dans Discord")
        report = engine.auto_share()["reports"]["powerplay"]
        assert report["message_id"] not in (None, power_report) and report["pinned"] is None
        # rien de privé n'est parti, et le jeton n'est écrit nulle part en clair
        text = json.dumps([body for _m, _u, body in discord.requests], ensure_ascii=False)
        for private in ("Effort", "★", "Cible épinglée", TOKEN):
            assert private not in text
        conn = db.connect_readonly(settings.db_path)
        paths = [str(row[0]) for row in conn.execute("SELECT path FROM source_requests")]
        meta = json.dumps([tuple(row) for row in conn.execute("SELECT key, value FROM meta")], ensure_ascii=False)
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        conn.close()
        assert len(paths) == len(discord.requests) and all("…" in path for path in paths)
        assert TOKEN not in meta and "Autre-Jeton" not in meta
        for section in view["sections"]:
            for card in section["cards"]:
                if card.get("distance_ly"):
                    assert not re.search(rf"(?<![\d,]){card['distance_ly']:.0f} al", text)
    finally:
        engine.stop()


def test_lost_new_weekly_report_confirmation_does_not_repeat_the_post(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    calls = []

    def lost_confirmation(request: Any, timeout: float) -> FakeResponse:
        calls.append((request.get_method(), request.full_url))
        raise TimeoutError("Synthetic lost response")

    monkeypatch.setattr(net, "_default_opener", lost_confirmation)
    monkeypatch.setattr(net.HttpClient, "_wait", lambda *_args: None)
    engine = _engine(settings, [NOW])
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True})
        for _ in range(2):
            with pytest.raises(share.ShareError):
                engine._job_discord()
        assert calls == [("POST", HOOK + "?wait=true")]
        report = engine.auto_share()["reports"]["powerplay"]
        assert report["creation_attempt"]["id"] and TOKEN not in json.dumps(report)
    finally:
        engine.stop()


@pytest.mark.parametrize("seen", [False, True])
@pytest.mark.parametrize("weeks", [1, 3])
def test_unconfirmed_weekly_report_waits_across_restart_and_changes_of_route(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, seen: bool, weeks: int
):
    conn = _universe(settings)
    conn.close()
    clock = [NOW]
    calls = []

    def lost_confirmation(request: Any, timeout: float) -> FakeResponse:
        calls.append(request.full_url)
        raise TimeoutError("Synthetic lost response")

    monkeypatch.setattr(net, "_default_opener", lost_confirmation)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        with pytest.raises(share.ShareError):
            engine._job_discord()
        attempt = engine.auto_share()["reports"]["powerplay"]["creation_attempt"]
        assert calls == [HOOK + "?wait=true"]
    finally:
        engine.stop()
    engine = _engine(settings, clock)
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    try:
        engine.report_now("powerplay")
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert not discord.requests
        engine.resolve_uncertain_report_creation("powerplay", attempt["id"], seen=seen)
        assert engine.flush_writes()
        assert not discord.requests
        engine.set_webhook("powerplay", HOOK_BGS)
        clock[0] = TICK + timedelta(weeks=weeks - 1, hours=1)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert not discord.requests
        engine.set_webhook("powerplay", HOOK)
        engine._job_discord()
        assert [request[0] for request in discord.requests] == (["POST", "POST"] if seen else ["POST"])
        assert all(request[1] == HOOK + "?wait=true" for request in discord.requests)
        report = engine.auto_share()["reports"]["powerplay"]
        assert report["creation_attempt"] is None and report["cycle"] == cycle_id(clock[0])
        if seen:
            assert report["final_cycle"] == cycle_id(NOW)
        else:
            assert report["final_cycle"] is None
    finally:
        engine.stop()


def test_seen_report_without_id_is_not_modified_before_next_cycle(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    conn = _universe(settings)
    conn.close()
    clock = [NOW]
    monkeypatch.setattr(net, "_default_opener", lambda *_args: (_ for _ in ()).throw(TimeoutError("lost")))
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        with pytest.raises(share.ShareError):
            engine._job_discord()
        attempt = engine.auto_share()["reports"]["powerplay"]["creation_attempt"]
        engine.resolve_uncertain_report_creation("powerplay", attempt["id"], seen=True)
        assert engine.flush_writes()
        discord = Discord()
        monkeypatch.setattr(net, "_default_opener", discord)
        engine.report_now("powerplay")
        engine._job_discord()
        assert not discord.requests
        report = engine.auto_share()["reports"]["powerplay"]
        assert report["creation_attempt"]["decision"] == "seen" and report["message_id"] is None
    finally:
        engine.stop()


def test_new_report_refusal_is_retryable_but_failed_confirmation_commit_is_not(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    clock = [NOW]
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True})

        def refused(request: Any, timeout: float) -> FakeResponse:
            raise urllib.error.HTTPError(request.full_url, 403, "Synthetic refusal", {}, None)  # type: ignore[arg-type]

        monkeypatch.setattr(net, "_default_opener", refused)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert engine.auto_share()["reports"]["powerplay"]["creation_attempt"] is None
        discord = Discord()
        monkeypatch.setattr(net, "_default_opener", discord)
        save = alerts.save_report

        def fail_confirmation(connection, kind, state):
            if state.message_id and state.creation_attempt is None:
                raise sqlite3.OperationalError("Synthetic commit failure")
            return save(connection, kind, state)

        monkeypatch.setattr(alerts, "save_report", fail_confirmation)
        with pytest.raises(sqlite3.OperationalError):
            engine._job_discord()
        assert len(discord.requests) == 1
        assert engine.auto_share()["reports"]["powerplay"]["creation_attempt"] is not None
        monkeypatch.setattr(alerts, "save_report", save)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert len(discord.requests) == 1
    finally:
        engine.stop()


def test_missing_report_remains_tied_to_original_webhook_after_a_definite_refusal(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    engine = _engine(settings, [NOW])
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True})
        monkeypatch.setattr(net, "_default_opener", lambda *_args: (_ for _ in ()).throw(TimeoutError("lost")))
        with pytest.raises(share.ShareError):
            engine._job_discord()
        attempt = engine.auto_share()["reports"]["powerplay"]["creation_attempt"]
        engine.resolve_uncertain_report_creation("powerplay", attempt["id"], seen=False)
        assert engine.flush_writes()

        def refused(request: Any, timeout: float) -> FakeResponse:
            raise urllib.error.HTTPError(request.full_url, 403, "Synthetic refusal", {}, None)  # type: ignore[arg-type]

        monkeypatch.setattr(net, "_default_opener", refused)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert engine.auto_share()["reports"]["powerplay"]["creation_attempt"]["decision"] == "absent"
        engine.set_webhook("powerplay", HOOK_BGS)
        discord = Discord()
        monkeypatch.setattr(net, "_default_opener", discord)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert not discord.requests
        engine.set_webhook("powerplay", HOOK)
        engine._job_discord()
        assert [request[1] for request in discord.requests] == [HOOK + "?wait=true"]
    finally:
        engine.stop()


@pytest.mark.parametrize("field", ["payload", "cycle", "webhook_id"])
def test_corrupted_new_report_payload_stays_suspended_without_disclosure(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, field: str
):
    conn = _universe(settings)
    conn.close()
    engine = _engine(settings, [NOW])
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True})
        monkeypatch.setattr(net, "_default_opener", lambda *_args: (_ for _ in ()).throw(TimeoutError("lost")))
        with pytest.raises(share.ShareError):
            engine._job_discord()
        conn = db.connect(settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            state = alerts.load_report(conn, "powerplay")
            if field == "payload":
                state.creation_attempt["payload"]["content"] = "SyntheticSecret"
            elif field == "cycle":
                state.creation_attempt["cycle"] += 1
            else:
                state.creation_attempt["webhook_id"] = "999"
            alerts.save_report(conn, "powerplay", state)
            conn.execute("COMMIT")
        finally:
            conn.close()
        report = engine.auto_share()["reports"]["powerplay"]
        assert report["creation_attempt"] == {"invalid": True} and "SyntheticSecret" not in json.dumps(report)
        discord = Discord()
        monkeypatch.setattr(net, "_default_opener", discord)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert not discord.requests
    finally:
        engine.stop()


@pytest.mark.parametrize("missing", [False, True])
def test_seen_report_corrupted_after_decision_never_becomes_a_final_report(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, missing: bool
):
    conn = _universe(settings)
    conn.close()
    clock = [NOW]
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        monkeypatch.setattr(net, "_default_opener", lambda *_args: (_ for _ in ()).throw(TimeoutError("lost")))
        with pytest.raises(share.ShareError):
            engine._job_discord()
        attempt = engine.auto_share()["reports"]["powerplay"]["creation_attempt"]
        engine.resolve_uncertain_report_creation("powerplay", attempt["id"], seen=True)
        assert engine.flush_writes()
        conn = db.connect(settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            state = alerts.load_report(conn, "powerplay")
            state.last = None if missing else {"content": "SyntheticSecret"}
            alerts.save_report(conn, "powerplay", state)
            conn.execute("COMMIT")
        finally:
            conn.close()
        clock[0] = TICK + timedelta(hours=1)
        discord = Discord()
        monkeypatch.setattr(net, "_default_opener", discord)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert not discord.requests
    finally:
        engine.stop()


def test_final_confirmation_survives_uncertain_creation_of_the_next_report(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    clock, discord = [NOW], Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        engine._job_discord()
        discord.gone.add(engine.auto_share()["reports"]["powerplay"]["message_id"])
        clock[0] = TICK + timedelta(hours=1)
        posts = []

        def final_then_lost_creation(request: Any, timeout: float) -> FakeResponse:
            if request.get_method() == "POST":
                posts.append(request.full_url)
                if len(posts) == 2:
                    raise TimeoutError("Synthetic lost creation response")
            return discord(request, timeout)

        monkeypatch.setattr(net, "_default_opener", final_then_lost_creation)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        report = engine.auto_share()["reports"]["powerplay"]
        attempt, final_id = report["creation_attempt"], report["final_message_id"]
        assert len(posts) == 2 and attempt and final_id
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert len(posts) == 2
        engine.resolve_uncertain_report_creation("powerplay", attempt["id"], seen=False)
        assert engine.flush_writes()
        monkeypatch.setattr(net, "_default_opener", discord)
        before = len(discord.requests)
        engine._job_discord()
        assert [method for method, _url, _body in discord.since(before)] == ["POST"]
        report = engine.auto_share()["reports"]["powerplay"]
        assert report["final_message_id"] == final_id and report["creation_attempt"] is None
    finally:
        engine.stop()


def test_seen_report_then_unconfirmed_final_can_resume_without_duplicate_final(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    clock, discord = [NOW], Discord()
    calls = []

    def lost(request: Any, timeout: float) -> FakeResponse:
        calls.append(request.full_url)
        raise TimeoutError("Synthetic lost response")

    monkeypatch.setattr(net, "_default_opener", lost)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        with pytest.raises(share.ShareError):
            engine._job_discord()
        creation = engine.auto_share()["reports"]["powerplay"]["creation_attempt"]
        engine.resolve_uncertain_report_creation("powerplay", creation["id"], seen=True)
        assert engine.flush_writes()
        clock[0] = TICK + timedelta(hours=1)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        final = engine.auto_share()["reports"]["powerplay"]["final_attempt"]
        assert final and len(calls) == 2
        engine.resolve_uncertain_final_report("powerplay", final["id"], seen=True)
        assert engine.flush_writes()
        monkeypatch.setattr(net, "_default_opener", discord)
        engine._job_discord()
        assert [method for method, _url, _body in discord.requests] == ["POST"]
        report = engine.auto_share()["reports"]["powerplay"]
        assert report["final_cycle"] == cycle_id(NOW) and report["creation_attempt"] is None
    finally:
        engine.stop()


def test_unconfirmed_final_cannot_retry_if_its_seen_report_provenance_is_corrupted(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    clock = [NOW]
    monkeypatch.setattr(net, "_default_opener", lambda *_args: (_ for _ in ()).throw(TimeoutError("lost")))
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        with pytest.raises(share.ShareError):
            engine._job_discord()
        creation = engine.auto_share()["reports"]["powerplay"]["creation_attempt"]
        engine.resolve_uncertain_report_creation("powerplay", creation["id"], seen=True)
        assert engine.flush_writes()
        clock[0] = TICK + timedelta(hours=1)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        final = engine.auto_share()["reports"]["powerplay"]["final_attempt"]
        engine.resolve_uncertain_final_report("powerplay", final["id"], seen=False)
        assert engine.flush_writes()
        conn = db.connect(settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            state = alerts.load_report(conn, "powerplay")
            state.creation_attempt["payload"]["content"] = "SyntheticSecret"
            alerts.save_report(conn, "powerplay", state)
            conn.execute("COMMIT")
        finally:
            conn.close()
        discord = Discord()
        monkeypatch.setattr(net, "_default_opener", discord)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert not discord.requests
    finally:
        engine.stop()


def test_lost_final_report_confirmation_does_not_repeat_the_post(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    conn = _universe(settings)
    conn.close()
    clock = [NOW]
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    monkeypatch.setattr(net.HttpClient, "_wait", lambda *_args: None)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        engine._job_discord()
        previous = engine.auto_share()["reports"]["powerplay"]["message_id"]
        assert previous is not None
        clock[0] = TICK + timedelta(hours=1)
        calls = []

        def lost_confirmation(request: Any, timeout: float) -> FakeResponse:
            calls.append((request.get_method(), request.full_url))
            raise TimeoutError("Synthetic lost response")

        monkeypatch.setattr(net, "_default_opener", lost_confirmation)
        for _ in range(2):
            try:
                engine._job_discord()
            except share.ShareError:
                pass
        assert len(calls) == 1
        assert calls[0] == ("POST", HOOK + "?wait=true")
        report = engine.auto_share()["reports"]["powerplay"]
        assert report["message_id"] == previous and report["final_attempt"]["id"]
        assert TOKEN not in json.dumps(report)
    finally:
        engine.stop()


@pytest.mark.parametrize("seen", [False, True])
def test_uncertain_final_report_survives_restart_until_the_players_decision(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, seen: bool
):
    conn = _universe(settings)
    conn.close()
    clock = [NOW]
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        engine._job_discord()
        old = engine.auto_share()["reports"]["powerplay"]["message_id"]
        clock[0] = TICK + timedelta(hours=1)
        lost = []

        def lost_confirmation(request: Any, timeout: float) -> FakeResponse:
            lost.append(request.full_url)
            raise TimeoutError("Synthetic lost response")

        monkeypatch.setattr(net, "_default_opener", lost_confirmation)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        attempt = engine.auto_share()["reports"]["powerplay"]["final_attempt"]
        assert len(lost) == 1 and attempt["id"]
    finally:
        engine.stop()
    engine = _engine(settings, clock)
    try:
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert len(lost) == 1
        assert engine.auto_share()["reports"]["powerplay"]["final_attempt"] == attempt
        engine.resolve_uncertain_final_report("powerplay", attempt["id"], seen=seen)
        engine.flush_writes()
        assert len(lost) == 1
        monkeypatch.setattr(net, "_default_opener", discord)
        before = len(discord.requests)
        engine._job_discord()
        emitted = discord.since(before)
        assert [method for method, _url, _body in emitted] == (["PATCH"] if seen else ["POST", "PATCH"])
        if not seen:
            assert emitted[0][1] == HOOK + "?wait=true"
        report = engine.auto_share()["reports"]["powerplay"]
        assert report["message_id"] == old and report["final_attempt"] is None
        assert report["final_cycle"] == cycle_id(NOW)
        assert (report["final_message_id"] is None) is seen
    finally:
        engine.stop()


def test_definite_final_report_refusal_can_be_retried_without_a_false_uncertainty(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    clock, discord = [NOW], Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        engine._job_discord()
        clock[0] = TICK + timedelta(hours=1)
        calls = []

        def refused(request: Any, timeout: float) -> FakeResponse:
            calls.append(request.full_url)
            raise urllib.error.HTTPError(request.full_url, 400, "Synthetic refusal", {}, None)  # type: ignore[arg-type]

        monkeypatch.setattr(net, "_default_opener", refused)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert calls == [HOOK + "?wait=true"]
        assert engine.auto_share()["reports"]["powerplay"]["final_attempt"] is None
        monkeypatch.setattr(net, "_default_opener", discord)
        before = len(discord.requests)
        engine._job_discord()
        assert [method for method, _url, _body in discord.since(before)] == ["POST", "PATCH"]
    finally:
        engine.stop()


def test_final_report_confirmation_followed_by_commit_failure_stays_suspended(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    clock, discord = [NOW], Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        engine._job_discord()
        clock[0] = TICK + timedelta(hours=1)
        save = alerts.save_report

        def fail_confirm(connection, kind, state):
            if state.final_message_id and state.final_attempt is None:
                raise sqlite3.OperationalError("Synthetic commit failure")
            return save(connection, kind, state)

        monkeypatch.setattr(alerts, "save_report", fail_confirm)
        before = len(discord.requests)
        with pytest.raises(sqlite3.OperationalError):
            engine._job_discord()
        assert [method for method, _url, _body in discord.since(before)] == ["POST"]
        assert engine.auto_share()["reports"]["powerplay"]["final_attempt"] is not None
        monkeypatch.setattr(alerts, "save_report", save)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert [method for method, _url, _body in discord.since(before)] == ["POST"]
    finally:
        engine.stop()


def test_absent_final_report_waits_for_its_original_webhook_after_a_route_change(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    clock, discord = [NOW], Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True, "recap": True})
        engine._job_discord()
        clock[0] = TICK + timedelta(hours=1)
        lost = []

        def lost_confirmation(request: Any, timeout: float) -> FakeResponse:
            lost.append(request.full_url)
            raise TimeoutError("Synthetic lost response")

        monkeypatch.setattr(net, "_default_opener", lost_confirmation)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        attempt = engine.auto_share()["reports"]["powerplay"]["final_attempt"]
        engine.set_webhook("powerplay", HOOK_BGS)
        engine.resolve_uncertain_final_report("powerplay", attempt["id"], seen=False)
        engine.flush_writes()
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert lost == [HOOK + "?wait=true"]
        assert engine.auto_share()["reports"]["powerplay"]["final_attempt"]["decision"] == "absent"
        engine.set_webhook("powerplay", HOOK)

        def refused(request: Any, timeout: float) -> FakeResponse:
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)  # type: ignore[arg-type]

        monkeypatch.setattr(net, "_default_opener", refused)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert engine.auto_share()["reports"]["powerplay"]["final_attempt"]["decision"] == "absent"
        engine.set_webhook("powerplay", HOOK_BGS)
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert engine.auto_share()["reports"]["powerplay"]["final_attempt"]["decision"] == "absent"
        engine.set_webhook("powerplay", HOOK)
        monkeypatch.setattr(net, "_default_opener", discord)
        before = len(discord.requests)
        engine._job_discord()
        emitted = discord.since(before)
        assert [method for method, _url, _body in emitted] == ["POST", "PATCH"]
        assert emitted[0][1] == HOOK + "?wait=true"
    finally:
        engine.stop()


def test_automatic_pass_recaptures_a_changed_webhook_before_sending(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    conn = _universe(settings)
    conn.close()
    clock, discord = [NOW], Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True})
        actual_run = alerts.run

        def change_before_guard(*args, **kwargs):
            engine.set_webhook("powerplay", HOOK_BGS)
            return actual_run(*args, **kwargs)

        monkeypatch.setattr(alerts, "run", change_before_guard)
        engine._job_discord()
        assert len(discord.requests) == 1 and discord.requests[0][1] == HOOK_BGS + "?wait=true"
    finally:
        engine.stop()


@pytest.mark.parametrize("raw", ["{", "null", "[]", '"Synthetic secret"'])
def test_corrupt_report_state_suspends_automatic_publication(settings: Settings, monkeypatch: pytest.MonkeyPatch, raw):
    conn = _universe(settings)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, alerts.REPORT_META_KEYS["powerplay"], raw)
    conn.execute("COMMIT")
    conn.close()
    clock, discord = [NOW], Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"report": True})
        with pytest.raises(share.ShareError):
            engine._job_discord()
        assert not discord.requests
        assert engine.auto_share()["reports"]["powerplay"]["final_attempt"] == {"invalid": True}
    finally:
        engine.stop()


def test_a_failed_send_is_retried_and_reported(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _universe(settings)
    conn.close()
    clock = [NOW]
    engine = _engine(settings, clock)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"controlled_only": False, "alerts": True})

        def refused(request: Any, timeout: float) -> FakeResponse:
            raise urllib.error.HTTPError(request.full_url, 404, "Unknown Webhook", {}, None)  # type: ignore[arg-type]

        monkeypatch.setattr(net, "_default_opener", refused)
        with pytest.raises(share.ShareError, match="webhook refusé"):
            engine._job_discord()
        conn = db.connect_readonly(settings.db_path)
        rows = repo.share_alerts(conn, "defense")
        conn.close()
        assert rows and all(row["notified_at"] is None for row in rows)  # vues, pas parties : retentées
        assert "webhook refusé" in engine.auto_share()["errors"]["powerplay"]  # l'onglet Réglages le dit
        discord = Discord()
        monkeypatch.setattr(net, "_default_opener", discord)
        assert engine._job_discord().startswith("alerte Powerplay")
        assert len(discord.requests) == 1 and engine.auto_share()["errors"] == {}
    finally:
        engine.stop()


def test_a_sent_alert_stays_sent_across_restarts_and_unchecking(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """« Alerte déjà envoyée » vit dans la base (`share_alerts`), pas dans l'application : ni une nouvelle version, ni
    un redémarrage, ni la case décochée puis recochée ne la renvoient (25/09/2026)."""
    conn = _universe(settings)
    conn.close()
    clock = [NOW]
    engine = _engine(settings, clock)
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_auto_share("powerplay", {"controlled_only": False, "alerts": True})
        assert engine._job_discord().startswith("alerte Powerplay") and len(discord.requests) == 1
        # décochée une nuit entière, puis recochée : les deux urgences tiennent toujours, rien ne repart
        engine.set_auto_share("powerplay", {"alerts": False})
        clock[0] = NOW + timedelta(hours=1)
        assert engine._job_discord() == alerts.IDLE
        engine.set_auto_share("powerplay", {"alerts": True})
        clock[0] = NOW + timedelta(hours=9)
        assert engine._job_discord() == "rien à envoyer" and len(discord.requests) == 1
    finally:
        engine.stop()
    # une nouvelle version, un redémarrage : même base, même mémoire
    again = _engine(settings, [NOW + timedelta(hours=10)])
    try:
        assert again._job_discord() == "rien à envoyer" and len(discord.requests) == 1
    finally:
        again.stop()


def test_the_command_previews_what_would_go_out(
    settings: Settings, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _universe(settings)
    _history(conn)
    with db.write_transaction(conn):
        repo.set_meta(
            conn,
            alerts.SETTINGS_META_KEY,
            alerts.dump_settings(
                {
                    "powerplay": alerts.PowerplayAuto(controlled_only=False),
                    "bgs": alerts.BgsAuto(controlled_only=False),
                }
            ),
        )
    conn.close()
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    assert cmd_share(settings, "alerts", now=NOW) == 0
    out = capsys.readouterr().out
    assert "== alertes Powerplay (non cochées : voici ce qui partirait) : 2 en cours" in out
    assert "🚨 **À défendre** avant le tick <t:1790838000:R> : Sous-Plancher et Fragile" in out
    assert "⚠️ **BGS** · Maison" in out
    assert cmd_share(settings, "report", "bgs", now=NOW) == 0
    assert "Ses systèmes (4)" in capsys.readouterr().out
    assert cmd_share(settings, "report", now=NOW) == 2
    assert discord.requests == []  # un aperçu, jamais un envoi


def test_the_settings_tab_turns_alerts_on_and_previews(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _universe(settings)
    _history(conn)
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = _engine(settings, [NOW])
    window = MainWindow(engine, engine.settings)
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    try:
        window.webhook_edits["bgs"].setText(HOOK_BGS)
        window.save_webhook("bgs")
        window.webhook_edits["powerplay"].setText(HOOK)
        window.save_webhook("powerplay")
        controls = window.auto_controls["bgs"]
        assert not controls["gap_points"].isEnabled()  # réglages grisés tant que la case n'est pas cochée
        controls["alerts"].setChecked(True)
        controls["gap_points"].setValue(12)
        controls["trend_days"].setCurrentIndex(controls["trend_days"].findData(5))
        saved = engine.auto_share()["settings"]["bgs"]
        assert (saved["alerts"], saved["gap_points"], saved["trend_days"]) == (True, 12, 5)
        assert controls["gap_points"].isEnabled()
        app.processEvents()
        assert window.auto_alert_states["bgs"].text() == "aucune alerte partie pour l'instant"
        window.preview_auto("bgs")
        dialog = window.auto_dialog
        assert dialog is not None and "Maison" in dialog.preview.toPlainText()
        assert "rapport de la semaine" in dialog.preview.toPlainText()
        dialog.copy()
        assert QApplication.clipboard().text().startswith(f"**📌 {VALE} · rapport de la semaine")
        dialog.reject()
        powers = window.auto_controls["powerplay"]["powers"]
        assert powers.text() == "toutes ▾"  # la rangée dit « Puissances » ; « ▾ » comme « Partager ▾ »
        powers.choices[ARCHER].setChecked(True)  # l'escadron vise Jerome Archer
        assert list(engine.auto_share()["settings"]["powerplay"]["powers"]) == [ARCHER]
        assert powers.text() == f"{ARCHER} ▾" and powers.isEnabled()
        window.report_now("bgs")  # moteur non démarré : demandé, sans erreur
        assert discord.requests == []  # l'aperçu n'envoie rien
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def _targets(conn: Any, *entries: tuple[str, int, str]) -> None:
    conn.execute("BEGIN IMMEDIATE")
    for kind, address, label in entries:
        repo.set_strategy_target(conn, kind, str(address), label, iso_utc(NOW), system_address=address)
    conn.execute("COMMIT")


def _names(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def test_squad_targets_are_starred_or_listed_and_personal_ones_never_leave(settings: Settings) -> None:
    """Décision D157 : les cibles d'escadron partent dans les messages Powerplay, marquées ★ là où elles paraissent, les
    autres dans leur section avec leur état ; une cible perso ne part jamais, ni ne change ce qui part."""
    conn = _universe(settings)
    _history(conn)
    _targets(conn, ("squad", TARGET, "Cible"), ("squad", FAR, "Lointain"), ("perso", FORTRESS, "Forteresse"))
    # le rayon des messages : celui des réglages Discord (décision 8) ; Lointain, à 400 AL, hors du rayon
    config = {"powerplay": alerts.PowerplayAuto(controlled_only=False, radius_ly=200.0), "bgs": alerts.BgsAuto()}
    digest = alerts.digest_payload(conn, RULES, _scope(conn, config), config, "powerplay", NOW)
    titles = [embed["title"] for embed in digest["embeds"]]
    assert titles[1] == "★ Cibles de l'escadron (2)"  # juste sous l'en-tête
    squad = digest["embeds"][1]
    assert squad["description"] == "Plus bas, dans leur section : ★ Cible"
    assert [field["name"] for field in squad["fields"]] == ["★ Lointain · Exploité, Arissa Lavigny-Duval"]
    attack = next(embed for embed in digest["embeds"] if embed["title"].startswith("À faire tomber"))
    assert attack["fields"][0]["name"].startswith("★ Cible")
    text = _names(digest)
    assert "Forteresse" not in text and "☆" not in text and "Cible perso" not in text
    # la cible perso ne change rien : le même message sans elle
    _targets(conn)  # rien
    conn.execute("BEGIN IMMEDIATE")
    repo.set_strategy_target(conn, "perso", str(FORTRESS), "Forteresse", iso_utc(NOW), active=False)
    conn.execute("COMMIT")
    assert alerts.digest_payload(conn, RULES, _scope(conn, config), config, "powerplay", NOW) == digest
    # le rapport de la semaine a la même section
    reported = {**config, "powerplay": alerts.PowerplayAuto(controlled_only=False, report=True, radius_ly=200.0)}
    report = alerts.preview(conn, RULES, _scope(conn, reported), reported, "powerplay", NOW)
    assert "★ Cibles de l'escadron (2)" in [embed["title"] for embed in report["report"]["embeds"]]
    # section décochée : plus de section, mais la ★ reste
    quiet = {**config, "powerplay": alerts.PowerplayAuto(controlled_only=False, squad_section=False, radius_ly=200.0)}
    plain = alerts.digest_payload(conn, RULES, _scope(conn, quiet), quiet, "powerplay", NOW)
    assert not any(embed["title"].startswith("★ Cibles") for embed in plain["embeds"]) and "★ Cible" in _names(plain)
    conn.close()


def test_the_report_can_aim_at_chosen_powers(settings: Settings) -> None:
    """Le périmètre des messages Powerplay : toutes les puissances (tour d'horizon), ou celles que l'escadron vise ; une
    cible d'escadron d'une autre puissance garde sa section (D157)."""
    conn = _universe(settings)
    _history(conn)
    _targets(conn, ("squad", TARGET, "Cible"))
    everyone = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto()}
    digest = alerts.digest_payload(conn, RULES, _scope(conn, everyone), everyone, "powerplay", NOW)
    attack = next(embed for embed in digest["embeds"] if embed["title"].startswith("À faire tomber"))
    assert attack["title"] == "À faire tomber ce cycle (1)"
    aimed = {**everyone, "powerplay": alerts.PowerplayAuto(powers=("Yuri Grom",))}
    digest = alerts.digest_payload(conn, RULES, _scope(conn, aimed), aimed, "powerplay", NOW)
    attack = next(embed for embed in digest["embeds"] if embed["title"].startswith("À faire tomber"))
    assert attack["title"] == "À faire tomber ce cycle (0)"  # Jerome Archer n'est pas visé
    assert "Puissances visées : Yuri Grom" in digest["embeds"][0]["description"]
    squad = next(embed for embed in digest["embeds"] if embed["title"].startswith("★ Cibles"))
    assert squad["fields"][0]["name"].startswith("★ Cible") and "tombe au tick" in squad["fields"][0]["value"]
    # les réglages refusent une puissance inconnue et gardent les connues
    assert alerts.parse_kind("powerplay", {"powers": [ARCHER, "Personne"]}, known_powers=RULES.headquarters).powers == (
        ARCHER,
    )
    with pytest.raises(ValueError):
        alerts.parse_kind("powerplay", {"powers": ["Personne"]}, strict=True, known_powers=RULES.headquarters)
    chosen = {"powerplay": alerts.PowerplayAuto(powers=(ARCHER,)), "bgs": alerts.BgsAuto()}
    assert alerts.load_settings(alerts.dump_settings(chosen)) == chosen
    conn.close()


def test_a_defense_alert_stars_a_squad_target(settings: Settings) -> None:
    conn = _universe(settings)
    _targets(conn, ("squad", FRAGILE, "Fragile"))
    config = {"powerplay": alerts.PowerplayAuto(controlled_only=False, alerts=True), "bgs": alerts.BgsAuto()}
    payload = alerts.preview(conn, RULES, _scope(conn, config), config, "powerplay", NOW)["alerts"]
    assert payload["content"].endswith(": Sous-Plancher et ★ Fragile")
    assert [embed["title"].split(" · ")[0] for embed in payload["embeds"]] == ["Sous-Plancher", "★ Fragile"]
    conn.close()


def test_schema_33_turns_pinned_systems_into_squad_targets(tmp_path: Any) -> None:
    from emerit.storage import schema

    conn = db.connect(tmp_path / "v32.sqlite3")
    for version in range(1, 33):
        step = schema.MIGRATIONS[version]
        if callable(step):
            step(conn)
        else:
            conn.executescript(step)
    conn.execute("PRAGMA user_version = 32")
    conn.execute(
        "INSERT INTO strategy_targets (kind, target_key, label, system_address, added_at)"
        " VALUES ('system', '42', 'Cible', 42, 'x'), ('power', ?, ?, NULL, 'x')",
        (ARCHER, ARCHER),
    )
    schema.initialize(conn)
    assert repo.target_systems(conn) == {42: "squad"}
    assert {row["kind"] for row in repo.strategy_targets(conn)} == {"squad", "power"}
    conn.close()
