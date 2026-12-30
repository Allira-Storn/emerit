# SPDX-License-Identifier: GPL-3.0-or-later
"""Paired public conflicts reach an independent, consented and deduplicated alert."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from emerit import alerts, i18n, share, sheet, strategy
from emerit.app.engine import AppEngine
from emerit.msg import say
from emerit.powerplay import iso_utc
from emerit.storage import db, repo
from tests.test_alerts import HOOK_BGS, TICK, Discord, _scope
from tests.test_net import _client
from tests.test_strategy import HOME, NOW, RULES, VALE, WARZONE, _history, _prefs, _universe


def paired(won=0, lost=2, status="active", *, reverse=False, observed=None):
    entry = {
        "faction1": VALE,
        "faction2": "Pirates",
        "won_days1": won,
        "won_days2": lost,
        "stake1": "Public Port",
        "stake2": "Other Port",
        "war_type": "war",
        "status": status,
        "last_seen_at": observed if observed is not None else iso_utc(NOW),
    }
    if reverse:
        for first, second in (("faction1", "faction2"), ("won_days1", "won_days2"), ("stake1", "stake2")):
            entry[first], entry[second] = entry[second], entry[first]
    return entry


def put(conn, won=0, lost=2, status="active", *, at=NOW, reverse=False, observed=None):
    conn.execute("BEGIN IMMEDIATE")
    try:
        repo.record_faction_history(
            conn,
            WARZONE,
            [{"name": VALE, "influence": 0.44, "active": ["War"]}],
            conn.execute("SELECT controlling_faction FROM systems WHERE system_address = ?", (WARZONE,)).fetchone()[0],
            [paired(won, lost, status, reverse=reverse)],
            observed
            if observed is not None
            else at.isoformat().replace("+00:00", "Z")
            if at.microsecond
            else iso_utc(at),
            "synthetic",
            True,
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


@pytest.fixture
def world(settings):
    conn = _universe(settings)
    _history(conn)
    # The monitored faction holds Front even though Pirates lead on influence.
    with db.write_transaction(conn):
        conn.execute("UPDATE systems SET controlling_faction = ? WHERE system_address = ?", (VALE, WARZONE))
    put(conn)
    try:
        yield conn
    finally:
        conn.close()


def config(**changes):
    return {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(conflicts=True, **changes)}


def rows(conn, kind="conflict"):
    return [dict(row) for row in repo.share_alerts(conn, kind)]


def run(conn, client, chosen=None, now=NOW):
    chosen = chosen or config()
    return alerts.run(conn, client, RULES, _scope(conn, chosen), chosen, {"bgs": HOOK_BGS}, now)


@pytest.mark.parametrize("controller", ["Pirates", None])
@pytest.mark.parametrize("old_choice", ["lead", "all"])
def test_bot_requires_system_control_even_with_a_station_an_influence_lead_and_a_conflict(
    world, controller, old_choice
):
    world.execute("BEGIN IMMEDIATE")
    world.execute(
        "UPDATE systems SET controlling_faction = ? WHERE system_address IN (?, ?)", (controller, HOME, WARZONE)
    )
    world.execute(
        "INSERT INTO stations(market_id, system_address, station_name, controlling_faction, "
        "first_seen_at, last_seen_at, last_source) VALUES (45678, ?, 'Example Port', ?, ?, ?, 'synthetic')",
        (HOME, VALE, iso_utc(NOW), iso_utc(NOW)),
    )
    world.execute("COMMIT")
    chosen = config(alerts=True, controlled_only=True, where=old_choice)
    scope = _scope(world, chosen)
    snap = alerts.snapshot(world, RULES, scope, chosen, NOW, reports=frozenset({"bgs"}))
    assert not snap.approaches and not snap.approach and not snap.conflicts
    assert not snap.faction_rows and not snap.view["bgs_conflicts"]
    assert snap.view["faction_summary"]["present"] == 0
    assert snap.view["faction_summary"]["mean_influence"] is None
    preview = alerts.preview(world, RULES, scope, chosen, "bgs", NOW)
    assert preview["alerts"] is None
    for payload in (preview["report"], alerts.digest_payload(world, RULES, scope, chosen, "bgs", NOW)):
        text = json.dumps(payload, ensure_ascii=False)
        assert all(name not in text for name in ("Maison", "Front", "Fragile", "Minuscule"))
    assert strategy.build(world, RULES, _prefs(world), NOW)["faction_summary"]["present"] == 4
    assert len(strategy.faction_rows(world, RULES, _prefs(world), NOW)) == 4


def test_bot_counts_controlled_systems_including_a_controller_behind_its_rival(world):
    world.execute("UPDATE systems SET controlling_faction = 'ma faction corp' WHERE system_address = ?", (WARZONE,))
    chosen = config(alerts=True)
    scope = _scope(world, chosen)
    snap = alerts.snapshot(world, RULES, scope, chosen, NOW, reports=frozenset({"bgs"}))
    assert {row["name"] for row in snap.faction_rows} == {"Maison", "Front"}
    assert [alert.data["name"] for alert in snap.conflicts] == ["Front"]
    assert [alert.data["name"] for alert in snap.approach] == ["Maison"]
    assert snap.view["faction_summary"]["mean_influence"] == pytest.approx(0.42)
    assert snap.view["faction_summary"]["conflicts"] == 1
    for payload in (
        alerts.report_message("bgs", snap, chosen["bgs"], NOW, lang=i18n.lang("fr")),
        alerts.digest_payload(world, RULES, scope, chosen, "bgs", NOW),
    ):
        text = json.dumps(payload, ensure_ascii=False)
        assert "Maison" in text and "Front" in text and "Fragile" not in text and "Minuscule" not in text


def test_changing_territory_updates_the_same_message_on_the_next_pass(world, settings):
    discord = Discord()
    client, _ = _client(settings, discord)
    wide = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(report=True, controlled_only=False)}
    narrow = {**wide, "bgs": replace(wide["bgs"], controlled_only=True)}
    for index, chosen in enumerate((wide, narrow, narrow, wide)):
        assert not run(world, client, chosen, NOW + timedelta(minutes=15 * index)).errors
        state = alerts.load_report(world, "bgs")
        assert ("Fragile" in json.dumps(state.last)) is (chosen is wide)
        assert state.controlled_only == chosen["bgs"].controlled_only
    assert [method for method, *_ in discord.requests] == ["POST", "PATCH", "PATCH"]


@pytest.mark.parametrize("old_retry", [False, True])
def test_upgrade_never_reposts_a_broader_bgs_report_or_retries_it_with_the_new_week(world, settings, old_retry):
    discord = Discord()
    client, _ = _client(settings, discord)
    chosen = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(report=True)}
    assert not run(world, client, chosen).errors
    state = alerts.load_report(world, "bgs")
    state.controlled_only = False
    state.last["embeds"][0]["title"] = "Outdated territory"
    if old_retry:
        state.final_attempt = {
            "id": "a" * 32,
            "at": iso_utc(TICK),
            "cycle": state.cycle,
            "webhook_id": state.webhook,
            "decision": "absent",
        }
    with db.write_transaction(world):
        alerts.save_report(world, "bgs", state)
    discord.requests.clear()
    for now in (TICK, TICK + timedelta(minutes=15)):
        assert not run(world, client, chosen, now).errors
    assert [method for method, *_ in discord.requests] == ["PATCH"]
    assert "Outdated territory" not in json.dumps(discord.requests)
    updated = alerts.load_report(world, "bgs")
    assert updated.controlled_only and updated.final_attempt is None


def test_bgs_report_confirmed_by_player_retains_its_controlled_scope_at_the_tick(world, settings):
    def no_reply(request, timeout):
        raise TimeoutError("Synthetic lost response")

    chosen = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(report=True)}
    failed, _ = _client(settings, no_reply)
    assert run(world, failed, chosen).errors
    attempt = alerts.load_report(world, "bgs").creation_attempt
    assert alerts.resolve_uncertain_report_creation(world, "bgs", attempt["id"], seen=True)
    discord = Discord()
    client, _ = _client(settings, discord)
    assert not run(world, client, chosen, TICK).errors
    assert [method for method, *_ in discord.requests] == ["POST", "POST"]
    assert alerts.load_report(world, "bgs").final_cycle == attempt["cycle"]


@pytest.mark.parametrize(
    ("won", "lost", "severity"),
    [
        (0, 0, "élevée"),
        (0, 1, "élevée"),
        (0, 2, "critique"),
        (1, 3, "critique"),
        (3, 3, "critique"),
        (None, 3, "critique"),
        (None, 2, "élevée"),
        (2, None, "élevée"),
        (None, None, "élevée"),
        (False, True, "élevée"),
        (-1, -2, "élevée"),
        ("0", "2", "élevée"),
    ],
)
def test_one_canonical_assessment_preserves_known_days_and_never_coerces_unknown(won, lost, severity):
    facts = strategy.conflict_details(paired(won, lost), VALE)
    assert facts is not None and facts["severity"] == severity
    assert facts["won_days"] == (won if type(won) is int and won >= 0 else None)
    assert facts["lost_days"] == (lost if type(lost) is int and lost >= 0 else None)
    assert strategy.conflict_details(paired(won, lost, reverse=True), VALE) == facts


@pytest.mark.parametrize("status", [None, "", "unknown", "ended", [], False])
def test_unreceived_phases_do_not_become_live_conflicts(status):
    assert strategy.conflict_details(paired(status=status), VALE) is None


@pytest.mark.parametrize("value", [None, "yes", 1, {}, []])
def test_new_option_is_off_and_foreign_values_cannot_enable_it(value):
    assert alerts.BgsAuto().conflicts is False
    assert alerts.parse_kind("bgs", {"conflicts": value}).conflicts is False
    with pytest.raises(ValueError):
        alerts.parse_kind("bgs", {"conflicts": value}, strict=True)


def test_old_json_and_positional_constructors_keep_their_previous_contract():
    old = alerts.load_settings('{"bgs":{"alerts":true,"quiet_hours":24}}')
    assert old["bgs"].alerts and old["bgs"].quiet_hours == 24 and not old["bgs"].conflicts
    assert alerts.BgsAuto(True, "", 8, 3, 24, "all", False, 6, True).conflicts is False
    chosen = config(alerts=True)
    assert alerts.load_settings(alerts.dump_settings(chosen)) == chosen
    assert share.KINDS == ("powerplay", "bgs") and "bgs_conflict" not in share.WEBHOOK_KINDS


def test_zero_two_reaches_alert_without_an_influence_approach(world):
    chosen = config()
    snap = alerts.snapshot(world, RULES, _scope(world, chosen), chosen, NOW)
    conflict = snap.conflicts[0]
    assert conflict.data["name"] == "Front" and conflict.data["won_days"] == 0 and conflict.data["lost_days"] == 2
    assert conflict.data["severity"] == "critique" and conflict.level == 4
    assert all(alert.data["name"] != "Front" for alert in snap.approach)
    assert strategy.conflict_details(paired(), VALE)["severity"] == conflict.data["severity"]


def test_explicit_pair_does_not_need_influence_trend_lead_or_powerplay_radius(world):
    world.execute("BEGIN IMMEDIATE")
    world.execute("UPDATE system_factions SET influence = NULL WHERE system_address = ?", (WARZONE,))
    world.execute("DELETE FROM faction_history WHERE system_address = ?", (WARZONE,))
    world.execute("COMMIT")
    chosen = config(where="lead", gap_points=2, trend_days=7)
    chosen["powerplay"] = alerts.PowerplayAuto(radius_ly=50)
    snap = alerts.snapshot(world, RULES, _scope(world, chosen), chosen, NOW)
    assert [(alert.data["name"], alert.data["severity"]) for alert in snap.conflicts] == [("Front", "critique")]
    assert all(alert.data["name"] != "Front" for alert in snap.approach)


def test_state_alone_has_no_invented_opponent_or_conflict_identity(world):
    world.execute("DELETE FROM conflict_history")
    view = strategy.build(world, RULES, _prefs(world), NOW)
    assert view["bgs_conflicts"] == []
    card = next(card for section in view["sections"] for card in section["cards"] if card["name"] == "Front")
    assert "score inconnu" in say(card["headline"], i18n.lang("fr"))


def test_unknown_days_stay_unknown_in_cards_rows_and_conflict_payload(world):
    put(world, None, 2, at=NOW + timedelta(seconds=1))
    view = strategy.build(world, RULES, _prefs(world), NOW + timedelta(seconds=1))
    card = next(card for section in view["sections"] for card in section["cards"] if card["name"] == "Front")
    assert "inconnu–2" in say(card["headline"], i18n.lang("fr"))
    row = next(row for row in strategy.faction_rows(world, RULES, _prefs(world), NOW) if row["name"] == "Front")
    assert "inconnu–2" in say(row["conflict"], i18n.lang("fr"))
    data = alerts.conflict_alerts(view)[0].message_data()
    payload = share.bgs_alert([data], NOW, lang=i18n.lang("fr"))
    text = json.dumps(payload, ensure_ascii=False)
    assert "M.A. Faction Corp. ?" in text and "Pirates 2" in text
    assert "None" not in text and "premier à quatre" not in text


def test_key_survives_orientation_new_score_phase_and_first_seen_correction():
    def receive(entry):
        facts = strategy.conflict_details(entry, VALE)
        return alerts.conflict_alerts({"bgs_conflicts": [{"address": 17, "name": "Port", **facts}]})[0]

    first = receive(paired(0, 0, "pending"))
    changed = paired(0, 2, reverse=True)
    changed["first_seen_at"] = "2000-01-01T00:00:00Z"
    later = receive(changed)
    assert first.key == later.key and (first.level, later.level) == (1, 4)
    assert json.loads(first.key) == [17, strategy.faction_key(VALE), strategy.faction_key("Pirates"), "war"]


def test_pending_active_and_critical_realert_but_same_risk_waits_for_reminder(world, settings):
    discord = Discord()
    client, _ = _client(settings, discord)
    chosen = config()
    for seconds, status, lost, expected in [
        (1, "pending", 0, 1),
        (2, "active", 0, 2),
        (3, "active", 1, 2),
        (4, "active", 2, 3),
        (5, "active", 3, 3),
    ]:
        now = NOW + timedelta(seconds=seconds)
        put(world, 0, lost, status, at=now)
        run(world, client, chosen, now)
        assert len(discord.requests) == expected
    assert "Conflit maintenant en cours." in json.dumps(discord.requests[1][2], ensure_ascii=False)
    assert "Gravité accrue depuis la dernière alerte." in json.dumps(discord.requests[2][2], ensure_ascii=False)
    assert "était élevée" not in json.dumps(discord.requests[1][2], ensure_ascii=False)
    run(world, client, chosen, NOW + timedelta(hours=73))
    assert len(discord.requests) == 4 and len(rows(world)) == 1


def test_disabled_family_and_unknown_absence_preserve_its_memory(world, settings):
    discord = Discord()
    client, _ = _client(settings, discord)
    run(world, client, config(alerts=True))
    assert len(discord.requests) == 1
    before_conflict, before_approach = rows(world), rows(world, "approach")
    assert before_conflict and before_approach
    run(world, client, config(alerts=False), NOW + timedelta(minutes=1))
    assert rows(world, "approach") == before_approach
    before_conflict = rows(world)
    run(
        world,
        client,
        {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(alerts=True)},
        NOW + timedelta(minutes=2),
    )
    assert rows(world) == before_conflict
    world.execute("DELETE FROM conflict_history")
    run(world, client, config(), NOW + timedelta(hours=80))
    assert rows(world) == before_conflict and len(discord.requests) == 1


def test_single_combined_post_is_not_recorded_as_sent_on_failure(world, settings, monkeypatch):
    discord = Discord()
    client, _ = _client(settings, discord)
    chosen = config(alerts=True)
    original = share.send_manual
    monkeypatch.setattr(
        share, "send_manual", lambda *_args, **_kwargs: (_ for _ in ()).throw(share.ShareError("synthetic"))
    )
    failed = run(world, client, chosen)
    assert failed.errors and not failed.sent and discord.requests == []
    assert all(row["notified_at"] is None for row in rows(world) + rows(world, "approach"))
    monkeypatch.setattr(share, "send_manual", original)
    received = run(world, client, chosen)
    assert received.sent == {"bgs": ["Front", "Maison"]} and len(discord.requests) == 1
    assert all(row["notified_at"] for row in rows(world) + rows(world, "approach"))
    text = json.dumps(discord.requests[0][2], ensure_ascii=False)
    assert "Conflits BGS" in text and "Rivale" in text and "Pirates" in text


def test_report_error_does_not_revoke_the_conflict_delivery(world, settings, monkeypatch):
    discord = Discord()
    client, _ = _client(settings, discord)
    monkeypatch.setattr(alerts, "_report", lambda *_a, **_kw: (_ for _ in ()).throw(share.ShareError("synthetic")))
    chosen = config(report=True)
    result = run(world, client, chosen)
    assert result.sent == {"bgs": ["Front"]} and result.errors and rows(world)[0]["notified_at"]
    assert len(discord.requests) == 1
    run(world, client, config(), NOW + timedelta(seconds=1))
    assert len(discord.requests) == 1


def test_preview_is_pure_and_approach_only_keeps_its_exact_payload(world):
    before = rows(world), rows(world, "approach")
    chosen = config(alerts=True)
    statements = []
    world.set_trace_callback(statements.append)
    preview = alerts.preview(world, RULES, _scope(world, chosen), chosen, "bgs", NOW)
    world.set_trace_callback(None)
    assert preview["conflicts_enabled"] is True and preview["current"] == 2
    assert rows(world) == before[0] and rows(world, "approach") == before[1]
    assert not any(sql.startswith(("INSERT", "UPDATE", "DELETE", "BEGIN IMMEDIATE")) for sql in statements)
    legacy = {"powerplay": alerts.PowerplayAuto(), "bgs": alerts.BgsAuto(alerts=True)}
    old = alerts.preview(world, RULES, _scope(world, legacy), legacy, "bgs", NOW)
    assert old["conflicts_enabled"] is False
    source = strategy.approaches(world, RULES, VALE, NOW, gap=0.1, trend_days=3)
    expected = share.approach_alert(
        [{**entry, "reason": "nouvelle", "previous": 0} for entry in source], NOW, lang=i18n.lang("fr")
    )
    assert old["alerts"] == expected


def test_same_conflict_is_not_reposted_after_reopening_database(world, settings):
    discord = Discord()
    client, _ = _client(settings, discord)
    run(world, client)
    other = db.connect(settings.db_path)
    try:
        run(other, client, now=NOW + timedelta(minutes=1))
    finally:
        other.close()
    assert len(discord.requests) == 1


def test_engine_exposes_sent_memory_separately_from_current_approaches(world, settings):
    discord = Discord()
    client, _ = _client(settings, discord)
    run(world, client)
    engine = AppEngine(
        replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False, clock=lambda: NOW
    )
    try:
        state = engine.auto_share()
        assert state["conflicts"] == {
            "signalled": 1,
            "last_label": f"Front · {VALE} / Pirates",
            "last_at": iso_utc(NOW),
        }
        assert state["alerts"]["bgs"] == {"active": 0, "last_label": None, "last_at": None}
    finally:
        engine.stop()


@pytest.mark.parametrize("code", ["fr", "en"])
def test_message_is_public_and_overflow_accounts_for_both_families(world, code):
    chosen = config(alerts=True)
    snap = alerts.snapshot(world, RULES, _scope(world, chosen), chosen, NOW)
    base = snap.conflicts[0].message_data()
    base.update(private_actions=["PRIVATE_ACTION"], distance_ly="PRIVATE_DISTANCE", personal_target="PRIVATE_TARGET")
    conflicts = [{**base, "name": f"Public conflict {i}", "rival": "Rival " + "x" * 250} for i in range(16)]
    approaches = [
        {**snap.approach[0].message_data(), "name": f"Public approach {i}", "address": 100 + i} for i in range(16)
    ]
    payload = share.bgs_alert([*conflicts, *approaches], NOW, lang=i18n.lang(code))
    text = json.dumps(payload, ensure_ascii=False)
    assert all(secret not in text for secret in ("PRIVATE_ACTION", "PRIVATE_DISTANCE", "PRIVATE_TARGET"))
    assert payload["allowed_mentions"] == {"parse": []}
    assert len(payload["embeds"]) <= 10 and share._size(payload) <= 6000
    summary = payload["embeds"][0]["description"]
    assert ("rapprochements" in summary and "conflits" in summary) or (
        "approaches" in summary and "conflicts" in summary
    )
    shown_conflicts = sum("Public conflict" in embed["title"] for embed in payload["embeds"])
    shown_approaches = sum("Public approach" in embed["title"] for embed in payload["embeds"])
    assert str(16 - shown_conflicts) in summary and str(16 - shown_approaches) in summary
    assert shown_conflicts > 0 and shown_approaches > 0


def test_unknown_observation_time_has_no_invented_date_or_age(world):
    data = alerts.snapshot(world, RULES, _scope(world, config()), config(), NOW).conflicts[0].message_data()
    data["observed_at"] = None
    text = json.dumps(share.bgs_alert([data], NOW, lang=i18n.lang("fr")), ensure_ascii=False)
    assert "Relevé du conflit : date inconnue." in text and "0 h" not in text and "début" not in text


def test_duplicate_conflict_uses_true_timestamp_order_across_fractional_precision():
    earlier = {"address": 17, "name": "Port", **strategy.conflict_details(paired(0, 1), VALE)}
    earlier["observed_at"] = "2026-09-29T12:00:00Z"
    later = {"address": 17, "name": "Port", **strategy.conflict_details(paired(0, 2, reverse=True), VALE)}
    later["observed_at"] = "2026-09-29T12:00:00.500000Z"
    for received in ([earlier, later], [later, earlier]):
        found = alerts.conflict_alerts({"bgs_conflicts": received})
        assert len(found) == 1 and found[0].data["lost_days"] == 2 and found[0].level == 4


@pytest.mark.parametrize(("status", "expected"), [("pending", ["election"]), ("recovering", []), ("unknown", [])])
def test_newer_type_replaces_the_old_report_for_the_same_pair(world, status, expected):
    later = NOW + timedelta(seconds=1)
    with db.write_transaction(world):
        repo.record_faction_history(
            world,
            WARZONE,
            [{"name": VALE, "influence": 0.44}],
            VALE,
            [dict(paired(0, 0, status, reverse=True), war_type="election")],
            iso_utc(later),
            "synthetic",
            True,
        )
    view = strategy.build(world, RULES, _prefs(world), later)
    assert [row["war_type"] for row in view["bgs_conflicts"]] == expected
    assert [alert.data["war_type"] for alert in alerts.conflict_alerts(view)] == expected
    assert view["faction_summary"]["conflicts"] == 0
    assert view["faction_summary"]["pending_conflicts"] == len(expected)
    assert (
        world.execute(
            "SELECT COUNT(DISTINCT war_type) FROM conflict_history WHERE system_address=?", (WARZONE,)
        ).fetchone()[0]
        == 2
    )


@pytest.mark.parametrize("offset_us", [0, 1, 500000, 500001])
def test_fractional_conflict_near_the_history_boundary(world, offset_us):
    put(world, 1, 1, "pending", reverse=True, observed="2026-09-29T12:00:00.500000Z")
    moment = NOW + timedelta(days=RULES.strategy.bgs.history_days, microseconds=offset_us)
    view = strategy.build(world, RULES, _prefs(world), moment)
    expected = ["pending"] if offset_us <= 500000 else []
    assert [r["status"] for r in view["bgs_conflicts"]] == expected


def test_tied_conflict_types_wait_for_a_newer_report(world):
    with db.write_transaction(world):
        repo.record_faction_history(
            world,
            WARZONE,
            [{"name": VALE, "influence": 0.44}],
            VALE,
            [dict(paired(reverse=True), war_type="election")],
            iso_utc(NOW),
            "synthetic",
            True,
        )
    assert strategy.build(world, RULES, _prefs(world), NOW)["bgs_conflicts"] == []
    later = NOW + timedelta(seconds=1)
    put(world, at=later)
    view = strategy.build(world, RULES, _prefs(world), later)
    assert [row["war_type"] for row in view["bgs_conflicts"]] == ["war"]


def test_newer_unknown_phase_with_reversed_sides_does_not_reuse_older_active(world):
    put(world, 0, 2, "unknown", at=NOW + timedelta(seconds=1), reverse=True)
    view = strategy.build(world, RULES, _prefs(world), NOW + timedelta(seconds=1))
    assert view["bgs_conflicts"] == []
    assert alerts.conflict_alerts(view) == []


@pytest.mark.parametrize("reverse", [False, True])
def test_native_conflict_order_uses_datetime_before_positive_projection(world, reverse):
    put(world, 0, 1, at=NOW + timedelta(seconds=1))
    put(world, 0, 2, at=NOW + timedelta(seconds=1, microseconds=500000), reverse=reverse)
    view = strategy.build(world, RULES, _prefs(world), NOW + timedelta(seconds=2))
    assert len(view["bgs_conflicts"]) == 1
    assert view["bgs_conflicts"][0]["lost_days"] == 2
    assert view["bgs_conflicts"][0]["observed_at"] == "2026-09-29T12:00:01.500000Z"


@pytest.mark.parametrize(("won", "lost", "score"), [(None, 2, "?–2"), (0, None, "0–?"), (None, None, "?–?")])
@pytest.mark.parametrize("language", ["fr", "en"])
def test_unknown_totals_detail_report_and_cli_never_print_a_partial_sum_as_zero(world, won, lost, score, language):
    put(world, won, lost, at=NOW + timedelta(seconds=1))
    view = strategy.build(world, RULES, _prefs(world), NOW + timedelta(seconds=1))
    summary = view["faction_summary"]
    assert summary["days_won"] == won and summary["days_lost"] == lost
    assert score in share._faction_lines(summary, i18n.lang(language))[0]
    assert score in strategy.text_report(view)
    detail = strategy.detail(world, RULES, _prefs(world), WARZONE, NOW, view=view)
    document = strategy.detail_document(detail, RULES, NOW, lang=i18n.lang(language))
    text = sheet.render_text(document)
    assert score in text and "None" not in text


@pytest.mark.parametrize("reverse_order", [False, True])
@pytest.mark.parametrize("reverse_precision", [False, True])
def test_equal_timestamp_contradiction_stays_unknown_until_a_strictly_newer_fact(
    world, reverse_order, reverse_precision
):
    stamps = ["2026-09-29T12:00:01Z", "2026-09-29T12:00:01.000000Z"]
    if reverse_precision:
        stamps.reverse()
    entries = [("active", False), ("unknown", True)]
    if reverse_order:
        entries.reverse()
    for (status, reverse), stamp in zip(entries, stamps, strict=True):
        put(world, 0, 2, status, reverse=reverse, observed=stamp)
    view = strategy.build(world, RULES, _prefs(world), NOW + timedelta(seconds=2))
    assert view["bgs_conflicts"] == [] and alerts.conflict_alerts(view) == []
    card = next(card for section in view["sections"] for card in section["cards"] if card["name"] == "Front")
    assert "score inconnu" in say(card["headline"], i18n.lang("fr"))
    put(world, 0, 2, at=NOW + timedelta(seconds=3))
    received = strategy.build(world, RULES, _prefs(world), NOW + timedelta(seconds=4))
    assert len(received["bgs_conflicts"]) == 1 and received["bgs_conflicts"][0]["lost_days"] == 2


def test_equal_timestamp_identical_inverted_sides_are_one_qualified_fact(world):
    put(world, 0, 2, observed="2026-09-29T12:00:01Z")
    put(world, 0, 2, reverse=True, observed="2026-09-29T12:00:01.000000Z")
    view = strategy.build(world, RULES, _prefs(world), NOW + timedelta(seconds=2))
    assert len(view["bgs_conflicts"]) == 1 and view["bgs_conflicts"][0]["severity"] == "critique"


def test_malformed_tied_self_pair_with_unknown_days_cannot_break_other_conflicts(world):
    world.execute("BEGIN IMMEDIATE")
    for reverse, stamp in [(False, "2026-09-29T12:00:01Z"), (True, "2026-09-29T12:00:01.000000Z")]:
        entry = paired(None, 2)
        entry["faction2"] = "MA Faction Corp"
        if reverse:
            entry["faction1"], entry["faction2"] = entry["faction2"], entry["faction1"]
            entry["won_days1"], entry["won_days2"] = entry["won_days2"], entry["won_days1"]
        repo.record_faction_history(world, WARZONE, [], "Pirates", [entry], stamp, "synthetic", True)
    world.execute("COMMIT")
    view = strategy.build(world, RULES, _prefs(world), NOW + timedelta(seconds=2))
    assert len(view["bgs_conflicts"]) == 1
    assert view["bgs_conflicts"][0]["rival"] == "Pirates"
