# SPDX-License-Identifier: GPL-3.0-or-later
"""Received verdicts preserve decisions, whole values and canonical consumers."""

from __future__ import annotations

import html
import inspect
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import candidates, i18n, rank_prose, sheet, terms
from emerit.app import present
from tests.test_candidates import RULES
from tests.test_here_screen import _candidate

RULE_HELP = {
    "fr": (
        "Verdict sur l'anneau où tu es (dernier drop ou session en cours) : CHANGER D'ANNEAU quand une autre option du"
        " système promet au moins {0} de mérites par tonne de plus (marge `next_margin` de la section [verification]"
        " des règles), CONTINUER sinon. Les relevés ne confirment pas le nombre d'astéroïdes distincts ; les parts"
        " issues des classements restent à confirmer. VENDRE quand la soute est (presque) pleine : ce que la raffinerie"
        " traite soute pleine ressort sans mérite dès qu'une place se libère. Fais de la place (drones en trop) ou va"
        " vendre. À ÉVITER indique pourquoi le système est écarté."
    ),
    "en": (
        "Verdict on the ring you are on (last drop or current session): SWITCH RING when another option in the system"
        " promises at least {0} more merits per tonne (`next_margin` margin of the rules' [verification] section), KEEP"
        " MINING otherwise. The observations do not confirm the number of distinct asteroids; shares from rankings"
        " still need confirmation. SELL when"
        " the hold is (almost) full: what the refinery processes with a full hold comes out without merits as soon as"
        " space frees up. Make room by discarding spare limpets or go and sell. AVOID explains why the system is ruled out."
    ),
}
WORDS = {
    "en": {"STOP": "SELL", "NEXT": "SWITCH RING", "EXPLOITER": "KEEP MINING", "EXCLU": "AVOID"},
    "fr": {"STOP": "VENDRE", "NEXT": "CHANGER D'ANNEAU", "EXPLOITER": "CONTINUER", "EXCLU": "À ÉVITER"},
}
NOTHING_HELP = {
    "en": "Nothing to farm here: no checked activity has an estimated yield in this system. “Better elsewhere” says"
    " where to go when a destination has one.",
    "fr": "Rien à exploiter ici : aucune activité cochée n'a de rendement estimé dans ce système. « Mieux ailleurs »"
    " dit où aller quand une destination en a un.",
}
ACTIVITY_HELP = {
    "en": "The best checked activity here, as the evaluation retains it: its estimated yield, then where the figure"
    " comes from (“Activities here” table of the summary).",
    "fr": "La meilleure activité cochée ici, telle que l'évaluation la retient : son rendement estimé, puis d'où"
    " vient le chiffre (tableau « Activités ici » de la synthèse).",
}


@pytest.fixture(autouse=True)
def restore_context():
    root = Path(__file__).resolve().parents[1]
    assert Path(present.__file__).resolve().is_relative_to(root / "src")
    assert Path(candidates.__file__).resolve().is_relative_to(root / "src")
    before = i18n.current(), terms.current()
    yield
    i18n.install(before[0])
    terms.install(before[1])


def context(ui, client):
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    return i18n.lang(ui, strict=True)


def mark(family, key, client):
    """Spell the documented native marker, independently of the composer."""
    word = terms.term(family, key, client)
    canonical = terms.canonical(family, key)
    return word if canonical is None else f"\x0e{family}\x1f{canonical}\x1f{client}\x1e{word}\x0f"


def received():
    local = {
        "usable": True,
        "commodity": "tritium",
        "merits_per_ton": 41.0,
        "sell_price": 57000,
        "measured": True,
        "share": 0.5,
        "hotspot": True,
        "station": "Here & <Port>",
    }
    other = {
        "usable": True,
        "commodity": "platinum",
        "merits_per_ton": 51.25,
        "sell_price": 200000,
        "hotspot": True,
        "station": "Other & <Port>",
    }
    row = _candidate(
        system_name="Context",
        best_commodity="platinum",
        best_demand=100,
        best_station="Other & <Port>",
        merit_score={"penalty": {"value": 0.5}},
        evidence={
            "cargo_capacity": 64,
            "ring_options": {
                "Context 3 B Ring": {"options": [{**local, "usable": False}, local]},
                "Context 2 A Ring": {"options": [other]},
            },
        },
    )
    live = {
        "hold_known": True,
        "hold": {"tritium": 2},
        "cargo_count": 4,
        "session": {"body_name": "Context 3 B Ring", "prospected": 12},
    }
    return {"candidate": row}, live, local, other


def ring_expected(ui, client, local, other, *, marked=True):
    name = (lambda key: mark("commodity", key, client)) if marked else lambda key: terms.term("commodity", key, client)
    detail = (
        f"here {name('tritium')} 20 merits/t on 3 B Ring (measured 50%, Here & <Port>); "
        f"better: {name('platinum')} 26 merits/t on 2 A Ring (hotspot, Other & <Port>)"
        if ui == "en"
        else f"ici {name('tritium')} 20 mérites/t sur 3 B Ring (mesuré 50 %, Here & <Port>) ; "
        f"mieux : {name('platinum')} 26 mérites/t sur 2 A Ring (hotspot, Other & <Port>)"
    )
    word = WORDS[ui]["NEXT"]
    return {
        "state": "next",
        "key": "NEXT",
        "text": f"{word}: {detail}" if ui == "en" else f"{word} : {detail}",
        "detail": detail,
        "here": local,
        "elsewhere": other,
    }


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_complete_ring_decision_at_the_exact_margin_uses_received_context(ui, client):
    language = context(ui, client)
    guide, live, local, other = received()
    before = deepcopy((guide, live))
    globals_before = i18n.current(), terms.current()
    calls = []

    def commodity_text(key):
        calls.append(key)
        return sheet.marked_term("commodity", key, client)

    got = candidates.verdict(
        guide["candidate"],
        "Context 3 B Ring",
        12,
        RULES,
        lang=language,
        terms_code=client,
        commodity_text=commodity_text,
    )
    assert got == ring_expected(ui, client, local, other)
    assert got["here"] is local and got["elsewhere"] is other
    assert calls == ["tritium", "platinum"]
    assert (guide, live) == before and (i18n.current(), terms.current()) == globals_before
    bare = candidates.verdict(guide["candidate"], "Context 3 B Ring", 12, RULES, lang=language, terms_code=client)
    assert bare == ring_expected(ui, client, local, other, marked=False)


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
@pytest.mark.parametrize(
    "case",
    [
        "ring",
        "rhino",
        "full",
        "demand",
        "exclusion",
        "activity",
        "blocked",
        "target",
        "acquisition",
        "nothing",
        "unchecked",
    ],
)
def test_whole_guide_dictionary_preserves_crossed_priorities(ui, client, case):
    language = context(ui, client)
    guide, live, local, other = received()
    row = guide["candidate"]
    expected_ring = ring_expected(ui, client, local, other)
    phrase = expected_ring["detail"]
    state, word, help_text = "NEXT", WORDS[ui]["NEXT"], RULE_HELP[ui].format("25 %" if ui == "fr" else "25%")
    extra = {}
    if case in ("rhino", "full", "demand", "exclusion", "activity", "blocked"):
        row["activity_scores"] = [{"key": "sell_mined_resources", "blocked": "opaque", "detail": "⊘ Opaque reason"}]
    if case in ("rhino", "full", "demand", "exclusion", "activity"):
        row.update(best_activity="opaque_activity", best_activity_label="Opaque activity", merits_per_hour_est=0)
        row["activity_scores"].insert(0, {"key": "opaque_activity", "detail": "Opaque detail"})
    if case in ("rhino", "full", "demand", "exclusion"):
        row.update(status="exclu", reasons=["Opaque exclusion"])
    if case in ("rhino", "full", "demand"):
        row["best_demand"] = 2
        live.update(hold={"platinum": 2}, cargo_count=4)
    if case in ("rhino", "full"):
        live.update(hold={"platinum": 63}, cargo_count=64)
        guide["sale_plan"] = {"items": [{}], "stations": ["Exact & <Port>"], "total_merits": 1234.4}
    if case == "rhino":
        live["vehicle"] = {"capacity": 72, "count": 72, "room": 0, "rigs": 2, "rig_tons": 8}
        state = "STOP"
        phrase = (
            "the ship's hold is full with what the Rhino carries: head back to sell; what it still harvests will be jettisoned before docking"
            if ui == "en"
            else "soute du vaisseau pleine avec ce que porte le Rhino : rentre vendre ; ce qu'il récolte encore sera largué avant l'amarrage"
        )
    elif case == "full":
        state = "STOP"
        phrase = (
            "hold full (64/64 t): make room now (spare limpets), or go and sell: Exact & <Port>, ≈ 1\u202f234 merits. "
            "What the refinery processes with a full hold comes out without merits"
            if ui == "en"
            else "soute pleine (64/64 t) : fais de la place maintenant (drones en trop), ou va vendre : Exact & <Port>, "
            "≈ 1\u202f234 mérites. Ce que la raffinerie traite soute pleine ressort sans mérite"
        )
    elif case == "demand":
        state = "STOP"
        help_text += (
            " SELL also applies when your cargo reaches the market’s sale limit."
            if ui == "en"
            else " VENDRE s’applique aussi quand ta cargaison atteint la limite de vente du marché."
        )
        phrase = (
            f"the demand for {mark('commodity', 'platinum', client)} (2 t at Other & <Port>) is already covered by your hold (2 t): sell, or switch to another commodity"
            if ui == "en"
            else f"la demande de {mark('commodity', 'platinum', client)} (2 t à Other & <Port>) est déjà couverte par ta soute (2 t) : vends, ou passe à une autre marchandise"
        )
    elif case == "exclusion":
        state, phrase = "EXCLU", "Opaque exclusion"
    elif case == "activity":
        state, word, phrase = "activity", "Opaque activity", "Opaque detail"
        help_text = ACTIVITY_HELP[ui] + "\nOpaque detail"
    elif case == "blocked":
        state = "EXCLU"
        phrase = (
            "mining earns no merits here (Opaque reason)" if ui == "en" else "minage sans mérite ici (Opaque reason)"
        )
        help_text = (
            "AVOID: mining pays no merits here, and no other checked activity has a known yield in this system."
            if ui == "en"
            else "À ÉVITER : le minage ne paie aucun mérite ici, et aucune autre activité cochée n'a de rendement connu dans ce système."
        )
    if case in ("target", "acquisition", "nothing", "unchecked"):
        row["evidence"]["ring_options"] = {}
        expected_ring = None
        if case in ("target", "acquisition"):
            state = "EXPLOITER"
            row["evidence"]["alternatives"] = [{"commodity": "platinum", "site": "Context 2 A Ring"}]
            phrase = (
                f"aim for {mark('commodity', 'platinum', client)} on 2 A Ring, sale at Other & <Port>"
                if ui == "en"
                else f"viser {mark('commodity', 'platinum', client)} sur 2 A Ring, vente à Other & <Port>"
            )
            if case == "acquisition":
                row["pp_activity"] = "acquisition"
                row["evidence"]["acquisition_source"] = {"address": 99, "name": "Exact & <Support>", "distance_ly": 0}
                extra["acquisition_target_phrase"] = phrase
                phrase = (
                    "mine in Exact & <Support>, then sell here: "
                    if ui == "en"
                    else "miner à Exact & <Support>, puis vendre ici : "
                ) + phrase
        else:
            row.pop("best_commodity")
            if case == "unchecked":
                row["chosen_activities"] = ["opaque_activity"]
            state = "nothing"
            word = "NOTHING TO FARM HERE" if ui == "en" else "RIEN À EXPLOITER ICI"
            phrase = (
                (
                    "no workable sale known in this system"
                    if ui == "en"
                    else "aucune vente exploitable connue dans ce système"
                )
                if case == "nothing"
                else (
                    "no checked activity has a known yield here"
                    if ui == "en"
                    else "aucune activité cochée n'a de rendement connu ici"
                )
            )
            help_text = NOTHING_HELP[ui]
    if state in WORDS[ui]:
        word = WORDS[ui][state]
    text_phrase = (
        ("≈ 0 merits/h estimated" if ui == "en" else "≈ 0 mérites/h estimés") if state == "activity" else phrase
    )
    expected = {
        "state": state,
        "word": word,
        "phrase": phrase,
        "text": f"{word}: {text_phrase}" if ui == "en" else f"{word} : {text_phrase}",
        "help": help_text,
        "ring": expected_ring,
        **extra,
    }
    before = deepcopy((guide, live))
    globals_before = i18n.current(), terms.current()
    rules = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=case == "demand"))
    got = present.guide_verdict(guide, live, rules, lang=language, terms_code=client)
    assert got == expected
    assert (guide, live) == before and (i18n.current(), terms.current()) == globals_before
    if got["ring"] is not None:
        assert got["ring"]["here"] is local and got["ring"]["elsewhere"] is other
    document = sheet.Document("Synthetic", "", [sheet.Fact("verdict", "Verdict", got["text"])], [])
    plain, rendered = sheet.render_text(document, lang=language), sheet.render_html_doc(document, lang=language)
    assert "\x0e" not in plain and "\x0e" not in rendered
    if case == "demand":
        assert terms.term("commodity", "platinum", client) in plain
        assert html.escape("Other & <Port>") in rendered


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
@pytest.mark.parametrize("prospected", [0, 1, 2])
@pytest.mark.parametrize("threshold", [1, 10])
def test_event_count_plural_does_not_claim_the_distinct_asteroid_threshold(ui, client, prospected, threshold):
    language = context(ui, client)
    guide, _, local, _ = received()
    row = guide["candidate"]
    row["evidence"]["ring_options"].pop("Context 2 A Ring")
    row["merit_score"]["penalty"]["value"] = 0
    rules = replace(RULES, verification=replace(RULES.verification, prospect_min_asteroids=threshold))
    count = str(prospected)
    suffix = (
        (
            ""
            if prospected == 0
            else f"; {count} {'prospecting event' if prospected == 1 else 'prospecting events'} in this session"
        )
        if ui == "en"
        else (
            ""
            if prospected == 0
            else f" ; {count} {'prospection' if prospected == 1 else 'prospections'} dans cette session"
        )
    )
    detail = (
        f"{terms.term('commodity', 'tritium', client)} 41 merits/t on 3 B Ring (measured 50%, Here & <Port>), best option in the system"
        if ui == "en"
        else f"{terms.term('commodity', 'tritium', client)} 41 mérites/t sur 3 B Ring (mesuré 50 %, Here & <Port>), meilleure option du système"
    ) + suffix
    word = WORDS[ui]["EXPLOITER"]
    assert candidates.verdict(row, "Context 3 B Ring", prospected, rules, lang=language, terms_code=client) == {
        "state": "stay",
        "key": "RESTE",
        "text": f"{word}: {detail}" if ui == "en" else f"{word} : {detail}",
        "detail": detail,
        "here": local,
        "elsewhere": None,
    }


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
@pytest.mark.parametrize("kind", ["share_missing", "hotspot", "prior", "zero", "unknown_rate"])
def test_proof_precedence_and_zero_unknown_rates_do_not_select_a_new_ring(ui, client, kind):
    language = context(ui, client)
    guide, _, local, other = received()
    row = guide["candidate"]
    if kind == "share_missing":
        local["share"] = None
    elif kind in ("hotspot", "prior"):
        local["measured"] = False
        local["hotspot"] = kind == "hotspot"
    else:
        local["merits_per_ton"] = 0 if kind == "zero" else None
    got = candidates.verdict(row, "Context 3 B Ring", 12, RULES, lang=language, terms_code=client)
    if kind in ("zero", "unknown_rate"):
        name = terms.term("commodity", "tritium", client)
        rate = (" 0 merits/t" if ui == "en" else " 0 mérites/t") if kind == "zero" else ""
        detail = (
            f"{name}{rate} on 3 B Ring (measured 50%, Here & <Port>), best option in the system; 12 prospecting events in this session"
            if ui == "en"
            else f"{name}{rate} sur 3 B Ring (mesuré 50 %, Here & <Port>), meilleure option du système ; 12 prospections dans cette session"
        )
        word = WORDS[ui]["EXPLOITER"]
        assert got == {
            "state": "stay",
            "key": "RESTE",
            "text": f"{word}: {detail}" if ui == "en" else f"{word} : {detail}",
            "detail": detail,
            "here": local,
            "elsewhere": other,
        }
    else:
        expected = ring_expected(ui, client, local, other, marked=False)
        tag = {
            "share_missing": "measured" if ui == "en" else "mesuré",
            "hotspot": "hotspot",
            "prior": "prior estimate" if ui == "en" else "a priori",
        }[kind]
        old = "measured 50%" if ui == "en" else "mesuré 50 %"
        expected["detail"] = expected["detail"].replace(old, tag)
        expected["text"] = expected["text"].replace(old, tag)
        assert got == expected


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_default_core_ignores_both_new_inputs_and_keeps_its_mixed_language(ui, client):
    i18n.install(ui)
    terms.install(client)
    guide, _, local, other = received()

    def forbidden(key):
        raise AssertionError("a renderer is inactive without Lang")

    detail = ring_expected("fr", client, local, other, marked=False)["detail"].replace("50 %", "50%")
    expected = {
        "state": "next",
        "key": "NEXT",
        "text": f"{WORDS[ui]['NEXT']} : {detail}",
        "detail": detail,
        "here": local,
        "elsewhere": other,
    }
    assert candidates.verdict(guide["candidate"], "Context 3 B Ring", 12, RULES) == expected
    assert (
        candidates.verdict(
            guide["candidate"], "Context 3 B Ring", 12, RULES, lang=None, terms_code="invalid", commodity_text=forbidden
        )
        == expected
    )
    assert candidates.mining_stop_text("⊘ ⊘ Opaque") == "minage sans mérite ici (⊘ Opaque)"


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_missing_local_ring_keeps_opaque_reason_and_selected_other(ui, client):
    language = context(ui, client)
    guide, _, _, other = received()
    row = guide["candidate"]
    row["evidence"]["ring_options"]["Context 3 B Ring"] = {"options": [], "weak": "Opaque & <weak>"}
    detail = (
        f"3 B Ring, measured concentration too low (Opaque & <weak>); better: {terms.term('commodity', 'platinum', client)} 26 merits/t on 2 A Ring (hotspot, Other & <Port>)"
        if ui == "en"
        else f"3 B Ring, teneur mesurée trop faible (Opaque & <weak>) ; mieux : {terms.term('commodity', 'platinum', client)} 26 mérites/t sur 2 A Ring (hotspot, Other & <Port>)"
    )
    word = WORDS[ui]["NEXT"]
    assert candidates.verdict(row, "Context 3 B Ring", 12, RULES, lang=language, terms_code=client) == {
        "state": "next",
        "key": "NEXT",
        "text": f"{word}: {detail}" if ui == "en" else f"{word} : {detail}",
        "detail": detail,
        "here": None,
        "elsewhere": other,
    }
    assert candidates.verdict(row, None, 12, RULES, lang=language, terms_code=client) is None
    assert present.guide_verdict(None, {}, RULES, lang=language, terms_code=client) is None


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_owned_activity_is_rendered_before_str_and_role_context_is_received(monkeypatch, ui):
    language = context(ui, "fr")
    with rank_prose.structured():
        owned = rank_prose.text("pas de score")
    role = {"role": "bulk_cargo", "reference": {"timestamp": "2026-10-01T12:00:00Z"}}
    score = {"key": "bounty_hunting", "detail": owned, "role_context": role}
    row = _candidate(
        best_activity="bounty_hunting", merits_per_hour_est=0, score_confidence="C", activity_scores=[score]
    )
    original = sheet.activity_detail
    calls = []

    def detail(value, **kwargs):
        assert value is score and value["detail"] is owned and rank_prose.is_owned(value["detail"])
        calls.append(("detail", kwargs))
        return original(value, **kwargs)

    def role_text(value, **kwargs):
        assert value is score and value["role_context"] is role
        calls.append(("role", kwargs))
        return "<received role>"

    monkeypatch.setattr(sheet, "activity_detail", detail)
    monkeypatch.setattr(present, "option_role_text", role_text)
    assert present.lead_activity(row, lang=language, terms_code="fr") == {
        "key": "bounty_hunting",
        "label": mark("activity", "bounty_hunting", "fr"),
        "merits_per_hour": 0.0,
        "confidence": "C",
        "detail": ("no score" if ui == "en" else "pas de score") + " <received role>",
    }
    assert calls == [("detail", {"lang": language, "terms_code": "fr"}), ("role", {"lang": language})]
    row["merits_per_hour_est"] = None
    assert present.lead_activity(row, lang=language, terms_code="fr") is None


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_synthesis_receives_the_complete_nothing_fact_and_preserves_default_children(monkeypatch, ui, client):
    language = context(ui, client)
    guide = {"candidate": _candidate()}
    original = present.guide_verdict
    calls = []

    def receive(*args, **kwargs):
        calls.append((len(args), kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(present, "guide_verdict", receive)
    shown = present.synthesis(guide, None, RULES, lang=language, terms_code=client)
    assert calls == [(3, {"lang": language, "terms_code": client})]
    value = (
        "NOTHING TO FARM HERE: no workable sale known in this system"
        if ui == "en"
        else "RIEN À EXPLOITER ICI : aucune vente exploitable connue dans ce système"
    )
    assert next(f for f in shown.facts if f.key == "verdict") == sheet.Fact("verdict", "Verdict", value, strong=True)
    calls.clear()
    canonical = present.synthesis(guide, None, RULES)
    assert calls == [(3, {})]
    calls.clear()
    assert present.synthesis(guide, None, RULES, terms_code="invalid") == canonical
    assert calls == [(3, {})]
    assert present.synthesis(guide, None, RULES, lang=language) == present.synthesis(
        guide, None, RULES, lang=language, terms_code=ui
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_whole_legacy_banner_is_unchanged_and_keeps_the_positional_verdict_call(monkeypatch, ui):
    i18n.install(ui)
    terms.install("fr")
    guide = {"candidate": _candidate()}
    original = present.guide_verdict
    calls = []

    def receive(*args, **kwargs):
        calls.append((len(args), kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(present, "guide_verdict", receive)
    word = "NOTHING TO FARM HERE" if ui == "en" else "RIEN À EXPLOITER ICI"
    phrase = (
        "no workable sale known in this system" if ui == "en" else "aucune vente exploitable connue dans ce système"
    )
    assert present.here_banner(guide, None, RULES) == {
        "state": "nothing",
        "word": word,
        "phrase": phrase,
        "text": f"{word} : {phrase}",
        "help": NOTHING_HELP[ui],
        "ring": None,
        "detail": "",
        "past": "",
        "tone": "muted",
        "merits_per_hour": None,
        "confidence": None,
        "yield_text": "no score" if ui == "en" else "pas de score",
        "yield_tip": "pas de score : prix retenu ou débit manquant",
        "warning": "",
        "sale": None,
        "hold": None,
        "elsewhere": None,
        "rigs": None,
        "acquisition_advice": None,
    }
    assert calls == [(3, {})]


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_sale_title_uses_its_captured_titles_without_changing_the_shared_default(ui):
    language = context(ui, "fr")
    row = _candidate(best_commodity="platinum", evidence={"cargo_capacity": 10})
    guide = {"candidate": row, "sale_plan": {"items": [{}]}}
    live = {"hold_known": True, "hold": {"platinum": 10}, "cargo_count": 10, "docked": True}
    phrase = (
        "hold full (10/10 t), go and sell; this ore earns no merits here (see “Hold: where to sell” in “What to do”)"
        if ui == "en"
        else "soute pleine (10/10 t), va vendre ; ce minerai ne rapporte aucun mérite ici (voir « Soute : où vendre » dans « Quoi faire »)"
    )
    word = WORDS[ui]["STOP"]
    assert present.guide_verdict(guide, live, RULES, lang=language) == {
        "state": "STOP",
        "word": word,
        "phrase": phrase,
        "text": f"{word}: {phrase}" if ui == "en" else f"{word} : {phrase}",
        "help": RULE_HELP[ui].format("25 %" if ui == "fr" else "25%"),
        "ring": None,
    }
    i18n.install("en")
    old = present.guide_verdict(guide, live, RULES)
    assert '"Soute : où vendre"' in old["phrase"]


@pytest.mark.parametrize("margin,number", [(0, "0 %"), (0.125, "12 %"), (0.255, "26 %")])
@pytest.mark.parametrize("ui", ["en", "fr"])
def test_help_keeps_the_received_numeric_protocol(margin, number, ui):
    language = context(ui, "fr")
    rules = replace(RULES, verification=replace(RULES.verification, next_margin=margin))
    assert present.verdict_help(rules, lang=language) == RULE_HELP[ui].format(
        number if ui == "fr" else number.replace(" ", "")
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_just_below_margin_and_equal_other_options_keep_the_first_owner_reference(ui, client):
    language = context(ui, client)
    guide, _, local, other = received()
    row = guide["candidate"]
    other["merits_per_ton"] = 51.249
    tied = {**other, "station": "Later equal option"}
    row["evidence"]["ring_options"]["Context 2 A Ring"]["options"].append(tied)
    row["evidence"]["ring_options"]["Context 3 B Ring"]["options"].append({**local, "merits_per_ton": 999})
    before = deepcopy(row)
    name = terms.term("commodity", "tritium", client)
    detail = (
        f"{name} 20 merits/t on 3 B Ring (measured 50%, Here & <Port>), best option in the system; 12 prospecting events in this session"
        if ui == "en"
        else f"{name} 20 mérites/t sur 3 B Ring (mesuré 50 %, Here & <Port>), meilleure option du système ; 12 prospections dans cette session"
    )
    word = WORDS[ui]["EXPLOITER"]
    got = candidates.verdict(row, "Context 3 B Ring", 12, RULES, lang=language, terms_code=client)
    assert got == {
        "state": "stay",
        "key": "RESTE",
        "text": f"{word}: {detail}" if ui == "en" else f"{word} : {detail}",
        "detail": detail,
        "here": local,
        "elsewhere": other,
    }
    assert got["here"] is local and got["elsewhere"] is other and row == before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("branch", ["transfer", "single", "plural", "no_rigs"])
def test_rhino_transfer_precedes_recovery_and_explicit_plural_uses_the_original_count(ui, branch):
    language = context(ui, "fr")
    vehicle = {"capacity": 72, "count": 4, "room": 8, "rigs": 1, "rig_tons": 8}
    if branch == "transfer":
        vehicle.update(count=72, room=16, rigs=2)
        expected = (
            "the Rhino's hold is full: transfer to the ship; what its refinery processes meanwhile will come out without merits"
            if ui == "en"
            else "soute du Rhino pleine : transfère au vaisseau ; ce que sa raffinerie traite en attendant ressortira sans mérite"
        )
    elif branch == "single":
        expected = (
            "1 rig deployed: collect it without redeploying it, then head back to sell; only 8 t of room left aboard"
            if ui == "en"
            else "1 foreuse posée : relève-la sans la reposer, puis rentre vendre ; plus que 8 t de place à bord"
        )
    elif branch == "plural":
        vehicle.update(room=16, rigs=2)
        expected = (
            "2 rigs deployed: collect them without redeploying them, then head back to sell; only 16 t of room left aboard"
            if ui == "en"
            else "2 foreuses posées : relève-les sans les reposer, puis rentre vendre ; plus que 16 t de place à bord"
        )
    else:
        vehicle["rigs"] = 0
        expected = (
            "deploy no more rigs, then head back to sell: one harvest will fill the 8 t left aboard"
            if ui == "en"
            else "ne repose plus de foreuse, puis rentre vendre : une récolte remplira les 8 t qui restent à bord"
        )
    before = deepcopy(vehicle)
    assert present.rhino_phrase(vehicle, lang=language) == expected
    assert vehicle == before
    for invalid in (None, {}, {"capacity": True}, {"capacity": 0}, {"capacity": "72"}):
        assert present.rhino_phrase(invalid, lang=language) is None


def test_all_new_inputs_are_optional_keyword_only():
    for function, names in (
        (present.guide_verdict, ("lang", "terms_code")),
        (present.lead_activity, ("lang", "terms_code")),
        (present.rhino_phrase, ("lang",)),
        (present.verdict_help, ("lang",)),
        (candidates.verdict, ("lang", "terms_code", "commodity_text")),
        (candidates.mining_stop_text, ("lang",)),
    ):
        for name in names:
            parameter = inspect.signature(function).parameters[name]
            assert parameter.kind is inspect.Parameter.KEYWORD_ONLY and parameter.default is None
