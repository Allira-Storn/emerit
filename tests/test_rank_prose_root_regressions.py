# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Independent regressions for ranking counts, absence and late terms."""

import gettext
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

from emerit import i18n, loops, score
from emerit import rank_prose as prose
from emerit.msg import Arg, Msg
from emerit.rules import load_rules


class ContextCatalogue(gettext.NullTranslations):
    def pgettext(self, context, template):
        return context


def test_missing_transport_origin_remains_an_explanation():
    rules = load_rules()
    target = loops.Target(loops.Place(17, "Opaque Target", (1, 2, 3)), "reinforcing")
    ctx = loops.LoopContext(
        None,
        power="Arissa Lavigny-Duval",
        own=(),
        capacity=None,
        required_pad="L",
        max_age_hours=24,
        now=datetime(2026, 10, 10, 9, tzinfo=UTC),
    )
    public, _ = loops._transport_line(target, ctx, rules, score.Calibration(), "opaque label")
    with prose.structured():
        structured, _ = loops._transport_line(target, ctx, rules, score.Calibration(), "opaque label")
    assert prose.render(structured.detail, prose.canonical("fr")) == public.detail


def test_one_way_one_jump_uses_captured_count():
    measures = SimpleNamespace(
        route=lambda *_: (),
        one_way=lambda *_: (SimpleNamespace(seconds=120, jumps=1),),
    )
    target = loops.Target(loops.Place(17, "Opaque Target", None), "reinforcing")
    origin = loops.Place(18, "Opaque Origin", None)
    public = loops._measured_route(origin, target, measures)
    with prose.structured():
        structured = loops._measured_route(origin, target, measures)
    assert prose.render(structured.text, prose.canonical("fr")) == public.text
    en = prose.RankProseContext(i18n.Lang("en", ContextCatalogue()), "en")
    assert prose.render(structured.text, en) == "ranking.e3-319.count.ss"


def test_empty_vulnerabilities_keep_canonical_fallback():
    rules = replace(load_rules(), vulnerabilities={})
    public = score.max_system_factor(score.Calibration(), rules)
    with prose.structured():
        structured = score.max_system_factor(score.Calibration(), rules)
    assert structured["targets"] == public["targets"] == []
    assert structured["value"] == public["value"]
    assert public["label"] == "puissance non vulnérable en SSP et BFP Standard"
    assert prose.render(structured["label"], prose.canonical("fr")) == "puissance non vulnérable en SSP et BFP standard"


def test_stale_sales_keep_penalty_details_structured():
    rules = load_rules()
    context = score.Context(activity="undermining", ssp="standard", bfp="standard", system_stale=1)
    public = score.penalty_factor(context, score.Calibration(), rules)
    with prose.structured():
        structured = score.penalty_factor(context, score.Calibration(), rules)
    assert structured.value == public.value
    assert prose.render(structured.detail, prose.canonical("fr")) == public.detail
    assert isinstance(structured.detail, Msg | Arg)


def test_fractional_one_way_count_remains_raw():
    measures = SimpleNamespace(
        route=lambda *_: (),
        one_way=lambda *_: (SimpleNamespace(seconds=120, jumps=1), SimpleNamespace(seconds=120, jumps=2)),
    )
    target = loops.Target(loops.Place(17, "Opaque Target", None), "reinforcing")
    with prose.structured():
        result = loops._measured_route(loops.Place(18, "Opaque Origin", None), target, measures)
    assert result.text.counts == (1.5, 2)
