# SPDX-License-Identifier: GPL-3.0-or-later
"""Mining context keeps its complete facts, canonical guards and captured languages."""

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest

from emerit import candidates, checks, i18n, rank_prose, sheet, terms
from tests.test_candidates import NOW, RULES

CONTEXTS = [("en", "en"), ("en", "fr"), ("fr", "en"), ("fr", "fr")]
KEYS = frozenset({"effect", "rate", "distance", "fortress", "notes"})


@pytest.fixture(autouse=True)
def captured_context():
    root = Path(__file__).resolve().parents[1]
    assert Path(sheet.__file__).resolve().is_relative_to(root / "src")
    assert Path(candidates.__file__).resolve().is_relative_to(root / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def candidate(**changes):
    value = {
        "status": "recommandable",
        "system_name": "Opaque <System>",
        "system_address": 9001,
        "controlling_power": "Opaque <Power>",
        "powerplay_state": "Exploited",
        "pp_activity": "undermining",
        "bonus": 0,
        "vulnerability": 1,
        "penalties_apply": True,
        "distance_ly": 0,
        "system_factor": 0,
        "carrier_status": "absent",
        "evidence": {},
    }
    value.update(changes)
    return value


def mining_facts(value, evidence, settings, *, ui, client, data=None):
    return [
        fact
        for fact in sheet._facts(
            data or {"reference_system": "Opaque <Reference>"},
            value,
            evidence,
            settings,
            RULES,
            NOW,
            lang=i18n.lang(ui),
            terms_code=client,
        )
        if fact.key in KEYS
    ]


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("value,rendered", [(None, None), (0, "0.00"), (1.25, "1.25")])
@pytest.mark.parametrize("estimated", [False, True])
def test_rate_keeps_zero_unknown_precision_and_estimation(ui, client, value, rendered, estimated):
    c = candidate(system_factor=value, system_factor_estimated=estimated)
    before = deepcopy(c)
    result = candidates.rate_fact_text(c, client, ui_lang=i18n.lang(ui))
    if rendered is None:
        assert result is None
    elif ui == "en":
        assert result == f"×{rendered} here ({'estimated' if estimated else 'measured'})"
    else:
        assert result == f"×{rendered.replace('.', ',')} ici ({'estimé' if estimated else 'mesuré'})"
    assert c == before


@pytest.mark.parametrize("client", ["fr", "en"])
def test_canonical_defaults_ignore_stray_ui_options_and_keep_shared_taux(settings, client):
    terms.install(client)
    i18n.install("en")
    c, evidence = candidate(), {}
    data = {"reference_system": "Opaque <Reference>"}
    baseline = sheet._facts(data, c, evidence, settings, RULES, NOW)
    assert asdict(sheet.Document("Opaque", "?", baseline, [])) == asdict(
        sheet.Document(
            "Opaque", "?", sheet._facts(data, c, evidence, settings, RULES, NOW, lang=None, terms_code="en"), []
        )
    )
    assert next(f for f in baseline if f.key == "rate") == sheet.Fact("rate", "Taux", "×0,00 ici (mesuré)")
    assert sheet._activity(c, settings, RULES) == sheet._activity(c, settings, RULES, lang=None, terms_code="en")
    assert sheet._carrier_text(c, evidence, RULES) == sheet._carrier_text(
        c, evidence, RULES, lang=None, terms_code="en"
    )
    assert candidates.rate_fact_text(c, client) == candidates.rate_fact_text(c, client, ui_lang=None)


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_reasons_render_owned_before_string_conversion_and_keep_filter_order(ui, client):
    with rank_prose.structured():
        owned = rank_prose.text("mesuré ici")
    raw = "mesuré ici <opaque> ; set_aside"
    c = candidate(
        evidence={
            "reason_points": [
                {"kind": "exclusion", "text": owned},
                {"kind": "", "text": owned},
                {"kind": "set_aside", "text": "not shown"},
                {"kind": "kept", "text": raw},
            ]
        },
        reasons=["legacy is not merged"],
    )
    before = deepcopy(c)
    exclude = frozenset({"exclusion", "set_aside"})
    assert checks.reasons(c, exclude=exclude) == ["mesuré ici", raw]
    result = checks.reasons(c, exclude=exclude, context=rank_prose.RankProseContext(i18n.lang(ui), client))
    assert result == ["measured here" if ui == "en" else "mesuré ici", raw]
    assert c == before
    assert rank_prose.is_structured() is False


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_legacy_reasons_remain_opaque_and_keep_their_order(ui, client):
    raw = ["mesuré ici <opaque>", "set_aside in prose is not a classification"]
    c = candidate(reasons=raw)
    assert (
        checks.reasons(c, exclude=frozenset({"set_aside"}), context=rank_prose.RankProseContext(i18n.lang(ui), client))
        == raw
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_absent_conditional_facts_stay_absent_and_zero_distance_is_known(settings, ui, client):
    c = candidate(system_factor=None, distance_ly=0)
    values = mining_facts(c, {}, settings, ui=ui, client=client)
    assert [fact.key for fact in values] == ["effect", "distance", "fortress"]
    assert next(f for f in values if f.key == "distance").value == (
        "0 LY from Opaque <Reference>" if ui == "en" else "0 AL de Opaque <Reference>"
    )
    assert all(f.strong is False and f.status_key == f.tone == f.gap_key == "" for f in values)


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("maximum", [None, 0, 1.5])
def test_reference_is_received_by_keys_without_recognizing_raw_suffixes(ui, client, maximum):
    c = candidate(
        system_factor=0.75,
        system_factor_max=maximum,
        system_factor_max_label="Opaque en SSP et BFP Standard",
        evidence={"rate_reference": {"targets": "invalid target list", "ssp": "standard", "bfp": "standard"}},
    )
    result = candidates.rate_fact_text(c, client, ui_lang=i18n.lang(ui))
    head = "×0.75 here (measured)" if ui == "en" else "×0,75 ici (mesuré)"
    if maximum is None:
        assert result == head
    else:
        number = "0.00" if maximum == 0 else "1.50"
        ref = (
            f"at best ×{number}: Opaque en SSP et BFP Standard"
            if ui == "en"
            else f"au mieux ×{number.replace('.', ',')} : Opaque en SSP et BFP Standard"
        )
        share = (
            (", which is 50% of the best possible" if ui == "en" else ", soit 50 % du mieux possible")
            if maximum
            else ""
        )
        assert result == head + ("; " if ui == "en" else " ; ") + ref + share


@pytest.mark.parametrize(
    "status,carrier,check,expected",
    [
        ("absent", {}, None, "absent"),
        (None, {}, None, "inconnu, aucune vérification sur place"),
        (
            "inconnu",
            {},
            {"verified_at": "2026-09-14T12:00:00Z", "cycle_id": "opaque-cycle"},
            "inconnu ; ta dernière vérification date du cycle opaque-cycle (honk le 14/09), à refaire",
        ),
        (
            "absent",
            {},
            {"verified_at": "2026-09-14T12:00:00Z", "cycle_id": "opaque-cycle", "dwell_s": 179},
            "absent, vérifié par toi (honk le 14/09, 2 min sur place, cycle opaque-cycle)",
        ),
        (
            "présent",
            {"station": "Opaque <Carrier>", "seen_at": "2026-09-14T12:00:00Z"},
            None,
            "présent (Opaque <Carrier>, vu le 14/09) : sans effet sur le score ici",
        ),
        (
            "présent",
            {"signal_seen_at": "2026-09-14T12:00:00Z"},
            None,
            "présent (signal FSS, vu le 14/09) : sans effet sur le score ici",
        ),
    ],
)
def test_complete_carrier_states_preserve_evidence_dates_and_unknowns(status, carrier, check, expected):
    i18n.install("en")
    terms.install("en")
    c = candidate(carrier_status=status)
    evidence = {"carrier": carrier, "verification": {"carrier": check}}
    before = deepcopy((c, evidence))
    assert sheet._carrier_text(c, evidence, RULES, lang=i18n.lang("fr"), terms_code="fr") == expected
    assert (c, evidence) == before


def test_carrier_verification_priority_and_moot_observation_are_preserved():
    c = candidate(carrier_status="sans objet")
    evidence = {
        "carrier": {"verification": {"verified_at": "2026-01-01T12:00:00Z", "cycle_id": "wrong-cycle"}},
        "verification": {"carrier": {"verified_at": "2026-09-14T12:00:00Z", "cycle_id": "right-cycle"}},
    }
    expected = (
        f"sans objet hors {sheet.marked_term('pp_state', 'Stronghold', 'fr')} (aucun ne s'y déploie)"
        " ; absent à ton honk du 14/09 (cycle right-cycle)"
    )
    assert sheet._carrier_text(c, evidence, RULES, lang=i18n.lang("fr"), terms_code="fr") == expected


@pytest.mark.parametrize("vulnerability", [None, 0, 1, 1.5])
def test_hostile_activity_keeps_bonus_focus_and_native_vulnerability_coalescence(settings, vulnerability):
    c = candidate(bonus=0.15, vulnerability=vulnerability, focused=True)
    expected = f"{sheet.marked_term('effect', 'undermining', 'fr')} contre Opaque <Power>, bonus +15 %"
    if vulnerability == 1.5:
        expected += ", vulnérable à la vente de minerai ×1,5"
    expected += " (⌖ cible Powerplay de ta puissance aujourd'hui, relevée par toi)"
    assert sheet._activity(c, settings, RULES, lang=i18n.lang("fr"), terms_code="fr") == expected


@pytest.mark.parametrize("bonus,tail", [(None, ""), (0, ""), (0.15, ", bonus +15 %"), (-0.15, ", bonus -15 %")])
def test_reinforcement_uses_same_system_and_keeps_signed_bonus(settings, bonus, tail):
    c = candidate(controlling_power=settings.power, bonus=bonus)
    expected = (
        f"{sheet.marked_term('effect', 'reinforcement', 'fr')} de {settings.power}, minerai extrait et vendu ici" + tail
    )
    assert sheet._activity(c, settings, RULES, lang=i18n.lang("fr"), terms_code="fr") == expected


def test_missing_state_and_ineligible_unoccupied_do_not_invent_an_activity(settings):
    assert sheet._activity(candidate(powerplay_state=None), settings, RULES, lang=i18n.lang("en")) == (
        "unknown (Powerplay state missing)"
    )
    c = candidate(powerplay_state="Unoccupied", controlling_power=None)
    assert sheet._activity(c, settings, RULES, lang=i18n.lang("fr"), terms_code="fr") == (
        f"aucun : {sheet.marked_term('pp_state', 'Unoccupied', 'fr', inline=True)},"
        " ta puissance n'est pas de celles qui peuvent l'acquérir"
    )


def test_legacy_fact_leaf_calls_do_not_gain_kwargs(monkeypatch, settings):
    calls = []
    real_activity, real_carrier, real_rate, real_reasons = (
        sheet._activity,
        sheet._carrier_text,
        sheet.rate_fact_text,
        checks.reasons,
    )

    def observe(name, owner):
        def call(*args, **kwargs):
            calls.append((name, len(args), kwargs))
            return owner(*args, **kwargs)

        return call

    monkeypatch.setattr(sheet, "_activity", observe("activity", real_activity))
    monkeypatch.setattr(sheet, "_carrier_text", observe("carrier", real_carrier))
    monkeypatch.setattr(sheet, "rate_fact_text", observe("rate", real_rate))
    monkeypatch.setattr(checks, "reasons", observe("reasons", real_reasons))
    sheet._facts({}, candidate(), {}, settings, RULES, NOW)
    assert calls == [
        ("activity", 3, {}),
        ("rate", 1, {}),
        ("carrier", 3, {}),
        ("reasons", 1, {"exclude": frozenset({"set_aside", "exclusion"})}),
    ]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_complete_five_facts_keep_metadata_context_and_distinct_evidence(settings, ui, client):
    with rank_prose.structured():
        owned = rank_prose.text("mesuré ici")
    raw = "mesuré ici <opaque>"
    c = candidate(
        evidence={
            "reason_points": [
                {"kind": "exclusion", "text": "not shown"},
                {"kind": "", "text": owned},
                {"kind": "set_aside", "text": "also not shown"},
                {"kind": "kept", "text": raw},
            ]
        }
    )
    evidence = {"reason_points": [{"kind": "", "text": "argument evidence is not candidate evidence"}]}
    before = deepcopy((c, evidence))
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    context_before = i18n.current(), terms.current()
    effect = sheet.marked_term("effect", "undermining", client)
    if ui == "en":
        effect_text = (
            f"{effect} against Opaque <Power>; {effect} penalties SSP / BFP not recorded"
            " (Powerplay panel in game, then the form on the Here screen)"
        )
    else:
        effect_text = (
            f"{effect} contre Opaque <Power> ; pénalités de {effect} SSP / BFP non relevées"
            " (panneau Powerplay en jeu, puis formulaire de l'écran Ici)"
        )
    expected = [
        sheet.Fact("effect", "Powerplay effect" if ui == "en" else "Effet", effect_text),
        sheet.Fact(
            "rate",
            "System multiplier" if ui == "en" else "Multiplicateur du système",
            "×0.00 here (measured)" if ui == "en" else "×0,00 ici (mesuré)",
        ),
        sheet.Fact(
            "distance", "Distance", "0 LY from Opaque <Reference>" if ui == "en" else "0 AL de Opaque <Reference>"
        ),
        sheet.Fact("fortress", terms.term("item", "stronghold_carrier", client), "absent"),
        sheet.Fact("notes", "Notes", ("measured here; " if ui == "en" else "mesuré ici ; ") + raw),
    ]
    actual = mining_facts(c, evidence, settings, ui=ui, client=client)
    assert actual == expected
    assert [(asdict(f), type(f.label), type(f.value)) for f in actual] == [
        (asdict(f), type(f.label), type(f.value)) for f in expected
    ]
    assert (c, evidence) == before and (i18n.current(), terms.current()) == context_before
    rendered = sheet.render_html_doc(sheet.Document("Opaque", "?", actual, []), lang=i18n.lang(ui))
    assert "Opaque &lt;Power&gt;" in rendered and "mesuré ici &lt;opaque&gt;" in rendered
    assert sheet.TERM_OPEN not in rendered


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_missing_client_follows_ui_and_never_the_ambient_client(settings, ui):
    terms.install("en" if ui == "fr" else "fr")
    c = candidate()
    language = i18n.lang(ui)
    implicit = sheet._facts({}, c, {}, settings, RULES, NOW, lang=language)
    explicit = sheet._facts({}, c, {}, settings, RULES, NOW, lang=language, terms_code=ui)
    assert [f for f in implicit if f.key in KEYS] == [f for f in explicit if f.key in KEYS]


def test_zero_front_distance_and_recorded_penalties_keep_terms_and_dates(settings):
    c = candidate(
        frontline_distance_ly=0,
        frontline_system="Opaque <Front>",
        frontline_state="Stronghold",
        ssp="standard",
        bfp="very_high",
        penalties_observed_at="2026-09-14T12:00:00Z",
    )
    effect = sheet.marked_term("effect", "undermining", "fr")
    expected = (
        f"{effect} contre Opaque <Power> ; front à 0 AL (Opaque <Front>, "
        f"{sheet.marked_term('pp_state', 'Stronghold', 'fr')}) ; pénalités de {effect} SSP "
        f"{sheet.marked_term('penalty_level', 'standard', 'fr')} / BFP "
        f"{sheet.marked_term('penalty_level', 'very_high', 'fr')} (relevées le 14/09)"
    )
    facts = mining_facts(c, {}, settings, ui="fr", client="fr")
    assert next(f for f in facts if f.key == "effect") == sheet.Fact("effect", "Effet", expected)
