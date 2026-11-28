# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Public bundled rules and synthetic aliases only; no Engine or database."""

from copy import copy, deepcopy
from dataclasses import asdict, fields, is_dataclass, replace
from threading import Thread
from uuid import UUID

import pytest

from emerit import rank_prose, ranking_admission, rules_snapshot
from emerit.rules import GameRules, load_rules
from emerit.rules_snapshot import FrozenDict, FrozenList, RulesLimits, RulesOwner, RulesSnapshotError


@pytest.fixture(scope="module")
def native_rules():
    with rank_prose.capture_rules() as captured:
        rules = load_rules()
    return rules, captured.source_for(rules)


def _owner_with_children(native_rules):
    original, _source = native_rules
    rules = replace(original, sources={"synthetic": [{"nested": [1, 2]}]})
    return RulesOwner(rules, None)


def test_real_graph_is_detached_and_every_reachable_mutable_container_is_sealed(native_rules):
    original, source = native_rules
    owner = RulesOwner(original, source)
    assert type(owner.rules) is GameRules and owner.rules is not original and owner.rules == original
    pending, seen, counts = [owner.rules], set(), {FrozenDict: 0, FrozenList: 0}
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if is_dataclass(item):
            assert item.__dataclass_params__.frozen
            pending.extend(getattr(item, field.name) for field in fields(item))
        elif isinstance(item, dict):
            assert type(item) is FrozenDict
            counts[FrozenDict] += 1
            pending.extend(item.values())
        elif isinstance(item, list):
            assert type(item) is FrozenList
            counts[FrozenList] += 1
            pending.extend(item)
        elif type(item) in (tuple, frozenset):
            pending.extend(item)
        else:
            assert type(item) in (type(None), bool, int, float, str)
    assert counts[FrozenDict] > 0 and counts[FrozenList] > 0


@pytest.mark.parametrize(
    "operation",
    [
        "init",
        "set",
        "delete",
        "delete_missing",
        "clear",
        "pop",
        "pop_missing",
        "popitem",
        "existing_default",
        "new_default",
        "update",
        "noop_update",
        "ior",
        "noop_ior",
        "fromkeys",
        "constructor",
    ],
)
def test_dict_mutation_refuses_before_iterators_even_for_noop_or_invalid_operations(native_rules, operation):
    frozen = _owner_with_children(native_rules).rules.sources

    def forbidden():
        pytest.fail("A forbidden dict mutation consumed its input")
        yield "never"

    actions = {
        "init": lambda: frozen.__init__(),
        "set": lambda: frozen.__setitem__("new", []),
        "delete": lambda: frozen.__delitem__("synthetic"),
        "delete_missing": lambda: frozen.__delitem__("missing"),
        "clear": frozen.clear,
        "pop": lambda: frozen.pop("synthetic"),
        "pop_missing": lambda: frozen.pop("missing", None),
        "popitem": frozen.popitem,
        "existing_default": lambda: frozen.setdefault("synthetic", []),
        "new_default": lambda: frozen.setdefault("new", []),
        "update": lambda: frozen.update(forbidden()),
        "noop_update": frozen.update,
        "ior": lambda: frozen.__ior__({"new": 2}),
        "noop_ior": lambda: frozen.__ior__({}),
        "fromkeys": lambda: FrozenDict.fromkeys(forbidden()),
        "constructor": lambda: FrozenDict({"new": 2}),
    }
    with pytest.raises(TypeError, match="cannot be mutated"):
        actions[operation]()
    assert frozen == {"synthetic": [{"nested": [1, 2]}]}


@pytest.mark.parametrize(
    "operation",
    [
        "init",
        "set",
        "slice",
        "extended_slice",
        "delete",
        "slice_delete",
        "append",
        "extend",
        "noop_extend",
        "insert",
        "pop",
        "remove",
        "clear",
        "reverse",
        "sort",
        "iadd",
        "imul",
        "noop_imul",
        "zero_imul",
        "constructor",
    ],
)
def test_list_mutation_refuses_before_iterators_keys_or_comparisons(native_rules, operation):
    frozen = _owner_with_children(native_rules).rules.sources["synthetic"]

    def forbidden(*_args):
        pytest.fail("A forbidden list mutation executed a callback")

    def iterable():
        forbidden()
        yield 1

    class Equality:
        def __eq__(self, _other):
            forbidden()

    actions = {
        "init": lambda: frozen.__init__(),
        "set": lambda: frozen.__setitem__(0, 3),
        "slice": lambda: frozen.__setitem__(slice(None), iterable()),
        "extended_slice": lambda: frozen.__setitem__(slice(None, None, 2), iterable()),
        "delete": lambda: frozen.__delitem__(0),
        "slice_delete": lambda: frozen.__delitem__(slice(None)),
        "append": lambda: frozen.append(3),
        "extend": lambda: frozen.extend(iterable()),
        "noop_extend": lambda: frozen.extend([]),
        "insert": lambda: frozen.insert(0, 3),
        "pop": frozen.pop,
        "remove": lambda: frozen.remove(Equality()),
        "clear": frozen.clear,
        "reverse": frozen.reverse,
        "sort": lambda: frozen.sort(key=forbidden),
        "iadd": lambda: frozen.__iadd__(iterable()),
        "imul": lambda: frozen.__imul__(2),
        "noop_imul": lambda: frozen.__imul__(1),
        "zero_imul": lambda: frozen.__imul__(0),
        "constructor": lambda: FrozenList([1]),
    }
    with pytest.raises(TypeError, match="cannot be mutated"):
        actions[operation]()
    assert frozen == [{"nested": [1, 2]}]


def test_detachment_nested_aba_refusal_alias_multiplicity_and_plain_deepcopy(native_rules):
    original, _source = native_rules
    shared = {"undermining": 0.2}
    steps = [(1, 0.9, 10)]
    rules = replace(
        original,
        bonuses={"one": shared, "two": shared},
        price_decay=replace(original.price_decay, levels={"one": steps, "two": steps}),
    )
    owner = RulesOwner(rules, None)
    shared["undermining"] = 0.7
    steps.append((2, 0.8, 10))
    assert owner.rules.bonuses["one"]["undermining"] == 0.2
    assert owner.rules.price_decay.levels["one"] == [(1, 0.9, 10)]
    for attempt in (0.7, 0.2):
        with pytest.raises(TypeError):
            owner.rules.bonuses["one"]["undermining"] = attempt
    assert owner.rules.bonuses["one"] is owner.rules.bonuses["two"]
    assert owner.rules.price_decay.levels["one"] is owner.rules.price_decay.levels["two"]
    plain, _ = owner.plain()
    assert type(plain.bonuses) is dict and type(plain.price_decay.levels["one"]) is list
    assert plain.bonuses["one"] is plain.bonuses["two"]
    assert plain.price_decay.levels["one"] is plain.price_decay.levels["two"]
    plain.bonuses["one"]["undermining"] = 9.0
    assert owner.rules.bonuses["one"]["undermining"] == 0.2


@pytest.mark.parametrize(
    "operation",
    ["dict_copy", "copy_dict", "left_union", "right_union", "list_copy", "copy_list", "slice", "concat", "multiply"],
)
def test_mutable_shallow_results_never_expose_a_mutable_owned_child(native_rules, operation):
    frozen = _owner_with_children(native_rules).rules.sources
    actions = {
        "dict_copy": frozen.copy,
        "copy_dict": lambda: copy(frozen),
        "left_union": lambda: frozen | {},
        "right_union": lambda: {} | frozen,
        "list_copy": frozen["synthetic"].copy,
        "copy_list": lambda: copy(frozen["synthetic"]),
        "slice": lambda: frozen["synthetic"][:],
        "concat": lambda: frozen["synthetic"] + [],
        "multiply": lambda: frozen["synthetic"] * 2,
    }
    result = actions[operation]()
    if type(result) is dict:
        result["new"] = 1
        with pytest.raises(TypeError):
            result["synthetic"].append(2)
    else:
        assert type(result) is list
        result.append(2)
        with pytest.raises(TypeError):
            result[0]["nested"].append(3)
    assert frozen == {"synthetic": [{"nested": [1, 2]}]}


def test_native_copy_preserves_provenance_equality_and_exact_existing_digest(native_rules):
    original, source = native_rules
    owner = RulesOwner(original, source)
    assert owner.source.rules is owner.rules
    baseline = ranking_admission.input_digest(original)
    for plain, copied_source in (owner.plain(), deepcopy((owner.rules, owner.source))):
        assert type(plain) is GameRules and plain is not owner.rules and plain == original
        assert copied_source.rules is plain
        assert type(plain.bonuses) is dict and all(type(value) is list for value in plain.price_decay.levels.values())
        assert ranking_admission.input_digest(plain) == baseline
        assert asdict(plain) == asdict(original)
        assert owner.stamp(owner.rules, owner.source) not in repr(asdict(plain))
    with pytest.raises(ranking_admission.RankingAdmissionError, match="unsupported"):
        ranking_admission.input_digest(owner.rules)
    with pytest.raises(TypeError):
        asdict(owner.rules)  # Explicitly unsupported; serialize the plain photo.


def test_selected_actual_rule_methods_preserve_results(native_rules):
    original, source = native_rules
    owner = RulesOwner(original, source)
    methods = [
        lambda rule: rule.bonus("*", "undermining"),
        lambda rule: rule.entries(frozenset({"laser", "core"})),
        lambda rule: rule.activities_for("undermining"),
        lambda rule: rule.followed_conduct("undermining", system=True, port=True),
        lambda rule: rule.rings_for("laser"),
        lambda rule: rule.merits_per_cp("undermining"),
        lambda rule: rule.price_decay.factor(1000.0, 100.0, 24.0),
        lambda rule: rule.hotspot_prior("eRingClass_MetalRich"),
    ]
    for method in methods:
        assert method(owner.rules) == method(original)


def test_uuid_lifetime_identity_root_replacement_and_reinitialization(native_rules):
    original, source = native_rules
    owner, other = RulesOwner(original, source), RulesOwner(original, source)
    token = owner.stamp(owner.rules, owner.source)
    assert type(token) is str and len(token) == 32 and UUID(token).version == 4
    assert ranking_admission._job_generation(lambda: (owner.stamp(owner.rules, owner.source),)) == (token,)
    assert token != other.stamp(other.rules, other.source)
    for expected_rules, expected_source in (
        (original, source),
        (owner.rules, source),
        (other.rules, other.source),
        (owner.rules, None),
    ):
        with pytest.raises(RulesSnapshotError):
            owner.stamp(expected_rules, expected_source)
    for field in ("rules", "source"):
        with pytest.raises(AttributeError):
            setattr(owner, field, None)
    with pytest.raises(RulesSnapshotError, match="reinitialized"):
        owner.__init__(original, source)
    assert owner.stamp(owner.rules, owner.source) == token
    for clone in (copy, deepcopy):
        with pytest.raises(RulesSnapshotError, match="cannot be copied"):
            clone(owner)
    owner.close()
    owner.close()
    with pytest.raises(RulesSnapshotError):
        owner.stamp(owner.rules, owner.source)
    with pytest.raises(RulesSnapshotError):
        owner.plain()
    with pytest.raises(RulesSnapshotError):
        owner.__init__(original, source)
    assert other.stamp(other.rules, other.source) != token


def test_missing_or_mismatched_loader_source_never_acquires_authority(native_rules):
    original, source = native_rules
    owner = RulesOwner(original, None)
    assert owner.source is None and owner.plain() == (original, None)
    with pytest.raises(RulesSnapshotError):
        owner.stamp(owner.rules, None)
    for invalid in (object(), replace(source, rules=deepcopy(original)), replace(source, bundled=1)):
        with pytest.raises(RulesSnapshotError):
            RulesOwner(original, invalid)


def test_unknown_types_cycles_and_invalid_scalars_refuse_before_token_issuance(native_rules, monkeypatch):
    original, _source = native_rules
    cyclic = []
    cyclic.append(cyclic)

    class ForeignDict(dict):
        pass

    class ForeignList(list):
        pass

    def forbidden_uuid():
        pytest.fail("An unreceived graph must not acquire a lifetime token")

    monkeypatch.setattr(rules_snapshot, "uuid4", forbidden_uuid)
    for value in (
        cyclic,
        object(),
        ForeignDict(a=1),
        ForeignList([1]),
        {1: "key"},
        {"bad"},
        float("nan"),
        float("inf"),
        "\ud800",
    ):
        with pytest.raises(RulesSnapshotError):
            RulesOwner(replace(original, sources={"synthetic": value}), None)
    with pytest.raises(RulesSnapshotError):
        RulesOwner(object(), None)


@pytest.mark.parametrize(
    "limits",
    [RulesLimits(max_nodes=1), RulesLimits(max_depth=1), RulesLimits(max_string_bytes=1), RulesLimits(max_int_bits=1)],
)
def test_structural_byte_and_integer_limits_refuse(native_rules, limits):
    original, source = native_rules
    with pytest.raises(RulesSnapshotError):
        RulesOwner(original, source, limits=limits)


@pytest.mark.parametrize(
    "kwargs", [{"max_nodes": 0}, {"max_depth": -1}, {"max_string_bytes": True}, {"max_int_bits": 1.5}]
)
def test_invalid_limits_refuse(kwargs):
    with pytest.raises(RulesSnapshotError):
        RulesLimits(**kwargs)


def test_unicode_byte_budget_is_checked_before_full_utf8_encoding(native_rules):
    original, _source = native_rules
    rules = replace(original, reference_date="😀")
    with pytest.raises(RulesSnapshotError, match="string byte"):
        RulesOwner(rules, None, limits=RulesLimits(max_string_bytes=3))


def test_plain_snapshot_and_concurrent_forbidden_mutation(native_rules):
    original, source = native_rules
    owner = RulesOwner(original, source)
    token, failures = owner.stamp(owner.rules, owner.source), []

    def mutate():
        try:
            owner.rules.bonuses.clear()
        except TypeError:
            failures.append("refused")

    worker = Thread(target=mutate)
    worker.start()
    plain, copied_source = owner.plain()
    worker.join(timeout=2.0)
    assert not worker.is_alive() and failures == ["refused"]
    assert plain == original and copied_source.rules is plain
    assert owner.stamp(owner.rules, owner.source) == token
