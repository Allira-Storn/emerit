# SPDX-License-Identifier: GPL-3.0-or-later
"""Captured measurement prose preserves evidence, numeric protocols and legacy consumers."""

from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest

from emerit import candidates, i18n, sheet, terms, trials
from tests.test_candidates import RULES
from tests.test_historical_sales_context_language import CONTEXTS, marker


@pytest.fixture(autouse=True)
def isolated_contexts():
    assert Path(sheet.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def opposed(ui, client):
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    return i18n.lang(ui)


@pytest.mark.parametrize(
    ("ui", "gain", "rate", "stamp", "day"),
    [
        ("fr", "9 007 199 254 740 993", "1 234,5", "23/09 23:30", "23/09"),
        ("en", "9,007,199,254,740,993", "1,234.5", "23 Sep 23:30", "23 Sep"),
    ],
)
def test_loop_and_sale_keep_their_exact_award_and_observation_precision(ui, gain, rate, stamp, day):
    lang = opposed(ui, "fr")
    exact = 9_007_199_254_740_993
    instant = "2026-09-24T01:30:00+02:00"
    row = {
        "sold_at": instant,
        "commodity": "platinum",
        "tons": 1,
        "sell_price": exact,
        "station_name": "Opaque, Port",
        "merits": exact,
        "merits_per_ton": 1234.5,
    }
    sale = sheet._sale_row(row, lang=lang, terms_code="fr")
    assert (sale[0], sale[3], sale[4], sale[5], sale[6]) == (stamp, gain, "Opaque, Port", gain, rate)
    loop = {
        "started_at": instant,
        "body_name": "Example A Ring",
        "loop_s": 3600,
        "merits": exact,
        "measured_per_hour": exact,
        "mining_per_hour": None,
    }
    ledger = sheet._ledger_row(loop, "Example", lang=lang)
    assert ledger[0] == stamp and ledger[3].count(gain) == 2 and ledger[4] == "-"
    assert trials.fmt_stamp("2026-09-23", lang=lang) == day


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_summary_whole_rows_use_source_order_top_four_and_distinct_zero_guards(ui, client):
    language = opposed(ui, client)
    summary = {
        "sessions": 2,
        "tons": 4,
        "mining_seconds": 120,
        "tons_per_hour": 120,
        "sales": 5,
        "sold_tons": 24,
        "merits": 12,
        "paired_sales": 1,
        "control_ratio": 1.25,
        "expected_merits": 9.6,
        "expected_paid": 12,
        "backlog_tons": 1,
        "quay_tons": 2,
        "carrier_tons": 3,
        "merits_per_ton": 0,
        "merits_per_hour_mining": 0,
        "merits_per_hour": 0,
        "loops": 2,
        "sold_by": {
            "platinum": {"tons": 6, "credits": 600, "merits": 2},
            "tritium": {"tons": 6, "credits": 1200, "merits": 0},
            "gold": {"tons": 5, "credits": 1500},
            "silver": {"tons": 4, "credits": 1600},
            "water": {"tons": 3, "credits": 1500},
        },
    }
    before = deepcopy(summary)
    goods = [marker("commodity", k, client) for k in ("platinum", "tritium", "gold", "silver")]
    if ui == "fr":
        expected = [
            ["Mérites", "12 sur 1 vente appariée"],
            [
                "Reçu / attendu",
                "12 mérites reçus pour 10 attendus (+25 %), pénalités du système, cible relevée et avantage d'escadron compris",
            ],
            [
                "Vendu",
                f"24 t en 5 ventes : {goods[0]} 6 t à 100 cr/t (2 mérites) ; {goods[1]} 6 t à 200 cr/t ; {goods[2]} 5 t à 300 cr/t ; {goods[3]} 4 t à 400 cr/t",
            ],
            [
                "Sans mérite",
                "≈ 1 t rendues par la raffinerie après soute pleine ; 2 t sorties de la raffinerie à quai ; 3 t reprises du carrier",
            ],
            ["Miné", "4 t en 2 min, 120 t/h, 2 sessions"],
            ["Taux", "0,0 mérites/t ; 0 mérites/h au minage ; 0 mérites/h en boucle (2 boucles mesurées)"],
        ]
    else:
        expected = [
            ["Merits", "12 from 1 sale matched to merits"],
            [
                "Received / expected",
                "12 merits received for 10 expected (+25%), including system penalties, the recorded target and squadron advantage",
            ],
            [
                "Sold",
                f"24 t in 5 sales: {goods[0]} 6 t at 100 cr/t (2 merits); {goods[1]} 6 t at 200 cr/t; {goods[2]} 5 t at 300 cr/t; {goods[3]} 4 t at 400 cr/t",
            ],
            [
                "No merits",
                "≈ 1 t released from the refinery after the hold was full; 2 t released from the refinery while docked; 3 t retrieved from the carrier",
            ],
            ["Mined", "4 t in 2 min, 120 t/h, 2 sessions"],
            ["Rate", "0.0 merits/t; 0 merits/h while mining; 0 merits/h over the loop (2 measured loops)"],
        ]
    assert sheet._trials_rows(summary, None, lang=language, terms_code=client) == expected
    assert summary == before


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
@pytest.mark.parametrize("rate", [12.5, 12.0])
def test_control_points_keep_per_sale_rule_calls_boosts_order_and_decimal_precision(ui, client, rate):
    language = opposed(ui, client)
    calls = []

    class ObservedRules:
        def control_points(self, value, *, squadron, focus):
            calls.append((value, squadron, focus))
            return {25: 2, 50: 4}[value]

        def merits_per_cp(self, activity, *, squadron, focus):
            assert activity == "undermining"
            return rate

    summary = {
        "sales": 2,
        "merits": 75,
        "paired_sales": 2,
        "merit_values": [25, 50],
        "merit_boosts": [[0.1, 0], [0.2, 0.3], [0.9, 0.9]],
    }
    rate_word = ("12,5" if rate == 12.5 else "12,0") if ui == "fr" else ("12.5" if rate == 12.5 else "12.0")
    effect = marker("effect", "undermining", client)
    expected = (
        [
            [
                "Mérites",
                f"75 sur 2 ventes appariées, soit 6 points de contrôle en {effect} ({rate_word} mérites par point)",
            ]
        ]
        if ui == "fr"
        else [
            [
                "Merits",
                f"75 from 2 sales matched to merits, giving 6 control points for {effect} ({rate_word} merits per point)",
            ]
        ]
    )
    assert (
        sheet._trials_rows(
            summary, ObservedRules(), candidate={"pp_activity": "undermining"}, lang=language, terms_code=client
        )
        == expected
    )
    assert calls == [(25, 0.1, 0), (50, 0.2, 0.3)]


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_donations_keep_independent_counts_and_show_when_relative_difference_is_unavailable(ui, client):
    language = opposed(ui, client)
    donations = [
        {"amount": 1_000_000, "merits": 29, "pp_activity": "undermining"},
        {"amount": 0, "merits": 10},
        {"amount": 2, "merits": None},
    ]
    before = deepcopy(donations)
    effect = marker("effect", "undermining", client)
    text = (
        f"1 don payé sur 3 dons : 29,0 à 30,0 mérites par million donné ({effect}) ; pénalités annoncées ×0,00, tes ventes ici ×0,50 (écart relatif indéterminé)"
        if ui == "fr"
        else f"1 paid donation out of 3 donations: 29.0 to 30.0 merits per million donated ({effect}); reported penalties ×0.00, your sales here ×0.50 (relative difference unavailable)"
    )
    assert sheet._trials_rows(
        {}, None, donations, {"donation_ratio": 0, "sales_ratio": 0.5}, lang=language, terms_code=client
    ) == [["Dons" if ui == "fr" else "Donations", text]]
    assert donations == before
    for ratio, signed in [(1.5, "+50"), (0.5, "-50"), (1, "+0")]:
        many = sheet._donations_text(
            [donations[0]] * 1001, {"donation_ratio": 1, "sales_ratio": ratio}, lang=language, terms_code=client
        )
        assert many.count("1 001" if ui == "fr" else "1,001") == 2
        assert many.endswith(f"({signed} %)" if ui == "fr" else f"({signed}%)")
    assert sheet._donations_text([], lang=language, terms_code=client) is None
    assert sheet._donations_text([{"amount": 1, "merits": 0}], lang=language) == (
        "1 don, aucun mérite apparié" if ui == "fr" else "1 donation, no matched merits"
    )
    variable = sheet._donations_text(
        [{"amount": 1_000_000, "merits": 29}, {"amount": 1_000_000, "merits": 31}], lang=language
    )
    assert variable == (
        "2 dons payés sur 2 dons : taux variable d'un don à l'autre (cycles différents ?)"
        if ui == "fr"
        else "2 paid donations out of 2 donations: rate varies between donations (different cycles?)"
    )


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
@pytest.mark.parametrize("scope", ["current", "stale", "outside"])
def test_penalty_observation_dates_follow_the_interface_in_details_and_system_facts(settings, ui, client, scope):
    language = opposed(ui, client)
    stamp = "2026-09-14T07:00:00Z"
    row = {"status": "recommandable", "pp_activity": "undermining"}
    if scope == "stale":
        row["stale_penalties"] = {"observed_at": stamp, "ssp": "standard", "bfp": "high", "state": "Exploited"}
    else:
        row.update(ssp="standard", bfp="high", penalties_observed_at=stamp, penalties_apply=scope == "current")
    day = "14/09" if ui == "fr" else "14 Sep"
    now = datetime(2026, 9, 15, tzinfo=UTC)
    detail = candidates.context_text(row, client, ui_lang=language)
    facts = sheet._facts({}, row, {}, settings, RULES, now, lang=language, terms_code=client)
    assert (day in detail) == (scope != "outside")
    assert day in next(fact.value for fact in facts if fact.key == "effect")


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_session_tools_ledger_and_reference_preserve_unknowns_and_separate_client(ui, client):
    language = opposed(ui, client)
    tool = marker("mining_tool", "laser", client, short=True)
    assert sheet.tools_text("laser_medium", RULES, lang=language, terms_code=client) == tool + (
        " (moyen)" if ui == "fr" else " (medium)"
    )
    assert sheet.tools_text("", RULES, lang=language, terms_code=client) == (
        "outil inconnu" if ui == "fr" else "unknown tool"
    )
    assert sheet.tools_text("laser_unknown", RULES, lang=language, terms_code=client) == tool + " (unknown)"
    assert sheet.session_tool_text({"vehicle": True, "rigs": 2, "collections": 1}, None, lang=language) == (
        "Rhino, 2 foreuses (1 récolte)" if ui == "fr" else "Rhino, 2 rigs (1 harvest)"
    )
    assert sheet.session_tool_text({"vehicle": True, "rigs": None, "collections": 0}, None, lang=language) == (
        "Rhino, essai (0 récolte)" if ui == "fr" else "Rhino, trial (0 harvests)"
    )
    session = {
        "started_at": "bad",
        "body_name": "",
        "res_class": "alien-site",
        "duration_s": 0,
        "tons": 0,
        "tons_per_hour": 0,
        "prospected": None,
        "refined": '{"gold": 2, "platinum": 2}',
        "ejected": '{"gold": 3, "silver": true, "platinum": 2.5, "water": "4"}',
    }
    goods = (
        marker("commodity", "gold", client, short=True)
        + " 2, "
        + marker("commodity", "platinum", client, short=True)
        + " 2"
    )
    assert sheet._session_row(session, "Opaque", None, lang=language, terms_code=client) == [
        "?",
        "anneau inconnu" if ui == "fr" else "unknown ring",
        "alien-site",
        "-",
        "0 min",
        "0",
        "-",
        "0",
        goods + (" ; 4 t larguées" if ui == "fr" else "; 4 t jettisoned"),
    ]
    session["ejected"] = "invalid"
    assert sheet._session_row(session, "Opaque", lang=language, terms_code=client)[-1] == goods
    loop = {
        "started_at": None,
        "body_name": None,
        "predicted_per_hour": 0,
        "predicted_confidence": None,
        "ratio": 0,
        "measured_per_hour": 0,
        "merits": 0,
        "loop_s": 0,
        "mining_per_hour": 0,
        "duration_s": 0,
        "mined_share": 0,
    }
    assert sheet._ledger_row(loop, "Opaque", lang=language) == [
        "?",
        "?",
        "Indisponible" if ui == "fr" else "Unavailable",
        "0 (0 mérites en 0 min)" if ui == "fr" else "0 (0 merits in 0 min)",
        "0 (0 % de la boucle)" if ui == "fr" else "0 (0% of the loop)",
        "-",
    ]
    loop.update(duration_s=120, mined_share=0.5)
    assert sheet.mining_cell(loop, lang=language) == (
        "0 (2 min minées, 50 % de la boucle)" if ui == "fr" else "0 (2 min spent mining, 50% of the loop)"
    )
    assert sheet.mining_cell({"mining_per_hour": None, "mined_share": 0}, lang=language) == "-"


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_core_summary_counts_are_independent_and_required_fields_stay_required(ui):
    language = opposed(ui, ui)
    data = {
        "sessions": 1,
        "tons": 4,
        "mining_seconds": 120,
        "tons_per_hour": 120,
        "sales": 2,
        "paired_sales": 1,
        "merits_per_ton": 0,
        "merits_per_hour_mining": 0,
        "merits_per_hour": 0,
        "loops": 2,
    }
    expected = (
        "1 session de minage, 4 t en 2 min (120 t/h) ; 2 ventes de minerai, 1 vente appariée à des mérites : 0.0 mérites/t, 0 mérites/h au minage, 0 mérites/h sur 2 boucles mesurées"
        if ui == "fr"
        else "1 mining session, 4 t in 2 min (120 t/h); 2 ore sales, 1 sale matched to merits: 0.0 merits/t, 0 merits/h while mining, 0 merits/h over 2 measured loops"
    )
    assert trials.summary_line(data, lang=language) == expected
    assert trials.summary_line({}) == "aucun essai"
    with pytest.raises(KeyError):
        trials.summary_line({"sessions": 1}, lang=language)


@pytest.mark.parametrize("ambient", ["fr", "en"])
def test_legacy_child_call_shapes_and_terms_only_ignore_new_context(ambient, monkeypatch):
    i18n.install(ambient)
    terms.install(ambient)
    calls = []
    original = sheet._donations_text

    def record(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(sheet, "_donations_text", record)
    assert sheet._trials_rows({}, None) == []
    assert sheet._trials_rows({}, None, terms_code="en" if ambient == "fr" else "fr") == []
    assert calls == [(([], None), {}), (([], None), {})]
    row = {"vehicle": True, "rigs": 2, "collections": 1}
    assert sheet.session_tool_text(row, None) == "Rhino, 2 foreuses (1 récolte)"
    assert sheet.session_tool_text(row, None, terms_code="en") == "Rhino, 2 foreuses (1 récolte)"
    assert sheet._ledger_row(
        {"predicted_per_hour": None, "measured_per_hour": 0, "merits": 0, "loop_s": 0, "started_at": None}, "A"
    )[2:] == ["Indisponible", "0 (0 mérites en 0 min)", "-", "-"]
    assert trials.summary_line({"sales": 2, "paired_sales": 1}) == "2 vente(s) de minerai, 1 appariée(s) à des mérites"
