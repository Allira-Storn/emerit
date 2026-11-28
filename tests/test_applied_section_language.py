# SPDX-License-Identifier: GPL-3.0-or-later
"""Retained rules preserve full structure, provenance and optional language scope."""

from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from emerit import bgs, i18n, rank_prose, sheet, terms
from emerit.rules import load_rules
from tests.test_candidates import NOW
from tests.test_d419_mining_basket_decision import _valid_receipt
from tests.test_mining_section_language import metadata

CONTEXTS = [("en", "en"), ("en", "fr"), ("fr", "en"), ("fr", "fr")]


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("receipt", [{}, {"version": 1, "branch": "historical", "state": "partial"}, "explicit"])
def test_refused_mining_is_not_reintroduced_as_a_secondary_activity(settings, ui, receipt):
    evidence = {} if receipt == "explicit" else {"mining_basket_receipt": receipt}
    mining = {
        "key": "sell_mined_resources",
        "label": "Refused mining marker",
        "merits_per_hour": 987654,
        "detail": "Refused mining detail",
    }
    if receipt == "explicit":
        mining["decision_state"] = "unavailable"
    other = {
        "key": "bounty_hunting",
        "label": "Admitted bounty marker",
        "merits_per_hour": 12,
        "detail": "Admitted bounty detail",
    }
    candidate = {
        "best_activity": "bounty_hunting",
        "chosen_activities": [mining["key"], other["key"]],
        "activity_scores": [mining, other],
    }
    assert not sheet.mining_decision_available(mining) or not sheet._mining_receipt_admits_decision(
        evidence, mining["merits_per_hour"]
    )
    result = sheet._applied_section(candidate, evidence, load_rules(), settings, lang=i18n.lang(ui), terms_code=ui)
    text = sheet.render_text(sheet.Document("Synthetic", "", [], [result]))
    assert terms.term("activity", other["key"], ui) in text and "Admitted bounty detail" in text
    assert terms.term("activity", mining["key"], ui) not in text
    assert "Refused mining detail" not in text and "987" not in text


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("legacy", [False, True])
def test_admitted_zero_mining_remains_visible_with_or_without_a_legacy_receipt(settings, ui, legacy):
    evidence = {} if legacy else {"mining_basket_receipt": _valid_receipt("single_price")}
    mining = {
        "key": "sell_mined_resources",
        "label": "Zero mining marker",
        "merits_per_hour": 0.0,
        "detail": "Zero mining detail",
    }
    candidate = {"best_activity": mining["key"], "chosen_activities": [mining["key"]], "activity_scores": [mining]}
    assert sheet._mining_receipt_admits_decision(evidence, 0.0)
    result = sheet._applied_section(candidate, evidence, load_rules(), settings, lang=i18n.lang(ui), terms_code=ui)
    text = sheet.render_text(sheet.Document("Synthetic", "", [], [result]))
    assert terms.term("activity", mining["key"], ui) in text and "Zero mining detail" in text
    assert "0 mérites/h" in text if ui == "fr" else "0 merits/h" in text


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_explicitly_unselected_activity_is_not_invented_as_a_selection(settings, ui):
    mining = {"key": "sell_mined_resources", "label": "No retained marker", "merits_per_hour": 0.0}
    candidate = {"best_activity": None, "chosen_activities": [mining["key"]], "activity_scores": [mining]}
    result = sheet._applied_section(candidate, {}, load_rules(), settings, lang=i18n.lang(ui), terms_code=ui)
    table = next(value for kind, value in result.blocks if kind == "table")
    selected = "Activité retenue" if ui == "fr" else "Selected activity"
    assert all(row[0] != selected for row in table.rows)


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("empty_scores", [False, True])
@pytest.mark.parametrize("case", ["legacy", "malformed", "refused", "explicit_none", "explicit_other"])
def test_empty_scores_only_restore_legacy_mining_rules_when_no_new_refusal_exists(
    settings, monkeypatch, ui, empty_scores, case
):
    candidate = {"activity_scores": []} if empty_scores else {}
    evidence = {}
    if case == "malformed":
        evidence["mining_basket_receipt"] = {}
    elif case == "refused":
        evidence["mining_basket_receipt"] = {"version": 1, "branch": "historical", "state": "partial"}
    elif case == "explicit_none":
        candidate["best_activity"] = None
    elif case == "explicit_other":
        candidate["best_activity"] = "bounty_hunting"
    called = []

    def mining_rules(*_args, **_kwargs):
        called.append(True)
        return [["Synthetic mining rule", "kept", "synthetic source"]]

    monkeypatch.setattr(sheet, "_mining_rule_rows", mining_rules)
    result = sheet._applied_section(candidate, evidence, load_rules(), settings, lang=i18n.lang(ui), terms_code=ui)
    text = sheet.render_text(sheet.Document("Synthetic", "", [], [result]))
    assert bool(called) is (case == "legacy")
    assert ("Synthetic mining rule" in text) is (case == "legacy")


@pytest.fixture(autouse=True)
def restore_context():
    assert Path(sheet.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def expected_section(ui, rows, *, warning=None):
    en = ui == "en"
    return sheet.Section(
        "Rules used here" if en else "Règles retenues ici",
        ([("strong", warning)] if warning else [])
        + [
            (
                "table",
                sheet.Table(
                    ("Rule", "Value used", "Source") if en else ("Règle", "Valeur retenue", "D'où elle vient"),
                    rows,
                ),
            ),
            (
                "note",
                "The factors listed are those of the selected activity; the full details of activities and modifiers"
                " are in the Rules screen."
                if en
                else "Les facteurs cités sont ceux de l'activité retenue ; le détail complet des activités et des"
                " modificateurs est dans l'écran Règles.",
            ),
        ],
        key="applied",
    )


def assert_complete(actual, expected):
    assert actual == expected
    assert [(kind, metadata(value)) for kind, value in actual.blocks] == [
        (kind, metadata(value)) for kind, value in expected.blocks
    ]


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("rate", [None, 0, 1234.5])
def test_complete_activity_selection_preserves_order_zero_and_opaque_details(settings, ui, client, rate):
    en = ui == "en"
    i18n.install("fr" if en else "en")
    terms.install("fr" if client == "en" else "en")
    activities = [
        {"key": "blocked", "label": "Opaque blocked", "blocked": True, "merits_per_hour": 9000, "detail": "raw B"},
        {"key": "retained", "label": "Opaque retained", "merits_per_hour": rate, "detail": "raw <R>"},
        {"key": "avoided", "label": "Opaque avoided", "avoided": True, "merits_per_hour": 5, "detail": "raw A"},
        {"key": "unchecked", "label": "Opaque unchecked", "merits_per_hour": 99000, "detail": "raw U"},
    ]
    candidate = {"activity_scores": activities, "chosen_activities": ["blocked", "retained", "avoided"]}
    before = deepcopy(candidate)
    value = (
        ("1,234 merits/h" if en else "1\u202f234 mérites/h")
        if rate
        else ("0 merits/h" if en else "0 mérites/h")
        if rate == 0
        else ("not estimated" if en else "non chiffrée")
    )
    expected = expected_section(
        ui,
        [
            [
                "Selected activity" if en else "Activité retenue",
                f"Opaque retained{': ' if en else ' : '}{value}",
                "raw <R>",
            ],
            [
                "Other selected activity" if en else "Autre activité cochée",
                "Opaque blocked: 9,000 merits/h" if en else "Opaque blocked : 9\u202f000 mérites/h",
                "raw B",
            ],
            [
                "Other selected activity" if en else "Autre activité cochée",
                "Opaque avoided: 5 merits/h" if en else "Opaque avoided : 5 mérites/h",
                "raw A",
            ],
        ],
    )
    result = sheet._applied_section(candidate, {}, load_rules(), settings, lang=i18n.lang(ui), terms_code=client)
    assert_complete(result, expected)
    assert candidate == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("value", [None, 0, 1.25])
def test_complete_empty_mining_keeps_unknown_and_zero_penalty_distinct(settings, ui, client, value):
    en = ui == "en"
    candidate = {"penalties_apply": True, "ethos": 1}
    evidence = {"merit_score": {"penalty": {"value": value, "detail": "Opaque <penalty>"}}}
    before = deepcopy((candidate, evidence))
    rows = (
        []
        if value is None
        else [
            [
                "System penalties" if en else "Pénalités du système",
                "×0" if value == 0 else ("×1.25" if en else "×1,25"),
                "Opaque <penalty>",
            ]
        ]
    )
    result = sheet._applied_section(candidate, evidence, load_rules(), settings, lang=i18n.lang(ui), terms_code=client)
    assert_complete(result, expected_section(ui, rows))
    assert (candidate, evidence) == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_squadron_notes_render_only_owned_prose_and_preserve_raw_text(settings, ui, client):
    en = ui == "en"
    with rank_prose.structured():
        owned = rank_prose.text("mesuré ici")
    evidence = {"squadron": {"notes": [owned, "mesuré ici <opaque>"]}}
    candidate = {"ethos": 1, "penalties_apply": True}
    result = sheet._applied_section(candidate, evidence, load_rules(), settings, lang=i18n.lang(ui), terms_code=client)
    assert_complete(
        result,
        expected_section(
            ui,
            [
                [
                    "Squadron advantage" if en else "Avantage d'escadron",
                    "measured here" if en else "mesuré ici",
                    "declared in the Settings screen" if en else "déclaré dans les réglages",
                ],
                [
                    "Squadron advantage" if en else "Avantage d'escadron",
                    "mesuré ici <opaque>",
                    "declared in the Settings screen" if en else "déclaré dans les réglages",
                ],
            ],
        ),
    )


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("source,confidence", [(None, None), ("rules", "A"), ("measured", "A"), ("measured", "B")])
def test_measure_scope_depends_on_source_and_confidence_not_prose(ui, source, confidence):
    result = sheet._in_measure(
        {"source": source, "confidence": confidence, "detail": "measured here"}, lang=i18n.lang(ui)
    )
    if source != "measured":
        assert result is None
    elif confidence == "A":
        assert result == (
            "already included in your measurement here" if ui == "en" else "déjà compris dans ta mesure ici"
        )
    else:
        assert result == (
            "already included in your measurements for the same effect elsewhere"
            if ui == "en"
            else "déjà compris dans tes mesures du même effet, ailleurs"
        )


def test_canonical_four_arguments_and_terms_only_remain_exact(settings, monkeypatch):
    rules = load_rules()
    c = {"activity_scores": [{"key": "opaque", "label": "Opaque", "merits_per_hour": 1000, "detail": "raw"}]}
    i18n.install("en")
    canonical = sheet._applied_section(c, {}, rules, settings)
    assert canonical.title == "Règles retenues ici"
    assert asdict(canonical) == asdict(sheet._applied_section(c, {}, rules, settings, lang=None, terms_code="en"))
    original, calls = sheet._applied_section, []

    def capture(*args, **kwargs):
        calls.append((len(args), kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(sheet, "_applied_section", capture)
    data = {"candidate": {"system_name": "Opaque", "status": "à vérifier", "evidence": {}}}
    sheet.document(data, settings, rules, NOW)
    sheet.document(data, settings, rules, NOW, lang=None, terms_code="en")
    language = i18n.lang("en")
    sheet.document(data, settings, rules, NOW, lang=language, terms_code="fr")
    assert calls == [(4, {}), (4, {}), (4, {"lang": language, "terms_code": "fr"})]
    excluded = {"candidate": {"system_name": "Opaque", "status": "exclu", "evidence": {"exclusion": "Opaque"}}}
    sheet.document(excluded, settings, rules, NOW, lang=language, terms_code="fr")
    assert len(calls) == 3


@pytest.mark.parametrize("facade", ["law", "stale", "warning"])
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("failure", [None, "owner", "render"])
def test_scoped_factory_calls_once_and_restores_before_render(monkeypatch, facade, nested, failure):
    rules, calls = load_rules(), []
    owner_name = {"law": "law_text", "stale": "stale_sales_text", "warning": "followed_warning"}[facade]

    class Message:
        def render(self, lang, terms_code):
            calls.append(("render", rank_prose.is_structured(), lang.code, terms_code))
            assert rank_prose.is_structured() is nested
            if failure == "render":
                raise RuntimeError("render")
            return "Opaque rendered"

    message = Message()

    def owner(*args):
        calls.append(("owner", rank_prose.is_structured()))
        assert rank_prose.is_structured()
        if failure == "owner":
            raise RuntimeError("owner")
        return message

    monkeypatch.setattr(sheet, owner_name, owner)
    real_render = rank_prose.render

    def render(value, context):
        return value.render(context.lang, context.terms_code) if value is message else real_render(value, context)

    monkeypatch.setattr(rank_prose, "render", render)

    def invoke():
        kwargs = {"lang": i18n.lang("en"), "terms_code": "fr"}
        if facade == "law":
            return sheet._applied_law_text(rules, "acquisition", **kwargs)
        if facade == "stale":
            return sheet._applied_stale_sales_text(2, **kwargs)
        return sheet._applied_followed_warning({}, "undermining", "Opaque", rules, "power_kills", **kwargs)

    def check():
        if failure:
            with pytest.raises(RuntimeError, match=failure):
                invoke()
        else:
            assert invoke() == "Opaque rendered"
        assert rank_prose.is_structured() is nested

    if nested:
        with rank_prose.structured():
            check()
    else:
        check()
    assert not rank_prose.is_structured()
    assert calls[0] == ("owner", True)
    assert len(calls) == (1 if failure == "owner" else 2)


def test_real_bgs_message_is_admitted_without_owned_rank_marker(monkeypatch):
    message = bgs.jurisdiction_msg("Opaque faction", "Opaque power")
    assert not rank_prose.is_owned(message)
    monkeypatch.setattr(sheet, "followed_warning", lambda *args: message)
    result = sheet._applied_followed_warning(
        {}, None, None, load_rules(), "power_kills", lang=i18n.lang("en"), terms_code="fr"
    )
    assert (
        result
        == "⚠ Opaque faction holds jurisdiction here: shoot Opaque power's agents only, never the police or its ships."
    )
    monkeypatch.setattr(sheet, "followed_warning", lambda *args: None)
    assert (
        sheet._applied_followed_warning(
            {}, None, None, load_rules(), "power_kills", lang=i18n.lang("en"), terms_code="fr"
        )
        is None
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("ratio,stale", [(0, 0), (0, 2), (0.8, 0), (0.8, 2)])
def test_zero_sale_ratio_is_not_a_measured_yield_and_stale_keeps_its_owner(settings, ui, client, ratio, stale):
    en = ui == "en"
    candidate = {"ethos": 1, "penalties_apply": True, "sales_ratio": ratio, "sales_samples": 2, "sales_stale": stale}
    result = sheet._applied_section(candidate, {}, load_rules(), settings, lang=i18n.lang(ui), terms_code=client)
    table = result.blocks[0][1]
    assert table.columns == (("Rule", "Value used", "Source") if en else ("Règle", "Valeur retenue", "D'où elle vient"))
    if not ratio and not stale:
        assert table.rows == []
    elif ratio:
        assert len(table.rows) == 1
        assert table.rows[0][:2] == ["Yield measured here" if en else "Rendement mesuré ici", "×0.8" if en else "×0,8"]
        source = (
            "2 paired sales in this system: they capture all modifiers the game applied there"
            if en
            else "2 ventes appariées dans ce système : elles portent tout ce que le jeu y applique"
        )
        if stale:
            source += (
                "; 2 sales made in a state no longer active, not counted"
                if en
                else " ; 2 vente(s) faite(s) dans un état quitté, non comptée(s)"
            )
        assert table.rows[0][2] == source
    else:
        assert len(table.rows) == 1
        assert table.rows[0][:2] == [
            "Yield measured here" if en else "Rendement mesuré ici",
            "to be measured" if en else "à mesurer",
        ]
        assert table.rows[0][2].endswith(
            ": the system has changed Powerplay state since then"
            if en
            else ": le système a changé d'état Powerplay depuis"
        )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_unestablished_acquisition_source_never_becomes_local_ore_or_a_sale_law(settings, ui, client):
    en = ui == "en"
    candidate = {
        "system_address": 12,
        "system_name": "Opaque target",
        "pp_activity": "acquisition",
        "best_activity": "sell_mined_resources",
        "ethos": 1,
        "penalties_apply": True,
    }
    result = sheet._applied_section(candidate, {}, load_rules(), settings, lang=i18n.lang(ui), terms_code=client)
    rows = result.blocks[0][1].rows
    assert len(rows) == 2
    assert rows[0][0] == ("Powerplay effect" if en else "Effet Powerplay")
    assert rows[1][0] == ("Ore" if en else "Minerai")
    assert rows[1][2] == (
        "mining location not established by the evaluation" if en else "lieu de minage non établi par l'évaluation"
    )
    assert all(row[0] != ("Sale formula" if en else "Loi de la vente") for row in rows)


@pytest.mark.parametrize(
    ("raw", "fr", "en"),
    [
        ("2026-10-02", "02/10/2026", "2 Oct 2026"),
        ("2026-12-31T23:45:00-10:00", "31/12/2026", "31 Dec 2026"),
        ("custom date", "custom date", "custom date"),
    ],
)
def test_acquisition_rule_uses_the_written_calendar_day_in_each_language(raw, fr, en):
    rules = load_rules()
    rules = replace(rules, score=replace(rules.score, acquisition_measured_at=raw))
    for code, expected in (("fr", fr), ("en", en)):
        assert expected in sheet._applied_law_text(rules, "acquisition", lang=i18n.lang(code), terms_code="en")
