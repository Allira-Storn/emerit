# SPDX-License-Identifier: GPL-3.0-or-later
"""Captured activity choices keep canonical preferences and one post-seed transaction."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import __version__, candidates, ship_role_reader
from emerit.app import engine as engine_module
from emerit.app import first_launch as flow
from emerit.rules import METHODS
from emerit.storage import db, repo
from tests.test_first_launch_flow import NEVER, NOW, POWER, context, create, read_meta

MINING = "sell_mined_resources"
HUNTING = "bounty_hunting"
ACTIVITIES = frozenset({MINING, HUNTING})
METHOD_CHOICES = frozenset({"laser", "planetary"})


@pytest.fixture
def activity_cfg(settings):
    return replace(
        settings,
        power=POWER,
        offline_mode=True,
        jobs_enabled=False,
        update_check=False,
        eddn_enabled=False,
        mining_methods=frozenset({"core", "planetary"}),
    )


def fields(*, activities=None, methods=None):
    return (
        flow.MetaField(
            repo.ACTIVITIES_META_KEY, activities is not None, "text" if activities is not None else None, activities
        ),
        flow.MetaField(
            repo.MINING_METHODS_META_KEY, methods is not None, "text" if methods is not None else None, methods
        ),
    )


def save(cfg, activities=None, methods=None, *, baseline=None, retry=None):
    received = baseline or flow.read_choice_snapshot(cfg, context(cfg), stopped=NEVER)
    return flow.save_initial_choices(
        cfg,
        flow.InitialChoices(POWER, "SYNTHETIC faction", "en", None, activities, methods),
        now=NOW,
        expected_context=retry.context if retry else received.context,
        expected_fields=retry.baseline if retry else received.fields,
        stopped=NEVER,
        retry_attempt=retry,
    )


def test_optional_transport_is_immutable_and_preserves_old_constructors(activity_cfg):
    owner = context(activity_cfg)
    snapshot = flow.read_choice_snapshot(activity_cfg, owner, stopped=NEVER)
    legacy = flow.StartupFacts(snapshot, POWER, owner)
    assert legacy.activity_choices is None and flow.InitialChoices(POWER, "").activities is None
    assert flow.InitialChoices(POWER, "").methods is None
    projection = flow.StartupActivityFacts(ACTIVITIES, METHOD_CHOICES)
    assert not hasattr(projection, "__dict__")
    with pytest.raises(FrozenInstanceError):
        projection.activities = frozenset()
    assert tuple(field.key for field in snapshot.fields) == (
        "ui:welcomed",
        "ui:power",
        "squadron:faction",
        "ui:language",
        "ui:journal_dir",
        "ui:activities",
        "ui:mining_methods",
        "squadron:declared_absent_at",
        "squadron:membership_at",
        "squadron:previous_membership",
        "squadron:last_startup_at",
    )
    assert repo.MINING_METHODS_META_KEY == engine_module.METHODS_META_KEY == ship_role_reader.METHODS_META_KEY


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, candidates.DEFAULT_ACTIVITIES),
        ("", frozenset()),
        (",,,", frozenset()),
        ("bounty_hunting,bounty_hunting", frozenset({HUNTING})),
        ("bounty_hunting,sell_mined_resources", ACTIVITIES),
        ("bounty_hunting,unknown", None),
        (" bounty_hunting", None),
    ],
)
def test_activity_projection_preserves_absence_empty_and_unknown_without_acquiring_data(
    activity_cfg, monkeypatch, raw, expected
):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Pure activity projection acquired data")

    monkeypatch.setattr(db, "connect", forbidden)
    monkeypatch.setattr(db, "connect_readonly", forbidden)
    monkeypatch.setattr(flow, "_current", forbidden)
    received = flow.activity_facts(activity_cfg, fields(activities=raw))
    assert received.activities == expected and received.methods == activity_cfg.mining_methods
    assert not activity_cfg.db_path.exists()


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, frozenset({"core", "planetary"})),
        ("", frozenset({"core", "planetary"})),
        (" ; , ", frozenset({"core", "planetary"})),
        ("LASER; core,laser", frozenset({"laser", "core"})),
        ("planetary,unknown", None),
    ],
)
def test_methods_projection_reuses_aliases_and_empty_configuration_semantics(activity_cfg, raw, expected):
    assert flow.activity_facts(activity_cfg, fields(methods=raw)).methods == expected


@pytest.mark.parametrize("configured", [None, frozenset(), {"laser"}, frozenset({"unknown"}), "laser"])
def test_invalid_configured_methods_remain_unknown_only_when_used_as_the_default(activity_cfg, configured):
    configured = replace(activity_cfg, mining_methods=configured)
    for raw in (None, "", ",;"):
        received = flow.activity_facts(configured, fields(methods=raw))
        assert received.activities == candidates.DEFAULT_ACTIVITIES and received.methods is None
    assert flow.activity_facts(configured, fields(methods="laser")).methods == frozenset({"laser"})


@pytest.mark.parametrize(
    "received",
    [
        (),
        [],
        (object(),),
        (flow.MetaField([], False, None, None),),
        (flow.MetaField(repo.ACTIVITIES_META_KEY, False, None, None),) * 2,
        (flow.MetaField(repo.ACTIVITIES_META_KEY, True, "blob", b"PRIVATE"),),
        (flow.MetaField(repo.ACTIVITIES_META_KEY, 1, "text", HUNTING),),
        (flow.MetaField(repo.ACTIVITIES_META_KEY, False, "text", ""),),
    ],
)
def test_missing_or_foreign_projection_is_unknown_without_coercion(activity_cfg, received):
    assert flow.activity_facts(activity_cfg, received) == flow.StartupActivityFacts()


@pytest.mark.parametrize("reader", [flow.read_startup_facts, flow.read_selected_journal_facts])
def test_owned_workers_receive_preferences_once_and_keep_the_other_observations(activity_cfg, monkeypatch, reader):
    create(activity_cfg, [(repo.ACTIVITIES_META_KEY, HUNTING), (repo.MINING_METHODS_META_KEY, "laser,core")])
    original, calls = flow.activity_facts, []

    def observed(settings, received):
        calls.append((settings, tuple(field.key for field in received)))
        return original(settings, received)

    monkeypatch.setattr(flow, "activity_facts", observed)
    monkeypatch.setattr(flow.identity, "commander_name", lambda _folder: None)
    received = reader(activity_cfg, context(activity_cfg), stopped=NEVER)
    assert received.activity_choices == flow.StartupActivityFacts(frozenset({HUNTING}), frozenset({"laser", "core"}))
    assert received.game == flow.StartupGameFacts("accepted")
    assert received.power_candidate == POWER and calls == [(activity_cfg, flow.CHOICE_KEYS)]
    assert read_meta(activity_cfg) == {repo.ACTIVITIES_META_KEY: HUNTING, repo.MINING_METHODS_META_KEY: "laser,core"}


@pytest.mark.parametrize("reader", [flow.read_startup_facts, flow.read_selected_journal_facts])
@pytest.mark.parametrize("early", ["unknown", "welcomed"])
def test_early_returns_do_not_project_or_acquire_activity_facts(activity_cfg, monkeypatch, reader, early):
    if early == "welcomed":
        create(activity_cfg, [("ui:welcomed", "SYNTHETIC")])
    else:
        create(activity_cfg, [(repo.ACTIVITIES_META_KEY, b"PRIVATE")])
    monkeypatch.setattr(flow, "activity_facts", lambda *_: pytest.fail("Early return projected choices"))
    assert reader(activity_cfg, context(activity_cfg), stopped=NEVER).activity_choices is None


@pytest.mark.parametrize("reader", [flow.read_startup_facts, flow.read_selected_journal_facts])
@pytest.mark.parametrize("change", ["stop", "database"])
def test_the_worker_guard_rejects_changes_after_projecting_preferences(activity_cfg, monkeypatch, reader, change):
    stopped = threading.Event()
    owner = context(activity_cfg)
    original = flow.activity_facts

    def altered(settings, received):
        facts = original(settings, received)
        if change == "stop":
            stopped.set()
        else:
            create(activity_cfg, [("external:change", "SYNTHETIC")])
        return facts

    monkeypatch.setattr(flow, "activity_facts", altered)
    received = reader(activity_cfg, owner, stopped=stopped.is_set)
    assert received.snapshot.state == "unknown" and received.activity_choices is None


@pytest.mark.parametrize("key", [repo.ACTIVITIES_META_KEY, repo.MINING_METHODS_META_KEY])
@pytest.mark.parametrize("raw", [b"PRIVATE foreign", "x" * ((1 << 20) + 1)], ids=["blob", "oversized"])
def test_new_preferences_keep_the_existing_whole_snapshot_type_and_size_refusal(activity_cfg, key, raw):
    create(activity_cfg, [(key, raw)])
    received = flow.read_choice_snapshot(activity_cfg, context(activity_cfg), stopped=NEVER)
    assert received.state == "unknown" and received.fields == ()
    assert read_meta(activity_cfg) == {key: raw}


@pytest.mark.parametrize(
    "activities,methods",
    [
        (None, frozenset({"laser"})),
        (frozenset(), None),
        ({HUNTING}, None),
        ((HUNTING,), None),
        (frozenset({"unknown"}), None),
        (frozenset({MINING}), None),
        (frozenset({MINING}), frozenset()),
        (frozenset({MINING}), {"laser"}),
        (frozenset({MINING}), frozenset({"unknown"})),
        (frozenset({HUNTING}), frozenset()),
        (frozenset({HUNTING}), frozenset({"laser"})),
    ],
)
def test_invalid_or_inactive_intents_are_refused_before_preparing_any_database(
    activity_cfg, monkeypatch, activities, methods
):
    monkeypatch.setattr(flow, "prepare_database", lambda *_: pytest.fail("Invalid choices reached preparation"))
    result = save(activity_cfg, activities, methods)
    assert result.state == "safe_failure" and result.reason == "choices"
    assert result.commit_state == "not_attempted" and result.attempt is None and result.effective_settings is None
    assert not activity_cfg.data_dir.exists()


@pytest.mark.parametrize("raw", [None, "", "unknown,private raw"])
def test_none_intents_preserve_the_exact_existing_preferences_and_do_not_call_writers(activity_cfg, monkeypatch, raw):
    create(activity_cfg, [] if raw is None else [(repo.ACTIVITIES_META_KEY, raw), (repo.MINING_METHODS_META_KEY, raw)])
    monkeypatch.setattr(repo, "set_chosen_activities", lambda *_: pytest.fail("None wrote activities"))
    monkeypatch.setattr(repo, "set_mining_methods", lambda *_: pytest.fail("None wrote methods"))
    result = save(activity_cfg)
    assert result.state == "saved" and result.effective_settings is activity_cfg
    actual = read_meta(activity_cfg)
    for key in (repo.ACTIVITIES_META_KEY, repo.MINING_METHODS_META_KEY):
        assert (key in actual) is (raw is not None)
        if raw is not None:
            assert actual[key] == raw


def test_explicit_choices_share_the_post_seed_lot_and_canonical_serializers(activity_cfg, monkeypatch):
    create(activity_cfg, [("seed:installed", "SYNTHETIC retained")])
    writes, sql = [], []
    original_write, original_connect = repo.set_meta, db.connect

    def write(conn, key, raw):
        writes.append((key, raw))
        return original_write(conn, key, raw)

    def connect(path, **kwargs):
        conn = original_connect(path, **kwargs)
        conn.set_trace_callback(sql.append)
        return conn

    monkeypatch.setattr(repo, "set_meta", write)
    monkeypatch.setattr(db, "connect", connect)
    result = save(activity_cfg, ACTIVITIES, METHOD_CHOICES)
    assert result.state == "saved" and result.effective_settings is activity_cfg
    assert result.attempt.choices.activities == ACTIVITIES and result.attempt.choices.methods == METHOD_CHOICES
    assert result.attempt.choices.language == "en"
    actual = read_meta(activity_cfg)
    assert actual[repo.ACTIVITIES_META_KEY] == "bounty_hunting,sell_mined_resources"
    assert actual[repo.MINING_METHODS_META_KEY] == "laser,planetary"
    assert actual["seed:installed"] == "SYNTHETIC retained" and actual["ui:welcomed"] == __version__
    assert sql.count("BEGIN IMMEDIATE") == sql.count("COMMIT") == 1
    assert sql.index("BEGIN IMMEDIATE") < next(
        i for i, statement in enumerate(sql) if "ui:activities" in statement and "INSERT" in statement
    )
    assert writes.index((repo.MINING_METHODS_META_KEY, "laser,planetary")) < writes.index(("ui:welcomed", __version__))


def test_explicit_nonmining_choices_do_not_write_inactive_methods(activity_cfg, monkeypatch):
    create(activity_cfg, [(repo.MINING_METHODS_META_KEY, "unknown raw retained")])
    monkeypatch.setattr(repo, "set_mining_methods", lambda *_: pytest.fail("Inactive methods were written"))
    assert save(activity_cfg, frozenset({HUNTING}), None).state == "saved"
    assert read_meta(activity_cfg)[repo.MINING_METHODS_META_KEY] == "unknown raw retained"


@pytest.mark.parametrize("key", [repo.ACTIVITIES_META_KEY, repo.MINING_METHODS_META_KEY])
@pytest.mark.parametrize("explicit", [False, True])
def test_each_preference_alone_requires_reconfirmation_and_none_keeps_the_reconfirmed_raw(activity_cfg, key, explicit):
    create(activity_cfg, [(key, "old raw")])
    baseline = flow.read_choice_snapshot(activity_cfg, context(activity_cfg), stopped=NEVER)
    with closing(db.connect(activity_cfg.db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, key, "concurrent raw <&>")
        conn.execute("COMMIT")
    activities, methods = (ACTIVITIES, METHOD_CHOICES) if explicit else (None, None)
    refused = save(activity_cfg, activities, methods, baseline=baseline)
    assert refused.state == "safe_failure" and refused.reason == "changed"
    assert read_meta(activity_cfg) == {key: "concurrent raw <&>"}
    received = save(activity_cfg, activities, methods)
    assert received.state == "saved"
    expected = {
        repo.ACTIVITIES_META_KEY: "bounty_hunting,sell_mined_resources",
        repo.MINING_METHODS_META_KEY: "laser,planetary",
    }
    assert read_meta(activity_cfg)[key] == (expected[key] if explicit else "concurrent raw <&>")


def test_a_failed_methods_write_rolls_back_the_whole_lot_and_retry_identity_includes_both_choices(
    activity_cfg, monkeypatch
):
    create(activity_cfg, [(repo.ACTIVITIES_META_KEY, HUNTING), (repo.MINING_METHODS_META_KEY, "core")])
    before, original = read_meta(activity_cfg), repo.set_mining_methods

    def fail(*_args):
        raise sqlite3.OperationalError("PRIVATE write failure")

    monkeypatch.setattr(repo, "set_mining_methods", fail)
    failed = save(activity_cfg, ACTIVITIES, METHOD_CHOICES)
    assert failed.state == "safe_failure" and failed.rollback_state == "confirmed"
    assert failed.attempt.choices.activities == ACTIVITIES and failed.attempt.choices.methods == METHOD_CHOICES
    assert read_meta(activity_cfg) == before and "PRIVATE" not in failed.reason
    monkeypatch.setattr(repo, "set_mining_methods", original)
    for activities, methods in ((frozenset({MINING}), METHOD_CHOICES), (ACTIVITIES, frozenset({"core"}))):
        refused = save(activity_cfg, activities, methods, retry=failed.attempt)
        assert refused.state == "safe_failure" and refused.reason == "changed" and read_meta(activity_cfg) == before
    received = save(activity_cfg, ACTIVITIES, METHOD_CHOICES, retry=failed.attempt)
    assert received.state == "saved" and received.attempt.now == NOW


def test_existing_repo_parser_and_engine_writers_keep_their_semantics_and_one_serializer(activity_cfg, monkeypatch):
    create(activity_cfg)
    with closing(db.connect(activity_cfg.db_path)) as conn:
        for raw in (None, "", ",,", "bounty_hunting,bounty_hunting", "unknown, bounty_hunting"):
            if raw is None:
                repo.delete_meta(conn, repo.ACTIVITIES_META_KEY)
            else:
                repo.set_meta(conn, repo.ACTIVITIES_META_KEY, raw)
            expected = (
                candidates.DEFAULT_ACTIVITIES if raw is None else frozenset(part for part in raw.split(",") if part)
            )
            assert repo.parse_activities(raw, candidates.DEFAULT_ACTIVITIES) == expected
            assert repo.chosen_activities(conn, candidates.DEFAULT_ACTIVITIES) == expected
    calls, original = [], repo.set_mining_methods

    def observed(conn, methods):
        calls.append(frozenset(methods))
        return original(conn, methods)

    monkeypatch.setattr(repo, "set_mining_methods", observed)
    engine = engine_module.AppEngine(activity_cfg, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine._request_safely = lambda *_args, **_kwargs: None
    engine.set_mining_methods({"laser", "abrasion"})
    engine.set_profile(methods={"core", "planetary"})
    assert calls == [frozenset({"laser", "abrasion"}), frozenset({"core", "planetary"})]
    assert read_meta(activity_cfg)[repo.MINING_METHODS_META_KEY] == "core,planetary"
    assert tuple(METHODS) == ("laser", "abrasion", "subsurface", "core", "planetary")
