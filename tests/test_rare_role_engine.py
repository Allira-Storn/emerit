# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional role source separates reusable content from monotone admission."""

from dataclasses import replace

import pytest

from emerit import fleet, rare_ship_plan, ship_roles
from emerit.app import engine as engine_module
from emerit.storage import db
from tests.test_rare_circuit_reader import _prepare, _read
from tests.test_rare_role_reader import document
from tests.test_ship_roles_engine import _store
from tests.test_ship_roles_engine import owner as owner


def test_source_defaults_to_session_and_role_pending_has_no_reusable_key(owner):
    engine, _settings, _requests = _prepare(owner)
    assert engine.rare_plan_source == "session"
    before, semantic = engine.rare_circuit_context_stamp, engine.rare_circuit_semantic_key
    result = _read(engine)
    assert result["source_mode"] == "session" and result["semantic_key"] == semantic
    engine.select_rare_plan_source("role")
    assert engine.rare_circuit_semantic_key is None
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        _read(engine)
    engine.select_rare_plan_source("session")
    assert engine.rare_circuit_semantic_key == semantic and engine.rare_circuit_context_stamp != before
    assert engine.estimate_ship_stamp[0] is None


def test_role_future_uses_the_same_reader_but_no_physical_session_cargo(owner):
    engine, _settings, _requests = _prepare(owner)
    physical = engine.activity_snapshot()
    _store(engine, document())
    engine.select_rare_plan_source("role")
    result = _read(engine)
    assert result["source_mode"] == "role" and result["fleet"] is None
    assert result["semantic_key"] == engine.rare_circuit_semantic_key
    assert result["database_generation"] == engine._role_database_revision
    circuit = result["plan"]["proposals"][0]["circuit"]
    assert circuit["quantity"] == 30 and circuit["source_context"]["selection_key"] is None
    assert circuit["limits"]["future_purchase_budget"] == 180
    assert [leg["cargo_load"] for leg in circuit["legs"]] == [None, None]
    assert engine.activity_snapshot() == physical


def test_invalid_or_absent_book_is_an_explicit_role_refusal_not_session_fallback(owner):
    engine, _settings, _requests = _prepare(owner)
    engine._job_role_context()
    engine.select_rare_plan_source("role")
    result = _read(engine)
    assert result["plan"]["status"] == "unavailable" and result["fleet"] is None
    assert result["plan"]["source_context"]["source_kind"] == "role"
    assert engine.rare_circuit_semantic_key is not None
    engine.select_rare_plan_source("session")
    assert _read(engine)["plan"]["proposals"][0]["quantity"] == 3


def test_semantics_ignore_other_roles_ship_choice_and_unreceived_cargo_but_admission_closes_pending(owner):
    engine, _settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    before, semantic = engine.rare_circuit_context_stamp, engine.rare_circuit_semantic_key
    first = document()
    mining = ship_roles.RoleConfig(
        "laser_mining", "custom", overrides=(("capacity", ship_roles.EvidenceValue(900, "user", "t")),)
    )
    changed = replace(first, roles=tuple(mining if role.role == mining.role else role for role in first.roles))
    _store(engine, changed)
    assert engine.rare_circuit_semantic_key == semantic
    assert engine.rare_circuit_context_stamp != before
    engine.select_estimate_ship(("other", "scope", 7, "save"))
    assert engine.rare_circuit_semantic_key == semantic
    stable = engine.rare_circuit_context_stamp
    engine._role_inputs_changed("synthetic pending")
    assert engine.rare_circuit_semantic_key is None and engine.rare_circuit_context_stamp != stable
    engine._job_role_context()
    assert engine.rare_circuit_semantic_key == semantic
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        engine.rare_circuit_plan(1, request=("old",), context_stamp=before)


def test_all_public_getters_are_ram_only_and_same_mode_has_no_effect(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    before = engine.rare_circuit_context_stamp
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("RAM getter opened SQLite"))
    monkeypatch.setattr(engine, "clock", lambda: pytest.fail("RAM getter read clock"))
    assert engine.rare_plan_source == "role" and engine.rare_circuit_semantic_key is not None
    engine.select_rare_plan_source("role")
    assert engine.rare_circuit_context_stamp == before
    with pytest.raises(ValueError):
        engine.select_rare_plan_source("current")


def test_role_worker_refuses_queued_source_change_and_real_writer_after_release(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    original = rare_ship_plan.load

    def commit(conn, *args, **kwargs):
        result = original(conn, *args, **kwargs)
        writer = db.connect(settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE market_observations SET sell_price=501 WHERE market_id=10")
            writer.execute("COMMIT")
        finally:
            writer.close()
        return result

    monkeypatch.setattr(rare_ship_plan, "load", commit)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="evidence changed"):
        _read(engine)


def test_unannounced_committed_role_change_is_refused_against_the_ram_receipt(owner):
    from emerit import ship_role_reader
    from emerit.storage import repo

    engine, settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    conn = db.connect(settings.db_path)
    try:
        repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document(capacity=9, reserves=1)))
    finally:
        conn.close()
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="differs from receipt"):
        _read(engine)
    assert engine.rare_circuit_semantic_key is None


def test_invalid_book_in_role_mode_keeps_role_provenance_and_does_not_read_session_fleet(owner, monkeypatch):
    from emerit import ship_role_reader
    from emerit.storage import repo

    engine, settings, _requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        repo.set_meta(conn, ship_role_reader.META_KEY, "{bad")
    finally:
        conn.close()
    engine._job_role_context()
    engine.select_rare_plan_source("role")
    monkeypatch.setattr(fleet, "load", lambda *_args, **_kwargs: pytest.fail("Refused role loaded session fleet"))
    result = _read(engine)
    assert result["source_mode"] == "role" and result["fleet"] is None
    assert "role_document_unavailable" in result["plan"]["reasons"]
    assert result["plan"]["source_context"]["source_kind"] == "role"


def test_codec_valid_rejected_budget_is_a_ram_safe_refusal_with_original_units(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    original = document()
    rare = next(role for role in original.roles if role.role == "long_range_cargo")
    changed = replace(
        rare,
        overrides=tuple(
            (name, replace(proof, unit="kg")) if name == "capacity" else (name, proof) for name, proof in rare.overrides
        ),
    )
    source = replace(original, roles=tuple(changed if role.role == rare.role else role for role in original.roles))
    _store(engine, source)
    engine.select_rare_plan_source("role")
    with monkeypatch.context() as guard:
        guard.setattr(engine, "_read", lambda: pytest.fail("Refusal getter opened SQLite"))
        guard.setattr(engine, "clock", lambda: pytest.fail("Refusal getter read clock"))
        assert engine.rare_circuit_semantic_key is not None and engine.rare_circuit_context_stamp
    result = _read(engine)
    assert result["plan"]["status"] == "unavailable" and result["fleet"] is None
    budget = result["plan"]["source_context"]["future_budget"]
    assert budget["capacity"]["value"] is None
    assert budget["rejected_budget_evidence"][0][1]["unit"] == "kg"


@pytest.mark.parametrize("mode", ["follow_latest", "pinned"])
def test_native_role_uses_its_own_identity_reference_and_observed_maximum(owner, mode):
    engine, settings, _requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        selected = fleet.load(conn, engine.rules, engine.clock())["selected"]
    finally:
        conn.close()
    config = ship_roles.RoleConfig(
        "long_range_cargo",
        mode,
        selected["selection_key"],
        ship_roles.LoadoutReference(**selected["loadout_ref"]) if mode == "pinned" else None,
        overrides=(("reserves", ship_roles.EvidenceValue(2, "user", "t")),),
    )
    original = document()
    role_doc = replace(original, roles=tuple(config if role.role == config.role else role for role in original.roles))
    _store(engine, role_doc)
    engine.select_rare_plan_source("role")
    circuit = _read(engine)["plan"]["proposals"][0]["circuit"]
    context = circuit["source_context"]
    assert tuple(context["selection_key"]) == selected["selection_key"]
    assert context["reference_maximum_range"] == selected["maximum_jump_range"]
    assert context["future_budget"]["capacity"]["origin"] == "observed"
    assert context["future_budget"]["reserves"]["origin"] == "user"
    assert circuit["quantity"] == 18 and context["retained_cargo"] is None
