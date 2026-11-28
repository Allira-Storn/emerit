# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Whole reference sections use captured prose; synthetic inputs are not native-owner evidence."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import activity_scenario_present, candidates, combat_present, i18n, local_activity_present, sheet, terms
from emerit.app import engine as engine_module
from emerit.app import local_activities, present
from emerit.app.system_sheet import SystemSheet
from emerit.rules import load_rules
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_routine_task_language import freeze_owners
from tests.test_sheet_loading import Held
from tests.test_tracking import NOW

CONTEXTS = (("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en"))
AT = "2026-09-29T12:00:00.125+02:00"
UNKNOWN = {"fr": "inconnu", "en": "unknown"}
UNKNOWN_DATE = {"fr": "date inconnue", "en": "unknown date"}
DAY = {"fr": "29/09/2026 10:00:00.125 UTC", "en": "29 Sep 2026 10:00:00.125 UTC"}
BIG = {"fr": "9\u202f007\u202f199\u202f254\u202f740\u202f993", "en": "9,007,199,254,740,993"}
MARKET = {"fr": "Marché fermé.", "en": "Market closed."}
STALE = {
    "fr": "Le contexte a changé ; l'évaluation reprendra avec la prochaine fiche reçue.",
    "en": "The context has changed; evaluation will resume when the next sheet arrives.",
}
FUTURE = {
    "fr": "D'autres limites de couverture ou de contexte sont présentes dans le détail.",
    "en": "Further coverage or context limitations are shown in the details.",
}


@pytest.fixture(autouse=True)
def isolated_context_and_clocks(monkeypatch):
    assert Path(local_activity_present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    freeze_owners(monkeypatch, NOW)
    monkeypatch.setattr(candidates, "datetime", engine_module.datetime)
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def captured(ui, client):
    language = i18n.lang(ui, strict=True)
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    return language


def marked(family, key, client, word):
    """Literal marker protocol, independent of sheet.marked_term and terms lookup."""
    return f"\x0e{family}\x1f{key}\x1f{client}\x1e{word}\x0f"


def received():
    return [
        {
            "activity_key": "sell_rare_goods",
            "current": {"ship_id": 9007199254740993, "cargo_capacity": 0, "maximum_jump_range": 12.5, "loadout_at": AT},
            "groups": [
                {
                    "group_id": "opaque-group",
                    "commodity": "lavianbrandy",
                    "source_station": "Opaque <origin & station>",
                    "source_market_id": 1234,
                    "sale_station": None,
                    "sale_market_id": 0,
                    "quantity": 0,
                    "observed_merits_per_lot": None,
                    "observed_merits_per_hour": 1234.6,
                    "first_at": AT,
                    "last_at": "invalid-date",
                    "ship_id": 17,
                    "lot_count": 1,
                    "cycle_count": 1,
                    "context": {"player_power": "Opaque Power <A>", "rank": 0},
                    "avg_price_paid": None,
                    "unit_price": 1000,
                    "limitations": ["market_closed", "market_closed"],
                }
            ],
            "lots": [
                {
                    "sale_event_id": 1,
                    "sold_at": AT,
                    "commodity": "lavianbrandy",
                    "quantity": 0,
                    "sale_credits": None,
                    "merits": 0,
                    "merits_event_id": None,
                    "rarity": {"snapshot_ids": [0, 1234], "observed_at": AT},
                    "context": {"rank": None},
                    "limitations": ["payment_total_incomplete", "market_closed", "market_closed"],
                }
            ],
            "cycles": [
                {
                    "start_sale_event_id": 1,
                    "end_sale_event_id": 2,
                    "seconds": 90,
                    "merits": 0,
                    "started_at": AT,
                    "ended_at": None,
                    "complete": False,
                    "source_refs": [2, 1],
                    "limitations": ["future-first", "future-second"],
                }
            ],
            "coverage": {"reasons": ["market_closed"]},
            "proposal": {"group_id": "opaque-group", "reasons": ["market_closed"]},
            "reason_codes": ["future-data"],
        },
        {
            "activity_key": "powerplay_cz",
            "reason_codes": ["exclusive_combat_payment_unknown", "exclusive_combat_payment_unknown"],
            "selection": {"passage_ids": ["opaque-first", "opaque-second"]},
            "detail_data": {
                "groups": [{"kind": "powerplay_cz"}, {"kind": "operation"}],
                "start": AT,
                "end": None,
                "computed_at": AT,
                "profiles": {"current": None},
                "proposals": [],
                "context": {},
            },
        },
    ]


def expected_section(ui, client, *, stale=False):
    """Every owned block and table is a literal witness, never a target result."""
    fr = ui == "fr"
    number = "1\u202f234" if fr else "1,234"
    rounded = "1\u202f235" if fr else "1,235"
    thousand = "1\u202f000" if fr else "1,000"
    unknown, day, unknown_date = UNKNOWN[ui], DAY[ui], UNKNOWN_DATE[ui]
    rare = marked(
        "activity", "sell_rare_goods", client, "Vente de marchandises rares" if client == "fr" else "Sell rare goods"
    )
    cz = marked(
        "activity",
        "powerplay_cz",
        client,
        "Combat en zone Powerplay" if client == "fr" else "Powerplay conflict-zone combat",
    )
    commodity = marked("commodity", "lavianbrandy", client, "Brandy lavien" if client == "fr" else "Lavian Brandy")
    if stale:
        current = (
            "Vaisseau retenu inconnu · soute inconnu t · portée maximale native inconnu AL · équipement reçu date inconnue."
            if fr
            else "Selected ship unknown · cargo capacity unknown t · native maximum jump range unknown LY · loadout received on unknown date."
        )
    else:
        current = (
            f"Vaisseau retenu inconnu · soute 0 t · portée maximale native 12,5 AL · équipement reçu {day}."
            if fr
            else f"Selected ship unknown · cargo capacity 0 t · native maximum jump range 12.5 LY · loadout received on {day}."
        )
    final_reason = MARKET[ui] + " " + (STALE[ui] + " " if stale else "") + FUTURE[ui]
    combat_reason = (
        "L'origine exclusivement combat des gains reste inconnue."
        if fr
        else "Whether the gains came exclusively from combat remains unknown."
    ) + (" " + STALE[ui] if stale else "")
    group_context = (
        f"{day} → {unknown_date} · vaisseau 17 · 1 ventes · 1 boucles. "
        f"Puissance Opaque Power <A> · rang du premier lot 0 · achat {unknown} cr/t · vente {thousand} cr/t. {MARKET[ui]}"
        if fr
        else f"{day} → {unknown_date} · ship 17 · sales: 1 · loops: 1. "
        f"Power Opaque Power <A> · rank for the first lot 0 · purchase {unknown} cr/t · sale {thousand} cr/t. {MARKET[ui]}"
    )
    sale_evidence = (
        f"Paiement {unknown} · relevés 0, {number} · {day}. Rang reçu pour cette vente : {unknown}. "
        f"Certains paiements restent inconnus ; le total est incomplet. {MARKET[ui]}"
        if fr
        else f"Payment {unknown} · snapshots 0, {number} · {day}. Recorded rank for this sale: {unknown}. "
        f"Some payments remain unknown; the total is incomplete. {MARKET[ui]}"
    )
    cycle_evidence = f"{day} → {unknown_date} · {'incomplète' if fr else 'incomplete'} · 2, 1. {FUTURE[ui]}"
    return sheet.Section(
        "Détail des repères personnels · 2 groupes" if fr else "Personal reference details · 2 groups",
        [
            ("strong", rare),
            (
                "note",
                "Le lot observé n'est pas augmenté pour remplir la soute."
                if fr
                else "The observed batch is not scaled up to fill the hold.",
            ),
            (
                "note",
                "La cadence est mesurée de vente à vente, trajets et attente compris."
                if fr
                else "The rate is measured from one sale to the next, including travel and waiting time.",
            ),
            (
                "note",
                "À lot, prix, trajet, disponibilité à l'achat et conditions de paiement identiques."
                if fr
                else "Assumes the same batch, prices, route, purchase availability and payment conditions.",
            ),
            ("p", current),
            (
                "note",
                "La portée maximale native ne permet pas de connaître la portée avec cette cargaison."
                if fr
                else "The native maximum jump range does not establish the jump range with this cargo.",
            ),
            ("p", "1 groupe · 1 vente · 1 boucle reçue." if fr else "1 group · 1 sale · 1 recorded loop."),
            ("note", "Nombre de cycles indisponible" if fr else "Cycle counts unavailable"),
            (
                "table",
                sheet.Table(
                    (
                        "Marchandise",
                        "Marchés origine → vente",
                        "Lot (t)",
                        "Mérites/lot",
                        "Mérites/h",
                        "Contexte et limites",
                    )
                    if fr
                    else (
                        "Commodity",
                        "Markets: origin → sale",
                        "Batch (t)",
                        "Merits/batch",
                        "Merits/h",
                        "Context and limitations",
                    ),
                    [
                        [
                            commodity,
                            f"Opaque <origin & station> ({number}) → {unknown} (0)",
                            "0",
                            unknown,
                            rounded,
                            group_context,
                        ]
                    ],
                    numeric=frozenset({2, 3, 4}),
                ),
            ),
            (
                "table",
                sheet.Table(
                    ("Vente · date", "Marchandise", "Lot (t)", "Crédits reçus", "Mérites reçus", "Preuves et limites")
                    if fr
                    else (
                        "Sale · date",
                        "Commodity",
                        "Batch (t)",
                        "Credits received",
                        "Merits received",
                        "Evidence and limitations",
                    ),
                    [[f"1 · {day}", commodity, "0", unknown, "0", sale_evidence]],
                    numeric=frozenset({2, 3, 4}),
                ),
            ),
            (
                "table",
                sheet.Table(
                    ("Ventes de début → fin", "Durée", "Mérites reçus", "Preuves et limites")
                    if fr
                    else ("Sales: start → end", "Length", "Merits received", "Evidence and limitations"),
                    [["1 → 2", "1,5 min" if fr else "1.5 min", "0", cycle_evidence]],
                    numeric=frozenset({2}),
                ),
            ),
            ("note", final_reason),
            ("strong", cz),
            (
                "p",
                "Le chiffre décrit des gains reçus pendant les passages ; leur origine exclusivement combat reste inconnue."
                if fr
                else "This figure describes gains recorded during combat intervals; whether they came exclusively from combat remains unknown.",
            ),
            (
                "note",
                "Les exclusions connues ou probables sont retirées ; d'autres gains ponctuels restent possibles."
                if fr
                else "Known or probable exclusions are removed; other one-off gains may still be included.",
            ),
            ("p", combat_reason),
            (
                "p",
                f"Observations du {day} au {unknown_date} · calcul local du {day}"
                if fr
                else f"Observations from {day} to {unknown_date} · calculated locally on {day}",
            ),
            ("p", "2 passages retenus pour ce repère." if fr else "2 combat intervals used for this reference."),
            (
                "note",
                "Retrouve la synthèse et les conditions de combat dans « Mes mesures »."
                if fr
                else "Find the combat summary and conditions in “My measurements”.",
            ),
        ],
        key="activities:local",
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("stale", (False, True))
def test_whole_fresh_and_stale_section_and_exact_basket_complement(monkeypatch, ui, client, stale):
    language = captured(ui, client)
    data = received()
    if stale:
        data = local_activities.historical_references(data, reason="scenario_context_changed")
    before = deepcopy(data)
    basket = sheet.Section("Opaque basket", [("p", "Opaque body <&>")], key="activities:local:basket")
    calls = []

    def basket_projection(items, *, basket_id, basket_details):
        assert items is data
        calls.append((basket_id, basket_details))
        return {"section": basket}

    monkeypatch.setattr(local_activity_present, "basket_projection", basket_projection)
    actual = local_activity_present.details(
        data, basket_id="opaque-id", basket_details=True, lang=language, terms_code=client
    )
    assert actual == [expected_section(ui, client, stale=stale), basket]
    assert actual[1] is basket and calls == [("opaque-id", True)] and data == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_rare_subsection_has_the_same_complete_independent_witness(ui, client):
    language = captured(ui, client)
    data = received()[0]
    before = deepcopy(data)
    actual = sheet.Section("Opaque", key="opaque")
    local_activity_present._rare_details(data, actual, lang=language, terms_code=client)
    assert actual == sheet.Section("Opaque", expected_section(ui, client).blocks[:12], key="opaque")
    assert data == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_reason_order_duplicate_phrases_future_fallback_and_client_mark(ui, client):
    language = captured(ui, client)
    codes = [
        "event_limit_reached",
        "stronghold_carrier_blocks",
        "event_limit",
        "future-a",
        "future-b",
        "stronghold_carrier_blocks",
    ]
    carrier = marked(
        "item",
        "stronghold_carrier",
        client,
        "Porte-vaisseaux de forteresse" if client == "fr" else "Stronghold Carrier",
    )
    expected = (
        f"Limite de lecture des événements atteinte. {carrier} empêche cette activité ici. {FUTURE[ui]}"
        if ui == "fr"
        else f"Event read limit reached. {carrier} prevents this activity here. {FUTURE[ui]}"
    )
    assert local_activity_present._reasons(codes, lang=language, terms_code=client) == expected
    assert codes == [
        "event_limit_reached",
        "stronghold_carrier_blocks",
        "event_limit",
        "future-a",
        "future-b",
        "stronghold_carrier_blocks",
    ]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_plain_html_marks_and_opaque_names_remain_owned(ui, client):
    language = captured(ui, client)
    section = local_activity_present.details(received(), lang=language, terms_code=client)[0]
    assert section == expected_section(ui, client)
    document = sheet.Document("Opaque", "", [], [section])
    plain = sheet.render_text(document)
    html = sheet.render_html_doc(document, lang=language)
    assert "\x0e" not in plain and "\x0f" not in plain
    assert "Opaque <origin & station>" in plain and "Opaque Power <A>" in plain
    assert "Opaque &lt;origin &amp; station&gt;" in html and "Opaque Power &lt;A&gt;" in html
    assert ("Brandy lavien" if client == "fr" else "Lavian Brandy") in plain
    assert (
        "terme du client français"
        if ui == "fr" and client == "fr"
        else "terme du client anglais"
        if ui == "fr"
        else "French client term"
        if client == "fr"
        else "English client term"
    ) in html


@pytest.mark.parametrize("ui", ("fr", "en"))
@pytest.mark.parametrize(
    "value,decimals,fr,en",
    [
        (None, 0, "inconnu", "unknown"),
        (0, 0, "0", "0"),
        (True, 0, "1", "1"),
        (9007199254740993, 0, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993"),
        (12.5, 1, "12,5", "12.5"),
        (1234.6, 0, "1\u202f235", "1,235"),
        (float("inf"), 0, "inconnu", "unknown"),
        (float("nan"), 0, "inconnu", "unknown"),
        ("invalid", 0, "inconnu", "unknown"),
    ],
)
def test_number_keeps_exact_parent_conversion_with_explicit_language(ui, value, decimals, fr, en):
    language = captured(ui, ui)
    assert combat_present._number(value, decimals, lang=language) == (fr if ui == "fr" else en)
    i18n.install(ui)
    assert combat_present._number(value, decimals) == (fr if ui == "fr" else en)
    assert combat_present._number(value, decimals, lang=None) == (fr if ui == "fr" else en)


@pytest.mark.parametrize("ui", ("fr", "en"))
@pytest.mark.parametrize(
    "value,fr,en",
    [
        (None, "durée inconnue", "unknown duration"),
        (0, "0,0 min", "0.0 min"),
        (90, "1,5 min", "1.5 min"),
        (float("nan"), "inconnu min", "unknown min"),
    ],
)
def test_duration_keeps_unknown_zero_and_one_decimal(ui, value, fr, en):
    language = captured(ui, ui)
    assert combat_present._duration(value, lang=language) == (fr if ui == "fr" else en)
    i18n.install(ui)
    assert combat_present._duration(value) == (fr if ui == "fr" else en)
    assert combat_present._duration(value, lang=None) == (fr if ui == "fr" else en)


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_duration_error_and_context_restoration_are_not_repaired(ui):
    language = captured(ui, ui)
    previous = i18n.current(), terms.current()
    with pytest.raises(ValueError):
        combat_present._duration("invalid", lang=language)
    with pytest.raises(TypeError):
        combat_present._duration(object(), lang=language)
    assert (i18n.current(), terms.current()) == previous


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_none_and_terms_only_preserve_the_complete_legacy_section(ui, client):
    i18n.install(ui)
    terms.install(client)
    data = received()
    expected = [expected_section(ui, client)]
    assert local_activity_present.details(data) == expected
    assert local_activity_present.details(data, lang=None, terms_code="") == expected
    assert local_activity_present._reasons(["market_closed"], terms_code="") == MARKET[ui]
    carrier = marked(
        "item",
        "stronghold_carrier",
        client,
        "Porte-vaisseaux de forteresse" if client == "fr" else "Stronghold Carrier",
    )
    expected_reason = (
        f"{carrier} empêche cette activité ici." if ui == "fr" else f"{carrier} prevents this activity here."
    )
    assert local_activity_present._reasons(["stronghold_carrier_blocks"], lang=None, terms_code="") == expected_reason


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_unknown_commodity_remains_opaque_in_the_whole_section(ui, client):
    language = captured(ui, client)
    data = received()
    data[0]["groups"][0]["commodity"] = "future_opaque_commodity"
    data[0]["lots"][0]["commodity"] = "future_opaque_commodity"
    expected = expected_section(ui, client)
    expected.blocks[8][1].rows[0][0] = "future_opaque_commodity"
    expected.blocks[9][1].rows[0][1] = "future_opaque_commodity"
    assert local_activity_present.details(data, lang=language, terms_code=client) == [expected]


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_missing_client_follows_explicit_ui_and_empty_client_reaches_owner(ui):
    language = captured(ui, ui)
    assert local_activity_present.details(received(), lang=language) == [expected_section(ui, ui)]
    previous = i18n.current(), terms.current()
    with pytest.raises(ValueError, match="langue des termes inconnue"):
        local_activity_present.details(received(), lang=language, terms_code="")
    assert (i18n.current(), terms.current()) == previous


def test_empty_input_returns_before_any_new_context_access():
    class TrappedLanguage:
        @property
        def code(self):
            pytest.fail("Empty data read a new context")

    assert local_activity_present.details([], lang=TrappedLanguage(), terms_code="") == []
    with pytest.raises(KeyError):
        local_activity_present.details([{"activity_key": "opaque"}], lang=i18n.lang("en"))


@pytest.mark.parametrize("ui", ("fr", "en"))
@pytest.mark.parametrize("count", (0, 1, 2))
def test_all_five_plural_counts_use_raw_cardinals_in_a_whole_section(ui, count):
    language = captured(ui, ui)
    data = received()
    for field in ("groups", "lots", "cycles"):
        data[0][field] = [deepcopy(data[0][field][0]) for _ in range(count)]
    data[1]["detail_data"]["groups"] = [{"kind": "operation"}]
    data[1]["selection"]["passage_ids"] = [f"opaque-{index}" for index in range(count)]
    expected = expected_section(ui, ui)
    titles = {
        "fr": (
            "Détail des repères personnels · 0 groupe",
            "Détail des repères personnels · 1 groupe",
            "Détail des repères personnels · 2 groupes",
        ),
        "en": (
            "Personal reference details · 0 groups",
            "Personal reference details · 1 group",
            "Personal reference details · 2 groups",
        ),
    }
    counts = {
        "fr": (
            "0 groupe · 0 vente · 0 boucle reçue.",
            "1 groupe · 1 vente · 1 boucle reçue.",
            "2 groupes · 2 ventes · 2 boucles reçues.",
        ),
        "en": (
            "0 groups · 0 sales · 0 recorded loops.",
            "1 group · 1 sale · 1 recorded loop.",
            "2 groups · 2 sales · 2 recorded loops.",
        ),
    }
    intervals = {
        "fr": (
            "0 passage retenu pour ce repère.",
            "1 passage retenu pour ce repère.",
            "2 passages retenus pour ce repère.",
        ),
        "en": (
            "0 combat intervals used for this reference.",
            "1 combat interval used for this reference.",
            "2 combat intervals used for this reference.",
        ),
    }
    expected.title = titles[ui][count]
    expected.blocks[6] = ("p", counts[ui][count])
    expected.blocks[17] = ("p", intervals[ui][count])
    for index in (8, 9, 10):
        table = expected.blocks[index][1]
        table.rows = [deepcopy(table.rows[0]) for _ in range(count)]
    if count == 0:
        expected.blocks = [(kind, value) for kind, value in expected.blocks if kind != "table"]
    assert local_activity_present.details(data, lang=language, terms_code=ui) == [expected]


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_missing_passage_list_keeps_the_whole_unknown_section(ui):
    language = captured(ui, ui)
    data = received()
    data[1]["selection"].pop("passage_ids")
    expected = expected_section(ui, ui)
    expected.blocks[17] = (
        "p",
        "Nombre de passages retenus pour ce repère : inconnu."
        if ui == "fr"
        else "Combat intervals used for this reference: unknown.",
    )
    assert local_activity_present.details(data, lang=language, terms_code=ui) == [expected]


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("with_candidate", (False, True))
def test_both_synthesis_forwards_keep_the_whole_section_and_other_owner_outputs(
    monkeypatch, ui, client, with_candidate
):
    language = captured(ui, client)
    data = received()
    before = deepcopy(data)
    activity = sheet.Section("Opaque activity", [("p", "Opaque activity body")], key="activities")
    scenario = sheet.Section("Opaque scenario", [("p", "Opaque scenario body")], key="scenario")
    hold = sheet.Section("Opaque hold", [], key="hold")
    targets = sheet.Section("Opaque targets", [], key="targets_here")
    marks = sheet.Section("Opaque marks", [], key="landmarks")
    monkeypatch.setattr(present, "activities_section", lambda *_args, **_kwargs: activity)
    scenario_calls = []

    def scenario_details(items, **kwargs):
        scenario_calls.append((items, kwargs))
        return [scenario]

    monkeypatch.setattr(activity_scenario_present, "details", scenario_details)
    guide = {"local_activities": data}
    if with_candidate:
        guide["candidate"] = {"system_name": "Opaque", "status": "à vérifier"}
        monkeypatch.setattr(present, "hold_state", lambda *_args: {"hold": {}})
        monkeypatch.setattr(present, "_known_sale_plan", lambda *_args: {})
        monkeypatch.setattr(present, "exclusion_reason", lambda *_args: None)
        monkeypatch.setattr(present, "mining_block", lambda *_args: None)
        monkeypatch.setattr(
            present, "guide_verdict", lambda *_args, **_kwargs: {"state": "?", "text": "Opaque verdict"}
        )
        monkeypatch.setattr(present, "potential_text", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(present, "low_value_cargo", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(present, "quay_fact", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(present, "backlog_fact", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(present, "followed_warning", lambda *_args: None)
        monkeypatch.setattr(present, "cycle_facts", lambda *_args, **_kwargs: [])
        monkeypatch.setattr(present, "_synthesis_hold_section", lambda *_args, **_kwargs: hold)
        monkeypatch.setattr(present, "_synthesis_targets_section", lambda *_args, **_kwargs: targets)
        monkeypatch.setattr(present, "landmarks", lambda *_args, **_kwargs: marks)
    actual = present.synthesis(guide, None, load_rules(), lang=language, terms_code=client)
    sections = [hold, activity, targets, marks] if with_candidate else [activity]
    facts = [sheet.Fact("verdict", "Verdict", "Opaque verdict", strong=True)] if with_candidate else []
    assert actual == sheet.Document(
        "Synthèse",
        "à vérifier" if with_candidate else "",
        facts,
        [*sections, expected_section(ui, client), scenario],
        kind="synthesis",
    )
    assert scenario_calls == [([], {"lang": language, "terms_code": client})]
    assert data == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_stale_recomposition_uses_admitted_key_and_preserves_complete_document(monkeypatch, ui, client):
    captured(ui, client)
    data = received()
    before = deepcopy(data)
    activity = sheet.Section("Opaque activity", [("p", "Opaque body")], key="activities")
    basket = sheet.Section("Opaque basket", [("p", "Opaque basket body")], key="activities:local:basket")
    other = sheet.Section("Opaque complement", [("p", "Opaque complement body")], key="unrelated")
    original = sheet.Document(
        "Opaque document",
        "opaque-status",
        [sheet.Fact("opaque", "Opaque", "Opaque value")],
        [activity, expected_section(ui, client), basket, other],
        kind="synthesis",
    )
    snapshot = deepcopy(original)
    monkeypatch.setattr(present, "activities_section", lambda *_args, **_kwargs: activity)
    scenario_calls = []

    def scenario_details(items, **kwargs):
        scenario_calls.append((items, kwargs))
        return []

    monkeypatch.setattr(activity_scenario_present, "details", scenario_details)
    monkeypatch.setattr(
        local_activity_present,
        "basket_projection",
        lambda _data, *, basket_id=None, basket_details=False: {"section": basket},
    )
    invalidations = []
    owner = SimpleNamespace(
        main=SimpleNamespace(_market_strict_verification_required=False),
        _scenario_synthesis=original,
        _local_activity_evaluations=[{"conditions": {}, "automatic": None}],
        _local_activity_data=data,
        _scenario_memory=SimpleNamespace(
            context=("old",), invalidate=lambda value: invalidations.append(value), overlay=deepcopy
        ),
        _scenario_live_context=lambda: ("new",),
        _current_rare_activity_display=lambda: None,
        _cache_active_key=SimpleNamespace(language=ui, terms_language=client),
        _guide_candidate={},
        _documents={},
        _local_consignes_projection=None,
        _show_facet=lambda *_args: None,
    )
    SystemSheet._render_scenarios(owner)
    assert owner._documents == {
        "synthesis": sheet.Document(
            "Opaque document",
            "opaque-status",
            original.facts,
            [activity, expected_section(ui, client, stale=True), basket, other],
            kind="synthesis",
        )
    }
    assert invalidations == [None] and data == before and original == snapshot
    assert len(scenario_calls) == 1
    assert scenario_calls[0][1]["lang"].code == ui and scenario_calls[0][1]["terms_code"] == client


def test_real_guide_closure_keeps_captured_context_after_ambient_flip(visible, monkeypatch):
    app, engine, main, seconds = visible
    owner = main.consulted
    real_guide = engine.guide

    def guide(*args, **kwargs):
        # Unit-supplied owner inputs; the separate native RAW stage must prove real owner outputs.
        result = real_guide(*args, **kwargs)
        return {**result, "local_activities": received()}

    monkeypatch.setattr(engine, "guide", guide)
    held = Held(main, lambda name: name == "consulted:guide")
    monkeypatch.setattr(main, "_request_view", held)
    for ui, client in CONTEXTS:
        i18n.install(ui)
        terms.install(client)
        seconds[0] += 61
        owner.refresh_guide()
        assert held.names() == ["consulted:guide"]
        name, compute, apply = held.waiting.pop()
        assert name == "consulted:guide"
        captured(ui, client)
        opposite = i18n.current(), terms.current()
        model = compute()
        assert model["key"][5][:2] == (ui, client)
        assert sheet.section_by_key(model["documents"]["synthesis"], "activities:local") == expected_section(ui, client)
        assert (i18n.current(), terms.current()) == opposite
        i18n.install(ui)
        terms.install(client)
        apply(model)
        app.processEvents()


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize(
    "name,model,expected", [("Synthetic Transport", "anaconda", "Synthetic Transport"), (None, "anaconda", "Anaconda")]
)
def test_rare_current_ship_uses_received_name_or_model_without_internal_id(ui, name, model, expected):
    data = received()
    data[0]["current"].update(ship_name=name, ship=model)
    sections = local_activity_present.details(data, lang=i18n.lang(ui), terms_code=ui)
    text = sheet.render_text(sheet.Document("Synthetic", "", [], sections))
    label = "Vaisseau retenu " if ui == "fr" else "Selected ship "
    assert label + expected in text
    assert label + BIG[ui] not in text
