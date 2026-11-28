# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Role ownership across real synthetic native observations and local documents."""

from dataclasses import asdict, replace
from datetime import timedelta

import pytest

from emerit import fleet, ship_role_reader, ship_roles
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.test_fleet import NOW, add, base, outfit, read

MOMENT = NOW + timedelta(hours=2)


def _store(conn, document):
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document))
    conn.execute("COMMIT")


def _roles(document, **changes):
    return replace(document, roles=tuple(changes.get(role.role, role) for role in document.roles))


@pytest.mark.parametrize("receipt", ("ship_id", "stored_model", "unknown_hold"))
def test_partial_native_inventory_preserves_separate_history_until_a_hull_has_its_own_hold(conn, settings, receipt):
    records = [("LoadGame", {"ShipID": 23}), ("GameModeChange", {"GameMode": "Operation"}), ("Loadout", outfit(23))]
    if receipt == "stored_model":
        records.append(("StoredShips", {"ShipsHere": [{"ShipID": 23, "ShipType": "anacondamkii"}], "ShipsRemote": []}))
    if receipt == "unknown_hold":
        loadout = outfit(23)
        del loadout["CargoCapacity"]
        records.extend([("GameModeChange", {"GameMode": "MainGame"}), ("Loadout", loadout)])
    add(conn, records)
    rules = load_rules()
    absent, native = ship_role_reader.load_with_fleet(conn, settings, rules, MOMENT)
    assert native["ship_count"] == 1 and not absent.fleet_assignments and not absent.fleet_mining
    document = ship_roles.convert_legacy(mining_capacity=80, methods=("laser",), pad="M")
    _store(conn, document)
    partial = ship_role_reader.load(conn, settings, rules, MOMENT)
    assert not partial.fleet_assignments and not partial.fleet_mining
    role = partial.context("ring_mining")
    assert role.role.ship_key is None and ship_role_reader.effective_capacity(role) == 80
    add(
        conn,
        [("GameModeChange", {"GameMode": "MainGame"}), ("Loadout", outfit(12, capacity=62))],
        start=10,
        line_start=10,
    )
    comparison = ship_role_reader.load(conn, settings, rules, MOMENT)
    assert "ring_mining" in comparison.fleet_assignments
    options = {c.role.ship_key[2]: ship_role_reader.effective_capacity(c) for c in comparison.fleet_mining}
    assert options[12] == 62
    if receipt != "ship_id":
        assert 23 in options and options[23] is None


def test_rare_assignment_only_reads_its_own_native_reference(conn, settings, monkeypatch):
    from emerit import rare_role_context

    add(conn, base() + [("Loadout", outfit(2, capacity=144))])
    rules = load_rules()
    native = fleet.load(conn, rules, MOMENT)
    first, second = sorted(ship["key"] for ship in native["ships"])
    no_role = ship_role_reader.load(conn, settings, rules, MOMENT, rare_goods_only=True)
    assert no_role.document.status == "absent" and not no_role.fleet_assignments
    document = _roles(
        ship_roles.convert_legacy(),
        laser_mining=ship_roles.RoleConfig("laser_mining", "follow_latest", first),
        long_range_cargo=ship_roles.RoleConfig("long_range_cargo", "follow_latest", second),
    )
    _store(conn, document)
    usual = rare_role_context.from_snapshot(ship_role_reader.load(conn, settings, rules, MOMENT))
    calls = []
    batch = fleet.load_many

    def receive(*args, **kwargs):
        calls.append(args[3])
        return batch(*args, **kwargs)

    monkeypatch.setattr(fleet, "load_many", receive)
    only_rare = ship_role_reader.load(conn, settings, rules, MOMENT, rare_goods_only=True)
    assert calls == [((second, None),)] and not only_rare.fleet_assignments
    assert only_rare.context("ring_mining") is None and only_rare.context("rare_goods").role.ship_key == second
    assert rare_role_context.from_snapshot(only_rare) == usual


def test_cargo_fits_use_their_own_holds_and_pads_for_each_assigned_role(conn, settings):
    from emerit.app.engine import AppEngine
    from tests.test_fleet_mining_options import fitted

    add(
        conn,
        base()
        + [
            fitted(2, "Mandalay", 148),
            fitted(3, "PantherMkII", 1110),
            fitted(4, "Anaconda", 0),
            ("SellShipOnRebuy", {"SellShipId": 1}),
        ],
    )
    rules = load_rules()
    first = ship_role_reader.load(conn, settings, rules, MOMENT)
    assert first.document.status == "absent"
    assert all(ctx.physical_cargo_outfit and not ctx.physical_mining_outfit for ctx in first.fleet_cargo)
    assert {
        (
            ctx.assignment,
            ctx.role.ship_key[2],
            ship_role_reader.effective_capacity(ctx),
            ship_role_reader.effective_pad(ctx),
        )
        for ctx in first.fleet_cargo
    } == {
        (activity, i, tons, pad)
        for activity in ("power_transport", "flood")
        for i, tons, pad in ((2, 148, "M"), (3, 1110, "L"))
    }
    assert {ctx.role.reference.source_key for ctx in first.fleet_for("flood")} == {
        ctx.role.reference.source_key for ctx in first.fleet_for("power_transport")
    }
    doc = ship_roles.convert_legacy(pad="L")
    bulk = next(role for role in doc.roles if role.role == "bulk_cargo")
    reserved = replace(bulk, overrides=(*bulk.overrides, ("reserves", ship_roles.EvidenceValue(14, "user", "t"))))
    doc = _roles(
        replace(doc, assignments=tuple((k, "medium_cargo" if k == "flood" else v) for k, v in doc.assignments)),
        bulk_cargo=reserved,
    )
    _store(conn, doc)
    configured = ship_role_reader.load(conn, settings, rules, MOMENT)
    assert [ctx.role.role for ctx in configured.fleet_for("flood")] == ["medium_cargo"] * 2
    assert sorted(ship_role_reader.effective_capacity(ctx) for ctx in configured.fleet_for("power_transport")) == [
        134,
        1096,
    ]
    assert sorted(ship_role_reader.effective_capacity(ctx) for ctx in configured.fleet_for("flood")) == [148, 1110]
    first_keys = AppEngine._role_fingerprints(configured, ())
    _store(conn, _roles(doc, bulk_cargo=bulk))
    updated = ship_role_reader.load(conn, settings, rules, MOMENT)
    last_keys = AppEngine._role_fingerprints(updated, ())
    assert {k for k in first_keys if first_keys[k] != last_keys[k]} == {"power_transport"}
    assert not configured.context("rare_goods").physical_cargo_outfit


@pytest.mark.parametrize("mode", ["follow_latest", "pinned"])
def test_exact_cargo_hold_and_pad_are_independent_from_the_rare_goods_circuit(conn, settings, mode):
    from tests.test_fleet_mining_options import fitted

    add(conn, base() + [fitted(2, "Mandalay", 148)])
    rules = load_rules()
    first = ship_role_reader.load(conn, settings, rules, MOMENT)
    selected = next(ctx for ctx in first.fleet_cargo if ctx.role.ship_key[2] == 2)
    doc = ship_roles.convert_legacy(pad="L")
    bulk = next(role for role in doc.roles if role.role == "bulk_cargo")
    config = replace(
        bulk,
        mode=mode,
        ship_key=selected.role.ship_key,
        loadout_reference=selected.role.reference if mode == "pinned" else None,
    )
    doc = _roles(
        replace(doc, assignments=tuple((k, "bulk_cargo" if k == "rare_goods" else v) for k, v in doc.assignments)),
        bulk_cargo=config,
    )
    _store(conn, doc)
    exact = ship_role_reader.load(conn, settings, rules, MOMENT)
    cargo = exact.context("power_transport")
    rare = exact.context("rare_goods")
    assert not exact.fleet_cargo and "power_transport" not in exact.fleet_assignments
    assert cargo.physical_cargo_outfit and cargo.role.reference.source_key == selected.role.reference.source_key
    assert (ship_role_reader.effective_pad(cargo), ship_role_reader.effective_capacity(cargo)) == ("M", 148)
    assert rare == ship_role_reader.load(conn, settings, rules, MOMENT, rare_goods_only=True).context("rare_goods")
    assert not rare.physical_cargo_outfit and ship_role_reader.effective_pad(rare) == "L"
    _store(
        conn, _roles(doc, bulk_cargo=replace(config, overrides=(("reserves", ship_roles.EvidenceValue(None, "user")),)))
    )
    unknown = ship_role_reader.load(conn, settings, rules, MOMENT).context("flood")
    assert unknown.physical_cargo_outfit and ship_role_reader.effective_capacity(unknown) is None


def test_declared_cargo_dimensions_and_a_documented_empty_fleet_are_distinct(conn, settings):
    from emerit.app.ship_role_view import role_profile
    from tests.test_fleet_mining_options import fitted

    add(conn, base()[:2] + [fitted(1, "Anaconda", 0)])
    rules = load_rules()
    empty = ship_role_reader.load(conn, settings, rules, MOMENT)
    assert "power_transport" in empty.fleet_assignments and not empty.fleet_cargo
    add(conn, [fitted(2, "Mandalay", 148)], start=20, line_start=20)
    assign = ship_roles.convert_legacy()
    _store(
        conn,
        _roles(
            assign,
            bulk_cargo=ship_roles.RoleConfig(
                "bulk_cargo", overrides=(("pad", ship_roles.EvidenceValue(None, "user")),)
            ),
        ),
    )
    declared = ship_role_reader.load(conn, settings, rules, MOMENT)
    assert not declared.fleet_cargo and "flood" not in declared.fleet_assignments
    ctx = declared.context("flood")
    assert ship_role_reader.effective_pad(ctx) is None and not ctx.physical_cargo_outfit
    assert "Configuration déclarée" in dict(role_profile(declared).by_assignment)["flood"]


def test_automatic_rare_role_uses_its_transport_and_pad_without_mining_sources(conn, settings, monkeypatch):
    from emerit import rare_role_context

    add(conn, base(2))
    _store(conn, ship_roles.convert_legacy())
    rules = load_rules()
    expected = rare_role_context.from_snapshot(ship_role_reader.load(conn, settings, rules, MOMENT))

    def forbidden(*args, **kwargs):
        pytest.fail("the rare circuit requested an unrelated mining source")

    monkeypatch.setattr(fleet, "load", forbidden)
    monkeypatch.setattr(ship_role_reader, "committed_profile", forbidden)
    monkeypatch.setattr(ship_role_reader, "_legacy_vehicle", forbidden)
    monkeypatch.setattr(repo, "mining_capacity", forbidden)
    projected = rare_role_context.from_snapshot(
        ship_role_reader.load(conn, settings, rules, MOMENT, rare_goods_only=True)
    )
    assert projected == expected and projected.planning.nominal_capacity == 72


def test_absent_document_keeps_the_legacy_path_without_a_fleet_read_or_write(conn, settings):
    statements = []
    conn.set_trace_callback(statements.append)
    result = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    conn.set_trace_callback(None)
    assert result.document.status == "absent" and result.context("ring_mining") is None
    assert not any("journal_events" in sql or "INSERT" in sql or "UPDATE" in sql for sql in statements)


def test_latest_and_pinned_for_the_same_ship_never_share_the_wrong_outfit(conn, settings):
    add(conn, base())
    original = read(conn)["selected"]
    key = original["selection_key"]
    reference = ship_roles.LoadoutReference(**original["loadout_ref"])
    add(conn, [("Loadout", outfit(capacity=160)), ("Loadout", outfit(2, capacity=240))], start=10, line_start=3)
    reserve = (("reserves", ship_roles.EvidenceValue(0, "user", "t")),)
    document = _roles(
        ship_roles.convert_legacy(),
        laser_mining=ship_roles.RoleConfig("laser_mining", "follow_latest", key, overrides=reserve),
        planetary_mining=ship_roles.RoleConfig("planetary_mining", "pinned", key, reference, reserve),
    )
    _store(conn, document)
    statements = []
    conn.set_trace_callback(statements.append)
    result = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    conn.set_trace_callback(None)
    laser = result.context("ring_mining").role
    ground = result.context("planetary_mining").role
    assert laser.field("capacity").value == 160 and laser.field("useful_capacity").value == 160
    assert ground.field("capacity").value == 72 and ground.field("useful_capacity").value == 72
    assert laser.reference.sha256 != ground.reference.sha256
    assert sum("SELECT value FROM meta WHERE key='fleet:dataset_id'" in sql for sql in statements) == 1
    assert ground.ship_key == laser.ship_key == key


def test_pin_fingerprint_ignores_a_new_outfit_and_an_unrelated_assignment(conn, settings):
    add(conn, base())
    original = read(conn)["selected"]
    key = original["selection_key"]
    document = _roles(
        ship_roles.convert_legacy(),
        laser_mining=ship_roles.RoleConfig(
            "laser_mining", "pinned", key, ship_roles.LoadoutReference(**original["loadout_ref"])
        ),
    )
    _store(conn, document)
    first = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    add(conn, [("Loadout", outfit(capacity=160))], start=10, line_start=3)
    second = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    assignments = dict(document.assignments)
    assignments["flood"] = "medium_cargo"
    _store(conn, replace(document, assignments=tuple(assignments.items())))
    third = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    assert first.context("ring_mining").fingerprint == second.context("ring_mining").fingerprint
    assert second.context("ring_mining").fingerprint == third.context("ring_mining").fingerprint
    assert second.context("flood").fingerprint != third.context("flood").fingerprint


def test_explicit_unknowns_and_known_zero_never_borrow_the_current_ship(conn, settings):
    add(conn, base())
    zero = ship_roles.EvidenceValue(0, "user", "t")
    document = _roles(
        ship_roles.convert_legacy(),
        laser_mining=ship_roles.RoleConfig("laser_mining", "custom", overrides=(("capacity", zero),)),
        medium_cargo=ship_roles.RoleConfig(
            "medium_cargo", "custom", overrides=(("capacity", zero), ("reserves", zero))
        ),
    )
    assignments = dict(document.assignments)
    assignments["power_transport"] = "medium_cargo"
    document = replace(document, assignments=tuple(assignments.items()))
    _store(conn, document)
    result = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    mining = result.context("ring_mining").role
    transport = result.context("power_transport").role
    assert mining.field("capacity").value == 0 and mining.field("useful_capacity").value is None
    assert mining.field("pad").value is None and mining.field("model").value is None
    assert transport.field("useful_capacity").value == 0 and transport.field("loaded_range").value is None
    assert not mining.legacy and not transport.legacy


def test_unavailable_explicit_identity_stays_unavailable(conn, settings):
    add(conn, base())
    old = read(conn)["selected"]
    key = old["selection_key"]
    document = _roles(
        ship_roles.convert_legacy(),
        laser_mining=ship_roles.RoleConfig("laser_mining", "follow_latest", key),
    )
    _store(conn, document)
    add(conn, [("ShipyardNew", {"NewShipID": 1}), ("Loadout", outfit(capacity=160))], start=10, line_start=3)
    result = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    role = result.context("ring_mining").role
    assert role.ship_key == key and role.field("capacity").value is None
    assert "configuration_unavailable" in role.reasons


@pytest.mark.parametrize("raw", ["{broken", '{"version":7,"roles":{},"assignments":{}}', b"\xffbroken"])
def test_an_invalid_or_unknown_document_is_kept_and_never_activates_defaults(conn, settings, raw):
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (ship_role_reader.META_KEY, raw))
    result = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    assert result.document.raw == raw and result.document.status in {"invalid", "unsupported"}
    with pytest.raises(ship_role_reader.RoleReadFailure, match="role_document_unavailable"):
        result.context("ring_mining")
    assert conn.execute("SELECT value FROM meta WHERE key=?", (ship_role_reader.META_KEY,)).fetchone()[0] == raw


def test_an_oversized_document_is_refused_without_materializing_or_changing_it(conn, settings):
    raw = "x" * (ship_role_reader.MAX_STORED_BYTES + 1)
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (ship_role_reader.META_KEY, raw))
    result = ship_role_reader.read_document(conn)
    assert result.raw is None and result.reasons == ("document_budget_exceeded",)
    assert conn.execute("SELECT length(value) FROM meta WHERE key=?", (ship_role_reader.META_KEY,)).fetchone()[
        0
    ] == len(raw)


def test_legacy_fields_come_from_one_received_calculation_without_reserve_invention(conn, settings):
    add(conn, base())
    document = ship_roles.convert_legacy(mining_capacity=128, methods=("laser",), pad="M")
    _store(conn, document)
    result = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    role = result.context("ring_mining").role
    assert role.legacy and role.field("capacity").value == 128
    assert role.field("pad").value == "M" and role.field("methods").value == ("laser",)
    assert role.field("reserves").value is None and role.field("useful_capacity").value is None
    assert result.legacy_ships.current.capacity == 72


def test_grouped_reader_passes_exact_reference_shape_to_its_only_fleet_owner(conn, settings, monkeypatch):
    add(conn, base())
    original = read(conn)["selected"]
    ref = ship_roles.LoadoutReference(**original["loadout_ref"])
    document = _roles(
        ship_roles.convert_legacy(),
        laser_mining=ship_roles.RoleConfig("laser_mining", "pinned", original["selection_key"], ref),
    )
    _store(conn, document)
    calls = []
    native = fleet.load_many

    def receive(conn, rules, now, requests, **kwargs):
        calls.append(requests)
        return native(conn, rules, now, requests, **kwargs)

    monkeypatch.setattr(fleet, "load_many", receive)
    ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    assert calls == [((original["selection_key"], asdict(ref)),)]


def test_automatic_mining_hold_survives_an_independent_override(conn, settings):
    from emerit import candidates
    from emerit.app import ship_role_view

    original = ship_roles.convert_legacy(mining_capacity=1254, methods=("laser", "planetary"), pad="L")
    for name, assignment in (("laser_mining", "ring_mining"), ("planetary_mining", "planetary_mining")):
        config = next(role for role in original.roles if role.role == name)
        config = replace(
            config, overrides=(*config.overrides, ("reference_load", ship_roles.EvidenceValue(900, "user")))
        )
        for reserve, expected in ((None, 1254), (0, 1254), (54, 1200), (1300, None), ("unknown", None)):
            overrides = (
                config.overrides
                if reserve is None
                else (
                    *config.overrides,
                    ("reserves", ship_roles.EvidenceValue(None if reserve == "unknown" else reserve, "user")),
                )
            )
            _store(conn, _roles(original, **{name: replace(config, overrides=overrides)}))
            ctx = ship_role_reader.load(conn, settings, load_rules(), MOMENT).context(assignment)
            assert not ctx.role.legacy and ship_role_reader.effective_capacity(ctx) == expected
            if reserve is None:
                assert ctx.role.field("useful_capacity").value is None
                metadata = candidates._role_metadata(ctx)
                assert metadata["fields"][metadata["capacity_field"]]["origin"] == "legacy"
                assert "1254" in ship_role_view.option_role_text({"role_context": metadata})


def test_shared_effective_fields_keep_native_absence_and_an_explicit_unknown_distinct(conn, settings):
    add(conn, base())
    original = read(conn)["selected"]
    document = _roles(
        ship_roles.convert_legacy(mining_capacity=128, methods=("planetary",), pad="M"),
        laser_mining=ship_roles.RoleConfig("laser_mining", "follow_latest", original["selection_key"]),
    )
    _store(conn, document)
    rules = load_rules()
    snapshot = ship_role_reader.load(conn, settings, rules, MOMENT)
    ring, ground = snapshot.context("ring_mining"), snapshot.context("planetary_mining")
    assert ship_role_reader.effective_methods(ring, rules) == frozenset()
    assert ship_role_reader.effective_capacity(ring) == 72
    assert ship_role_reader.effective_pad(ring) == "L"
    assert ring.role.field("pad").source == "hull_size"
    assert ship_role_reader.effective_capacity(ground) == 128
    assert ship_role_reader.effective_methods(ground, rules) == {"planetary"}
    known = ship_roles.RoleConfig(
        "laser_mining",
        "follow_latest",
        original["selection_key"],
        overrides=(
            ("methods", ship_roles.EvidenceValue(None, "user")),
            ("reserves", ship_roles.EvidenceValue(0, "user", "t")),
        ),
    )
    _store(conn, _roles(document, laser_mining=known))
    explicit = ship_role_reader.load(conn, settings, rules, MOMENT).context("ring_mining")
    assert ship_role_reader.effective_methods(explicit, rules) is None
    assert ship_role_reader.effective_capacity(explicit) == 72


def test_legacy_scalar_choices_follow_commit_and_ignore_a_pending_writer(conn, settings):
    _store(conn, ship_roles.convert_legacy())
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, ship_role_reader.PAD_META_KEY, "M")
    repo.set_meta(conn, ship_role_reader.METHODS_META_KEY, "laser")
    conn.execute("COMMIT")
    writer = db.connect(settings.db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        repo.set_meta(writer, ship_role_reader.PAD_META_KEY, "S")
        repo.set_meta(writer, ship_role_reader.METHODS_META_KEY, "planetary")
        previous = ship_role_reader.load(conn, settings, load_rules(), MOMENT).context("ring_mining").role
        assert previous.field("pad").value == "M" and previous.field("methods").value == ("laser",)
        writer.execute("COMMIT")
        current = ship_role_reader.load(conn, settings, load_rules(), MOMENT).context("ring_mining").role
        assert current.field("pad").value == "S" and current.field("methods").value == ("planetary",)
        writer.execute("BEGIN IMMEDIATE")
        repo.set_meta(writer, ship_role_reader.PAD_META_KEY, "L")
        repo.set_meta(writer, ship_role_reader.METHODS_META_KEY, "core")
        writer.execute("ROLLBACK")
        unchanged = ship_role_reader.load(conn, settings, load_rules(), MOMENT).context("ring_mining")
        assert unchanged.role.fingerprint == current.fingerprint
    finally:
        writer.close()


@pytest.mark.parametrize("pad,methods", [(b"M", "laser,unknown"), ("too long a pad", "x" * 4097), ("X", "laser,laser")])
def test_present_unreadable_legacy_settings_never_fall_back_to_constructor_values(conn, settings, pad, methods):
    _store(conn, ship_roles.convert_legacy())
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, ship_role_reader.PAD_META_KEY, pad)
    repo.set_meta(conn, ship_role_reader.METHODS_META_KEY, methods)
    conn.execute("COMMIT")
    snapshot = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    role = snapshot.context("ring_mining").role
    assert role.field("pad").value is None and role.field("methods").value is None
    assert {"legacy_pad_unavailable", "legacy_methods_unavailable"} <= set(snapshot.problems)


def test_committed_profile_distinguishes_missing_auto_zero_and_an_invalid_capacity(conn, settings):
    assert ship_role_reader.committed_profile(conn, settings) == (
        settings.mining_methods,
        None,
        settings.required_pad,
        (),
    )
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, "0")
    repo.set_meta(conn, ship_role_reader.METHODS_META_KEY, "laser,planetary")
    repo.set_meta(conn, ship_role_reader.PAD_META_KEY, "S")
    conn.execute("COMMIT")
    assert ship_role_reader.committed_profile(conn, settings) == (frozenset({"laser", "planetary"}), None, "S", ())
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, b"100")
    conn.execute("COMMIT")
    assert ship_role_reader.committed_profile(conn, settings) == (
        frozenset({"laser", "planetary"}),
        None,
        "S",
        ("legacy_capacity_unavailable",),
    )


def test_automatic_ground_vehicle_is_dated_legacy_and_never_carrier_equipment(conn, settings):
    add(conn, base())
    add(conn, [("LaunchSRV", {"SRVType": "mev_rhino"})], start=10, line_start=3)
    _store(conn, ship_roles.convert_legacy())
    snapshot = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    vehicle = snapshot.context("planetary_mining").role.field("vehicle")
    assert vehicle.value == "mev_rhino" and vehicle.origin == "legacy"
    assert vehicle.at is not None and vehicle.source == "previous_vehicle"
    assert snapshot.context("ring_mining").role.field("vehicle").value is None
    custom = _roles(snapshot.document, planetary_mining=ship_roles.RoleConfig("planetary_mining", "custom"))
    _store(conn, custom)
    explicit = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    assert explicit.context("planetary_mining").role.field("vehicle").value is None


@pytest.mark.parametrize(
    "payload",
    [
        {"SRVType": "unknown"},
        {"SRVType": None},
        {"SRVType": "mev_rhino", "event": "Loadout"},
    ],
)
def test_invalid_legacy_vehicle_never_becomes_rhino(conn, settings, payload):
    add(conn, base())
    add(conn, [("LaunchSRV", payload)], start=10, line_start=3)
    _store(conn, ship_roles.convert_legacy())
    snapshot = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    assert snapshot.context("planetary_mining").role.field("vehicle").value is None


def test_automatic_preview_uses_the_same_ship_without_a_second_fleet_read(conn, settings, monkeypatch):
    add(conn, base())
    selected = read(conn)["selected"]
    config = ship_roles.RoleConfig(
        "laser_mining",
        "follow_latest",
        selected["selection_key"],
        overrides=(("capacity", ship_roles.EvidenceValue(0, "user")),),
    )
    _store(conn, _roles(ship_roles.convert_legacy(), laser_mining=config))
    original = fleet.load_many
    calls = []

    def count(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(fleet, "load_many", count)
    received = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    role = received.context("ring_mining").role
    automatic = next(item for item in received.automatic_roles if item.role == "laser_mining")
    assert role.field("capacity").value == 0 and role.field("capacity").origin == "user"
    assert automatic.field("capacity").value == 72 and automatic.field("capacity").origin == "observed"
    assert automatic.ship_key == role.ship_key and automatic.reference == role.reference
    assert calls == [True]
