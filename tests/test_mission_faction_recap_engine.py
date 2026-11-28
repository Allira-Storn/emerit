# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Synthetic Recap acquisition, durable invalidation and generation admission."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import contribution, share
from emerit.app.engine import WEBHOOK_META_KEYS, AppEngine, RecapSuperseded
from emerit.collector import prepare_database
from emerit.config import Settings
from emerit.powerplay import iso_utc
from emerit.records import EventRow
from emerit.storage import db, repo
from emerit.storage.writer import Writer

NOW = datetime(2026, 10, 25, 12, tzinfo=UTC)
STAMP = "2026-10-25T10:00:00Z"


def _row(event: str, line: int = 1, **fields: Any) -> EventRow:
    payload = {"timestamp": STAMP, "event": event, **fields}
    return EventRow(line, line * 100, STAMP, event, 123, "Synthetic", None, None, json.dumps(payload))


@pytest.fixture
def engine(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    settings = replace(settings, offline_mode=True, jobs_enabled=False)
    monkeypatch.setattr(repo, "now_iso", lambda: iso_utc(NOW))
    prepare_database(settings)
    instance = AppEngine(settings, clock=lambda: NOW, enable_eddn=False, enable_journal=False)
    monkeypatch.setattr(instance, "commander_name", lambda: None)
    monkeypatch.setattr(instance, "_followed_faction", lambda _conn: ("Alpha", "Alpha"))
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = [
            _row("Location", SystemAddress=123, StarSystem="Synthetic"),
            _row(
                "MissionCompleted",
                2,
                Faction="Giver",
                FactionEffects=[
                    {"Faction": "Alpha", "Influence": [{"SystemAddress": 123, "Trend": "UpGood", "Influence": "++"}]},
                    {"Faction": "Beta", "Influence": []},
                ],
            ),
        ]
        repo.ingest_journal_batch(conn, "synthetic.log", rows, 1000, 1000, len(rows))
        conn.execute("COMMIT")
    finally:
        conn.close()
    yield instance
    instance.stop()


def test_enriched_recap_keeps_public_activity_and_all_old_reports_exact(engine: AppEngine) -> None:
    """Keep the inherited public/default contract separate from the enriched reports."""
    activity = engine.activity("today")
    received = engine.recap("today")
    assert received["activity"] == activity
    assert "bgs_factions" not in activity and "mission_factions" not in activity
    for scope in ("all", "targets", "bgs"):
        payload = share.activity_report(
            activity, lang=received["report_lang"], scope=scope, signature=activity["signature"], now=NOW
        )
        assert "Beta" not in json.dumps(payload)
        if scope == "targets":
            assert engine.activity_payload("today", scope) == payload


def test_enriched_recap_keeps_public_activity_and_targets_but_enriches_full_and_bgs_reports(engine: AppEngine) -> None:
    activity = engine.activity("today")
    result = engine.recap("today", expected_generation=engine.recap_generation())
    assert result["activity"] == activity
    assert "mission_factions" not in activity and "mission_facts" not in activity
    missions = result["mission_factions"]
    assert missions["facts"]["coverage"]["completed_events"] == 1
    assert {f["name"] for f in missions["facts"]["factions"]} == {"Alpha", "Beta"}
    assert missions["facts"]["period"] == activity["period"] == "today"
    assert (missions["facts"]["start"], missions["facts"]["end"]) == (activity["start"], activity["end"])
    assert missions["computed_at"] == result["computed_at"] == iso_utc(NOW)
    assert missions["report_lang"] is result["report_lang"]
    assert missions["signature"] == activity["signature"]
    assert result["bgs_factions"]["identity"] == missions["identity"]
    assert result["report_configured"] is False
    for scope in ("all", "targets", "bgs"):
        expected = share.activity_report(
            activity,
            lang=result["report_lang"],
            scope=scope,
            signature=activity["signature"],
            now=NOW,
            **({"bgs_snapshot": result["bgs_factions"]} if scope != "targets" else {}),
        )
        assert engine.activity_payload("today", scope) == expected
        if scope == "all":
            assert result["report"] == expected


def test_recap_report_keeps_payload_language_date_and_identity_together_without_a_reader(engine, monkeypatch):
    received = engine.recap("today")
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("cached message must not open SQL"))
    monkeypatch.setattr(engine, "clock", lambda: pytest.fail("cached message must not read a new business clock"))
    for scope in ("all", "targets", "bgs"):
        value = engine.recap_report("today", scope, expected_generation=0)
        assert set(value) == {"period", "scope", "payload", "report_lang", "computed_at", "identity"}
        assert (value["period"], value["scope"]) == ("today", scope)
        assert value["report_lang"] is received["report_lang"] and value["computed_at"] == received["computed_at"]
        assert value["identity"] == received["bgs_factions"]["identity"]
        if scope == "all":
            assert value["payload"] == received["report"] and value["payload"] is not received["report"]


@pytest.mark.parametrize("scope", ["missing", "", None, True])
def test_invalid_report_scope_is_refused_before_acquisition(engine, monkeypatch, scope):
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("invalid scope must not open SQL"))
    with pytest.raises(ValueError):
        engine.recap_report("today", scope)


def test_report_context_invalidated_during_composition_is_refused(engine, monkeypatch):
    engine.recap("today")
    original = share.activity_report

    def compose(*args, **kwargs):
        result = original(*args, **kwargs)
        engine.forget_recap()
        return result

    monkeypatch.setattr(share, "activity_report", compose)
    with pytest.raises(RecapSuperseded):
        engine.recap_report("today", "bgs", expected_generation=0)


@pytest.mark.parametrize(
    "stored,decrypted,expected",
    [
        (None, None, False),
        ("synthetic", "https://discord.com/api/webhooks/1/Synthetic", True),
        ("synthetic", "https://example.com/wrong", True),
        ("synthetic", None, False),
    ],
)
def test_recap_captures_only_the_validated_hook_boolean(engine, monkeypatch, stored, decrypted, expected):
    from emerit import vault

    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if stored:
            repo.set_meta(conn, WEBHOOK_META_KEYS["activity"], stored)
        conn.execute("COMMIT")
    finally:
        conn.close()

    def unprotect(value):
        assert value == stored
        if decrypted is None:
            raise ValueError("Synthetic vault refusal")
        return decrypted

    monkeypatch.setattr(vault, "unprotect", unprotect)
    result = engine.recap("today")
    assert result["report_configured"] is expected
    assert set(result["bgs_factions"]) == {
        "schema_version",
        "identity",
        "facts",
        "computed_at",
        "report_lang",
        "signature",
    }
    encoded = json.dumps(
        {k: v for k, v in result.items() if k not in ("report_lang", "mission_factions", "bgs_factions")}
    )
    assert "Synthetic vault refusal" not in encoded and "api/webhooks" not in encoded


def test_real_hint_value_error_is_received_as_unconfigured(engine, monkeypatch):
    from emerit import vault

    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, WEBHOOK_META_KEYS["activity"], "SyntheticCiphertext")
        conn.execute("COMMIT")
    finally:
        conn.close()
    monkeypatch.setattr(vault, "unprotect", lambda _value: "Synthetic decoded value")

    def refused_hint(_value):
        raise ValueError("Synthetic hint refusal")

    monkeypatch.setattr(share, "webhook_hint", refused_hint)
    assert engine.recap("today")["report_configured"] is False


def test_rolled_back_activity_hook_does_not_invalidate_recap(engine, monkeypatch):
    from emerit import vault

    pending = []
    monkeypatch.setattr(vault, "protect", lambda _value: "SyntheticCiphertext")
    monkeypatch.setattr(engine, "_write", lambda label, write, after=None: pending.append((write, after)))
    generation = engine.recap_generation()
    engine.set_webhook("activity", "https://discord.com/api/webhooks/1/Synthetic")
    write, _after = pending.pop()
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        write(conn)
        conn.execute("ROLLBACK")
    finally:
        conn.close()
    assert engine.recap_generation() == generation


@pytest.mark.parametrize("kind,clear", [("activity", False), ("activity", True), ("bgs", False), ("bgs", True)])
def test_hook_recaps_are_invalidated_only_after_the_activity_hook_commit(engine, monkeypatch, kind, clear):
    from emerit import vault

    pending, requested = [], []
    monkeypatch.setattr(vault, "protect", lambda _value: "SyntheticCiphertext")
    monkeypatch.setattr(engine, "_write", lambda label, write, after=None: pending.append((write, after)))
    monkeypatch.setattr(engine, "_request_safely", lambda *args, **kwargs: requested.append((args, kwargs)))
    generation = engine.recap_generation()
    engine.set_webhook(kind, None if clear else "https://discord.com/api/webhooks/1/Synthetic")
    assert engine.recap_generation() == generation
    write, after = pending.pop()
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        write(conn)
        conn.execute("COMMIT")
    finally:
        conn.close()
    if after:
        after()
    assert engine.recap_generation() == generation + (kind == "activity")
    assert not requested  # Linking a channel does not request an immediate network job.


def test_recap_captures_one_business_instant_and_preserves_cache_tuple_shape(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    monkeypatch.setattr(engine, "clock", lambda: calls.append(NOW) or NOW)
    result = engine.recap("today")
    assert calls == [NOW]
    assert len(engine._recap_cache["today"]) == 2
    assert engine._recap_cache["today"][1] is result
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("cache/getter must not read SQL"))
    assert engine.recap_generation() == 0
    assert engine.recap("today", expected_generation=0) is result


@pytest.mark.parametrize("period", ["today", "yesterday", "tick", "previous", "24h", "7d", "30d"])
def test_recap_cache_crosses_only_fixed_period_boundaries(engine, monkeypatch, period):
    if period in ("tick", "previous"):
        boundary = datetime(2026, 11, 26, 7, tzinfo=UTC)
    else:
        boundary = contribution.period_bounds("today", NOW)[0]
    moment = boundary - timedelta(seconds=1)
    monkeypatch.setattr(engine, "clock", lambda: moment)
    first = engine.recap(period)
    moment = boundary
    second = engine.recap(period)
    expected = contribution.fixed_period_start(period, moment)
    if expected is None:
        assert second is first
    else:
        assert second["activity"]["start"] == iso_utc(expected) != first["activity"]["start"]
    assert engine.recap(period) is second


def test_prior_day_read_finishing_last_preserves_the_new_day(engine, monkeypatch):
    boundary = contribution.period_bounds("today", NOW)[0]
    moment = boundary - timedelta(seconds=1)
    monkeypatch.setattr(engine, "clock", lambda: moment)
    acquire = engine._activity_data
    following = []

    def overlapped(*args, **kwargs):
        nonlocal moment
        value = acquire(*args, **kwargs)
        if moment < boundary:
            moment = boundary
            following.append(engine.recap("today"))
        return value

    monkeypatch.setattr(engine, "_activity_data", overlapped)
    late = engine.recap("today")
    assert late is following[0] is engine.recap("today")
    assert late["activity"]["start"] == iso_utc(boundary)


def test_snapshot_serial_increases_even_for_fresh_calculations_of_the_same_generation(engine: AppEngine) -> None:
    first = engine.recap("today")["mission_factions"]["identity"]
    second = engine.recap("today", fresh=True)["mission_factions"]["identity"]
    assert first == {"generation": 0, "snapshot_id": 1}
    assert second == {"generation": 0, "snapshot_id": 2}


@pytest.mark.parametrize("expected", [True, False, -1, 1.0, "0"])
def test_invalid_generation_is_refused_before_acquisition(engine: AppEngine, monkeypatch, expected: Any) -> None:
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("invalid generation must not read SQL"))
    with pytest.raises(ValueError, match="generation"):
        engine.recap("today", expected_generation=expected)


def test_old_generation_is_refused_before_clock_or_acquisition(engine: AppEngine, monkeypatch) -> None:
    engine.forget_recap()
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("superseded request must not read SQL"))
    monkeypatch.setattr(engine, "clock", lambda: pytest.fail("superseded request must not read the clock"))
    with pytest.raises(RecapSuperseded):
        engine.recap("today", expected_generation=0)


@pytest.mark.parametrize("fails", [False, True])
def test_invalidation_during_calculation_refuses_cache_and_direct_result(engine: AppEngine, monkeypatch, fails) -> None:
    acquire = engine._activity_data

    def delayed(*args, **kwargs):
        data = acquire(*args, **kwargs)
        engine.forget_recap()
        if fails:
            raise ValueError("old calculation error")
        return data

    monkeypatch.setattr(engine, "_activity_data", delayed)
    with pytest.raises(RecapSuperseded):
        engine.recap("today")
    assert engine._recap_cache == {} and engine._recap_serial == 0


def test_unchanged_context_preserves_real_calculation_errors(engine: AppEngine, monkeypatch) -> None:
    def failed(*_args, **_kwargs):
        raise TypeError("synthetic legacy failure")

    monkeypatch.setattr(engine, "_activity_data", failed)
    with pytest.raises(TypeError, match="synthetic legacy failure"):
        engine.recap("today")
    assert engine._recap_cache == {}


def test_power_change_is_atomic_with_cache_invalidation_before_live_settings(engine: AppEngine, monkeypatch) -> None:
    engine.recap("today")
    seen = []
    monkeypatch.setattr(
        engine.live, "set_settings", lambda value: seen.append((value.power, engine.recap_generation()))
    )
    engine._apply_power("Synthetic power")
    assert seen == [("Synthetic power", 1)] and engine._recap_cache == {}
    engine._apply_power("Synthetic power")
    assert engine.recap_generation() == 1


def test_power_mutation_during_calculation_also_refuses_direct_result(engine: AppEngine, monkeypatch) -> None:
    acquire = engine._activity_data

    def changed(*args, **kwargs):
        result = acquire(*args, **kwargs)
        engine.settings = replace(engine.settings, power="Synthetic changed power")
        return result

    monkeypatch.setattr(engine, "_activity_data", changed)
    with pytest.raises(RecapSuperseded):
        engine.recap("today")
    assert engine._recap_cache == {}


@pytest.mark.parametrize(
    "kind,payload",
    [
        *[(kind, {}) for kind in ("derived", "started", "squadron", "power", "focus")],
        ("profile", {"changed": ["power", "pad"]}),
        ("strategy", {"faction": "Alpha"}),
        ("strategy", {"target": None}),
        *[
            ("job", {"name": name, "running": False, "status": "error"})
            for name in (
                "rescan",
                "derive",
                "powerplay",
                "history",
                "enrich",
                "factions",
                "seed",
                "prune",
                "markets",
                "sites",
            )
        ],
    ],
)
def test_acquired_context_invalidates_before_listeners(engine: AppEngine, kind, payload) -> None:
    seen = []
    engine.subscribe(lambda _kind, _payload: seen.append(engine.recap_generation()))
    engine._emit(kind, payload)
    assert seen == [1] and engine.recap_generation() == 1


@pytest.mark.parametrize(
    "kind,payload",
    [
        ("journal", {"rows": 1}),
        ("journal_seen", {}),
        ("merits_committed", {}),
        ("profile", {"changed": ["methods", "pad"]}),
        ("strategy", {"power": "Other", "targeted": True}),
        ("job", {"name": "derive", "running": True}),
        *[("job", {"name": name, "running": False}) for name in ("discord", "update", "role_context", "candidates")],
        ("ground", {}),
        ("live", {}),
    ],
)
def test_excluded_events_do_not_add_a_recap_generation(engine: AppEngine, kind, payload) -> None:
    engine._emit(kind, payload)
    assert engine.recap_generation() == 0


def test_durable_bgs_only_batch_invalidates_before_the_fleet_early_return(engine: AppEngine) -> None:
    seen = []
    engine.subscribe(lambda kind, payload: seen.append((kind, payload, engine.recap_generation())))
    engine._on_fleet_committed([_row("MissionCompleted"), _row("MissionCompleted", 2)])
    assert seen == [("recap_committed", {"generation": 1, "missions": True, "bgs": True, "merits": False}, 1)]
    assert engine._fleet_revision == engine._merits_revision == 0


@pytest.mark.parametrize("event", ["ShipTargeted", "Location", "Docked", "JournalSeen"])
def test_committed_context_and_scan_only_batches_do_not_trigger_new_recap_work(engine: AppEngine, event: str) -> None:
    seen = []
    engine.subscribe(lambda kind, _payload: seen.append(kind))
    engine._on_fleet_committed([_row(event)])
    assert "recap_committed" not in seen and engine.recap_generation() == 0


@pytest.mark.parametrize(
    "event", ["MissionFailed", "RedeemVoucher", "MarketSell", "SearchAndRescue", "PowerplayMerits"]
)
def test_committed_candidate_flags_are_not_claims_of_attributed_gain(engine: AppEngine, event: str) -> None:
    seen = []
    engine.subscribe(lambda kind, payload: seen.append(payload) if kind == "recap_committed" else None)
    engine._on_fleet_committed([_row(event)])
    assert len(seen) == 1 and seen[0]["generation"] == 1 and seen[0]["missions"] is False
    assert seen[0]["bgs"] is (event in {"MissionFailed", "RedeemVoucher", "MarketSell"})
    assert seen[0]["merits"] is (event in {"SearchAndRescue", "PowerplayMerits"})


@pytest.mark.parametrize("operation", ["signature", "clear_signature", "language"])
def test_signature_and_language_advance_only_in_the_received_write_callback(
    engine: AppEngine, monkeypatch, operation
) -> None:
    callbacks = []

    def queued(_label, _write, after=None):
        callbacks.append(after)
        return None

    monkeypatch.setattr(engine, "_write", queued)
    if operation == "language":
        conn = db.connect(engine.settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, WEBHOOK_META_KEYS["activity"], "synthetic-linked")
            conn.execute("COMMIT")
        finally:
            conn.close()
        assert engine.set_webhook_language("activity", "en") is False
    else:
        assert engine.set_activity_signature("Synthetic signer" if operation == "signature" else "") == (
            "Synthetic signer" if operation == "signature" else ""
        )
    assert engine.recap_generation() == 0
    assert len(callbacks) == 1 and callable(callbacks[0])
    callbacks[0]()
    assert engine.recap_generation() == 1


def test_uninvoked_failed_write_callback_cannot_advance_generation(engine: AppEngine, monkeypatch) -> None:
    def failed(_label, _write, _after=None):
        raise ValueError("synthetic write refusal")

    monkeypatch.setattr(engine, "_write", failed)
    with pytest.raises(ValueError, match="synthetic write refusal"):
        engine.set_activity_signature("Synthetic")
    assert engine.recap_generation() == 0


@pytest.mark.parametrize("commits", [True, False])
def test_real_writer_notifies_only_after_commit_and_never_after_rollback(
    engine: AppEngine, monkeypatch, commits
) -> None:
    rows = [_row("MissionCompleted", Faction="Giver", FactionEffects=[])]
    observed = []
    done = threading.Event()
    monkeypatch.setattr(type(engine.scheduler), "request", lambda *_args, **_kwargs: None)

    def listener(kind, payload):
        if kind != "recap_committed":
            return
        conn = db.connect_readonly(engine.settings.db_path)
        try:
            observed.append(
                (
                    payload["generation"],
                    conn.execute("SELECT COUNT(*) FROM journal_events WHERE event = 'MissionCompleted'").fetchone()[0],
                )
            )
        finally:
            conn.close()

    engine.subscribe(listener)
    engine._on_rows(rows)
    assert observed == [] and engine.recap_generation() == 0

    def write(conn):
        repo.ingest_journal_batch(conn, "synthetic-commit.log", rows, 1000, 1000, 1)
        if not commits:
            raise ValueError("synthetic rollback")

    def committed():
        engine._on_fleet_committed(rows)
        done.set()

    writer = Writer(engine.settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    try:
        assert writer.wait_ready(5) and writer.startup_error is None
        ticket = writer.submit_receipt(write, on_committed=committed)
        assert ticket.accepted and ticket.event.wait(5)
        assert ticket.committed is commits
        if commits:
            assert done.wait(5)
    finally:
        writer.stop(5)
    assert not writer.is_alive()
    assert observed == ([(1, 2)] if commits else [])
    assert engine.recap_generation() == (1 if commits else 0)
