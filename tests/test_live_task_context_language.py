# SPDX-License-Identifier: GPL-3.0-or-later
"""Whole live-task units retain their facts, defaults and captured display context."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import candidates, i18n, rank_prose, sheet, terms
from emerit.app import present
from emerit.rules import load_rules

CONTEXTS = [(ui, client) for ui in ("fr", "en") for client in ("fr", "en")]
ADDRESS = 34601
STAMP = "2026-10-19T12:05:06Z"
MINING = frozenset({"sell_mined_resources"})


@pytest.fixture(autouse=True)
def restore_context():
    root = Path(__file__).resolve().parents[1] / "src"
    assert Path(present.__file__).resolve().is_relative_to(root)
    assert Path(sheet.__file__).resolve().is_relative_to(root)
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


@pytest.fixture
def rules():
    return load_rules()


def captured(ui, client):
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    return i18n.lang(ui, strict=True)


def candidate(**fields):
    return {
        "system_address": ADDRESS,
        "system_name": "Opaque System",
        "carrier_status": "sans objet",
        "status": "recommandable",
        "evidence": {"rings": [{"kind": "ring", "name": "Opaque Ring"}]},
        **fields,
    }


def sale(**fields):
    return {
        "commodity": "platinum",
        "tons": 2,
        "sell_price": 1200,
        "total_sale": 2400,
        "mined": 1,
        "rule_expects": 1,
        "expected_merits": 2.5,
        "merits": None,
        "mined_here": 1,
        "from_carrier": 0,
        "quay_tons": 0,
        "backlog_tons": 0,
        "sold_at": STAMP,
        "station_name": "Opaque Port",
        **fields,
    }


def docking(sales, **fields):
    return {"system_address": ADDRESS, "station_name": "Opaque Port", "sold_at": STAMP, "sales": sales, **fields}


def h(ui, *, completed=False):
    detail = (
        ("fait à 12:05:06 UTC" if completed else "faire un scan de découverte à l'arrivée")
        if ui == "fr"
        else ("completed at 12:05:06 UTC" if completed else "perform a discovery scan on arrival")
    )
    return present.HereTask(
        "Honk FSS",
        "✓" if completed else "à faire",
        detail,
        "done" if completed else "todo",
        "honk",
        0 if completed else 2,
    )


def rich_live():
    return {
        "system_address": ADDRESS,
        "star_system": "Opaque System",
        "visit": {
            "honk_at": STAMP,
            "dwell_seconds": 180,
            "dwell_required_seconds": 120,
            "carrier_status": "présent",
            "carrier_seen_at": STAMP,
            "carrier_name": "Opaque Carrier",
            "res_drops": [{"res_class": "res_hazardous", "body_name": "Opaque Ring", "at": STAMP}],
        },
        "session": {
            "prospected": 20,
            "materials": {
                "silver": {"hits": 1, "mean": 10},
                "palladium": {"hits": 2, "mean": 20},
                "osmium": {"hits": 2, "mean": 20},
                "gold": {"hits": 3, "mean": 12.5},
                "platinum": {"hits": 4, "mean": 30},
                "tritium": {"hits": 5, "mean": 40},
            },
            "tons": 3,
            "duration_s": 3661,
            "tons_per_hour": 0,
            "refined": {"platinum": 1, "tritium": 2},
            "ejected": {"platinum": 1},
        },
        "docking_sales": docking([sale(tons=3, total_sale=3600, merits=1)]),
    }


def rich_expected(ui, client, *, legacy=False):
    platinum = "Platine" if client == "fr" else "Platinum"
    res = "[Danger]" if client == "fr" else "HAZ"
    if ui == "fr":
        presence = "3 min sur place"
        seen = "signal vu à 12:05:06 : Opaque Carrier"
        drop = f"RES {res} sur Opaque Ring à 12:05:06 UTC"
        prospect = "20 prospections reçues · détails de prospection indisponibles"
        session = f"3 t en 1 h 01 : Tritium 2, {platinum} 1 ; 1 t larguées pendant cette session"
        sold = f"Dernière vente, 19/10 12:05 UTC : {platinum} 3 t à 1 200 cr/t, Opaque Port, 1 mérite"
    else:
        presence = "3 min on site"
        seen = "signal seen at 12:05:06: Opaque Carrier"
        drop = f"RES {res} at Opaque Ring at 12:05:06 UTC"
        prospect = "20 prospecting events received · prospecting details unavailable"
        session = f"3 t in 1 h 01: Tritium 2, {platinum} 1; 1 t jettisoned during this session"
        sold = f"Last sale, 19 Oct 12:05 UTC: {platinum} 3 t at 1,200 cr/t, Opaque Port, 1 merit"
    if legacy:
        # Historical FR source details coexist with global-EN session translations.
        prospect = "20 prospections reçues · détails de prospection indisponibles"
        sold = f"Dernière vente, 19/10 12:05 UTC : {platinum} 3 t à 1 200 cr/t, Opaque Port, 1 mérites"
        session = f"3 t in 1 h 01: Tritium 2, {platinum} 1; 1 t jettisoned during this session"
    return [
        h("fr" if legacy else ui, completed=True),
        present.HereTask("Présence après le honk", "✓", presence, "done", "presence", 0),
        present.HereTask("Porte-vaisseaux de forteresse", "✗", seen, "done", "carrier", 0),
        present.HereTask("Drop sur le RES", "✓", drop, "done", "drop", 0),
        present.HereTask("Prospection", "…", prospect, "todo", "prospect", 2),
        present.HereTask("Session de minage", "·", session, "done", "session", 0),
        present.HereTask("Dernière vente", "✓", sold, "done", "sale", 0),
    ]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_whole_live_unit_preserves_order_top_five_numbers_and_all_metadata(rules, ui, client):
    language = captured(ui, client)
    live, current = rich_live(), candidate(carrier_status="inconnu")
    before = deepcopy((live, current))
    result = present._live_tasks(live, rules, current, MINING, ADDRESS, lang=language, terms_code=client)
    assert result == rich_expected(ui, client)
    assert (live, current) == before
    assert all(sheet.TERM_OPEN not in task.detail for task in result)
    assert (i18n.current(), terms.current()) == ("en" if ui == "fr" else "fr", "en" if client == "fr" else "fr")


def test_default_and_terms_only_keep_the_entire_mixed_legacy_unit(rules):
    i18n.install("en")
    terms.install("en")
    live, current = rich_live(), candidate(carrier_status="inconnu")
    expected = rich_expected("fr", "en", legacy=True)
    assert present._live_tasks(live, rules, current, MINING, ADDRESS) == expected
    assert present._live_tasks(live, rules, current, MINING, ADDRESS, terms_code="fr") == expected


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_captured_ui_is_client_fallback_when_no_client_was_supplied(rules, ui, client):
    language = captured(ui, client)
    assert present._live_tasks(
        rich_live(), rules, candidate(carrier_status="inconnu"), MINING, ADDRESS, lang=language
    ) == rich_expected(ui, ui)


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_owned_advice_materializes_before_live_composition_and_opaque_text_is_not_translated(rules, ui, client):
    language = captured(ui, client)
    with rank_prose.structured():
        owned = rank_prose.text("viser {0}", rank_prose.term("commodity", "platinum"))
    source = candidates.Candidate(
        ADDRESS,
        "Opaque System",
        carrier_status="sans objet",
        evidence={"rings": [{"kind": "ring"}], "drop_advice": owned},
    )
    row = candidates.candidate_row(source, rank_prose.RankProseContext(language, client))
    word = "Platine" if client == "fr" else "Platinum"
    advice = f"viser {word}" if ui == "fr" else f"aim for {word}"
    assert row["evidence"]["drop_advice"] == advice
    assert rank_prose.is_owned(source.evidence["drop_advice"])
    row["evidence"]["drop_advice"] += " / Opaque état <x>"
    live = {"system_address": ADDRESS, "visit": {}}
    result = present._live_tasks(
        live, rules, row, frozenset({"bounty_hunting"}), ADDRESS, lang=language, terms_code=client
    )
    detail = "aucun signal RES vu pour l'instant ; " if ui == "fr" else "no RES signal seen yet; "
    assert result == [
        h(ui),
        present.HereTask("Drop sur le RES", "à faire", detail + advice + " / Opaque état <x>", "todo", "drop", 2),
    ]


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize(
    "level,fr,en", [(None, "?", "?"), ("alien_res", "alien_res", "alien_res"), ("res_high", "[Riche]", "High")]
)
def test_last_drop_keeps_native_res_fallback_and_opaque_body(rules, ui, client, level, fr, en):
    language = captured(ui, client)
    live = {
        "visit": {
            "res_drops": [
                {"res_class": "res_low", "body_name": "Older", "at": STAMP},
                {"res_class": level, "body_name": None, "at": STAMP},
            ]
        }
    }
    word = fr if client == "fr" else en
    detail = (
        f"RES {word} sur anneau inconnu à 12:05:06 UTC" if ui == "fr" else f"RES {word} at unknown ring at 12:05:06 UTC"
    )
    assert present._live_tasks(live, rules, {}, frozenset(), lang=language, terms_code=client) == [
        h(ui),
        present.HereTask("Drop sur le RES", "✓", detail, "done", "drop", 0),
    ]


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("case", ["waiting", "absent", "unhonked", "unknown", "seen_without_use"])
def test_carrier_whole_units_keep_observation_and_presence_priorities(rules, ui, case):
    language = captured(ui, "en")
    visit = {"honk_at": STAMP, "dwell_seconds": 59, "dwell_required_seconds": 120, "carrier_status": "en cours"}
    current = candidate(carrier_status="inconnu", evidence={})
    if case == "absent":
        visit.update(dwell_seconds=120, carrier_status="absent")
    elif case in ("unhonked", "unknown"):
        visit["carrier_status"] = "inconnu"
        if case == "unhonked":
            visit["honk_at"] = None
    elif case == "seen_without_use":
        current["carrier_status"] = "sans objet"
        visit.update(carrier_status="présent", carrier_seen_at=STAMP, carrier_name="Opaque Carrier")
    expected = [h(ui, completed=case != "unhonked")]
    if case not in ("unhonked", "seen_without_use"):
        done = case == "absent"
        detail = (
            ("2 min sur place" if done else "0 min sur 2 min")
            if ui == "fr"
            else ("2 min on site" if done else "0 min out of 2 min")
        )
        expected.append(
            present.HereTask(
                "Présence après le honk", "✓" if done else "…", detail, "done" if done else "waiting", "presence", 0
            )
        )
    details = {
        "waiting": ("aucun signal pour l'instant", "no signal yet", "…", "waiting", 0),
        "absent": (
            "aucun signal pendant la visite : absence vérifiée pour ce cycle",
            "no signal during this visit: absence verified for this cycle",
            "✓",
            "done",
            0,
        ),
        "unhonked": ("vérification impossible sans honk", "cannot check without a honk", "à faire", "todo", 2),
        "unknown": ("vérification impossible sans honk", "cannot check without a honk", "à faire", "todo", 2),
        "seen_without_use": (
            "signal vu à 12:05:06 : Opaque Carrier",
            "signal seen at 12:05:06: Opaque Carrier",
            "✗",
            "done",
            0,
        ),
    }
    fr, en, state, group, rank = details[case]
    expected.append(
        present.HereTask("Porte-vaisseaux de forteresse", state, fr if ui == "fr" else en, group, "carrier", rank)
    )
    assert present._live_tasks({"visit": visit}, rules, current, MINING, lang=language) == expected


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("count", [0, 1, 2])
def test_prospect_count_plural_and_minimum_one_without_changing_the_threshold(rules, ui, count):
    language = captured(ui, "en")
    rules = replace(rules, verification=replace(rules.verification, prospect_min_asteroids=1))
    session = {"prospected": count, "tons": 0, "duration_s": None, "tons_per_hour": None}
    if ui == "fr":
        noun = "prospection reçue" if count <= 1 else "prospections reçues"
        detail = f"{count} {noun} · détails de prospection indisponibles"
    else:
        noun = "prospecting event received" if count == 1 else "prospecting events received"
        detail = f"{count} {noun} · prospecting details unavailable"
    expected = [
        h(ui),
        present.HereTask("Prospection", "…", detail, "todo", "prospect", 2),
        present.HereTask("Session de minage", "·", "0 t en ?" if ui == "fr" else "0 t in ?", "done", "session", 0),
    ]
    assert present._live_tasks({"session": session}, rules, {}, MINING, lang=language) == expected
    next_detail = (
        "prospecter l'anneau du site ; le nombre d'astéroïdes distincts reste à confirmer"
        if ui == "fr"
        else "prospect the site's ring; the number of distinct asteroids still needs confirmation"
    )
    drop = "aucun signal RES vu pour l'instant" if ui == "fr" else "no RES signal seen yet"
    assert present._live_tasks({}, rules, candidate(), MINING, lang=language) == [
        h(ui),
        present.HereTask("Drop sur le RES", "à faire", drop, "todo", "drop", 2),
        present.HereTask("Prospection", "à faire", next_detail, "todo", "prospect", 2),
    ]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_whole_here_tasks_fold_keeps_external_check_and_moves_live_detail_into_tip(rules, monkeypatch, ui, client):
    language = captured(ui, client)
    rules = replace(rules, verification=replace(rules.verification, prospect_min_asteroids=1))
    current = candidate(
        evidence={
            "rings": [{"kind": "ring"}],
            "check_points": [
                {"label": "Stored prospect check", "detail": "Opaque check detail", "kind": "prospect"},
                {"label": "Stored outside check", "detail": "Outside stays exact", "kind": "outside"},
            ],
            "verified_points": [{"label": "Stored verification", "detail": "Opaque verified detail"}],
        }
    )
    guide, live = {"candidate": current, "system_address": ADDRESS}, {"system_address": ADDRESS, "visit": {}}
    before = deepcopy((guide, live))
    monkeypatch.setattr(present, "routine_items", lambda *args, **kwargs: [("sell", "Opaque routine detail")])
    drop = "aucun signal RES vu pour l'instant" if ui == "fr" else "no RES signal seen yet"
    prospect = (
        "prospecter l'anneau du site ; le nombre d'astéroïdes distincts reste à confirmer"
        if ui == "fr"
        else "prospect the site's ring; the number of distinct asteroids still needs confirmation"
    )
    raw = [
        h(ui),
        present.HereTask("Drop sur le RES", "à faire", drop, "todo", "drop", 2),
        present.HereTask("Prospection", "à faire", prospect, "todo", "prospect", 2),
    ]
    assert present._live_tasks(live, rules, current, MINING, ADDRESS, lang=language, terms_code=client) == raw
    # Check and verification shells share captured UI; source details and fold remain exact.
    blocking = (
        'To confirm on site: this point holds the "to check on site" status.'
        if ui == "en"
        else "À confirmer sur place : ce point tient le statut « à confirmer sur place »."
    )
    folded = ("Aussi : Prospection : " if ui == "fr" else "Also: Prospecting : ") + prospect
    expected = [
        raw[0],
        raw[1],
        present.HereTask("Mérites par tonne", "à faire", "Opaque routine detail", "todo", "sell", 3),
        present.HereTask(
            "Stored prospect check", "à faire", "Opaque check detail", "todo", "prospect", 1, blocking + "\n" + folded
        ),
        present.HereTask("Stored outside check", "à faire", "Outside stays exact", "todo", "outside", 1, blocking),
        present.HereTask(
            "Stored verification",
            "✓",
            "Opaque verified detail",
            "done",
            "",
            0,
            "Verified by you" if ui == "en" else "Vérifié par toi",
        ),
    ]
    assert present.here_tasks(guide, live, rules, activities=MINING, lang=language, terms_code=client) == expected
    assert (guide, live) == before


WAITING_CASES = [
    (0.0, "mérites attendus, pas encore reçus", "merits expected, not yet received"),
    (0.49, "mérites attendus, pas encore reçus", "merits expected, not yet received"),
    (0.5, "environ 0 mérite attendu, pas encore reçu", "about 0 merits expected, not yet received"),
    (1.0, "environ 1 mérite attendu, pas encore reçu", "about 1 merit expected, not yet received"),
    (1.49, "environ 1 mérite attendu, pas encore reçu", "about 1 merit expected, not yet received"),
    (1.5, "environ 2 mérites attendus, pas encore reçus", "about 2 merits expected, not yet received"),
    (2.5, "environ 2 mérites attendus, pas encore reçus", "about 2 merits expected, not yet received"),
    (1234.5, "environ 1 234 mérites attendus, pas encore reçus", "about 1,234 merits expected, not yet received"),
    (float("inf"), "environ inf mérites attendus, pas encore reçus", "about inf merits expected, not yet received"),
    (float("-inf"), "mérites attendus, pas encore reçus", "merits expected, not yet received"),
    (float("nan"), "mérites attendus, pas encore reçus", "merits expected, not yet received"),
]


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("value,fr,en", WAITING_CASES)
def test_waiting_grammar_uses_displayed_integer_and_preserves_nonfinite_branches(ui, value, fr, en):
    language = captured(ui, "fr")
    assert sheet.waiting_text(value, lang=language) == (fr if ui == "fr" else en)


def test_waiting_default_remains_raw_french_even_under_english_global():
    i18n.install("en")
    assert sheet.waiting_text(1) == "environ 1 mérites attendus, pas encore reçus"
    assert sheet.waiting_text(0.5) == "environ 0 mérites attendus, pas encore reçus"
    assert sheet.waiting_text(0) == "mérites attendus, pas encore reçus"


ORIGINS = [
    ({"from_carrier": 1, "quay_tons": 2}, "minerai repris du carrier", "ore retrieved from the carrier"),
    ({"quay_tons": 2}, "reliquat sorti de la raffinerie à quai", "refinery remainder released while docked"),
    (
        {"quay_tons": 1, "backlog_tons": 1},
        "minerai rendu par la raffinerie après soute pleine",
        "ore released by the refinery after a full hold",
    ),
    ({"mined_here": 1}, "minerai extrait ici", "ore mined here"),
    ({"mined_here": 0}, "minerai extrait dans un autre système", "ore mined in another system"),
    ({"mined_here": None}, "origine du minerai inconnue", "ore of unknown origin"),
]


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("fields,fr,en", ORIGINS)
def test_origin_identity_remains_canonical_and_zero_expected_sale_is_a_whole_unit(ui, client, fields, fr, en):
    language = captured(ui, client)
    row = sale(rule_expects=0, merits=0, **fields)
    assert present._sale_origin(row) == fr
    word = "Platine" if client == "fr" else "Platinum"
    text = (
        f"Dernière vente, 19/10 12:05 UTC : {word} 2 t à 1 200 cr/t, Opaque Port : aucun mérite attendu ({fr})"
        if ui == "fr"
        else f"Last sale, 19 Oct 12:05 UTC: {word} 2 t at 1,200 cr/t, Opaque Port: no merits expected ({en})"
    )
    original = docking([row])
    before = deepcopy(original)
    assert present.docking_sale(original, ADDRESS, lang=language, terms_code=client) == ("✓", text)
    assert original == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("case", ["waiting", "zero_received", "paid", "contradicted", "mixed"])
def test_whole_docking_states_paid_waiting_and_contradiction_priority(ui, client, case):
    language = captured(ui, client)
    rows = {
        "waiting": [sale()],
        "zero_received": [sale(merits=0)],
        "paid": [sale(merits=1)],
        "contradicted": [sale(merits=2, rule_expects=0, from_carrier=1)],
        "mixed": [
            sale(merits=2, rule_expects=0, from_carrier=1),
            sale(commodity="tritium"),
            sale(tons=1, total_sale=0, merits=0, rule_expects=0, quay_tons=1),
        ],
    }[case]
    word = "Platine" if client == "fr" else "Platinum"
    amount = "3" if case == "mixed" else "2"
    goods = f"{word} {amount} t à 1 200 cr/t" if ui == "fr" else f"{word} {amount} t at 1,200 cr/t"
    if case == "mixed":
        goods += ", Tritium 2 t à 1 200 cr/t" if ui == "fr" else ", Tritium 2 t at 1,200 cr/t"
    head = (
        f"Dernière vente, 19/10 12:05 UTC : {goods}, Opaque Port"
        if ui == "fr"
        else f"Last sale, 19 Oct 12:05 UTC: {goods}, Opaque Port"
    )
    tails = {
        "waiting": (
            "…",
            " : environ 2 mérites attendus, pas encore reçus",
            ": about 2 merits expected, not yet received",
        ),
        "zero_received": ("·", " : aucun mérite reçu", ": no merits received"),
        "paid": ("✓", ", 1 mérite", ", 1 merit"),
        "contradicted": (
            "✗",
            ", 2 mérites ; des mérites pour du minerai repris du carrier, règle infirmée",
            ", 2 merits; merits received for ore retrieved from the carrier; rule contradicted",
        ),
        "mixed": (
            "✗",
            ", 2 mérites (dont 1 t de reliquat sorti à quai, sans mérite), environ 2 mérites attendus, pas encore reçus ; des mérites pour du minerai repris du carrier, règle infirmée",
            ", 2 merits (including 1 t of refinery remainder released while docked, with no merits), about 2 merits expected, not yet received; merits received for ore retrieved from the carrier; rule contradicted",
        ),
    }
    state, fr, en = tails[case]
    assert present.docking_sale(docking(rows), ADDRESS, lang=language, terms_code=client) == (
        state,
        head + (fr if ui == "fr" else en),
    )


class CollidingOrigins:
    """A translation collision must not become an origin identity or aggregation key."""

    code = "en"
    source = False

    def __init__(self):
        self.language = i18n.lang("en", strict=True)
        self.origins = []

    def tr(self, text):
        if text in {"minerai extrait ici", "minerai extrait dans un autre système"}:
            self.origins.append(text)
            return "same displayed origin"
        return self.language.tr(text)

    def ntr(self, *args):
        return self.language.ntr(*args)

    def date_time(self, moment):
        return self.language.date_time(moment)


def test_origin_groups_and_deduplication_precede_translated_collisions():
    language = CollidingOrigins()
    unpaid = [
        sale(tons=1, merits=0, rule_expects=0),
        sale(tons=3, merits=0, rule_expects=0, mined_here=0),
        sale(tons=1, merits=0, rule_expects=0),
    ]
    assert present._unpaid_parts(unpaid, lang=language) == [
        "2 t of same displayed origin",
        "3 t of same displayed origin",
    ]
    assert language.origins == ["minerai extrait ici", "minerai extrait dans un autre système"]
    language.origins.clear()
    rows = [
        sale(tons=1, total_sale=1200, merits=1, rule_expects=0),
        sale(tons=1, total_sale=1200, merits=1, rule_expects=0, mined_here=0),
        sale(tons=1, total_sale=1200, merits=1, rule_expects=0),
    ]
    assert present.docking_sale(docking(rows), ADDRESS, lang=language, terms_code="en") == (
        "✗",
        "Last sale, 19 Oct 12:05 UTC: Platinum 3 t at 1,200 cr/t, Opaque Port, 3 merits; "
        "merits received for same displayed origin; same displayed origin; rule contradicted",
    )
    assert language.origins == ["minerai extrait ici", "minerai extrait dans un autre système"]


def test_docking_preserves_the_difference_between_missing_awards_and_refinery_origin():
    language = i18n.lang("en")
    missing = sale(rule_expects=None, expected_merits=None, merits=None)
    assert "no merit award found for this sale" in present.docking_sale(docking([missing]), ADDRESS, lang=language)[1]
    paid = sale(tons=2, quay_tons=2, merits=45, rule_expects=1)
    level, readout = present.docking_sale(docking([paid]), ADDRESS, lang=language)
    assert level == present.DONE and "45 merits" in readout
    assert "including 2 t of refinery remainder" in readout and "with no merits" not in readout
    assert present._refinery_parts([sale(tons=2, quay_tons=2, backlog_tons=3)], language) == [
        "2 t of refinery remainder released while docked"
    ]


@pytest.mark.parametrize("shown", [None, ADDRESS + 1])
def test_sale_from_another_displayed_system_remains_absent(shown):
    assert present.docking_sale(docking([sale()]), shown, lang=i18n.lang("en"), terms_code="fr") is None


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize(
    "broken", [None, "closed", "start", "held_start", "held_count", "vehicle", "launch", "contents", "hidden"]
)
def test_rhino_ejected_deduplication_requires_every_identity_guard(rules, monkeypatch, ui, broken):
    language = captured(ui, "en")
    vehicle = next(iter(rules.rhino.vehicles))
    live = {
        "system_address": ADDRESS,
        "star_system": "Opaque System",
        "visit": {},
        "session": {
            "vehicle": vehicle,
            "body_name": "Opaque Body",
            "open": True,
            "started_at": STAMP,
            "tons": 1,
            "duration_s": 600,
            "tons_per_hour": 6,
            "refined": {"platinum": 1},
            "ejected": {"platinum": 2},
        },
        "vehicle": {"vehicle": vehicle, "launched_at": STAMP, "ejected": {"platinum": 2}},
    }
    hold = {"vehicle_session_started_at": STAMP, "vehicle_ejected": 2}
    if broken == "closed":
        live["session"]["open"] = False
    if broken == "start":
        live["session"]["started_at"] = None
    if broken == "held_start":
        hold["vehicle_session_started_at"] = "Older"
    if broken == "held_count":
        hold["vehicle_ejected"] = 1
    if broken == "vehicle":
        live["vehicle"]["vehicle"] = "Other vehicle"
    if broken == "launch":
        live["vehicle"]["launched_at"] = "Older"
    if broken == "contents":
        live["vehicle"]["ejected"] = {"tritium": 2}
    monkeypatch.setattr(present, "hold_summary", lambda *args: hold)
    detail = "1 t en 10 min (6 t/h) : Platinum 1" if ui == "fr" else "1 t in 10 min (6 t/h): Platinum 1"
    if broken:
        detail += " ; 2 t larguées pendant cette session" if ui == "fr" else "; 2 t jettisoned during this session"
    action = present.GroundTaskAction(ADDRESS, "Opaque System", "Opaque Body")
    assert present._live_tasks(
        live, rules, {}, MINING, ADDRESS, hold_visible=broken != "hidden", lang=language, terms_code="en"
    ) == [h(ui), present.HereTask("Session de minage", "·", detail, "done", "session", 0, actions=(action,))]


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("missing", ["system", "body"])
def test_rhino_unavailable_notice_uses_captured_ui_and_default_still_uses_global(rules, ui, missing):
    language = captured(ui, "fr")
    live = {
        "system_address": None if missing == "system" else ADDRESS,
        "session": {"vehicle": next(iter(rules.rhino.vehicles)), "body_name": None, "tons": 0, "duration_s": 0},
    }
    fr = "Au sol indisponible : système inconnu" if missing == "system" else "Au sol indisponible : corps incertain"
    en = (
        "On the ground unavailable: system unknown"
        if missing == "system"
        else "On the ground unavailable: body uncertain"
    )
    assert present.session_ground_access(live, rules, lang=language) == present.GroundAccess(
        None, fr if ui == "fr" else en
    )
    assert present.session_ground_access(live, rules) == present.GroundAccess(None, en if ui == "fr" else fr)
    assert present._live_tasks(live, rules, {}, MINING, ADDRESS, lang=language) == [
        h(ui),
        present.HereTask(
            "Session de minage",
            "·",
            "0 t en 0 min" if ui == "fr" else "0 t in 0 min",
            "done",
            "session",
            0,
            notice=fr if ui == "fr" else en,
        ),
    ]


def test_legacy_child_calls_keep_their_positional_shapes(rules, monkeypatch):
    i18n.install("en")
    calls = []
    live = {"session": {"vehicle": "other", "tons": 0}, "docking_sales": docking([sale()])}

    def access(value, owner):
        calls.append(("access", value is live, owner is rules))
        return None

    def sold(value, address):
        calls.append(("sale", value is live["docking_sales"], address))
        return None

    monkeypatch.setattr(present, "session_ground_access", access)
    monkeypatch.setattr(present, "docking_sale", sold)
    assert present._live_tasks(live, rules, {}, MINING, ADDRESS, terms_code="fr") == [
        h("fr"),
        present.HereTask("Session de minage", "·", "0 t in ?", "done", "session", 0),
    ]
    assert calls == [("access", True, True), ("sale", True, ADDRESS)]


def test_legacy_docking_children_and_terms_only_do_not_gain_context_kwargs(monkeypatch):
    i18n.install("en")
    terms.install("en")
    calls = []

    def parts(rows):
        calls.append("parts")
        return []

    def waiting(value):
        calls.append(("waiting", value))
        return "Stored waiting"

    monkeypatch.setattr(present, "_unpaid_parts", parts)
    monkeypatch.setattr(present, "waiting_text", waiting)
    value = docking([sale(merits=1), sale()])
    assert present.docking_sale(value, ADDRESS, terms_code="fr") == (
        "…",
        "Dernière vente, 19/10 12:05 UTC : Platinum 4 t à 1 200 cr/t, Opaque Port, 1 mérites, Stored waiting",
    )
    assert calls == ["parts", ("waiting", 2.5)]
