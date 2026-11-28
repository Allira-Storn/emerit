"""Synthetic contracts for rare EDDN dependency registration."""

import pytest

from emerit.rare_eddn_watch import (
    MAX_RECEIPT_MARKETS,
    MAX_SCOPE_MARKETS,
    Dependencies,
    DependencyRecorder,
    Registry,
    Reservation,
    ReservationCapacityExceeded,
    Scope,
)


def receipt(*, markets=(), systems=(), complete=True, target=700):
    systems = frozenset(systems) | ({target} if target is not None else set())
    return Dependencies(frozenset(markets), systems, complete, target)


def test_recorder_requires_explicit_completion_and_freezes_a_copy():
    record = DependencyRecorder()
    record.target_system(71)
    record.market(9)
    assert record.freeze() == receipt(markets=(9,), systems=(71,), complete=False, target=71)
    record.complete()
    frozen = record.freeze()
    assert frozen == receipt(markets=(9,), systems=(71,), target=71)
    record.market(10)
    assert record.freeze().complete is False
    assert frozen == receipt(markets=(9,), systems=(71,), target=71)


def test_recorder_invalid_or_overflow_stays_incomplete_after_completion():
    bad = DependencyRecorder()
    bad.market(True)
    bad.system(None)
    bad.complete()
    assert bad.freeze().complete is False
    too_many = DependencyRecorder()
    too_many.target_system(1)
    for number in range(1, MAX_RECEIPT_MARKETS + 2):
        too_many.market(number)
    too_many.complete()
    assert len(too_many.freeze().markets) == MAX_RECEIPT_MARKETS
    assert too_many.freeze().complete is False


def test_mutation_scope_never_treats_bad_or_oversized_ids_as_unrelated():
    assert Scope.receive(markets=(1,), systems=(2,)) == Scope(frozenset({1}), frozenset({2}), False)
    assert Scope.receive(markets=(True,)).unknown
    assert Scope.receive(systems=None).unknown
    assert Scope.receive(markets=tuple(range(1, MAX_SCOPE_MARKETS + 2))).unknown
    assert Scope.receive(markets=(1,), unknown=True).unknown
    assert Scope.receive().unknown
    with pytest.raises(ValueError):
        Scope(frozenset({True}), frozenset(), False)
    with pytest.raises(ValueError):
        Scope(frozenset(), frozenset(), False)


def test_derived_collection_with_hostile_iteration_is_unknown_not_an_exception():
    class MalformedList(list):
        def __iter__(self):
            raise RuntimeError("unexpected iteration")

    assert Scope.receive(markets=MalformedList([1])).unknown


def test_missing_or_tampered_scope_is_global_and_original_scope_is_copied():
    registry = Registry()
    missing, missing_promoted, _ = registry.reserve(None)
    assert missing_promoted
    assert registry.finish(missing)
    original = Scope.receive(markets=(71,))
    pending, initially_promoted, _ = registry.reserve(original)
    assert not initially_promoted
    object.__setattr__(original, "markets", frozenset({72}))
    assert registry.register(receipt(markets=(71,))) == (pending,)
    assert registry.finish(pending)


def test_tampered_or_missing_receipt_is_not_admitted_as_complete():
    registry = Registry()
    waiting, _, _ = registry.reserve(Scope.receive(markets=(71,)))
    bad = receipt(markets=(1,))
    object.__setattr__(bad, "systems", None)
    assert registry.register(bad) == (waiting,)
    assert registry.global_watch and registry.finish(waiting)
    next_registry = Registry()
    another, _, _ = next_registry.reserve(Scope.receive(markets=(72,)))
    assert next_registry.register(None) == (another,)
    assert next_registry.global_watch and next_registry.finish(another)


def test_complete_receipt_requires_a_positively_identified_target():
    recorder = DependencyRecorder()
    recorder.market(1)
    recorder.system(71)
    recorder.complete()
    assert recorder.freeze().complete is False
    with pytest.raises(ValueError):
        Dependencies(frozenset({1}), frozenset({71}), True)
    with pytest.raises(ValueError):
        Dependencies(frozenset({1}), frozenset({71}), True, 72)
    conflicting = DependencyRecorder()
    conflicting.target_system(71)
    conflicting.target_system(72)
    conflicting.complete()
    assert conflicting.freeze().complete is False


def test_pending_reservation_is_promoted_when_new_packet_adds_its_market():
    registry = Registry()
    early, early_promoted, _ = registry.reserve(Scope.receive(markets=(7,)))
    other, other_promoted, _ = registry.reserve(Scope.receive(markets=(8,)))
    assert not early_promoted and not other_promoted
    assert registry.register(receipt(markets=(7,))) == (early,)
    assert registry.finish(other) is False
    assert registry.finish(early) is True
    assert registry.finish(early) is None


def test_unknown_or_target_system_mutation_is_fenced_even_without_known_station():
    registry = Registry()
    registry.register(receipt(systems=(101,)))
    new_station, new_promoted, _ = registry.reserve(Scope.receive(markets=(77,), systems=(101,)))
    unrelated, unrelated_promoted, _ = registry.reserve(Scope.receive(markets=(88,), systems=(102,)))
    unknown, unknown_promoted, _ = registry.reserve(Scope.receive(unknown=True))
    assert new_promoted and unknown_promoted and not unrelated_promoted
    assert registry.finish(new_station) and registry.finish(unknown)
    assert not registry.finish(unrelated)


def test_generation_union_preserves_both_sheets_and_inactive_packets():
    registry = Registry()
    registry.register(receipt(markets=(1,), systems=(11,)))
    registry.register(receipt(markets=(2,), systems=(22,)))
    a, a_promoted, _ = registry.reserve(Scope.receive(markets=(1,)))
    b, b_promoted, _ = registry.reserve(Scope.receive(markets=(2,)))
    assert a_promoted and b_promoted
    registry.retire()
    assert registry.finish(a) and registry.finish(b)
    after, after_promoted, _ = registry.reserve(Scope.receive(markets=(1,)))
    assert not after_promoted
    assert registry.finish(after) is False


def test_incomplete_receipt_promotes_existing_and_future_operations_globally():
    registry = Registry()
    old, old_promoted, _ = registry.reserve(Scope.receive(markets=(77,)))
    assert registry.register(receipt(markets=(3,), complete=False)) == (old,)
    assert registry.global_watch
    new, new_promoted, _ = registry.reserve(Scope.receive(systems=(99,)))
    assert not old_promoted and new_promoted
    assert registry.finish(old) and registry.finish(new)
    registry.retire()
    assert not registry.global_watch


def test_union_capacity_exhaustion_promotes_pending_and_keeps_global_watch():
    registry = Registry(max_markets=1)
    old, old_promoted, _ = registry.reserve(Scope.receive(markets=(3,)))
    registry.register(receipt(markets=(1,)))
    assert registry.register(receipt(markets=(2,))) == (old,)
    assert registry.global_watch and not old_promoted
    _, new_promoted, _ = registry.reserve(Scope.receive(markets=(99,)))
    assert new_promoted


def test_pending_capacity_exhaustion_requires_an_independent_global_fence():
    registry = Registry(max_reservations=1)
    first, first_promoted, _ = registry.reserve(Scope.receive(markets=(1,)))
    overflow, overflow_promoted, did_overflow = registry.reserve(Scope.receive(markets=(2,)))
    assert not first_promoted and did_overflow and overflow_promoted
    assert registry.overflow_count == 1
    assert registry.register(receipt(markets=(1,))) == (first,)
    assert registry.finish(first) and registry.finish(overflow)
    assert registry.overflow_count == 0


def test_reservations_cannot_be_settled_by_another_registry():
    first, second = Registry(), Registry()
    ticket, _, _ = first.reserve(Scope.receive(markets=(1,)))
    assert second.finish(ticket) is None
    assert first.finish(ticket) is False


def test_forged_overflow_and_mutated_ticket_cannot_release_another_fence():
    registry = Registry(max_reservations=1, max_overflow_reservations=1)
    first, _, _ = registry.reserve(Scope.receive(markets=(1,)))
    overflow, promoted, overflowed = registry.reserve(Scope.receive(markets=(2,)))
    assert promoted and overflowed
    forged = Reservation()
    assert registry.finish(forged) is None
    assert registry.overflow_count == 1
    with pytest.raises(AttributeError):
        overflow.initially_promoted = False
    with pytest.raises(AttributeError):
        object.__setattr__(overflow, "overflow", False)
    assert registry.finish(overflow) is True
    assert registry.overflow_count == 0
    assert registry.finish(first) is False


def test_both_reservation_tables_full_refuses_before_any_enqueue():
    registry = Registry(max_reservations=1, max_overflow_reservations=2)
    first, _, _ = registry.reserve(Scope.receive(markets=(1,)))
    overflow_a, _, _ = registry.reserve(Scope.receive(markets=(2,)))
    overflow_b, _, _ = registry.reserve(Scope.receive(markets=(3,)))
    with pytest.raises(ReservationCapacityExceeded):
        registry.reserve(Scope.receive(markets=(4,)))
    assert registry.overflow_count == 2
    assert registry.finish(overflow_b) is True
    assert registry.finish(overflow_a) is True
    assert registry.finish(first) is False
    assert registry.overflow_count == 0
