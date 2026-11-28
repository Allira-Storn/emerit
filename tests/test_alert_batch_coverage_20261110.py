from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from emerit import alerts, share
from emerit.net import ConfirmedWebhook, HttpError
from emerit.storage import repo, schema

NOW = datetime(2026, 11, 10, 7, 0, tzinfo=UTC)


def defense(index: int, *, long: bool = True) -> alerts.Alert:
    name = f"Synthetic defense {index}"
    data = {
        "address": index,
        "name": name,
        "severity": "critique",
        "headline": "H" * (180 if long else 20),
        "badges": ["B" * (950 if long else 10)],
        "actions": ["A" * 600, "C" * 600] if long else [],
        "metrics": [],
        "reason": "nouvelle",
    }
    return alerts.Alert(str(index), index, name, "", 2, 1, data)


def conflict(index: int) -> alerts.Alert:
    name = f"Conflict {index}"
    data = {
        "category": "conflict",
        "address": index,
        "name": name,
        "faction": "F" * 150,
        "rival": "R" * 150 + str(index),
        "war_type": "war",
        "status": "active",
        "severity": "critique",
        "observed_at": "2026-11-10T07:00:00Z",
        "won_days": 0,
        "lost_days": 2,
        "stake": "S" * 150,
        "rival_stake": "T" * 150,
    }
    return alerts.Alert(f"conflict-{index}", index, name, "", 4, None, data)


def approach(index: int, address: int = 91) -> alerts.Alert:
    rival = f"Rival {index}"
    data = {
        "address": address,
        "name": "Approach system",
        "faction": "Faction",
        "rival": rival,
        "rival_label": rival,
        "rival_influence": 0.3,
        "level": 2,
        "gap": 0.03,
        "gap_before": 0.05,
        "days": 2.0,
        "influence": 0.35,
        "rank": 2,
        "controlling": False,
    }
    return alerts.Alert(f"approach-{index}", address, rival, "", 2, None, data)


def snapshot() -> alerts.Snapshot:
    view = {"cycle": {"tick_at": "2026-11-12T07:00:00Z"}, "squad_systems": []}
    return alerts.Snapshot(view, view)


@pytest.mark.parametrize("code", ["fr", "en"])
def test_powerplay_long_messages_keep_each_identity_and_bounds(code: str) -> None:
    chosen = [defense(i) for i in range(1, 10)]
    batches = alerts.alert_batches("powerplay", chosen, snapshot(), NOW, lang=share.i18n.lang(code))
    assert len(batches) > 1
    assert [a.key for b in batches for a in b.alerts] == [a.key for a in chosen]
    for batch in batches:
        assert len(batch.payload["embeds"]) <= 10 and share._size(batch.payload) <= 6000
        assert len(batch.payload.get("content", "")) <= 2000
        assert len(batch.payload["embeds"]) == len(batch.alerts)
        for alert, embed in zip(batch.alerts, batch.payload["embeds"], strict=True):
            assert embed["title"].startswith(alert.data["name"] + " · ")


def test_single_alert_keeps_existing_payload_exactly() -> None:
    chosen = [defense(1, long=False)]
    snap = snapshot()
    batches = alerts.alert_batches("powerplay", chosen, snap, NOW, lang=share.FRENCH)
    assert len(batches) == 1
    assert batches[0].payload == alerts.alert_message("powerplay", chosen, snap, NOW, lang=share.FRENCH)


@pytest.mark.parametrize("code", ["fr", "en"])
def test_bgs_mixed_families_and_more_than_six_rivals_are_visible(code: str) -> None:
    chosen = [approach(i) for i in range(1, 11)] + [conflict(i) for i in range(101, 110)]
    batches = alerts.alert_batches("bgs", chosen, snapshot(), NOW, lang=share.i18n.lang(code))
    assert len(batches) > 1
    assert {a.key for batch in batches for a in batch.alerts} == {a.key for a in chosen}
    for batch in batches:
        payload = batch.payload
        assert len(payload["embeds"]) <= 10 and share._size(payload) <= 6000
        rendered = "\n".join(e.get("title", "") + "\n" + e.get("description", "") for e in payload["embeds"])
        for alert in batch.alerts:
            assert alert.data["name"] in rendered
            assert alert.data["rival"][:150] in rendered


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("padding", [0, 40, 100])
def test_bgs_approach_batches_keep_all_tables_and_actions_near_the_discord_limit(code: str, padding: int) -> None:
    chosen = [approach(i, address=1000 + i) for i in range(11)]
    for index, alert in enumerate(chosen):
        alert.data["name"] = f"System {index} " + "S" * padding
        alert.data["factions"] = [
            {"faction": "Faction", "influence": 0.35, "followed": True, "delta_tick": -0.02},
            {"faction": "Rival", "influence": 0.32, "delta_tick": 0.01},
        ]
    lang = share.i18n.lang(code)
    plan = alerts.alert_batch_plan("bgs", chosen, snapshot(), NOW, lang=lang)
    assert len(plan.batches) >= 2 and not plan.refused
    assert sorted(a.key for batch in plan.batches for a in batch.alerts) == sorted(a.key for a in chosen)
    for batch in plan.batches:
        assert share._size(batch.payload) <= 6000
        assert len(batch.payload["embeds"]) == len(batch.alerts)
        for alert, embed in zip(batch.alerts, batch.payload["embeds"], strict=True):
            expected = share._approach_embed([alert.message_data()], NOW, lang)
            assert embed["title"] == expected["title"] and embed["description"] == expected["description"]
            assert embed["fields"] == expected["fields"]


@pytest.mark.parametrize("code", ["fr", "en"])
def test_single_message_summary_uses_the_singular_for_one_other_system(code: str) -> None:
    chosen = [approach(index, address=1000 + index) for index in range(10)]
    for index, alert in enumerate(chosen):
        alert.data["name"] = f"System {index}"
    payload = share.approach_alert([alert.message_data() for alert in chosen], NOW, lang=share.i18n.lang(code))
    expected = "Et 1 autre système" if code == "fr" else "And 1 other system"
    assert payload["embeds"][-1]["title"] == expected
    assert len(payload["embeds"]) == share.LIMITS["embeds"]


@pytest.mark.parametrize("code", ["fr", "en"])
def test_mixed_single_message_summarizes_omitted_alerts_without_partial_tables(code: str) -> None:
    selected = [approach(i, address=1000 + i) for i in range(6)]
    for index, alert in enumerate(selected):
        alert.data["name"] = f"System {index}"
        alert.data["factions"] = [
            {"faction": f"Faction {row}", "influence": 0.4 - row / 100, "delta_tick": -0.02} for row in range(8)
        ]
    conflicts = [conflict(2000 + index) for index in range(6)]
    lang = share.i18n.lang(code)
    payload = share.bgs_alert([a.message_data() for a in [*selected, *conflicts]], NOW, lang=lang)
    summary, *detailed = payload["embeds"]
    assert summary["title"] == "BGS"
    assert share._size(payload) <= share.LIMITS["total"]
    assert len(payload["embeds"]) <= share.LIMITS["embeds"]
    expected_approaches = {
        share._approach_embed([alert.message_data()], NOW, lang)["title"]: share._approach_embed(
            [alert.message_data()], NOW, lang
        )
        for alert in selected
    }
    shown_approaches = [embed for embed in detailed if embed["title"] in expected_approaches]
    assert shown_approaches
    for embed in shown_approaches:
        expected = expected_approaches[embed["title"]]
        assert embed["description"] == expected["description"]
        assert embed["fields"] == expected["fields"]
    omitted_approaches = len(selected) - len(shown_approaches)
    omitted_conflicts = len(conflicts) - (len(detailed) - len(shown_approaches))
    separator = " ;" if code == "fr" else ";"
    assert f": {omitted_approaches}{separator}" in summary["description"]
    assert f": {omitted_conflicts}." in summary["description"]


@pytest.mark.parametrize("code", ["fr", "en"])
def test_discord_duplicate_system_urls_are_separated_between_bgs_messages(code: str) -> None:
    first, second = conflict(101), conflict(102)
    approaching = approach(1, address=101)
    second.address = 101
    second.data["address"] = 101
    second.data["name"] = first.data["name"]
    approaching.data["name"] = first.data["name"]
    chosen = [first, second, approaching]
    batches = alerts.alert_batches("bgs", chosen, snapshot(), NOW, lang=share.i18n.lang(code))
    assert len(batches) == 3
    assert {a.key for batch in batches for a in batch.alerts} == {a.key for a in chosen}
    for batch in batches:
        urls = [embed.get("url") for embed in batch.payload["embeds"] if embed.get("url")]
        assert len(urls) == len(set(urls))
        assert len(batch.alerts) == 1


def connection(*, cached_statements: int = 128) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:", isolation_level=None, cached_statements=cached_statements)
    con.row_factory = sqlite3.Row
    con.executescript(schema.DDL_V55)
    con.execute(
        "CREATE TABLE share_alerts (kind TEXT NOT NULL, alert_key TEXT NOT NULL, system_address INTEGER, "
        "label TEXT NOT NULL, headline TEXT, level INTEGER NOT NULL DEFAULT 0, cycle_id INTEGER, "
        "active INTEGER NOT NULL DEFAULT 1, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, "
        "notified_at TEXT, cleared_at TEXT, PRIMARY KEY(kind, alert_key))"
    )
    return con


def test_later_failure_records_only_confirmed_batches_then_retries_unsent(monkeypatch: pytest.MonkeyPatch) -> None:
    con = connection()
    snap = snapshot()
    snap.defense = [defense(i) for i in range(1, 10)]
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Faction"))
    monkeypatch.setattr(alerts, "load_report", lambda *_: alerts.ReportState())
    monkeypatch.setattr(alerts, "webhook_language", lambda *_: "fr")
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kw: snap)
    expected = alerts.alert_batches("powerplay", snap.defense, snap, NOW, lang=share.FRENCH)
    assert len(expected) >= 2
    attempts = []

    def publish(_client: object, _url: str, payload: dict) -> dict:
        attempts.append(payload)
        if len(attempts) == 2:
            raise share.ShareError("Synthetic refusal")
        return ConfirmedWebhook(str(1000 + len(attempts)))

    monkeypatch.setattr(share, "send_manual", publish)
    try:
        first = alerts.run(con, object(), object(), scope, config, {"powerplay": "synthetic"}, NOW)
        assert first.errors and len(attempts) == 2
        assert first.message_ids == {"powerplay": ["1001"]}
        sent = {a.key for a in expected[0].alerts}
        rows = {str(row["alert_key"]): row for row in repo.share_alerts(con, "defense")}
        assert {key for key, row in rows.items() if row["notified_at"] is not None} == sent
        attempts.clear()
        monkeypatch.setattr(
            share, "send_manual", lambda _c, _u, payload: attempts.append(payload) or ConfirmedWebhook("2001")
        )
        again = alerts.run(con, object(), object(), scope, config, {"powerplay": "synthetic"}, NOW)
        assert not again.errors
        assert set(again.sent["powerplay"]) == {a.label for a in snap.defense if a.key not in sent}
        assert all(row["notified_at"] is not None for row in repo.share_alerts(con, "defense"))
    finally:
        con.close()


def test_commit_failure_after_confirmed_post_stops_before_next_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    con = connection(cached_statements=0)
    snap = snapshot()
    snap.defense = [defense(i) for i in range(1, 10)]
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Faction"))
    monkeypatch.setattr(alerts, "load_report", lambda *_: alerts.ReportState())
    monkeypatch.setattr(alerts, "webhook_language", lambda *_: "fr")
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kw: snap)
    expected = alerts.alert_batches("powerplay", snap.defense, snap, NOW, lang=share.FRENCH)
    assert len(expected) >= 3
    calls = []
    monkeypatch.setattr(
        share, "send_manual", lambda _c, _u, payload: calls.append(payload) or ConfirmedWebhook(str(len(calls)))
    )
    commits = 0

    def deny_second_commit(action: int, first: str | None, *_args: object) -> int:
        nonlocal commits
        if action == sqlite3.SQLITE_TRANSACTION and first == "COMMIT":
            commits += 1
            if commits == 4:
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    con.set_authorizer(deny_second_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            alerts.run(con, object(), object(), scope, config, {"powerplay": "synthetic"}, NOW)
        assert len(calls) == 2  # The second POST succeeded; its durable state remains ambiguous.
        sent = {a.key for a in expected[0].alerts}
        rows = {str(row["alert_key"]): row for row in repo.share_alerts(con, "defense")}
        assert {key for key, row in rows.items() if row["notified_at"] is not None} == sent
        assert not con.in_transaction
    finally:
        con.set_authorizer(None)
        con.close()


def test_unconfirmed_rearmed_alert_remains_eligible_after_later_post_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    con = connection()
    snap = snapshot()
    snap.defense = [defense(i) for i in range(1, 10)]
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Faction"))
    monkeypatch.setattr(alerts, "load_report", lambda *_: alerts.ReportState())
    monkeypatch.setattr(alerts, "webhook_language", lambda *_: "fr")
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kw: snap)
    expected = alerts.alert_batches("powerplay", snap.defense, snap, NOW, lang=share.FRENCH)
    rearmed = expected[1].alerts[0]
    old = "2026-11-01T07:00:00Z"
    con.execute(
        "INSERT INTO share_alerts(kind, alert_key, system_address, label, level, cycle_id, active, "
        "first_seen_at, last_seen_at, notified_at, cleared_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
        ("defense", rearmed.key, rearmed.address, rearmed.label, rearmed.level, rearmed.cycle, old, old, old, old),
    )
    calls = []

    def publish(_client: object, _url: str, payload: dict) -> dict:
        calls.append(payload)
        if len(calls) == 2:
            raise share.ShareError("Synthetic failure")
        return ConfirmedWebhook("1001")

    monkeypatch.setattr(share, "send_manual", publish)
    try:
        first = alerts.run(con, object(), object(), scope, config, {"powerplay": "synthetic"}, NOW)
        assert first.errors and len(calls) == 2
        row = next(row for row in repo.share_alerts(con, "defense") if row["alert_key"] == rearmed.key)
        assert row["active"] == 0 and row["notified_at"] == old and row["cleared_at"] == old
        assert rearmed in alerts.pending(
            con, "powerplay", snap.defense, alerts.policy("powerplay", config["powerplay"]), NOW
        )
        monkeypatch.setattr(share, "send_manual", lambda *_args: ConfirmedWebhook("2001"))
        again = alerts.run(con, object(), object(), scope, config, {"powerplay": "synthetic"}, NOW)
        assert not again.errors and rearmed.label in again.sent["powerplay"]
        row = next(row for row in repo.share_alerts(con, "defense") if row["alert_key"] == rearmed.key)
        assert row["active"] == 1 and row["notified_at"] != old
    finally:
        con.close()


def test_ambiguous_confirmation_stops_later_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    con = connection()
    snap = snapshot()
    snap.defense = [defense(i) for i in range(1, 10)]
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Faction"))
    monkeypatch.setattr(alerts, "load_report", lambda *_: alerts.ReportState())
    monkeypatch.setattr(alerts, "webhook_language", lambda *_: "fr")
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kw: snap)
    expected = alerts.alert_batches("powerplay", snap.defense, snap, NOW, lang=share.FRENCH)
    assert len(expected) >= 3

    calls = []

    def publish(_client: object, _url: str, payload: dict) -> ConfirmedWebhook:
        calls.append(payload)
        if len(calls) == 1:
            return ConfirmedWebhook("1001")
        raise share.ManualSendUnconfirmed("Discord n'a pas confirmé l'envoi : le message peut déjà avoir été publié.")

    monkeypatch.setattr(share, "send_manual", publish)
    try:
        outcome = alerts.run(con, object(), object(), scope, config, {"powerplay": "synthetic"}, NOW)
        assert len(calls) == 2 and outcome.message_ids == {"powerplay": ["1001"]}
        assert "peut déjà avoir été publié" in outcome.errors["powerplay"]
        assert "synthetic-secret" not in outcome.errors["powerplay"]
        sent = {a.key for a in expected[0].alerts}
        rows = {str(row["alert_key"]): row for row in repo.share_alerts(con, "defense")}
        assert {key for key, row in rows.items() if row["notified_at"] is not None} == sent
        assert {row["alert_key"] for row in repo.discord_alert_intents(con)} == {a.key for a in expected[1].alerts}
    finally:
        con.close()


def test_explicit_discord_refusal_keeps_actionable_error() -> None:
    class Client:
        def execute_webhook(self, _url: str, _payload: dict) -> dict:
            raise HttpError(400, "synthetic")

    with pytest.raises(share.ShareError, match="Discord refuse ce message"):
        share.publish(Client(), "synthetic", {})


@pytest.mark.parametrize("failure_index", [1, 2, 3])
def test_bgs_mixed_batch_failure_never_marks_an_unsent_rival_or_conflict(
    monkeypatch: pytest.MonkeyPatch, failure_index: int
) -> None:
    con = connection()
    snap = snapshot()
    snap.approach = [approach(i) for i in range(1, 11)]
    snap.conflicts = [conflict(i) for i in range(101, 110)]
    config = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(alerts=True, conflicts=True)}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Faction"))
    monkeypatch.setattr(alerts, "load_report", lambda *_: alerts.ReportState())
    monkeypatch.setattr(alerts, "webhook_language", lambda *_: "fr")
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kw: snap)
    pending = snap.approach + snap.conflicts
    for item in pending:
        item.reason = "nouvelle"
    plan = alerts.alert_batches("bgs", pending, snap, NOW, lang=share.FRENCH)
    assert len(plan) >= 3
    calls = []

    def publish(_client: object, _url: str, payload: dict) -> dict:
        calls.append(payload)
        if len(calls) == failure_index:
            raise share.ShareError("Synthetic failure")
        return ConfirmedWebhook(str(3000 + len(calls)))

    monkeypatch.setattr(share, "send_manual", publish)
    try:
        outcome = alerts.run(con, object(), object(), scope, config, {"bgs": "synthetic"}, NOW)
        assert outcome.errors and len(calls) == failure_index
        expected = {a.key for batch in plan[: failure_index - 1] for a in batch.alerts}
        actual = {
            str(row["alert_key"])
            for kind in ("approach", "conflict")
            for row in repo.share_alerts(con, kind)
            if row["notified_at"] is not None
        }
        assert actual == expected
        assert len(outcome.message_ids.get("bgs", [])) == failure_index - 1
    finally:
        con.close()


def test_oversized_unrepresentable_identity_refuses_without_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    con = connection()
    snap = snapshot()
    oversized = defense(1, long=False)
    oversized.data["name"] = "X" * 300
    snap.defense = [oversized]
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Faction"))
    monkeypatch.setattr(alerts, "load_report", lambda *_: alerts.ReportState())
    monkeypatch.setattr(alerts, "webhook_language", lambda *_: "fr")
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kw: snap)
    monkeypatch.setattr(alerts, "report_message", lambda *_args, **_kw: {})
    monkeypatch.setattr(share, "send_manual", lambda *_args: pytest.fail("No message may be sent"))
    try:
        scope.info = lambda: {}
        preview = alerts.preview(con, object(), scope, config, "powerplay", NOW, lang=share.FRENCH)
        assert preview["alerts"] is None and preview["alert_refusals"] == [oversized.label]
        outcome = alerts.run(con, object(), object(), scope, config, {"powerplay": "synthetic"}, NOW)
        assert outcome.errors and not outcome.sent
        assert all(row["notified_at"] is None for row in repo.share_alerts(con, "defense"))
    finally:
        con.close()


@pytest.mark.parametrize("field", ["name", "faction", "rival"])
def test_preclipped_bgs_identity_is_refused_but_other_alerts_continue(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    con = connection()
    snap = snapshot()
    invalid, valid = conflict(101), conflict(102)
    invalid.data[field] = "X" * 161
    snap.conflicts = [invalid, valid]
    config = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(conflicts=True)}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Faction"), info=lambda: {})
    monkeypatch.setattr(alerts, "load_report", lambda *_: alerts.ReportState())
    monkeypatch.setattr(alerts, "webhook_language", lambda *_: "fr")
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kw: snap)
    monkeypatch.setattr(alerts, "report_message", lambda *_args, **_kw: {})
    calls = []
    monkeypatch.setattr(share, "send_manual", lambda _c, _u, payload: calls.append(payload) or ConfirmedWebhook("2001"))
    try:
        preview = alerts.preview(con, object(), scope, config, "bgs", NOW, lang=share.FRENCH)
        assert preview["alerts"] is not None and preview["alert_refusals"] == [invalid.label]
        outcome = alerts.run(con, object(), object(), scope, config, {"bgs": "synthetic"}, NOW)
        assert outcome.errors and outcome.sent == {"bgs": [valid.label]}
        assert len(calls) == 1 and valid.data["name"] in calls[0]["embeds"][0]["title"]
        rows = {str(row["alert_key"]): row for row in repo.share_alerts(con, "conflict")}
        assert rows[invalid.key]["notified_at"] is None and rows[valid.key]["notified_at"] is not None
    finally:
        con.close()


def test_preview_exposes_every_batch_and_keeps_legacy_first_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    con = connection()
    snap = snapshot()
    snap.defense = [defense(i) for i in range(1, 10)]
    config = {"powerplay": alerts.PowerplayAuto(alerts=True), "bgs": alerts.BgsAuto()}
    scope = SimpleNamespace(prefs=SimpleNamespace(faction="Faction"), info=lambda: {})
    monkeypatch.setattr(alerts, "snapshot", lambda *_args, **_kw: snap)
    monkeypatch.setattr(alerts, "report_message", lambda *_args, **_kw: {})
    try:
        result = alerts.preview(con, object(), scope, config, "powerplay", NOW, lang=share.FRENCH)
        assert len(result["alert_batches"]) > 1
        assert result["alerts"] == result["alert_batches"][0]
        expected = alerts.alert_batches("powerplay", snap.defense, snap, NOW, lang=share.FRENCH)
        assert result["alert_batches"] == [batch.payload for batch in expected]
        assert not repo.share_alerts(con, "defense")
    finally:
        con.close()
