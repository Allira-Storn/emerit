# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ranking composition preserves native operations and explicit contexts."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from emerit import i18n, terms
from emerit import rank_prose as prose
from emerit.msg import Arg, Ctx, Msg


def test_native_large_integer_and_one_format_before_projection():
    calls = []

    class Number:
        def __format__(self, spec):
            calls.append(spec)
            return "precise"

    with prose.structured():
        large = prose.native(2**53 + 1)
        value = prose.native(Number(), ".2f")
        message = prose.text("{0}/{1}", large, value)
    assert prose.render(message, prose.canonical("fr")) == "9007199254740993/precise"
    assert prose.render(message, prose.RankProseContext(i18n.lang("en"), "en")) == "9007199254740993/precise"
    assert calls == [".2f"]


def test_native_refusal_precedes_later_arguments():
    calls = []

    class Refusal:
        def __format__(self, spec):
            calls.append("format")
            raise ValueError("native refusal")

    def later():
        calls.append("later")
        return 4

    with prose.structured(), pytest.raises(ValueError, match="native refusal"):
        prose.text("{0}/{1}", prose.native(Refusal(), "g"), prose.native(later()))
    assert calls == ["format"]


def test_foreign_site_argument_keeps_native_format_refusal():
    from emerit import score

    class ForeignArgument(Arg):
        def render(self, lang, code):
            return "opaque external site"

        def __format__(self, spec):
            raise ValueError("opaque native format refusal")

    work = SimpleNamespace(rigs=1, sorties=1, per_rig=30, setup_seconds=60, end_seconds=30)
    with pytest.raises(ValueError, match="opaque native format refusal"):
        score.rhino_rate_text(work, ForeignArgument())
    with prose.structured(), pytest.raises(ValueError, match="opaque native format refusal"):
        score.rhino_rate_text(work, ForeignArgument())


def test_foreign_basket_detail_add_refusal_is_kept():
    from emerit import score
    from emerit.rules import load_rules
    from emerit.trials import TrialSummary

    class Foreign(str):
        def __add__(self, right):
            raise ValueError("foreign basket add refusal")

    rules = load_rules()
    basket = score.Factor(42.0, "site", Foreign("opaque external basket detail"))
    with pytest.raises(ValueError, match="foreign basket add refusal"):
        score.score_candidate(12345, "laser", TrialSummary(), score.Calibration(), rules, basket=basket)
    with prose.structured(), pytest.raises(ValueError, match="foreign basket add refusal"):
        score.score_candidate(12345, "laser", TrialSummary(), score.Calibration(), rules, basket=basket)


def test_foreign_sorties_count_does_not_add_a_raw_getter():
    from emerit import score

    class Foreign(prose.Native):
        def __format__(self, spec):
            return "opaque foreign sorties count"

        def __getattribute__(self, key):
            if key == "value":
                raise AssertionError("foreign raw getter")
            return object.__getattribute__(self, key)

    work = SimpleNamespace(rigs=1, sorties=Foreign("unused", 1), per_rig=30, setup_seconds=60, end_seconds=30)
    public = score.rhino_rate_text(work, "opaque place")
    with prose.structured():
        result = score.rhino_rate_text(work, "opaque place")
    assert prose.render(result, prose.canonical("fr")) == public


def test_native_string_subclass_basket_accepts_owned_suffix():
    from emerit import score
    from emerit.rules import load_rules
    from emerit.trials import TrialSummary

    class Opaque(str):
        pass

    rules = load_rules()
    basket = score.Factor(42.0, "site", Opaque("opaque external basket detail"))
    context = score.Context(merit_bonus=0.1, merit_bonus_label="opaque external bonus label")
    public = score.score_candidate(12345, "laser", TrialSummary(), score.Calibration(), rules, context, basket=basket)
    with prose.structured():
        result = score.score_candidate(
            12345, "laser", TrialSummary(), score.Calibration(), rules, context, basket=basket
        )
    assert prose.render(result.merits_per_ton.detail, prose.canonical("fr")) == public.merits_per_ton.detail


def test_conversion_preserves_native_order_and_refusal():
    calls = []

    class Value:
        def __repr__(self):
            calls.append("repr")
            return "quoted"

    def spec():
        calls.append("spec")
        return ">8"

    with prose.structured():
        value = prose.native(prose.converted(Value(), 114), spec())
    assert calls == ["repr", "spec"]
    assert prose.render(value, prose.canonical("fr")) == "  quoted"


def test_nested_mode_resets_on_exception_and_is_thread_local():
    marker = object()
    source = prose.RuleSource(marker, True)
    assert not prose.is_structured()
    with prose.structured(source):
        assert prose.rules_source_for(marker) is source
        with pytest.raises(RuntimeError), prose.structured():
            assert prose.rules_source_for(marker) is None
            raise RuntimeError("nested")
        assert prose.rules_source_for(marker) is source
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert not pool.submit(prose.is_structured).result()
    assert not prose.is_structured()


def test_loader_receipts_match_identity_only_and_reset():
    first, equal = {"value": 1}, {"value": 1}
    with prose.capture_rules() as capture:
        prose.record_loaded_rules(first, bundled=True)
        assert capture.source_for(first).bundled
        assert capture.source_for(equal) is None
        with prose.capture_rules() as nested:
            prose.record_loaded_rules(equal, bundled=False)
            assert not nested.source_for(equal).bundled
            assert capture.source_for(equal) is None
        prose.record_loaded_rules(equal, bundled=False)
        assert not capture.source_for(equal).bundled
    with prose.capture_rules() as fresh:
        assert fresh.source_for(first) is None


@pytest.mark.parametrize(
    "value,one", [(0, False), (1, True), (1.25, False), (1.9, False), (True, True), (2**53 + 1, False)]
)
def test_exact_plural_counts_are_captured_without_rounding(value, one):
    with prose.structured():
        argument = prose.native(value, ".0f")
        result = prose.counted_text((Ctx("other", "{0}", argument), Ctx("one", "{0}", argument)), (prose.count_ref(0),))
    assert result.counts == (value,)
    assert prose._one(result.counts[0]) is one


def test_count_ref_unwraps_decimal_helper_without_reformatting():
    with prose.structured():
        argument = prose.legacy_decimal_replace(prose.native(1.25, ".1f"))
        result = prose.plural_text(("{0}", "{0}"), prose.count_ref(0), argument)
    assert result.count == 1.25
    assert prose.render(result, prose.canonical("fr")) == "1,2"


def test_foreign_count_grammar_never_calls_numeric_hooks():
    class Foreign:
        def __format__(self, spec):
            return "one"

        def __eq__(self, other):
            raise AssertionError("foreign equality")

    with prose.structured():
        result = prose.plural_text(("{0}", "{0}"), prose.count_ref(0), prose.native(Foreign()))
    assert not prose._one(result.count)
    assert prose.render(result, prose.RankProseContext(i18n.lang("en"), "en")) == "one"


def test_game_term_reader_runs_at_native_point_once(monkeypatch):
    calls = []
    original = terms.term

    def reader(family, key, lang=None, *, short=False):
        calls.append((family, key, lang, short))
        return original(family, key, lang, short=short)

    monkeypatch.setattr(terms, "term", reader)
    with prose.structured():
        term = prose.term("effect", "undermining")
    assert calls == [("effect", "undermining", None, False)]
    assert prose.render(term, prose.canonical("fr")) == original("effect", "undermining", "fr")
    assert prose.render(term, prose.RankProseContext(i18n.lang("en"), "en")) == original("effect", "undermining", "en")
    assert calls == [
        ("effect", "undermining", None, False),
        ("effect", "undermining", "fr", False),
        ("effect", "undermining", "en", False),
    ]


def test_compatibility_does_not_coerce_or_fill_metadata():
    context = prose.canonical("fr")
    data = {
        "prose_language": "fr",
        "prose_version": True,
        "terms": "fr",
        "check_points_version": "1",
        "market_selection": 12,
    }
    result = prose.run_compatibility(data, context, selection_stamp="12", checks_signature=1)
    assert result.mismatches == ("prose_version", "checks", "market_selection")
    assert result.stored_context is None
    assert data["prose_version"] is True
    empty = prose.run_compatibility(None, context, selection_stamp="", checks_signature=1)
    assert empty.mismatches == ("prose_language", "prose_version", "terms", "checks", "market_selection")


def test_old_valid_version_is_readable_but_not_compatible():
    data = {
        "prose_language": "en",
        "prose_version": 2,
        "terms": "fr",
        "check_points_version": 1,
        "market_selection": "selection",
    }
    result = prose.run_compatibility(
        data, prose.RankProseContext(i18n.lang("en"), "fr"), selection_stamp="selection", checks_signature=1
    )
    assert result.mismatches == ("prose_version",)
    assert result.stored_context.key == ("en", "fr", 2)


def test_opaque_names_and_custom_text_stay_opaque():
    opaque = "mérites {0} Torval's Mine"
    with prose.structured():
        message = prose.text("{0}", prose.native(opaque))
    assert isinstance(message, Msg)
    assert prose.render(message, prose.RankProseContext(i18n.lang("en"), "en")) == opaque


def test_rhino_producer_keeps_two_rig_reads_with_divergent_values():
    from emerit import score

    trace = []

    class Work:
        sorties = 2
        per_rig = 40.0
        setup_seconds = 60.0
        end_seconds = 30.0

        def __init__(self):
            self.values = iter((1, 2))

        @property
        def rigs(self):
            value = next(self.values)
            trace.append(value)
            return value

    with prose.structured():
        result = score.rhino_rate_text(Work(), "opaque site")
    rendered = prose.render(result, prose.canonical("fr"))
    assert trace == [1, 2]
    assert "1 foreuses" in rendered
    assert "opaque site" in rendered


def test_rig_native_format_refusal_prevents_second_getter():
    from emerit import score

    trace = []

    class Value:
        def __format__(self, spec):
            trace.append(("format", spec))
            raise ValueError("rig format refusal")

    class Work:
        @property
        def rigs(self):
            trace.append("rigs")
            return Value()

    with prose.structured(), pytest.raises(ValueError, match="rig format refusal"):
        score.rhino_rate_text(Work(), "site")
    assert trace == ["rigs", ("format", "")]


def test_delivery_base_reuses_the_captured_squadron_bonus_once():
    from emerit import loops, score
    from emerit.rules import load_rules

    formats = []

    class Bonus(float):
        def __format__(self, spec):
            formats.append(spec)
            return super().__format__(spec)

    target = loops.Target(loops.Place(17, "Opaque Home", None), "reinforcing", merit_bonus=Bonus(0.1))
    with prose.structured():
        result = loops._unit_value(target, load_rules(), score.Calibration(), "Arissa Lavigny-Duval")
    assert formats == ["+.0%"]
    rendered = prose.render(result.text, prose.canonical("fr"))
    assert ", avantage d'escadron +10%" in rendered
    assert ", puis ton avantage" not in rendered
    assert formats == ["+.0%"]


def test_local_delivery_count_ref_does_not_reread_display_getters():
    from emerit import loops
    from emerit.rules import load_rules

    reads = []

    class Measured:
        deliveries = 3
        excluded = 0

        @property
        def per_unit(self):
            reads.append("rate")
            return 1.25

        @property
        def units(self):
            reads.append("units")
            return 2**53 + 1

    target = loops.Target(loops.Place(17, "Opaque Home", None), "reinforcing")
    calibration = SimpleNamespace(loops=SimpleNamespace(deliveries={(17, "reinforcing"): Measured()}))
    with prose.structured():
        result = loops._unit_value(target, load_rules(), calibration, "Arissa Lavigny-Duval")
    assert reads == ["rate", "units", "rate"]
    assert result.text.counts == (1.25, 3, 2**53 + 1)
    assert "1,25 mérites" in prose.render(result.text, prose.canonical("fr"))


@pytest.mark.parametrize("method", ["laser", "core", "planetary"])
@pytest.mark.parametrize("effect", ["acquisition", "undermining", "reinforcing"])
@pytest.mark.parametrize("has_basket", [False, True])
def test_score_structured_projection_preserves_canonical_facts(method, effect, has_basket):
    from emerit import score
    from emerit.rules import load_rules
    from emerit.trials import TrialSummary

    rules = load_rules()
    context = score.Context(activity=effect, merit_bonus=0.1, merit_bonus_label="opaque custom advantage")
    calibration = score.Calibration()
    basket = score.Factor(42.0, "site", "opaque basket provenance") if has_basket else None
    public = score.score_candidate(12345, method, TrialSummary(), calibration, rules, context, basket=basket)
    with prose.structured():
        structured = score.score_candidate(12345, method, TrialSummary(), calibration, rules, context, basket=basket)

    def project(value):
        if isinstance(value, Msg | Arg):
            return prose.render(value, prose.canonical("fr"))
        if isinstance(value, dict):
            return {key: project(item) for key, item in value.items()}
        if isinstance(value, tuple):
            return tuple(project(item) for item in value)
        if isinstance(value, list):
            return [project(item) for item in value]
        return value

    assert project(structured.as_dict()) == public.as_dict()
