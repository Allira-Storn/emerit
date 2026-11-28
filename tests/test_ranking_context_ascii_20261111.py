"""Byte-identical context accounting against the fixed pre-optimization encoder."""

import hashlib
import json
import math
from pathlib import PureWindowsPath
from types import FunctionType

import pytest

from emerit import ranking_admission as admission
from emerit.app import engine as engine_module
from tests.test_destinations_reader_receipt_20261111 import published as published

pytest_plugins = ("tests.test_ship_roles_engine",)

# Exact _json definition from delivered parent B57DF15D, target BFAAF8CD.
# Only tests compile this fixed reference; production never imports it.
_LEGACY_JSON_SOURCE = 'def _json(value: Any) -> bytes:\n    # Count UTF-8 and JSON escapes before constructing the complete JSON text.\n    # This bounds the encoding, not memory already owned by callers or the\n    # intermediate canonical tree built by input_digest.\n    remaining = _CONTEXT_ENCODING_MAX_BYTES\n    nodes = 0\n    active: set[int] = set()\n\n    def take(size):\n        nonlocal remaining\n        remaining -= size\n        if remaining < 0:\n            raise RankingAdmissionError("Ranking context encoding exceeds its byte limit")\n\n    def inspect(item, depth=0):\n        nonlocal nodes\n        nodes += 1\n        if nodes > 1_000_000 or depth > 256:\n            raise RankingAdmissionError("Ranking context encoding exceeds its structural limits")\n        if item is None:\n            take(4)\n        elif type(item) is bool:\n            take(4 if item else 5)\n        elif type(item) is int:\n            if item.bit_length() > 4096:\n                raise RankingAdmissionError("Ranking context integer exceeds its safety limit")\n            take(len(str(item)))\n        elif type(item) is float:\n            if not math.isfinite(item):\n                raise RankingAdmissionError("Ranking context number is not finite")\n            take(len(repr(item)))\n        elif type(item) is str:\n            take(2)\n            for char in item:\n                ordinal = ord(char)\n                if 0xD800 <= ordinal <= 0xDFFF:\n                    raise RankingAdmissionError("Ranking context contains invalid Unicode")\n                if char in (\'"\', "\\\\", "\\b", "\\f", "\\n", "\\r", "\\t"):\n                    take(2)\n                elif ordinal < 32:\n                    take(6)\n                else:\n                    take(1 if ordinal < 128 else 2 if ordinal < 2048 else 3 if ordinal < 65536 else 4)\n        elif type(item) in (dict, list, tuple):\n            identity = id(item)\n            if identity in active:\n                raise RankingAdmissionError("Ranking context contains a cycle")\n            active.add(identity)\n            try:\n                take(2)\n                if type(item) is dict:\n                    for index, (key, child) in enumerate(item.items()):\n                        if type(key) is not str:\n                            raise RankingAdmissionError("Ranking context JSON keys must be strings")\n                        take(1 + (index > 0))  # Colon and optional comma.\n                        inspect(key, depth + 1)\n                        inspect(child, depth + 1)\n                else:\n                    for index, child in enumerate(item):\n                        take(index > 0)\n                        inspect(child, depth + 1)\n            finally:\n                active.remove(identity)\n        else:\n            raise RankingAdmissionError("Ranking context has an unsupported JSON value")\n\n    inspect(value)\n    try:\n        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)\n        return encoded.encode("utf-8")\n    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:\n        raise RankingAdmissionError("Invalid ranking context") from exc\n'
_LEGACY_JSON_SHA256 = "d4ecf976be1429aa93f236d1ea27fd9b97dc011b7b6af6f10a37ce8fa8eb67d5"


@pytest.fixture
def legacy():
    assert hashlib.sha256(_LEGACY_JSON_SOURCE.encode()).hexdigest() == _LEGACY_JSON_SHA256
    namespace = dict(vars(admission))
    exec(compile(_LEGACY_JSON_SOURCE, "<fixed-previous-json>", "exec"), namespace)
    for name in ("input_digest", "make_context", "_context_digest"):
        original = getattr(admission, name)
        function = FunctionType(original.__code__, namespace, name, original.__defaults__, original.__closure__)
        function.__kwdefaults__ = original.__kwdefaults__
        namespace[name] = function
    return namespace


def _outcome(function, value):
    try:
        return "ok", function(value)
    except admission.RankingAdmissionError as exc:
        return "refused", type(exc), str(exc)


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        0,
        -1,
        -0.0,
        1.25,
        "",
        "plain ASCII",
        'quote"slash\\',
        "\x7f",
        "é",
        "🚀",
        {"z": [1, "é"], "a": {"second": False, "first": None}},
        *[chr(i) for i in range(32)],
    ],
)
def test_json_bytes_match_fixed_previous_and_standard_encoding(legacy, value):
    expected = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    assert admission._json(value) == legacy["_json"](value) == expected


@pytest.mark.parametrize("value", ["x" * 126, '"' * 63, "\\" * 63, "🚀" * 31, "\x01" * 21, "é" * 63])
def test_exact_budget_and_one_byte_over_match_previous(legacy, monkeypatch, value):
    expected = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    monkeypatch.setattr(admission, "_CONTEXT_ENCODING_MAX_BYTES", len(expected))
    legacy["_CONTEXT_ENCODING_MAX_BYTES"] = len(expected)
    assert admission._json(value) == legacy["_json"](value) == expected
    monkeypatch.setattr(admission, "_CONTEXT_ENCODING_MAX_BYTES", len(expected) - 1)
    legacy["_CONTEXT_ENCODING_MAX_BYTES"] -= 1
    actual = _outcome(admission._json, value)
    assert actual == _outcome(legacy["_json"], value)
    assert actual[0] == "refused" and "byte limit" in actual[2]


@pytest.mark.parametrize("function", ["_json", "input_digest"])
@pytest.mark.parametrize("value", ["x" * 127, '"' * 64, "\\" * 64, "🚀" * 32, "\x01" * 22, ["x" * 20] * 8])
def test_oversized_values_refuse_before_complete_json(legacy, monkeypatch, function, value):
    monkeypatch.setattr(admission, "_CONTEXT_ENCODING_MAX_BYTES", 128)
    legacy["_CONTEXT_ENCODING_MAX_BYTES"] = 128
    calls = []

    def forbidden(*_args, **_kwargs):
        calls.append(True)
        raise AssertionError("Encoding must follow the complete byte-budget check")

    monkeypatch.setattr(admission.json, "dumps", forbidden)
    actual = _outcome(getattr(admission, function), value)
    assert actual == _outcome(legacy[function], value)
    assert actual[0] == "refused" and "byte limit" in actual[2]
    assert calls == []


def test_bounded_prefix_keeps_byte_refusal_before_later_invalid_unicode(legacy, monkeypatch):
    monkeypatch.setattr(admission, "_CONTEXT_ENCODING_MAX_BYTES", 128)
    legacy["_CONTEXT_ENCODING_MAX_BYTES"] = 128
    value = "x" * 200 + "\ud800"
    actual = _outcome(admission._json, value)
    assert actual == _outcome(legacy["_json"], value)
    assert actual[0] == "refused" and "byte limit" in actual[2]


def _cycle():
    value = []
    value.append(value)
    return value


def _deep(levels):
    value = None
    for _ in range(levels):
        value = [value]
    return value


@pytest.mark.parametrize(
    "factory",
    [
        lambda: "\ud800",
        lambda: math.nan,
        lambda: math.inf,
        lambda: 1 << 4097,
        _cycle,
        lambda: _deep(257),
        lambda: {1: "unsupported JSON key"},
        object,
    ],
)
def test_json_refusal_type_reason_and_order_match_previous(legacy, factory):
    value = factory()
    actual = _outcome(admission._json, value)
    assert actual == _outcome(legacy["_json"], value)
    assert actual[0] == "refused"


@pytest.mark.parametrize(
    "factory", [lambda: "\ud800", lambda: math.nan, lambda: 1 << 4097, _cycle, lambda: _deep(65), object]
)
def test_input_refusals_match_previous(legacy, factory):
    value = factory()
    actual = _outcome(admission.input_digest, value)
    assert actual == _outcome(legacy["input_digest"], value)
    assert actual[0] == "refused"


def test_shared_values_are_charged_each_time(legacy, monkeypatch):
    shared = ["x" * 60]
    value = [shared, shared]
    encoded = legacy["_json"](value)
    monkeypatch.setattr(admission, "_CONTEXT_ENCODING_MAX_BYTES", len(encoded) - 1)
    legacy["_CONTEXT_ENCODING_MAX_BYTES"] = len(encoded) - 1
    actual = _outcome(admission._json, value)
    assert actual == _outcome(legacy["_json"], value)
    assert actual[0] == "refused" and "byte limit" in actual[2]


def test_canonical_order_types_and_mutation_remain_observable(legacy):
    values = [None, False, 0, 0.0, -0.0, "0", [0], (0,), {0}, frozenset({0}), PureWindowsPath("synthetic/path")]
    received = [admission.input_digest(value) for value in values]
    assert received == [legacy["input_digest"](value) for value in values]
    assert len(set(received)) == len(values)
    first = {"é": 1, "a": {"z", "a"}}
    reordered = {"a": {"a", "z"}, "é": 1}
    assert admission.input_digest(first) == admission.input_digest(reordered) == legacy["input_digest"](first)
    before = admission.input_digest(first)
    first["é"] = 2
    assert admission.input_digest(first) == legacy["input_digest"](first) != before


@pytest.fixture
def captured_native_inputs(monkeypatch):
    received = []
    original = engine_module.AppEngine._ranking_context_arguments

    def capture(*args, **kwargs):
        arguments = original(*args, **kwargs)
        received.append((args[4], args[5], arguments))
        return arguments

    monkeypatch.setattr(engine_module.AppEngine, "_ranking_context_arguments", staticmethod(capture))
    return received


@pytest.fixture
def native_context(captured_native_inputs, published):
    return captured_native_inputs, published


def test_real_native_publication_context_matches_fixed_previous(legacy, native_context):
    captured, (engine, _settings, proof) = native_context
    assert captured and proof.count == 9 and engine._ranking_publication.current
    for settings, rules, arguments in captured:
        old = legacy["make_context"](settings, rules, **arguments)
        new = admission.make_context(settings, rules, **arguments)
        assert new == old
        assert admission._context_digest(new) == legacy["_context_digest"](old) == proof.context_digest
        assert admission.input_digest((settings, rules, arguments)) == legacy["input_digest"](
            (settings, rules, arguments)
        )
