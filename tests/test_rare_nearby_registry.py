# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic contracts for stable references, bounded retention and ABA admission."""

from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import rare_nearby_registry as registry
from emerit.rare_nearby import Offer, Request, Result


def offer(*, market=11, address=2, commodity="syntheticrare", price=100):
    return Offer(
        system=f"Origin {address}",
        system_address=address,
        station=f"Port {market}",
        station_type="Coriolis",
        market_id=market,
        commodity=commodity,
        coordinates=(3.0, 4.0, 0.0),
        distance=5.0,
        coordinates_at=None,
        kind="offer",
        rarity_at="2026-11-04T10:00:00Z",
        rarity_relation="at_or_before",
        snapshot_ids=(1,),
        snapshot_hashes=("synthetic-hash",),
        price=price,
        stock=30,
        quote_at="2026-11-04T10:00:00Z",
        quote_source="local",
        quote_not_unique=False,
        station_status=None,
        station_status_at=None,
        station_closed=None,
    )


def result(*, address=1, price=100, empty=False, generation=1):
    return Result(
        request=Request(f"Center {address}", 50.0),
        center_address=address,
        center_name=f"Center {address}",
        center_coordinates=(0.0, 0.0, 0.0),
        searched_at="2026-11-04T12:00:00Z",
        offers=() if empty else (offer(price=price),),
        leads=(),
        reasons=("local_snapshots_only",),
        markets_seen=1,
        markets_inspected=1,
        candidate_pairs=0 if empty else 1,
        discovery_usage=(),
        proof_usage=(),
        database_identity=("synthetic-path-token", 1, 2),
        database_generation=generation,
    )


def publish(state, received):
    return registry.publish(state, received, known_source=("synthetic-path-token", received.database_generation))


def test_projection_preserves_centre_and_seller_identity_without_current_quotes():
    received = result()
    projected = registry.project_result(received)
    assert projected.center_address == 1
    assert projected.candidates[0].expected_system_address == 2
    assert projected.candidates[0].market_id == 11
    assert projected.searched_at == received.searched_at
    assert not hasattr(projected.candidates[0], "price")
    assert not hasattr(projected.candidates[0], "stock")


def test_date_only_and_execution_usage_keep_exact_effective_object():
    first = publish(registry.RegistryState(), result())
    captured = registry.reference_for(first.state, 1)
    later = replace(
        result(),
        searched_at="2026-11-04T12:05:00Z",
        discovery_usage=(("payloads", 3),),
        proof_usage=(("decompressed_bytes", 123),),
    )
    second = publish(first.state, later)
    assert second.status == "date_only" and second.changed_centres == ()
    assert registry.reference_for(second.state, 1) is captured
    assert second.state.entries[0].latest_received is later
    assert captured.hint.searched_at == "2026-11-04T12:00:00Z"
    assert second.state.next_epoch == first.state.next_epoch


def test_exact_duplicate_does_not_change_state_or_allocate_epoch():
    received = result()
    first = publish(registry.RegistryState(), received)
    second = publish(first.state, received)
    assert second.status == "duplicate"
    assert second.state is first.state
    assert second.changed_centres == second.retired_centres == ()


@pytest.mark.parametrize(
    "change",
    [
        {"stock": 0},
        {"quote_at": "2026-11-04T10:05:00Z"},
        {"rarity_at": "2026-11-04T10:05:00Z"},
        {"snapshot_hashes": ("another-proof",)},
        {"station_closed": True},
        {"coordinates": (6.0, 8.0, 0.0)},
    ],
)
def test_new_admission_facts_change_identity_even_for_same_keys(change):
    first = publish(registry.RegistryState(), result())
    newer = replace(result(), offers=(replace(offer(), **change),))
    second = publish(first.state, newer)
    old_ref = registry.reference_for(first.state, 1)
    new_ref = registry.reference_for(second.state, 1)
    assert second.changed_centres == (1,)
    assert new_ref.epoch > old_ref.epoch
    assert new_ref.content_key != old_ref.content_key


def test_aba_reuses_content_key_but_never_admission_epoch():
    first = publish(registry.RegistryState(), result(price=100))
    second = publish(first.state, result(price=101))
    third = publish(second.state, result(price=100))
    a1, b, a3 = (registry.reference_for(item.state, 1) for item in (first, second, third))
    assert a1.content_key == a3.content_key != b.content_key
    assert a1.epoch < b.epoch < a3.epoch
    assert a3 is not a1


def test_initial_empty_has_no_effective_reference_or_admission_epoch():
    initial = registry.RegistryState()
    first = publish(initial, result(empty=True))
    later = publish(first.state, replace(result(empty=True), searched_at="2026-11-04T12:10:00Z"))
    assert first.changed_centres == later.changed_centres == ()
    assert first.state.entries[0].effective is None
    assert registry.reference_for(later.state, 1) is None
    assert later.state.next_epoch == initial.next_epoch


def test_empty_withdrawal_creates_one_stable_tombstone_then_new_nonempty_epoch():
    first = publish(registry.RegistryState(), result())
    withdrawn = publish(first.state, result(empty=True))
    tombstone = registry.reference_for(withdrawn.state, 1)
    assert withdrawn.changed_centres == (1,)
    assert tombstone.hint is None and tombstone.content_key is None
    assert tombstone.epoch > registry.reference_for(first.state, 1).epoch
    later = publish(withdrawn.state, replace(result(empty=True), searched_at="2026-11-04T12:10:00Z"))
    assert registry.reference_for(later.state, 1) is tombstone
    assert later.changed_centres == () and later.state.next_epoch == withdrawn.state.next_epoch
    renewed = publish(later.state, result())
    assert registry.reference_for(renewed.state, 1).epoch > tombstone.epoch


def test_evict_oldest_unbound_centre_and_keep_only_eight_entries():
    state = registry.RegistryState()
    for address in range(1, 9):
        state = publish(state, result(address=address)).state
    state = registry.bind_owner(state, "here", 1)
    state = registry.bind_owner(state, "consulted", 2)
    ninth = publish(state, result(address=9))
    assert ninth.retired_centres == (3,) and ninth.changed_centres == (9,)
    assert tuple(entry.address for entry in ninth.state.entries) == (1, 2, 4, 5, 6, 7, 8, 9)
    assert registry.reference_for(ninth.state, 1) is registry.reference_for(state, 1)
    restored = publish(ninth.state, result(address=3))
    assert restored.retired_centres == (4,)
    assert registry.reference_for(restored.state, 3).epoch >= ninth.state.next_epoch


def test_source_retirement_preserves_epoch_allocator_and_bindings():
    first = publish(registry.bind_owner(registry.RegistryState(), "here", 1), result())
    cleared = registry.clear_incompatible_source(first.state, known_source=("synthetic-path-token", 2))
    assert cleared.retired_centres == (1,) and cleared.state.entries == ()
    assert cleared.state.next_epoch == first.state.next_epoch
    assert cleared.state.bindings == first.state.bindings
    renewed = publish(cleared.state, result(generation=2))
    assert registry.reference_for(renewed.state, 1).epoch > registry.reference_for(first.state, 1).epoch


@pytest.mark.parametrize(
    "change",
    [
        {"database_identity": None},
        {"database_generation": True},
        {"center_address": True},
        {"offers": []},
        {"request": Request("Center", float("nan"))},
    ],
)
def test_malformed_receipt_never_withdraws_previous_menu(change):
    first = publish(registry.RegistryState(), result())
    rejected = registry.publish(first.state, replace(result(), **change), known_source=("synthetic-path-token", 1))
    assert rejected.status == "rejected" and rejected.state is first.state
    assert rejected.changed_centres == rejected.retired_centres == ()


def test_foreign_source_and_boolean_known_generation_are_rejected_without_retirement():
    first = publish(registry.RegistryState(), result())
    for known in (("other-path", 1), ("synthetic-path-token", True)):
        rejected = registry.publish(first.state, result(), known_source=known)
        assert rejected.state is first.state and rejected.status == "rejected"


def test_bound_owner_validation_and_frozen_records():
    state = registry.RegistryState()
    for owner, address in (("third", 1), ("here", True), ("here", 0)):
        with pytest.raises(ValueError):
            registry.bind_owner(state, owner, address)
    with pytest.raises(FrozenInstanceError):
        state.next_epoch = 7
    bound = registry.bind_owner(state, "here", 1)
    assert registry.bind_owner(bound, "here", 1) is bound
    assert registry.bind_owner(bound, "here", None).bindings == state.bindings
