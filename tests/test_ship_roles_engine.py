# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Durable role receipts, delayed workers and the legacy committed boundary."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import pytest

from emerit import mineral_search, ship_role_reader, ship_roles
from emerit.app import engine as engine_module
from emerit.collector import prepare_database
from emerit.storage import db, repo
from tests.test_fleet import add, base, outfit

NOW = datetime(2026, 9, 14, 22, tzinfo=UTC)


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture
def owner(settings, monkeypatch):
    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    assert Path(engine_module.__file__).resolve() == Path(__file__).resolve().parents[1] / "src/emerit/app/engine.py"
    from emerit import collector
    from emerit.app import live as live_module

    for module in (collector, engine_module, live_module):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    prepare_database(settings)
    engine = engine_module.AppEngine(
        settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW, background_writes=True
    )
    requests = []
    monkeypatch.setattr(engine, "_request_safely", lambda *args: requests.append(args))
    try:
        yield engine, settings, requests
    finally:
        engine.stop()


def _store(engine, document):
    engine._write(
        "synthetic roles",
        lambda conn: repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document)),
        lambda: engine._role_inputs_changed("synthetic"),
    ).result(5)
    engine._job_role_context()


def _result(engine):
    return mineral_search.Result(
        mineral_search.Request("Synthetic", 10, "iridium"),
        engine.mineral_search_context(),
        (),
        (),
        (),
        0,
        NOW.isoformat(),
        "synthetic",
        engine._role_input_revision,
    )


def test_first_read_does_not_write_and_ram_context_never_reads_a_database(owner, monkeypatch):
    engine, settings, _requests = owner
    with pytest.raises(mineral_search.SearchFailure, match="roles_pending"):
        engine.mineral_search_context()
    engine._job_role_context()
    assert engine.role_snapshot().document.status == "absent"
    editor = engine.role_editor_context()
    assert editor["status"] == "absent" and editor["expected"] is None
    conn = db.connect(settings.db_path)
    try:
        assert repo.get_meta(conn, ship_role_reader.META_KEY) is None
    finally:
        conn.close()
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("RAM access opened SQLite"))
    assert engine.role_context_stamp()[0] == "received"
    assert engine.mineral_search_context().methods == settings.mining_methods
    assert engine.role_snapshot().document.status == "absent"


def test_shared_profile_stays_old_until_the_whole_transaction_commits(owner):
    engine, settings, requests = owner
    engine._job_role_context()
    old_methods = engine.mining_methods
    old_pad = engine.settings.required_pad
    entered, release = Event(), Event()

    def block(_conn):
        entered.set()
        assert release.wait(5)

    blocker = engine._writes.submit("synthetic blocker", block)
    assert entered.wait(3)
    try:
        result = engine.set_profile(
            methods={"core"},
            capacity=64,
            pad="L" if old_pad != "L" else "M",
            ship_roles_document=ship_roles.convert_legacy(),
            ship_roles_expected=None,
        )
        assert not result["handle"].done.is_set()
        assert engine.mining_methods == old_methods and engine.settings.required_pad == old_pad
        assert engine.mining_capacity is None and engine.role_snapshot().document.status == "absent"
        conn = db.connect(settings.db_path)
        try:
            assert repo.get_meta(conn, ship_role_reader.META_KEY) is None
        finally:
            conn.close()
    finally:
        release.set()
    blocker.result(5)
    result["handle"].result(5)
    assert result["handle"].committed and engine.mining_capacity == 64 and engine.mining_methods == {"core"}
    assert engine.role_snapshot() is None
    engine._job_role_context()
    assert engine.role_snapshot().document.status == "valid"
    assert any(request[0] == "role_context" for request in requests)


def test_stale_roles_refuse_global_edits_and_invalid_raw_survives_global_only_apply(owner):
    engine, settings, _requests = owner
    document = ship_roles.convert_legacy()
    _store(engine, document)
    raw = ship_roles.dump_roles(document)
    old_pad = engine.settings.required_pad
    result = engine.set_profile(
        pad="L" if old_pad != "L" else "M", ship_roles_document=document, ship_roles_expected=None
    )
    with pytest.raises(ValueError):
        result["handle"].result(5)
    assert not result["handle"].committed and engine.settings.required_pad == old_pad
    engine._write("synthetic invalid", lambda conn: repo.set_meta(conn, ship_role_reader.META_KEY, "{invalid")).result(
        5
    )
    result = engine.set_profile(capacity=48)
    result["handle"].result(5)
    conn = db.connect(settings.db_path)
    try:
        assert repo.get_meta(conn, ship_role_reader.META_KEY) == "{invalid" != raw
        assert repo.get_meta(conn, repo.MINING_CAPACITY_META_KEY) == "48"
    finally:
        conn.close()


def test_pending_legacy_ui_memory_does_not_leak_into_the_received_book(owner):
    engine, _settings, _requests = owner
    engine._job_role_context()
    original = engine.mineral_search_context()
    # The older individual setters mutate RAM early. The new book must ignore it.
    engine.mining_methods = frozenset({"core"})
    engine.mining_capacity = 999
    engine._job_role_context()
    assert engine.mineral_search_context().key == original.key
    engine.set_profile(capacity=32)["handle"].result(5)
    assert engine.role_snapshot() is None
    engine._job_role_context()
    assert engine.mineral_search_context().capacity == 32


def test_delayed_reader_cannot_publish_across_a_new_committed_generation(owner, monkeypatch):
    engine, _settings, _requests = owner
    engine._job_role_context()
    original = ship_role_reader.load
    fired = []

    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        if not fired:
            fired.append(True)
            engine._role_inputs_changed("new synthetic receipt")
        return result

    monkeypatch.setattr(ship_role_reader, "load", delayed)
    engine._job_role_context()
    assert engine.role_snapshot() is None
    engine._job_role_context()
    assert engine.role_snapshot().document.status == "absent"


def test_pin_survives_an_irrelevant_loadout_but_a_changed_mining_role_rejects_old_result(owner):
    engine, settings, _requests = owner
    conn = db.connect(settings.db_path)
    add(conn, base())
    from emerit import fleet

    native = fleet.load(conn, engine.rules, NOW)["selected"]
    pin = ship_roles.RoleConfig(
        "laser_mining", "pinned", native["selection_key"], ship_roles.LoadoutReference(**native["loadout_ref"])
    )
    document = ship_roles.convert_legacy()
    document = replace(document, roles=tuple(pin if role.role == pin.role else role for role in document.roles))
    conn.close()
    _store(engine, document)
    received = _result(engine)
    assert engine.mineral_result_current(received)
    conn = db.connect(settings.db_path)
    rows = add(conn, [("Loadout", outfit(capacity=160))], start=10, line_start=3)
    conn.close()
    engine._on_fleet_committed(rows)
    assert not engine.mineral_result_current(received)
    engine._job_role_context()
    # The other automatic mining role changed, so the combined search is correctly retired.
    assert not engine.mineral_result_current(received)
    both_pinned = replace(
        document,
        roles=tuple(
            replace(pin, role="planetary_mining") if role.role == "planetary_mining" else role
            for role in document.roles
        ),
    )
    _store(engine, both_pinned)
    received = _result(engine)
    conn = db.connect(settings.db_path)
    rows = add(conn, [("Loadout", outfit(capacity=240))], start=20, line_start=4)
    conn.close()
    engine._on_fleet_committed(rows)
    assert not engine.mineral_result_current(received)
    engine._job_role_context()
    assert engine.mineral_result_current(received)
    with engine._role_lock:
        engine._role_database_revision += 1
    assert not engine.mineral_result_current(received)


def _external_roles(settings, document):
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document))
        conn.execute("COMMIT")
    finally:
        conn.close()


def _changed_document():
    document = ship_roles.convert_legacy()
    replacement = ship_roles.RoleConfig(
        "laser_mining",
        "custom",
        overrides=(
            ("capacity", ship_roles.EvidenceValue(64, "user", "t")),
            ("reserves", ship_roles.EvidenceValue(0, "user", "t")),
            ("methods", ship_roles.EvidenceValue(("laser",), "user")),
        ),
    )
    return replace(
        document, roles=tuple(replacement if role.role == replacement.role else role for role in document.roles)
    )


@pytest.mark.parametrize("mode", ["before_read", "during_calculation"])
def test_external_writer_cannot_mix_old_ram_roles_and_new_ranking_inputs(owner, monkeypatch, mode):
    engine, settings, _requests = owner
    engine._job_role_context()
    changed = _changed_document()
    if mode == "before_read":
        _external_roles(settings, changed)

    def calculate(*_args, **_kwargs):
        assert mode == "during_calculation", "Stale RAM must be refused before calculating"
        _external_roles(settings, changed)
        return []

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", calculate)
    with pytest.raises(engine_module.RoleContextChanged):
        engine._job_candidates()
    conn = db.connect(settings.db_path)
    try:
        assert repo.latest_candidate_run(conn) is None
    finally:
        conn.close()


@pytest.mark.parametrize("changed_roles", [True, False])
def test_store_transaction_rechecks_external_roles_but_accepts_unrelated_public_observations(
    owner, monkeypatch, caplog, changed_roles
):
    import logging

    from emerit.app import ranking_diagnostics

    caplog.set_level(logging.INFO, logger=ranking_diagnostics.log.name)
    engine, settings, _requests = owner
    engine._job_role_context()
    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", lambda *_args, **_kwargs: [])
    original = engine_module.candidate_engine.store_received
    reached = []

    def store(*args, **kwargs):
        reached.append(True)
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            if changed_roles:
                repo.set_meta(other, ship_role_reader.META_KEY, ship_roles.dump_roles(_changed_document()))
            else:
                repo.upsert_system(other, 8181, "Public synthetic observation", 0.0, 1.0, 2.0, NOW.isoformat())
            other.execute("COMMIT")
        finally:
            other.close()
        return original(*args, **kwargs)

    monkeypatch.setattr(engine_module.candidate_engine, "store_received", store)
    engine._job_candidates()
    assert reached == [True]
    conn = db.connect(settings.db_path)
    try:
        received = repo.latest_candidate_run(conn)
        assert (received is None) is changed_roles
        if received is not None:
            assert engine.last_candidates["total"] == 0
            lines = [record.getMessage() for record in caplog.records if record.name == ranking_diagnostics.log.name]
            assert any("phase=pre_store other_commit_seen=False" in line for line in lines)
            assert any("calculation_admission" in line and "freshness=dated" in line for line in lines)
    finally:
        conn.close()


def test_external_roles_are_refused_before_a_system_guide_can_use_old_ram(owner, monkeypatch):
    engine, settings, _requests = owner
    engine._job_role_context()
    _external_roles(settings, _changed_document())
    monkeypatch.setattr(engine_module.views, "guide_view", lambda *_args, **_kwargs: pytest.fail("Old guide used"))
    with pytest.raises(engine_module.RoleContextChanged):
        engine.guide(8181, "Synthetic", allow_enrichment=False)


def test_mineral_worker_refuses_a_role_changed_without_local_notification(owner, monkeypatch):
    engine, settings, _requests = owner
    engine._job_role_context()
    context = engine.mineral_search_context()

    def calculate(_conn, request, received_context, _rules, **_kwargs):
        _external_roles(settings, _changed_document())
        return mineral_search.Result(request, received_context, (), (), (), 0, NOW.isoformat(), "synthetic")

    monkeypatch.setattr(engine_module.mineral_search_reader, "read", calculate)
    with pytest.raises(mineral_search.SearchFailure, match="settings_changed"):
        engine.search_mineral(mineral_search.Request("Synthetic", 10, "iridium"), context)


def test_future_rare_role_does_not_invalidate_the_four_current_consumers(owner):
    engine, settings, _requests = owner
    document = ship_roles.convert_legacy()
    _store(engine, document)
    stamp = engine.role_context_stamp()
    result = _result(engine)
    rare = ship_roles.RoleConfig(
        "long_range_cargo", "custom", overrides=(("capacity", ship_roles.EvidenceValue(100, "user", "t")),)
    )
    changed = replace(document, roles=tuple(rare if role.role == rare.role else role for role in document.roles))
    _external_roles(settings, changed)
    conn = engine._read()
    try:
        inputs = engine._worker_role_inputs(conn)
        engine._admit_worker_roles(conn, inputs)
    finally:
        conn.close()
    engine._job_role_context()
    assert engine.role_context_stamp() == stamp and engine.mineral_result_current(result)


def test_empty_ranking_still_records_the_received_role_fingerprint(owner, monkeypatch):
    engine, settings, _requests = owner
    _store(engine, _changed_document())
    expected = engine_module.candidate_engine.ranking_role_fingerprint(engine.role_snapshot())
    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", lambda *_args, **_kwargs: [])
    engine._job_candidates()
    conn = db.connect(settings.db_path)
    try:
        import json

        run = repo.latest_candidate_run(conn)
        parameters = json.loads(run["parameters"])
        assert parameters["ship_role_fingerprint"] == expected
        assert conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 0
    finally:
        conn.close()


def test_editor_receives_automatic_native_evidence_beside_the_user_override(owner):
    engine, settings, _requests = owner
    conn = db.connect(settings.db_path)
    try:
        add(conn, base())
        from emerit import fleet

        selected = fleet.load(conn, engine.rules, NOW)["selected"]
    finally:
        conn.close()
    override = ship_roles.EvidenceValue(32, "user", "t")
    role = ship_roles.RoleConfig(
        "laser_mining",
        "pinned",
        selected["selection_key"],
        ship_roles.LoadoutReference(**selected["loadout_ref"]),
        (("capacity", override),),
    )
    document = ship_roles.convert_legacy()
    document = replace(document, roles=tuple(role if old.role == role.role else old for old in document.roles))
    _store(engine, document)
    context = engine.role_editor_context()
    declared = context["resolved"]["laser_mining"]
    automatic = context["automatic"]["laser_mining"]
    assert declared.field("capacity").value == 32 and declared.field("capacity").origin == "user"
    assert automatic.field("capacity").value == 72 and automatic.field("capacity").origin == "observed"
    assert automatic.field("capacity").reference.source_key == declared.reference.source_key
