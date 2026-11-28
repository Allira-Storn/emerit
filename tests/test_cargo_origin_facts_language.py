# SPDX-License-Identifier: GPL-3.0-or-later
"""Cargo-origin advice keeps source order, current inventory and captured languages."""

from __future__ import annotations

import html
import inspect
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present
from tests.test_candidates import RULES
from tests.test_here_screen import _candidate


@pytest.fixture(autouse=True)
def isolated_context():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def mark(key, client):
    word = terms.term("commodity", key, client)
    canonical = terms.canonical("commodity", key)
    return word if canonical is None else f"\x0ecommodity\x1f{canonical}\x1f{client}\x1e{word}\x0f"


QUAY_END = {
    "en": ", with no merits. This is the overflow from the hold: sell it for credits rather than keep it in space"
    " that could hold ore that earns merits.",
    "fr": ", sans mérite. C'est ce qui dépassait la soute : vends-le pour les crédits plutôt que de lui garder la"
    " place de minerai payant.",
}
BACKLOG_END = {
    "en": ", with no merits. Make room before the hold fills so the refinery has no backlog to release.",
    "fr": ", sans mérite. Fais de la place avant que la soute soit pleine : la raffinerie n'aura alors rien en"
    " retard à rendre.",
}


def quay_expected(ui, client, one="platinum", many="osmium"):
    if ui == "en":
        return (
            f"{mark(one, client)}: 1 t produced by the refinery while docked; "
            f"{mark(many, client)}: 6 t produced by the refinery while docked" + QUAY_END[ui]
        )
    return (
        f"{mark(one, client)} : 1 t sortie de la raffinerie à quai ; "
        f"{mark(many, client)} : 6 t sorties de la raffinerie à quai" + QUAY_END[ui]
    )


def backlog_expected(ui, client):
    if ui == "en":
        return (
            f"{mark('platinum', client)}: ≈ 1 t produced by the refinery after the hold filled; "
            f"{mark('osmium', client)}: ≈ 6 t produced by the refinery after the hold filled" + BACKLOG_END[ui]
        )
    return (
        f"{mark('platinum', client)} : ≈ 1 t rendue par la raffinerie après soute pleine ; "
        f"{mark('osmium', client)} : ≈ 6 t rendues par la raffinerie après soute pleine" + BACKLOG_END[ui]
    )


def context(ui, client):
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    return i18n.lang(ui, strict=True)


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_source_order_precedes_clamp_and_grammar_uses_the_clamped_tonnes(ui, client):
    language = context(ui, client)
    origins = {"osmium": 6, "platinum": 99, "gold": 1, "silver": 0}
    hold = {"platinum": 1, "osmium": 6, "gold": 0, "silver": 4}
    before = deepcopy((origins, hold))
    globals_before = i18n.current(), terms.current()
    quay = present.quay_fact(origins, hold, lang=language, terms_code=client)
    backlog = present.backlog_fact(origins, hold, lang=language, terms_code=client)
    assert quay == quay_expected(ui, client)
    assert backlog == backlog_expected(ui, client)
    assert "≈" not in quay and backlog.count("≈") == 2
    assert (origins, hold) == before and (i18n.current(), terms.current()) == globals_before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_source_ties_use_keys_and_the_existing_integer_and_unknown_term_protocol(ui, client):
    language = context(ui, client)
    origins = {"silver": 9, "gold": 9, "Opaque & <cargo>": 3.9}
    hold = {"silver": 6, "gold": 1.9, "Opaque & <cargo>": 1.9}
    # Source ties are ordered by keys, not translated names or clamped quantities.
    first = quay_expected(ui, client, "gold", "silver")
    unknown = terms.term("commodity", "Opaque & <cargo>", client)
    tail = (
        f"{unknown}: 1 t produced by the refinery while docked"
        if ui == "en"
        else f"{unknown} : 1 t sortie de la raffinerie à quai"
    )
    expected = first.removesuffix(QUAY_END[ui]) + ("; " if ui == "en" else " ; ") + tail + QUAY_END[ui]
    before = deepcopy((origins, hold))
    assert present.quay_fact(origins, hold, lang=language, terms_code=client) == expected
    assert (origins, hold) == before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize(
    "origin,hold",
    [
        ({}, {}),
        ({"gold": 2}, {}),
        ({"gold": 2}, {"silver": 2}),
        ({"gold": 0}, {"gold": 2}),
        ({"gold": 2}, {"gold": None}),
        ({"gold": -2}, {"gold": 3}),
    ],
)
def test_origins_without_positive_current_intersection_are_absent(ui, origin, hold):
    before = deepcopy((origin, hold))
    assert present.quay_fact(origin, hold, lang=i18n.lang(ui, strict=True)) is None
    assert present.backlog_fact(origin, hold, lang=i18n.lang(ui, strict=True)) is None
    assert (origin, hold) == before


def low_inputs(penalty=0.8):
    candidate = _candidate(
        merit_score={"penalty": {"value": penalty}},
        evidence={
            "cargo_capacity": 60,
            "ring_options": {
                "Ring": {
                    "options": [
                        {"commodity": "platinum", "usable": True, "merits_per_ton": 125},
                        {"commodity": "osmium", "usable": True, "merits_per_ton": 125},
                        {"commodity": "gold", "usable": False, "merits_per_ton": 9999},
                        {"commodity": "silver", "usable": True, "merits_per_ton": 0},
                    ]
                }
            },
        },
    )
    hold = {"gallite": 12.5, "indite": 12, "platinum": 20, "osmium": 12}
    plan = {
        "items": [
            {"commodity": "gallite", "best": {"merits": 1000, "sellable": 1}},
            {"commodity": "platinum", "best": {"merits": 2000, "sellable": 20}},
            {"commodity": "osmium", "best": {"merits": 240, "sellable": 12}},
            {"commodity": "gallite", "best": {"merits": 120, "sellable": 10}},
        ]
    }
    return candidate, hold, plan


def low_expected(ui, client, reference="100"):
    no_sale = "merit estimate unavailable" if ui == "en" else "estimation des mérites indisponible"
    unit = "merits/t" if ui == "en" else "mérites/t"
    return (
        f"{mark('gallite', client)} (12.5 t, 12 {unit}), {mark('indite', client)} (12 t, {no_sale}), "
        f"{mark('osmium', client)} (12 t, 20 {unit})"
        + (
            f"; reference: {mark('platinum', client)} at {reference} {unit}"
            if ui == "en"
            else f" ; référence {mark('platinum', client)} {reference} {unit}"
        )
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_low_value_keeps_first_maximum_last_plan_item_and_stable_int_ties(ui, client):
    language = context(ui, client)
    candidate, hold, plan = low_inputs()
    before = deepcopy((candidate, hold, plan))
    globals_before = i18n.current(), terms.current()
    assert present.low_value_cargo(candidate, hold, plan, RULES, lang=language, terms_code=client) == low_expected(
        ui, client
    )
    assert (candidate, hold, plan) == before and (i18n.current(), terms.current()) == globals_before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("penalty", [0, None, 1])
def test_zero_penalty_retains_the_existing_or_one_fallback(ui, penalty):
    candidate, hold, plan = low_inputs(penalty)
    assert present.low_value_cargo(candidate, hold, plan, RULES, lang=i18n.lang(ui, strict=True), terms_code="en") == (
        low_expected(ui, "en", "125")
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("reason", ["hold", "plan", "reference", "threshold", "zero_sellable", "zero_merits"])
def test_low_value_absences_strict_threshold_and_zero_details(ui, reason):
    candidate, hold, plan = low_inputs()
    expected = None
    if reason == "hold":
        hold = {}
    elif reason == "plan":
        plan = None
    elif reason == "reference":
        candidate["evidence"]["ring_options"] = {}
    elif reason == "threshold":
        hold = {"gallite": 3}
        plan = {"items": [{"commodity": "gallite", "best": {"merits": 75, "sellable": 3}}]}
    else:
        hold = {"gallite": 3}
        plan = {
            "items": [
                {
                    "commodity": "gallite",
                    "best": {
                        "merits": 0 if reason == "zero_merits" else 500,
                        "sellable": 0 if reason == "zero_sellable" else 3,
                    },
                }
            ]
        }
        detail = (
            ("no merit gain estimated" if reason == "zero_merits" else "no tonnage counted for merits")
            if ui == "en"
            else (
                "aucun gain en mérites estimé" if reason == "zero_merits" else "aucun tonnage retenu pour les mérites"
            )
        )
        expected = f"{mark('gallite', 'en')} (3 t, {detail})" + (
            f"; reference: {mark('platinum', 'en')} at 100 merits/t"
            if ui == "en"
            else f" ; référence {mark('platinum', 'en')} 100 mérites/t"
        )
    before = deepcopy((candidate, hold, plan))
    assert (
        present.low_value_cargo(candidate, hold, plan, RULES, lang=i18n.lang(ui, strict=True), terms_code="en")
        == expected
    )
    assert (candidate, hold, plan) == before


def received_guide():
    candidate, _, _ = low_inputs()
    candidate["evidence"]["cargo_capacity"] = 20
    hold = {"platinum": 6, "gallite": 4, "indite": 2}
    items = [
        {
            "commodity": "platinum",
            "best": {"merits": 600, "sellable": 6, "station": "Opaque & <Port>", "sell_price": 250000, "pad": "L"},
        },
        {
            "commodity": "gallite",
            "best": {"merits": 40, "sellable": 4, "station": "Opaque & <Port>", "sell_price": 10000, "pad": "L"},
        },
    ]
    guide = {
        "candidate": candidate,
        "sale_plan": {"items": items, "total_merits": 640},
        "quay_cargo": {"platinum": 8},
        "backlog_cargo": {"gallite": 9},
    }
    return guide, {"hold": hold, "hold_known": True, "cargo_count": 12}


def expected_facts(ui, client):
    if ui == "en":
        backlog = f"{mark('gallite', client)}: ≈ 4 t produced by the refinery after the hold filled" + BACKLOG_END[ui]
        quay = f"{mark('platinum', client)}: 6 t produced by the refinery while docked" + QUAY_END[ui]
        ignore = (
            f"{mark('gallite', client)} (4 t, 10 merits/t), "
            f"{mark('indite', client)} (2 t, merit estimate unavailable); reference: {mark('platinum', client)} at 100 merits/t"
        )
    else:
        backlog = f"{mark('gallite', client)} : ≈ 4 t rendues par la raffinerie après soute pleine" + BACKLOG_END[ui]
        quay = f"{mark('platinum', client)} : 6 t sorties de la raffinerie à quai" + QUAY_END[ui]
        ignore = (
            f"{mark('gallite', client)} (4 t, 10 mérites/t), "
            f"{mark('indite', client)} (2 t, estimation des mérites indisponible) ; référence {mark('platinum', client)} 100 mérites/t"
        )
    return [
        sheet.Fact(
            "backlog", "Refinery output after a full hold" if ui == "en" else "Rendu après soute pleine", backlog
        ),
        sheet.Fact("quay", "Refinery remainder" if ui == "en" else "Reliquat de raffinerie", quay),
        sheet.Fact("ignore", "Ignore" if ui == "en" else "À ignorer", ignore, strong=True, tone="warn"),
    ]


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_complete_facts_precede_strict_complement_and_real_facet_rendering(ui, client, monkeypatch):
    guide, live = received_guide()
    before = deepcopy((guide, live))
    language = context(ui, client)
    shown = present.synthesis(guide, live, RULES, lang=language, terms_code=client)
    cargo_keys = {"backlog", "quay", "ignore"}
    facts = [f for f in shown.facts if f.key in cargo_keys]
    assert facts == expected_facts(ui, client)
    assert [f.key for f in shown.facts] == ["verdict", "backlog", "quay", "potential", "ignore"]
    saved = deepcopy(shown)
    projected = present.here_facets({"synthesis": shown}, lang=language)["todo"]
    assert [f for f in projected.facts if f.key in cargo_keys] == facts
    assert shown == saved
    text = sheet.render_text(projected)
    rendered = sheet.render_html_doc(projected, lang=language)
    assert sheet.TERM_OPEN not in text and sheet.TERM_CLOSE not in text
    for fact in facts:
        assert sheet.plain(fact.value) in text
    for key in ("platinum", "gallite", "indite"):
        word = terms.term("commodity", key, client)
        tip = terms.tip("commodity", key, client, translate=language.tr)
        encoded = html.escape(tip, quote=True).replace("\n", "&#10;")
        if tip:
            assert f'<span title="{encoded}">{html.escape(word)}</span>' in rendered
        else:
            assert tip == "" and html.escape(word) in rendered
            assert f'<span title="">{html.escape(word)}</span>' not in rendered
    # Only the already-asserted cargo facts may differ from canonical helper output.
    for name in ("quay_fact", "backlog_fact", "low_value_cargo"):
        original = getattr(present, name)

        def canonical(*args, _original=original, **_kwargs):
            return _original(*args)

        monkeypatch.setattr(present, name, canonical)
    control = present.synthesis(guide, live, RULES, lang=language, terms_code=client)
    old = {f.key: f for f in control.facts if f.key in cargo_keys}
    restored = replace(shown, facts=[old[f.key] if f.key in cargo_keys else f for f in shown.facts])
    assert restored == control and (guide, live) == before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("state", ["live_empty", "unknown", "no_hold", "no_longer_carried"])
def test_synthesis_honours_live_empty_unknown_and_current_cargo(ui, state):
    guide, live = received_guide()
    if state == "live_empty":
        live.update(quay_cargo={}, backlog_cargo={})
    elif state == "unknown":
        live["hold_known"] = False
    elif state == "no_hold":
        live["hold"] = {}
    else:
        live["hold"] = {"silver": 2}
        guide["sale_plan"] = None
    before = deepcopy((guide, live))
    doc = present.synthesis(guide, live, RULES, lang=i18n.lang(ui, strict=True))
    assert not {f.key for f in doc.facts} & {"quay", "backlog"}
    if state != "live_empty":
        assert not any(f.key == "ignore" for f in doc.facts)
    assert (guide, live) == before


def test_none_language_preserves_legacy_text_and_stray_client_is_inert():
    for name in ("quay_fact", "backlog_fact", "low_value_cargo"):
        signature = inspect.signature(getattr(present, name))
        for option in ("lang", "terms_code"):
            assert signature.parameters[option].kind is inspect.Parameter.KEYWORD_ONLY
            assert signature.parameters[option].default is None
    commodity = terms.term("commodity", "platinum", "fr")
    assert present.quay_fact({"platinum": 9}, {"platinum": 1}) == (
        f"{commodity} : 1 t sorties de la raffinerie à quai" + QUAY_END["fr"]
    )
    assert present.backlog_fact({"platinum": 9}, {"platinum": 1}) == (
        f"{commodity} : ≈ 1 t rendues par la raffinerie après soute pleine" + BACKLOG_END["fr"]
    )
    candidate, hold, plan = low_inputs()
    expected = (
        f"{terms.term('commodity', 'gallite', 'fr')} (12.5 t, 12 mérites/t), "
        f"{terms.term('commodity', 'indite', 'fr')} (12 t, estimation des mérites indisponible), "
        f"{terms.term('commodity', 'osmium', 'fr')} (12 t, 20 mérites/t) ; référence {commodity} 100 mérites/t"
    )
    assert present.low_value_cargo(candidate, hold, plan, RULES) == expected
    for helper, args in (
        (present.quay_fact, ({"platinum": 9}, {"platinum": 1})),
        (present.backlog_fact, ({"platinum": 9}, {"platinum": 1})),
        (present.low_value_cargo, (candidate, hold, plan, RULES)),
    ):
        assert helper(*args, terms_code="not-a-client") == helper(*args, lang=None)


@pytest.mark.parametrize("explicit", [False, True])
def test_synthesis_child_calls_and_here_tasks_default_stay_separate(monkeypatch, explicit):
    guide, live = received_guide()
    language = i18n.lang("en", strict=True)
    calls = []
    for name in ("low_value_cargo", "quay_fact", "backlog_fact"):
        original = getattr(present, name)

        def receive(*args, _name=name, _original=original, **kwargs):
            calls.append((_name, len(args), kwargs))
            return _original(*args, **kwargs)

        monkeypatch.setattr(present, name, receive)
    present.synthesis(guide, live, RULES, lang=language if explicit else None, terms_code="fr")
    keywords = {"lang": language, "terms_code": "fr"} if explicit else {}
    assert calls == [("low_value_cargo", 4, keywords), ("quay_fact", 2, keywords), ("backlog_fact", 2, keywords)]
    calls.clear()
    present.here_tasks(guide, live, RULES, lang=language, terms_code="fr")
    assert calls == [("low_value_cargo", 4, {"lang": language, "terms_code": "fr"})]


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_captured_ui_is_the_default_client_without_reinstalling_globals(ui):
    context(ui, ui)
    language = i18n.lang(ui, strict=True)
    candidate, hold, plan = low_inputs()
    assert present.low_value_cargo(candidate, hold, plan, RULES, lang=language) == low_expected(ui, ui)
    origins, cargo = {"platinum": 99, "osmium": 6}, {"platinum": 1, "osmium": 6}
    assert present.quay_fact(origins, cargo, lang=language) == quay_expected(ui, ui)
    assert present.backlog_fact(origins, cargo, lang=language) == backlog_expected(ui, ui)


@pytest.mark.parametrize("ui", ["en", "fr", None])
@pytest.mark.parametrize("client", ["en", "fr"])
@pytest.mark.parametrize(
    "best,detail_fr,detail_en",
    [
        ({"merits": 0, "sellable": 3}, "aucun gain en mérites estimé", "no merit gain estimated"),
        ({"merits": -3, "sellable": 3}, "aucun gain en mérites estimé", "no merit gain estimated"),
        ({"sellable": 0}, "aucun tonnage retenu pour les mérites", "no tonnage counted for merits"),
        ({"sellable": -0.0}, "aucun tonnage retenu pour les mérites", "no tonnage counted for merits"),
        (None, "estimation des mérites indisponible", "merit estimate unavailable"),
        ({"merits": 0}, "estimation des mérites indisponible", "merit estimate unavailable"),
        ({"sellable": None}, "estimation des mérites indisponible", "merit estimate unavailable"),
        ({"sellable": False}, "estimation des mérites indisponible", "merit estimate unavailable"),
        ({"sellable": ""}, "estimation des mérites indisponible", "merit estimate unavailable"),
        ({"merits": 0.8, "sellable": 2}, "0 mérites/t", "0 merits/t"),
        ({"merits": 1, "sellable": 2}, "0 mérites/t", "0 merits/t"),
    ],
    ids=[
        "zero_gain",
        "negative_yield",
        "zero_volume",
        "negative_zero_volume",
        "missing_best",
        "missing_volume",
        "unknown_volume",
        "false_volume",
        "empty_volume",
        "positive_point_four",
        "positive_half",
    ],
)
def test_low_value_details_distinguish_merits_volume_and_unknown_without_changing_inputs(
    ui, client, best, detail_fr, detail_en
):
    # Constructed contract cases, including malformed falsy values, not observed owner outputs.
    candidate, _, _ = low_inputs()
    hold = {"gallite": 3}
    plan = {"items": [{"commodity": "gallite", "best": best}]}
    language = context(ui or "fr", client) if ui else None
    if language is None:
        terms.install("fr")
        expected = f"Gallite (3 t, {detail_fr}) ; référence Platine 100 mérites/t"
    else:
        expected = f"{mark('gallite', client)} (3 t, {detail_en if ui == 'en' else detail_fr})" + (
            f"; reference: {mark('platinum', client)} at 100 merits/t"
            if ui == "en"
            else f" ; référence {mark('platinum', client)} 100 mérites/t"
        )
    before = deepcopy((candidate, hold, plan)), (i18n.current(), terms.current())
    assert present.low_value_cargo(candidate, hold, plan, RULES, lang=language, terms_code=client) == expected
    assert (deepcopy((candidate, hold, plan)), (i18n.current(), terms.current())) == before


@pytest.mark.parametrize("ui", [None, "fr", "en"])
@pytest.mark.parametrize(
    "best,error",
    [
        ({"sellable": 1}, KeyError),
        ({"sellable": 1, "merits": None}, TypeError),
        ({"sellable": 1, "merits": "bad"}, ValueError),
        ({"sellable": "0", "merits": 1}, ZeroDivisionError),
    ],
)
def test_low_value_malformed_truthy_volume_keeps_its_original_error(ui, best, error):
    candidate, _, _ = low_inputs()
    with pytest.raises(error):
        present.low_value_cargo(
            candidate,
            {"gallite": 3},
            {"items": [{"commodity": "gallite", "best": best}]},
            RULES,
            lang=i18n.lang(ui, strict=True) if ui else None,
        )
