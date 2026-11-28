# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep mineral input receipts distinct from coherent enriched observations."""

import inspect
from dataclasses import replace
from threading import Event

import pytest

from emerit import fleet, mineral_search, ship_roles
from emerit.app import engine as engine_module
from emerit.storage import db, repo
from tests.test_fleet import add, base, outfit
from tests.test_mineral_search_reader import setup_system
from tests.test_ship_roles_engine import NOW, _result, _store
from tests.test_ship_roles_engine import owner as owner

REQUEST = mineral_search.Request("Center", 10, "platinum")


def _facts(settings, *, equipment=False, vehicle=None):
    conn = db.connect(settings.db_path)
    try:
        events = []
        conn.execute("BEGIN IMMEDIATE")
        setup_system(conn, 1, "Center")
        if equipment:
            repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "72")
            repo.set_meta(conn, repo.SHIP_META_KEY, "python")
            repo.set_meta(conn, repo.TOOLS_META_KEY, "synthetic-tools")
            events = [("Loadout", outfit())]
            if vehicle is not None:
                events.append(("LaunchSRV", {"SRVType": vehicle}))
        conn.execute("COMMIT")
        if events:
            add(conn, events, start=100)
    finally:
        conn.close()


@pytest.mark.parametrize("equipment", [False, True])
def test_real_worker_admits_enrichment_without_losing_observed_metadata(owner, equipment):
    engine, settings, requests = owner
    vehicle = sorted(engine.rules.rhino.vehicles)[0]
    _facts(settings, equipment=equipment, vehicle=vehicle)
    engine._job_role_context()
    before_requests = tuple(requests)
    context = engine.mineral_search_context()
    result = engine.search_mineral(REQUEST, context)
    assert result.input_context_key == context.key
    assert result.input_document_status == "absent"
    assert result.context.key != context.key
    assert result.context.rig_limit == engine.rules.rhino.max_rigs
    assert result.leads and result.leads[0].site.system == "Center"
    assert engine.mineral_result_current(result)
    if equipment:
        assert result.context.capacity == 72 and result.context.capacity_source == "loadout"
        assert result.context.tools == "synthetic-tools" and result.context.ship == "python"
        assert result.context.loadout_at and result.context.vehicle_at
        assert result.context.vehicle == vehicle
    else:
        assert result.context.capacity is None and result.context.vehicle is None
    assert tuple(requests) == before_requests


def test_native_legacy_result_is_retired_after_receiving_the_same_scalars(owner, monkeypatch):
    engine, settings, _requests = owner
    _facts(settings)
    engine._job_role_context()
    context = engine.mineral_search_context()
    result = engine.search_mineral(REQUEST, context)
    engine._role_inputs_changed("synthetic physical receipt")
    assert not engine.mineral_result_current(result)
    engine._job_role_context()
    assert engine.mineral_search_context().key == context.key
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("Admission opened SQLite"))
    assert not engine.mineral_result_current(result)


def test_native_pinned_result_survives_an_irrelevant_committed_loadout(owner):
    engine, settings, _requests = owner
    _facts(settings)
    conn = db.connect(settings.db_path)
    try:
        add(conn, base())
        native = fleet.load(conn, engine.rules, NOW)["selected"]
    finally:
        conn.close()
    reference = ship_roles.LoadoutReference(**native["loadout_ref"])
    document = ship_roles.convert_legacy()
    document = replace(
        document,
        roles=tuple(
            ship_roles.RoleConfig(role.role, "pinned", native["selection_key"], reference)
            if role.role in ("laser_mining", "planetary_mining")
            else role
            for role in document.roles
        ),
    )
    _store(engine, document)
    context = engine.mineral_search_context()
    result = engine.search_mineral(REQUEST, context)
    assert result.input_document_status == "valid" and engine.mineral_result_current(result)
    conn = db.connect(settings.db_path)
    try:
        rows = add(conn, [("Loadout", outfit(capacity=160))], start=200, line_start=3)
    finally:
        conn.close()
    engine._on_fleet_committed(rows)
    assert not engine.mineral_result_current(result)
    engine._job_role_context()
    assert result.role_generation != engine._role_input_revision
    assert engine.mineral_search_context().key == context.key
    assert engine.mineral_result_current(result)


@pytest.mark.parametrize(
    ("key", "status"),
    [
        (None, "absent"),
        ("current", None),
        ("", "absent"),
        (12, "absent"),
        ("current", "future"),
        ("current", "valid"),
        ("wrong", "absent"),
    ],
)
def test_partial_unknown_or_mismatched_native_receipt_is_refused(owner, key, status):
    engine, _settings, _requests = owner
    engine._job_role_context()
    original = _result(engine)
    assert engine.mineral_result_current(original)
    key = original.context.key if key == "current" else key
    receipt = replace(original, input_context_key=key, input_document_status=status)
    assert not engine.mineral_result_current(receipt)


def test_result_preserves_its_nine_positional_fields(owner):
    engine, _settings, _requests = owner
    engine._job_role_context()
    result = _result(engine)
    fields = (
        "request",
        "context",
        "comparable",
        "leads",
        "rejected",
        "system_count",
        "received_at",
        "data_key",
        "role_generation",
    )
    assert mineral_search.Result.__match_args__ == fields
    values = tuple(getattr(result, name) for name in fields)
    assert mineral_search.Result(*values) == result
    with pytest.raises(TypeError):
        mineral_search.Result(*values, "extra positional input")
    signature = inspect.signature(mineral_search.Result)
    for name in ("input_context_key", "input_document_status"):
        assert signature.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY


def test_choices_and_physical_facts_share_one_snapshot_despite_an_external_public_commit(owner, monkeypatch):
    engine, settings, _requests = owner
    _facts(settings, equipment=True)
    engine._job_role_context()
    context = engine.mineral_search_context()
    original = engine_module.mineral_search_reader.read

    def commit_before_facts(conn, *args, **kwargs):
        assert conn.in_transaction
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, repo.CARGO_CAPACITY_META_KEY, "144")
            other.execute("UPDATE body_rings SET source = 'later-public-commit'")
            other.execute("COMMIT")
        finally:
            other.close()
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(engine_module.mineral_search_reader, "read", commit_before_facts)
    result = engine.search_mineral(REQUEST, context)
    assert result.context.capacity == 72
    assert result.leads[0].site.source == "synthetic"
    assert engine.mineral_result_current(result)
    conn = db.connect(settings.db_path)
    try:
        assert repo.get_meta(conn, repo.CARGO_CAPACITY_META_KEY) == "144"
        assert conn.execute("SELECT source FROM body_rings").fetchone()[0] == "later-public-commit"
    finally:
        conn.close()


def test_external_legacy_choice_change_is_refused_after_the_snapshot_is_released(owner, monkeypatch):
    engine, settings, _requests = owner
    _facts(settings)
    engine._job_role_context()
    context = engine.mineral_search_context()
    original = engine_module.mineral_search_reader.read

    def change_choices(conn, *args, **kwargs):
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, repo.MINING_CAPACITY_META_KEY, "64")
            other.execute("COMMIT")
        finally:
            other.close()
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(engine_module.mineral_search_reader, "read", change_choices)
    with pytest.raises(mineral_search.SearchFailure, match="settings_changed"):
        engine.search_mineral(REQUEST, context)
    assert engine.role_snapshot() is None


@pytest.mark.parametrize("mode", ["cancel", "exception"])
def test_reader_failure_releases_both_read_snapshots_before_closing(owner, monkeypatch, mode):
    engine, settings, _requests = owner
    _facts(settings)
    engine._job_role_context()
    context = engine.mineral_search_context()
    original = engine._read
    closed_transactions = []

    class Connection:
        def __init__(self):
            self.connection = original()

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def close(self):
            closed_transactions.append(self.connection.in_transaction)
            self.connection.close()

    monkeypatch.setattr(engine, "_read", Connection)
    cancel = Event()
    reason = "cancelled" if mode == "cancel" else "synthetic_failure"
    if mode == "cancel":
        cancel.set()
    else:

        def fail(*_args, **_kwargs):
            raise mineral_search.SearchFailure(reason)

        monkeypatch.setattr(engine_module.mineral_search_reader, "read", fail)
    with pytest.raises(mineral_search.SearchFailure, match=reason):
        engine.search_mineral(REQUEST, context, cancel=cancel)
    assert closed_transactions == [False]
