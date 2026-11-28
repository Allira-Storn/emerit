# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Finite typed-message retention with no engine, window or configuration load."""

import math
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from emerit import i18n, msg, strategy
from emerit.app import sheet_cache
from emerit.app.sheet_cache import CacheBudget, ProjectionKey, SheetCache, register_types

NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)
VALUES = (
    msg.Msg("{0}: {amount}", "Opaque name", amount=msg.Num(0)),
    msg.Plural("{0} lecture", "{0} lectures", 2, msg.Num(2), note="opaque"),
    msg.Ctx("powerplay", "{0}", msg.Term("pp_state", "Exploited")),
    msg.Num(None),
    msg.Signed(-0.0),
    msg.Pct(-0.125, digits=2),
    msg.Pts(0, signed=False),
    msg.Dur(1.5),
    msg.Ago(None, fine=True),
    msg.Day(NOW),
    msg.Date(None),
    msg.Date(NOW),
    msg.Date(NOW, local=False),
    msg.DayTime(NOW),
    msg.Of("Opaque Power"),
    msg.Names(("Opaque A", "Opaque B", "Opaque C"), limit=2),
    msg.Join((msg.Msg("Marge"), msg.Num(0)), msg.SEMICOLON),
    msg.Bound(msg.Signed(-10), "most", True),
    msg.Term("pp_state", "Exploited", short=True, inline=True),
    msg.States(("War", "Boom")),
    msg.Ordinal(2),
    msg.Cap(msg.Term("effect", "reinforcement")),
    msg.Sentence(msg.Msg("Opaque sentence")),
    msg.Quote(msg.Msg("Opaque quoted name")),
    msg.Rule("{faction} stays opaque", "Opaque Faction"),
)


def key(address=1):
    return ProjectionKey(address, "consulted", (), (1,), "en", "fr", "received-v1")


@pytest.fixture(autouse=True)
def native_card_records(monkeypatch):
    monkeypatch.setattr(sheet_cache, "_value_types", dict(sheet_cache._value_types))
    register_types(strategy.Metric, strategy.Reason)


@pytest.mark.parametrize("value", VALUES, ids=lambda value: type(value).__name__)
def test_each_exact_message_type_round_trips_all_fields_and_explicit_languages(value):
    cache = SheetCache()
    expected = {(ui, client): msg.say(value, i18n.lang(ui), client) for ui in ("fr", "en") for client in ("fr", "en")}
    assert cache.put(key(), "powerplay", value, admission=(("guide-A", 7), 11), received_at=40.0)
    first, second = cache.get(key(), "powerplay"), cache.get(key(), "powerplay")
    assert type(first.value) is type(value) and first.value == value
    assert first.value is not value and second.value is not first.value
    assert first.admission == (("guide-A", 7), 11) and first.received_at == 40.0
    assert first.revision == second.revision
    for context, rendered in expected.items():
        assert msg.say(first.value, i18n.lang(context[0]), context[1]) == rendered
    assert cache.budget.nodes > 0


@pytest.mark.parametrize(
    "record", [strategy.Metric("margin", msg.Msg("Marge"), msg.Num(0)), strategy.Reason("other", msg.Msg("Marge"))]
)
def test_native_metric_and_reason_keep_named_tuple_and_message_types(record):
    cache = SheetCache()
    assert cache.put(key(), "powerplay", record)
    first, second = cache.get(key(), "powerplay").value, cache.get(key(), "powerplay").value
    assert type(first) is type(record) and first == second == record
    assert first is not record and second is not first
    messages = [item for item in first if isinstance(item, msg.Msg | msg.Arg)]
    original = [item for item in record if isinstance(item, msg.Msg | msg.Arg)]
    assert messages and all(item is not previous for item, previous in zip(messages, original, strict=True))


def test_nested_mutable_message_graph_is_isolated_from_sender_and_each_reader():
    child = msg.Msg("{name}", name=["original"])
    value = msg.Plural("{0}", "{0}", 1, msg.Join((msg.Term("pp_state", "Exploited"), child)), label="original")
    graph = {"cards": [{"headline": value, "metrics": [strategy.Metric("nested", child, msg.Num(None))]}]}
    cache = SheetCache()
    assert cache.put(key(), "powerplay", graph)
    child.named[0][1].append("sender mutation")
    child.template = "sender template"
    value.count = 10
    graph["cards"].clear()
    first = cache.get(key(), "powerplay").value
    headline = first["cards"][0]["headline"]
    nested = headline.args[0].items[1]
    assert type(headline) is msg.Plural and headline.count == 1
    assert nested.template == "{name}" and nested.named == (("name", ["original"]),)
    assert first["cards"][0]["metrics"][0].value.value is None
    nested.named[0][1].append("reader mutation")
    nested.template = "reader template"
    headline.args[0].items = ()
    second = cache.get(key(), "powerplay").value
    assert second["cards"][0]["headline"].args[0].items[1].named == (("name", ["original"]),)
    assert second["cards"][0]["metrics"][0].label.template == "{name}"


def test_slot_codec_never_calls_message_initializers_or_virtual_copy_render_access_hooks():
    # Replacing __new__ changes CPython type slots even after descriptor undo.
    # Exercise those native hooks in one child, leaving the test process intact.
    root = Path(__file__).resolve().parents[1]
    source = f"""
import sys
sys.dont_write_bytecode = True
sys.path[:0] = {[str(root / "src"), str(root)]!r}
import pytest
from emerit.app.sheet_cache import SheetCache
from tests.test_sheet_cache_messages import VALUES, key
cache = SheetCache()
expected = list(VALUES)
def forbidden(*args, **kwargs):
    raise AssertionError('Message retention executed an initializer or virtual value hook')
with pytest.MonkeyPatch.context() as blocked:
    for cls in {{type(value) for value in expected}}:
        for name in ('__init__', '__new__', '__getattribute__', '__setattr__', '__copy__', '__deepcopy__', '__reduce__', '__str__', 'render'):
            blocked.setattr(cls, name, forbidden, raising=False)
    assert cache.put(key(), 'powerplay', expected)
    got = cache.get(key(), 'powerplay').value
assert [type(value) for value in got] == [type(value) for value in expected]
assert got == expected and all(one is not two for one, two in zip(got, expected, strict=True))
for name, module in tuple(sys.modules.items()):
    if name == 'emerit' or name.startswith('emerit.') or name == 'tests' or name.startswith('tests.'):
        path = getattr(module, '__file__', None)
        if path:
            from pathlib import Path
            assert Path(path).resolve().is_relative_to(Path({str(root)!r}))
"""
    env = {name: value for name, value in os.environ.items() if not name.startswith("EMERIT_")}
    env["EMERIT_ENV_FILE"] = ""
    result = subprocess.run(
        [sys.executable, "-I", "-c", source], cwd=root, env=env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_unknown_message_subclasses_and_operational_children_are_refused_without_hooks():
    class Foreign(msg.Msg):
        __slots__ = ()

        def __getattribute__(self, _name):
            pytest.fail("An unknown subclass must not be inspected")

        def __deepcopy__(self, _memo):
            pytest.fail("An unknown subclass must not be copied")

    class Operational:
        def __str__(self):
            pytest.fail("An operational child must not be formatted")

        def __reduce__(self):
            pytest.fail("An operational child must not be reduced")

    foreign = object.__new__(Foreign)
    for value in (
        foreign,
        msg.Arg(),
        msg.Msg("{0}", Operational()),
        msg.Msg("{0}", i18n.lang("en")),
        msg.Cap(lambda: None),
    ):
        cache = SheetCache()
        assert not cache.put(key(), "powerplay", value)
        assert cache.get(key(), "powerplay") is None and cache.budget == CacheBudget()
    with pytest.raises(TypeError):
        register_types(msg.Msg)


@pytest.mark.parametrize(
    "field,value",
    [
        ("args", []),
        ("named", []),
        ("named", (("z", 1), ("a", 2))),
        ("named", (("a", 1), ("a", 2))),
        ("named", ((1, "value"),)),
        ("template", 1),
    ],
)
def test_malformed_message_storage_is_refused_without_coercion(field, value):
    original = msg.Msg("{0}", "opaque")
    object.__setattr__(original, field, value)
    cache = SheetCache()
    assert not cache.put(key(), "powerplay", original)
    assert cache.get(key(), "powerplay") is None


def test_missing_inherited_slot_and_malformed_subclass_fields_are_not_retained():
    missing = object.__new__(msg.Plural)
    malformed = msg.Plural("one", "many", 1)
    malformed.count = True
    bad_context = msg.Ctx("context", "template")
    bad_context.context = None
    for value in (missing, malformed, bad_context):
        cache = SheetCache()
        assert not cache.put(key(), "powerplay", value)
        assert cache.budget == CacheBudget()


@pytest.mark.parametrize("value", [None, False, 0, -0.0, -10, 3.5])
def test_scalar_children_keep_exact_type_none_zero_and_signed_float(value):
    cache = SheetCache()
    assert cache.put(key(), "powerplay", msg.Msg("{0}", value))
    received = cache.get(key(), "powerplay").value.args[0]
    assert type(received) is type(value) and received == value
    if type(value) is float:
        assert math.copysign(1, received) == math.copysign(1, value)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_message_children_remain_nonretainable(value):
    assert not SheetCache().put(key(), "powerplay", msg.Num(value))


def test_recursive_and_too_deep_message_children_remain_nonretainable():
    recursive = msg.Msg("{0}")
    recursive.args = (recursive,)
    deep = msg.Msg("leaf")
    for _ in range(130):
        deep = msg.Cap(deep)
    for value in (recursive, deep):
        cache = SheetCache()
        assert not cache.put(key(), "powerplay", value)
        assert cache.budget == CacheBudget()


def test_message_arguments_names_templates_and_readings_share_the_exact_global_budget():
    value = msg.Msg("template {0} {named}", msg.Join((msg.Num(0), "opaque")), named=msg.Term("pp_state", "Exploited"))
    sample = SheetCache()
    assert sample.put(key(), "powerplay", value)
    measured = sample.budget
    assert measured.chars >= len(value.template) + len("named") + len("opaque") + len("pp_state") + len("Exploited")
    exact = SheetCache(max_nodes=measured.nodes, max_chars=measured.chars)
    assert exact.put(key(), "powerplay", value) and exact.budget == measured
    assert not SheetCache(max_nodes=measured.nodes - 1, max_chars=measured.chars).put(key(), "powerplay", value)
    assert not SheetCache(max_nodes=measured.nodes, max_chars=measured.chars - 1).put(key(), "powerplay", value)
    assert not exact.put(key(2), "powerplay", msg.Msg("x" * (measured.chars + 1)))
    assert exact.get(key(), "powerplay").value == value and exact.budget == measured
    assert (exact.max_entries, exact.max_source_addresses) == (12, 32)


def test_typed_messages_do_not_become_immutable_projection_or_admission_keys():
    with pytest.raises(TypeError):
        ProjectionKey(1, "consulted", context=(msg.Msg("opaque"),))
    assert not SheetCache().put(key(), "powerplay", "value", admission=(msg.Term("pp_state", "Exploited"),))


def test_typed_value_invalidation_retains_its_date_and_never_promotes_source_admission():
    cache = SheetCache()
    current = cache.source_revision(1, "powerplay")
    assert cache.put(key(), "powerplay", msg.Msg("Marge"), admission=(("received", 7), 11), received_at=40.0)
    cache.invalidate(1, sections=("powerplay",))
    assert cache.get(key(), "powerplay") is None
    dated = cache.get(key(), "powerplay", allow_dirty=True)
    assert dated.dirty and dated.received_at == 40.0 and dated.admission == (("received", 7), 11)
    assert cache.source_revision(1, "powerplay") != current
