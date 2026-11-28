# SPDX-License-Identifier: GPL-3.0-or-later
"""Local rule readings retain the source, state and cargo of each individual estimate."""

from dataclasses import replace
from html import unescape

import pytest

from emerit import i18n, loops, sheet, terms
from emerit.app import destinations_view, present
from emerit.applied_rules import ActivityTargetRule
from emerit.rules import MINING_ACTIVITY, load_rules
from tests.test_d419_mining_basket_decision import _valid_receipt
from tests.test_present_window_formats import NOW, _candidate


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_two_cargo_origins_and_both_combined_conditions_survive_selection(ui, settings):
    lang = i18n.lang(ui, strict=True)
    transport, flood = (
        ActivityTargetRule("rule." + key, key, address, name, "undermining", "Power", True)
        for key, address, name in ((loops.TRANSPORT, 12, "Payment A"), (loops.FLOOD, 13, "Payment B"))
    )
    trip = dict(duration_seconds=600, cargo_tons=225, destination_system="Destination")
    best = dict(key=loops.TRANSPORT, merits_per_hour=2100, plan={**trip, "origin_system": "Depot Alpha"})
    other = dict(
        key=loops.COMBINED,
        parts=[loops.TRANSPORT, loops.FLOOD],
        merits_per_hour=1500,
        plan={**trip, "origin_system": "Depot <Beta>", "origin_pad_status": "unknown", "buy_stock": None},
    )
    bounty = dict(key="bounty_hunting", detail="Recorded personal rate", merits_per_hour=725, confidence="A")
    row = dict(best_activity=best["key"], merits_per_hour_est=2100, activity_scores=[best, other, bounty])
    section = sheet._applied_section(row, {}, load_rules(), settings, lang=lang, terms_code="en")
    section.note("Factor captured for the selected activity")
    document = sheet.Document("", "", [], [section], kind="facet")
    targets = {best["key"]: (transport,), other["key"]: (transport, flood)}
    readings = present.activity_readings(row, document, targets, {}, lang=lang, terms_code="en")
    first, second, hunt = (readings[s["key"]].html for s in (best, other, bounty))
    assert "Depot Alpha" in first and "Depot &lt;Beta&gt;" not in first
    assert "Depot &lt;Beta&gt;" in second and "Depot Alpha" not in second
    assert "225 t" in second and "10" in second and lang.tr("stock à confirmer") in second
    assert all(place in second for place in ("Payment A", "Payment B"))
    assert "Payment B" not in first and "Payment A" not in hunt
    assert "Factor captured for the selected activity" in first
    assert "Factor captured for the selected activity" not in second + hunt
    assert "Recorded personal rate" in hunt and "Recorded personal rate" not in first + second
    assert lang.tr("Autre activité cochée") not in first
    assert [key for key, reading in readings.items() if reading.selected] == [best["key"]]
    row["merits_per_hour_est"] = 2099
    unmatched = present.activity_readings(row, document, targets, {}, lang=lang, terms_code="en")
    assert not any(reading.selected for reading in unmatched.values())
    assert "Factor captured for the selected activity" not in unmatched[best["key"]].html


def test_refusal_precedes_mining_rate_and_its_factors_and_zero_remains_a_value():
    lang = i18n.lang("fr", strict=True)
    empty = sheet.Document("", "", [], [], kind="facet")
    mining = {"key": MINING_ACTIVITY, "merits_per_hour": 0.0, "detail": "Mining record", "confidence": "C"}
    score = {"merits_per_hour": 0.0, "tons_per_hour": {"value": 43}, "loop_share": 0.8}
    receipt = _valid_receipt("single_price")
    candidate = dict(activity_scores=[mining], merit_score=score, evidence={"mining_basket_receipt": receipt})

    def reading():
        return present.activity_readings(candidate, empty, {}, {}, lang=lang, terms_code="fr")[MINING_ACTIVITY].html

    assert "≈ 0 mérites/h" in reading() and "43,0 t/h" in reading()
    candidate["evidence"] = {"mining_basket_receipt": {}}
    assert "estimation du minage indisponible" in reading() and "43,0 t/h" not in reading()
    assert "Mining record" not in reading()
    candidate["evidence"] = {}
    assert "≈ 0 mérites/h" in reading() and "43,0 t/h" not in reading()
    candidate["status"] = "exclu"
    candidate["reasons"] = [""]
    assert present.activity_readings(candidate, empty, {}, {}, lang=lang, terms_code="fr") == {}


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("placement", ["observed", "estimated", "geology"])
def test_local_rules_and_destinations_explain_the_same_ground_rate(ui, placement):
    lang = i18n.lang(ui, strict=True)
    receipt = _valid_receipt("single_price")
    receipt["selected"].update(method="planetary", sell_price=238505)
    rate = 16670.6 if placement == "estimated" else 7906.8
    receipt["score_merits_per_hour"] = rate
    activity = dict(key=MINING_ACTIVITY, merits_per_hour=rate, confidence="C")
    merit = dict(merits_per_hour=rate, rhino={"rigs": 2, "per_rig": 76.9}, tons_per_hour={"value": 153.8})
    if placement != "observed":
        rank = 2.5 if placement == "estimated" else 1
        merit["rhino"]["rigs"] = 6
        merit["tons_per_hour"]["value"] = round(rank * 76.9, 1)
        merit["ground_placement"] = dict(
            low_rigs=1, rank_rigs=rank, high_rigs=3, low_rate=7906.8, high_rate=19016.6, conditional=rank == 1
        )
    row = _candidate(
        best_method="planetary",
        best_sell_price=238505,
        best_station="Synthetic",
        best_commodity="bromellite",
        best_activity=MINING_ACTIVITY,
        chosen_activities=[MINING_ACTIVITY],
        merits_per_hour_est=rate,
        merit_score=merit,
        activity_scores=[activity],
        evidence={"mining_basket_receipt": receipt},
    )
    empty = sheet.Document("", "", [], [], kind="facet")

    def explanations():
        detail = destinations_view.candidate_detail(row, load_rules(), NOW, lang=lang, terms_code=ui)
        rules = present.activity_readings(row, empty, {}, {}, lang=lang, terms_code=ui)[MINING_ACTIVITY].html
        return "\n".join(detail.groups[0].notes), rules

    unit = lang.tr("{0} t/h par foreuse").format(lang.decimal(76.9))
    expected = (
        sheet.ground_placement_text(merit.get("ground_placement"), rate, lang)
        if placement != "observed"
        else lang.ntr("{0} foreuse", "{0} foreuses", 2).format(2)
    )
    for explanation in explanations():
        assert expected in explanation and unit in explanation
        assert lang.ntr("{0} foreuse", "{0} foreuses", 6).format(6) not in explanation
    tooltip = present.destination_score_help(row, lang=lang, terms_code=ui)
    assert tooltip.count(expected) == 1
    if placement == "estimated":
        for key, other in (("best_sell_price", 45000), ("best_method", "laser")):
            original, row[key] = row[key], other
            for explanation in explanations():
                assert unit not in explanation and expected not in explanation
            row[key] = original
        merit["ground_placement"]["high_rate"] = 10
        for explanation in explanations():
            assert unit not in explanation and expected not in explanation
            assert lang.ntr("{0} foreuse", "{0} foreuses", 6).format(6) not in explanation


@pytest.mark.parametrize("ui,client", [("fr", "en"), ("en", "fr")])
def test_mining_score_names_the_site_buyer_and_quote_behind_each_valuation(ui, client):
    lang = i18n.lang(ui, strict=True)
    direct, donor = "2026-09-23T21:03:06Z", "2026-11-20T14:44:06Z"
    receipt = _valid_receipt("historical")
    sale = receipt["selected"]
    sale.update(
        station="Port Est", method="laser", site="Appui 8 A Ring", sell_price=145996, source="local", observed_at=direct
    )
    sale["price_decay"] = {"seen_price": 240500, "age_hours": 1416, "share": 0.625}
    activity = dict(key=MINING_ACTIVITY, merits_per_hour=43332, confidence="C")
    merit = dict(price=145996, merits_per_hour=43332, merits_per_ton={"value": 75.66})
    receipt.update(score_merits_per_hour=43332, score_merits_per_ton=75.66)
    quote = dict(market_id=101, station="Port Est", site=sale["site"], laser_hotspot_status="unknown")
    row = _candidate(
        best_activity=MINING_ACTIVITY,
        best_method="laser",
        best_commodity="bromellite",
        best_station="Port Est",
        best_sell_price=145996,
        chosen_activities=[MINING_ACTIVITY],
        merits_per_hour_est=43332,
        merit_score=merit,
        activity_scores=[activity],
        evidence={"mining_basket_receipt": receipt, "mining_quote": quote},
    )
    empty = sheet.Document("", "", [], [], kind="facet")

    def summaries():
        detail = destinations_view.candidate_detail(row, load_rules(), NOW, lang=lang, terms_code=client)
        local = present.activity_readings(row, empty, {}, {}, lang=lang, terms_code=client)[MINING_ACTIVITY].html
        return "\n".join(detail.groups[0].notes), unescape(local)

    for text in summaries():
        assert all(
            s in text
            for s in (
                "Appui 8 A Ring",
                "Port Est",
                lang.num(145996),
                lang.num(240500),
                lang.pct(0.625),
                sheet.quote_stamp(direct, lang),
                lang.tr("hotspot à vérifier"),
                lang.tr("{0} sur le panier historique").format(lang.tr("{0} mérites/t").format(lang.decimal(75.66))),
            )
        )
    del sale["price_decay"]
    sale["sibling_price"] = dict(station="Port Ouest", seen_price=125222, seen_at=donor, source="eddn", price=145996)
    receipt.update(branch="ratio", state="not_historical", ratio_proof={"value": 0.844, "samples": 6, "minimum": 3})
    for text in summaries():
        assert all(
            s in text for s in ("Port Ouest", lang.num(125222), sheet.quote_stamp(donor, lang), lang.pct(0.844), "EDDN")
        )
        assert lang.num(240500) not in text
    del sale["sibling_price"]
    sale["state_price"] = dict(state="Boom", seen_price=155555, price=145996, state_at=donor)
    receipt.update(branch="single_price")
    for text in summaries():
        assert lang.num(155555) in text and lang.tr("État daté du {0}").format(sheet.quote_stamp(donor, lang)) in text
        assert "Port Ouest" not in text and lang.pct(0.844) not in text
    del sale["state_price"]
    sale["observed_at"] = None
    assert all(lang.tr("Date du relevé inconnue") in text for text in summaries())
    sale["sibling_price"] = dict(station="Unrelated Port", price=54500, seen_at=donor)
    for text in summaries():
        assert lang.tr("≈ {0} cr/t (détail de l’estimation indisponible)").format(lang.num(145996)) in text
        assert "Unrelated Port" not in text and sheet.quote_stamp(donor, lang) not in text
    del sale["sibling_price"]
    for owner, key, other in ((quote, "market_id", 102), (merit, "price", 54500), (row, "best_method", "core")):
        original, owner[key] = owner[key], other
        for text in summaries():
            assert "Appui 8 A Ring" not in text and "Port Est" not in text and lang.num(43332) in text
        owner[key] = original


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_throughput_identifies_the_compared_outfit_and_its_measurement(ui, client):
    lang = i18n.lang(ui, strict=True)
    receipt = _valid_receipt("single_price")
    sale = receipt["selected"]
    sale.update(method="laser", site="Support Ring", sell_price=255513)
    receipt["score_merits_per_hour"] = 87883
    activity = dict(key=MINING_ACTIVITY, merits_per_hour=87883)
    option = dict(
        model="anacondamkii",
        equipment="proposed",
        assignment="ring_mining",
        capacity=276,
        pad="L",
        **{k: sale[k] for k in ("method", "commodity", "station", "sell_price")},
        merits_per_hour=87883,
        throughput=903.2,
        throughput_basis="same_tools",
        throughput_donors=["lakonminer"],
        tool_counts=[["miningtoolv2_large", 1]],
        quote={"market_id": 101, "site": "Support Ring"},
    )
    row = _candidate(
        best_activity=MINING_ACTIVITY,
        chosen_activities=[MINING_ACTIVITY],
        activity_scores=[activity],
        best_method="laser",
        best_commodity=sale["commodity"],
        best_station=sale["station"],
        best_sell_price=sale["sell_price"],
        merits_per_hour_est=87883,
        merit_score={"merits_per_hour": 87883, "tons_per_hour": {"value": 903.2}},
        evidence={"mining_basket_receipt": receipt, "activity_ships": {MINING_ACTIVITY: option}},
    )
    document = sheet.Document("", "", [], [], kind="facet")

    def readings():
        local = present.activity_readings(row, document, {}, {}, lang=lang, terms_code=client)[MINING_ACTIVITY]
        return "\n".join(present.destination_score_summary(row, lang=lang, terms_code=client)), unescape(local.html)

    tool = terms.term("mining_tool", "miningtoolv2", client)
    basis = lang.tr("mêmes outils sur une autre coque")
    for text in readings():
        assert all(token in text for token in (tool, "Type-11 Prospector", basis, lang.decimal(903.2)))
        assert lang.tr("équipement à prévoir") in text
    for owner, key, other in (
        (option, "merits_per_hour", 81000),
        (option, "throughput", 78.1),
        (option, "method", "planetary"),
        (option, "station", "Another Port"),
        (option["quote"], "market_id", 99),
    ):
        old, owner[key] = owner[key], other
        for text in readings():
            assert tool not in text and basis not in text and lang.decimal(903.2) in text
        owner[key] = old
    option.update(
        model="panthermkii",
        tool_counts=[["laser_medium", 2]],
        throughput=78.1,
        throughput_basis="sparse_same_tools",
        throughput_donors=[],
    )
    row["merit_score"]["tons_per_hour"]["value"] = 78.1
    for text in readings():
        assert all(
            token in text
            for token in (
                "2 ×",
                terms.term("mining_tool", "laser", client),
                lang.tr("peu de mesures avec les mêmes outils"),
                lang.decimal(78.1),
            )
        )
        assert tool not in text
    freight = dict(key=loops.TRANSPORT, merits_per_hour=90000, confidence="B")
    row.update(
        best_activity=loops.TRANSPORT,
        merits_per_hour_est=90000,
        activity_scores=[freight, activity],
        chosen_activities=[loops.TRANSPORT, MINING_ACTIVITY],
    )
    winner, secondary = readings()
    assert lang.tr("peu de mesures avec les mêmes outils") not in winner
    assert lang.tr("peu de mesures avec les mêmes outils") in secondary


def test_scoreless_blocked_and_avoided_rows_keep_their_distinct_readings():
    lang = i18n.lang("en", strict=True)
    doc = sheet.Document("", "", [], [], kind="facet")
    blocked = dict(key="bounty_hunting", merits_per_hour=1500, blocked="blocked", detail="Invalid payment")
    avoided = dict(key=loops.TRANSPORT, merits_per_hour=453, avoided="faction", detail="Faction preference")
    unknown = dict(key=loops.FLOOD, merits_per_hour=None, detail="Unknown duration")
    row = dict(activity_scores=[blocked, avoided, unknown], best_activity=None)
    readings = present.activity_readings(row, doc, {}, {}, lang=lang, terms_code="fr")
    for score, state in (
        (blocked, "Activité annulée ici"),
        (avoided, "Activité écartée du classement"),
        (unknown, "non chiffrée"),
    ):
        html = readings[score["key"]].html
        assert lang.tr(state) in html and score["detail"] in html
        assert ("≈ 453 merits/h" in html) == (score is avoided)
        if score is not avoided:
            assert "≈" not in html


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_mining_rules_use_sales_at_the_displayed_market_system_even_when_freight_wins(ui, settings):
    lang = i18n.lang(ui, strict=True)
    source = {"address": 8, "name": "Mining Support"}
    mining = dict(key=MINING_ACTIVITY, merits_per_hour=None)
    freight = dict(key=loops.TRANSPORT, merits_per_hour=2000, confidence="C")
    row = dict(
        system_address=7,
        pp_activity="acquisition",
        best_activity=freight["key"],
        merits_per_hour_est=2000,
        activity_scores=[mining, freight],
        evidence={"acquisition_source": source},
    )
    sale = dict(
        system_address=7,
        sold_at="2026-09-23T21:03:15Z",
        station_name="Local Port",
        commodity="platinum",
        tons=4,
        quay_tons=4,
        rule_expects=0,
        merits=None,
        mined=1,
    )
    guide = dict(
        system_address=7,
        trials=dict(sales=90, sold_tons=8733, quay_tons=194, backlog_tons=164, carrier_tons=173),
        sales=[
            sale,
            {
                **sale,
                "tons": 173,
                "quay_tons": 0,
                "backlog_tons": 1,
                "from_carrier": 1,
                "merits": 19085,
                "rule_expects": 1,
            },
            {**sale, "station_name": "Other system", "system_address": 8},
            {**sale, "station_name": "Mobile market", "station_type": "FleetCarrier"},
        ],
    )
    doc = sheet.Document("", "", [], [], kind="facet")

    rules = load_rules()

    def pages(loaded=rules):
        return present.activity_readings(row, doc, {}, {}, lang=lang, terms_code="en", guide=guide, rules=loaded)

    reading = pages()
    local = reading[MINING_ACTIVITY].html
    assert "Mining Support" in local and "Local Port" in local
    assert all(token in local for token in ("194", "≈ 164", lang.num(19085), lang.tr("aucun mérite attendu")))
    assert "Other system" not in local and "Mobile market" not in local
    assert lang.tr("Gain non identifié") in local
    assert lang.tr("{0} t dans les lots concernés").format(173) in local
    assert lang.tr("Lot avec reprise du porte-vaisseaux") in local
    assert "Local Port" not in reading[freight["key"]].html and "Mining Support" not in reading[freight["key"]].html
    source["address"] = row["system_address"]
    local = pages()[MINING_ACTIVITY].html
    assert "Mining Support" not in local
    assert (
        lang.tr(
            "Conseil de minage : l'appui reçu désigne le système consulté ; le lieu où miner ailleurs reste inconnu."
        ).replace("'", "&#x27;")
        in local
    )
    sale["donation_overlap"] = 1
    assert lang.tr(sheet.SALE_DONATION_OVERLAP) in pages()[MINING_ACTIVITY].html
    sale["payment_pending"] = 1
    assert lang.tr(sheet.SALE_PAYMENT_PENDING) in pages()[MINING_ACTIVITY].html
    sale.update(merits=0, quay_tons=0, mined_here=0, donation_overlap=0, payment_pending=0)
    updated = pages()[MINING_ACTIVITY].html
    assert (
        lang.ntr("{0} mérite", "{0} mérites", 2).format(0) in updated and lang.tr("Gain non identifié") not in updated
    )
    assert lang.tr("minerai extrait dans un autre système") in updated
    guide["system_address"] = 8
    other = pages()[MINING_ACTIVITY].html
    assert (
        "Local Port" not in other and "≈ 164" not in other and lang.tr("Aucun mérite attendu pour ces tonnes") in other
    )
    guide.update(system_address=7, trials={"sales": 0}, sales=[])
    assert lang.tr("Aucune vente de minerai en station relevée dans ce système.") in pages()[MINING_ACTIVITY].html
    row["pp_activity"] = "undermining"
    alternate = replace(rules.mining_rules, undermining_same_system=False, station_refined_keeps_merits=True)
    alternate_rules = replace(rules, mining_rules=alternate)
    changed = pages(alternate_rules)[MINING_ACTIVITY].html
    assert lang.tr("Les tonnes restent admissibles") in changed and "Mining Support" not in changed
    assert lang.tr("En {0}, le fichier chargé autorise un autre système d’extraction.").split("{0}")[1] in changed
    row["best_activity"] = MINING_ACTIVITY
    factors = sheet._mining_rule_rows(row, row["evidence"], {}, alternate_rules, settings, lang=lang, terms_code="en")
    assert [
        lang.tr("Sorti de la raffinerie à quai"),
        lang.tr("Les tonnes restent admissibles"),
        lang.tr("fichier de règles"),
    ] in factors
    assert all(lang.tr("Tonnes sans mérite") != factor[0] for factor in factors)
    assert sheet.mining_origin_rule("undermining", False, lang, "en") in next(
        factor for factor in factors if factor[0] == lang.tr("Minerai")
    )
