# SPDX-License-Identifier: GPL-3.0-or-later
"""The complete captured hold block keeps received plan facts and canonical defaults."""

from __future__ import annotations

import html
import inspect
from copy import deepcopy
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present
from tests.test_candidates import RULES
from tests.test_here_screen import _candidate

OPAQUE_SOURCE = "loi «Opaque» <raw> / prix ancien / measured elsewhere"


@pytest.fixture(autouse=True)
def isolated_languages():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def received():
    live = {"hold_known": True, "hold": {"platinum": 50, "osmium": 10, "waterpurifiers": 5}, "cargo_count": 70}
    guide = {"candidate": _candidate(evidence={"cargo_capacity": 212})}
    plan = {
        "items": [
            {
                "commodity": "platinum",
                "best": {
                    "station": "Surface & <Quay>",
                    "pad": "M",
                    "station_type": "OnFootSettlement",
                    "body": "5 d a",
                    "dist_ls": 1800.5,
                    "sell_price": 12345,
                    "demand": 0,
                    "sellable": 20,
                    "merits": 1234.5,
                    "fresh": False,
                    "price_decay": True,
                },
                "leftover": 7,
                "foreign": 13,
            },
            {
                "commodity": "osmium",
                "best": {
                    "station": None,
                    "pad": None,
                    "station_type": None,
                    "body": "6 b",
                    "dist_ls": 0,
                    "sell_price": 0,
                    "demand": None,
                    "sellable": 0,
                    "merits": 0,
                    "fresh": True,
                },
                "leftover": 0,
                "foreign": 0,
            },
            {"commodity": "waterpurifiers", "best": None, "leftover": 5, "foreign": 5},
        ],
        "total_merits": 1537.4,
        "stations": ["Surface & <Quay>"],
        "source": OPAQUE_SOURCE,
    }
    return present.hold_state(guide, live), plan


def expected_block(ui, client):
    """Literal shells and cells, using only the separate term-marking owner for client words."""
    mark = lambda key: sheet.marked_term("commodity", key, client)  # noqa: E731
    if ui == "en":
        title = "Hold: where to sell"
        columns = ("Commodity", "t", "Destination", "Demand", "Counted (t)", "Merits ≈")
        rows = [
            [
                mark("platinum"),
                "50",
                "Surface & <Quay> (M, surface settlement on 5 d a, 1,800 ls) ~12,345 cr/t",
                "0",
                "20 (7 t left)",
                "1,234 (price freshness unconfirmed)",
            ],
            [mark("osmium"), "10", "unknown station (?, body: 6 b, 0 ls) 0 cr/t", "-", "0", "0"],
            [mark("waterpurifiers"), "5", "no suitable buyer found here", "-", "-", "-"],
        ]
        line = "65 t of identified cargo → ≈ 1,537 merits; 5 t not itemised; 142 t free of 212"
        notes = [
            f"Mining calculation source (as received): {OPAQUE_SOURCE}.",
            "This calculation uses the assessment's factors, including its penalty factor.",
            f"Quantities outside this plan's mining calculation: {mark('platinum')} 13 t, {mark('waterpurifiers')} 5 t",
        ]
    else:
        title = "Soute : où vendre"
        columns = ("Marchandise", "t", "Destination", "Demande", "Pris en compte (t)", "Mérites ≈")
        rows = [
            [
                mark("platinum"),
                "50",
                "Surface & <Quay> (M, base au sol sur 5 d a, 1\u202f800 sl) ~12\u202f345 cr/t",
                "0",
                "20 (reste 7 t)",
                "1\u202f234 (fraîcheur du prix non confirmée)",
            ],
            [mark("osmium"), "10", "station inconnue (?, corps : 6 b, 0 sl) 0 cr/t", "-", "0", "0"],
            [mark("waterpurifiers"), "5", "aucun acheteur retenu ici", "-", "-", "-"],
        ]
        line = "65 t de marchandises identifiées → ≈ 1\u202f537 mérites ; 5 t non détaillées ; 142 t libres sur 212"
        notes = [
            f"Source du calcul minier (texte reçu) : {OPAQUE_SOURCE}.",
            "Ce calcul reprend les facteurs de l'évaluation, y compris son facteur de pénalité.",
            f"Quantités hors calcul minier de ce plan : {mark('platinum')} 13 t, {mark('waterpurifiers')} 5 t",
        ]
    return sheet.Section(
        title,
        [
            ("table", sheet.Table(columns, rows, numeric=frozenset({1, 3, 4, 5}), strong=frozenset({2}))),
            ("strong", line),
            *[("note", text) for text in notes],
        ],
        key="hold",
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_the_complete_block_has_literal_captured_oracles_without_changing_facts(ui, client):
    cargo, plan = received()
    before = deepcopy((cargo, plan))
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    globals_before = i18n.current(), terms.current()
    found = present._synthesis_hold_section(cargo, plan, None, lang=i18n.lang(ui, strict=True), terms_code=client)
    assert found == expected_block(ui, client)
    assert (cargo, plan) == before and (i18n.current(), terms.current()) == globals_before
    document = sheet.Document("Opaque", "", [], [found], kind="synthesis")
    rendered = sheet.render_html_doc(document, lang=i18n.lang(ui))
    assert html.escape(OPAQUE_SOURCE) in rendered and "Surface &amp; &lt;Quay&gt;" in rendered
    plain = sheet.render_text(document)
    for key in ("platinum", "osmium", "waterpurifiers"):
        word = terms.term("commodity", key, client)
        tip = terms.tip("commodity", key, client, translate=i18n.lang(ui).tr)
        assert word in plain
        if tip:
            encoded_tip = html.escape(tip, quote=True).replace("\n", "&#10;")
            assert f'<span title="{encoded_tip}">{html.escape(word)}</span>' in rendered
        else:
            assert f">{html.escape(word)}</td>" in rendered
            assert f'<span title="">{html.escape(word)}</span>' not in rendered
    assert sheet.TERM_OPEN not in plain


TAGS = [
    (
        "OnFootSettlement",
        "5 d a",
        1800.5,
        "surface settlement on 5 d a, 1,800 ls",
        "base au sol sur 5 d a, 1\u202f800 sl",
    ),
    ("OnFootSettlement", None, None, "surface settlement", "base au sol"),
    ("Planetary Outpost", "4 a", 0, "on the surface of 4 a, 0 ls", "au sol sur 4 a, 0 sl"),
    ("Planetary Construction Depot", None, None, "on the surface", "au sol"),
    ("MegaShip", "Opaque body", 1537.5, "megaship, 1,538 ls", "mégavaisseau, 1\u202f538 sl"),
    (None, "6 b <&>", 0, "body: 6 b <&>, 0 ls", "corps : 6 b <&>, 0 sl"),
    (None, None, None, "", ""),
    ("Coriolis Starport", "3", None, "", ""),
    ("Unknown opaque type", "3", None, "", ""),
    (None, "", "opaque distance", "opaque distance ls", "opaque distance sl"),
]


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("kind,body,distance,english,french", TAGS)
def test_station_tags_use_existing_classes_and_never_infer_surface_from_a_missing_type(
    ui, kind, body, distance, english, french
):
    i18n.install("fr" if ui == "en" else "en")
    tail = english if ui == "en" else french
    assert sheet.station_tags("M", kind, distance, body=body, lang=i18n.lang(ui, strict=True)) == "M" + (
        ", " + tail if tail else ""
    )


@pytest.mark.parametrize("flag", [False, True, None, 0])
def test_pad_guard_and_legacy_tags_keep_their_existing_admission(flag):
    expected = "? too small" if flag is False else "?"
    assert sheet.station_tags(None, pad_ok=flag, lang=i18n.lang("en")) == expected
    assert sheet.station_tags("L", None, body="6 b") == "L, au sol sur 6 b"
    assert sheet.station_tags("L", "Coriolis Starport", body="3", lang=None) == "L"


@pytest.mark.parametrize("fresh", [False, None, 0])
@pytest.mark.parametrize("ui", ["en", "fr"])
def test_unconfirmed_price_freshness_does_not_claim_an_old_date_and_unknowns_stay_unknown(ui, fresh):
    cargo, plan = received()
    first = plan["items"][0]
    first["best"].update(sell_price=None, demand=None, sellable=None, merits=None, fresh=fresh)
    first["leftover"] = 0
    found = present._synthesis_hold_section(cargo, plan, None, lang=i18n.lang(ui, strict=True), terms_code="fr")
    row = found.blocks[0][1].rows[0]
    assert row[3:5] == ["-", "-"]
    assert row[5] == ("- (price freshness unconfirmed)" if ui == "en" else "- (fraîcheur du prix non confirmée)")
    assert row[2].endswith("~- cr/t")


@pytest.mark.parametrize("state,decay,prefix", [(False, False, ""), (True, False, "~"), (False, True, "~")])
def test_adjustment_flags_are_independent_and_absent_freshness_keeps_the_parent_default(state, decay, prefix):
    cargo, plan = received()
    best = plan["items"][0]["best"]
    best.update(state_price=state, price_decay=decay)
    best.pop("fresh")
    found = present._synthesis_hold_section(cargo, plan, None, lang=i18n.lang("en"), terms_code="en")
    row = found.blocks[0][1].rows[0]
    assert row[2] == f"Surface & <Quay> (M, surface settlement on 5 d a, 1,800 ls) {prefix}12,345 cr/t"
    assert row[5] == "1,234"


@pytest.mark.parametrize("total,word", [(None, "-"), (0, "0")])
def test_the_complete_block_keeps_unknown_and_zero_totals_in_the_unchanged_d332_line(total, word):
    cargo, plan = received()
    plan["total_merits"] = total
    found = present._synthesis_hold_section(cargo, plan, None, lang=i18n.lang("en"), terms_code="en")
    assert found.blocks[1] == (
        "strong",
        f"65 t of identified cargo → ≈ {word} merits; 5 t not itemised; 142 t free of 212",
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_absent_source_is_not_replaced_by_an_invented_law_and_empty_plan_has_no_notes(ui):
    cargo, plan = received()
    plan["source"] = None
    found = present._synthesis_hold_section(cargo, plan, None, lang=i18n.lang(ui, strict=True), terms_code="en")
    assert found.blocks[2] == (
        "note",
        "Mining calculation source (as received): source not specified."
        if ui == "en"
        else "Source du calcul minier (texte reçu) : source non indiquée.",
    )
    plan["items"] = []
    found = present._synthesis_hold_section(cargo, plan, None, lang=i18n.lang(ui), terms_code="en")
    assert [kind for kind, _ in found.blocks] == ["table", "strong"]


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_market_restrictions_use_their_existing_owner_and_keep_opaque_market_names(ui):
    cargo, plan = received()
    selection = {"ids": [1, 2], "names": ["Opaque & <market>"], "unknown_count": 1}
    before = deepcopy(selection)
    expected = sheet.market_selection_words(selection, lang=i18n.lang(ui))
    found = present._synthesis_hold_section(cargo, plan, selection, lang=i18n.lang(ui), terms_code="en")
    assert found.blocks[:2] == [("strong", expected["text"]), ("note", expected["tip"])]
    assert "Opaque & <market>" in found.blocks[1][1] and selection == before


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_synthesis_transports_the_explicit_client_without_reopening_unknown_inventory(ui):
    cargo, plan = received()
    guide = {"candidate": _candidate(evidence={"cargo_capacity": 212}), "sale_plan": plan}
    live = {"hold_known": False, "hold": {"iridium": 1625}, "cargo_count": 173}
    before = deepcopy((guide, live))
    terms.install("fr" if ui == "en" else "en")
    doc = present.synthesis(guide, live, RULES, lang=i18n.lang(ui), terms_code=ui)
    hold = sheet.section_by_key(doc, "hold")
    assert hold == sheet.Section(
        "Hold: where to sell" if ui == "en" else "Soute : où vendre",
        [
            (
                "p",
                "173 t in hold · contents unknown · 39 t free of 212"
                if ui == "en"
                else "173 t en soute · contenu inconnu · 39 t libres sur 212",
            )
        ],
        key="hold",
    )
    assert (guide, live) == before


def test_keywords_and_canonical_synthesis_children_keep_their_existing_shapes(monkeypatch):
    assert inspect.signature(present.synthesis).parameters["terms_code"].kind is inspect.Parameter.KEYWORD_ONLY
    assert inspect.signature(sheet.station_tags).parameters["lang"].default is None
    cargo, plan = received()
    guide = {"candidate": _candidate(evidence={"cargo_capacity": 212}), "sale_plan": plan}
    live = {"hold": cargo["hold"], "cargo_count": 70}
    calls = []
    original = present.station_tags

    def receive(*args, **kwargs):
        calls.append((len(args), kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(present, "station_tags", receive)
    canonical = present.synthesis(guide, live, RULES)
    assert present.synthesis(guide, live, RULES, terms_code="not-a-client") == canonical
    assert calls == [(3, {"body": "5 d a"}), (3, {"body": "6 b"})] * 2
    calls.clear()
    implicit = present.synthesis(guide, live, RULES, lang=i18n.lang("en"))
    explicit = present.synthesis(guide, live, RULES, lang=i18n.lang("en"), terms_code="en")
    assert implicit == explicit
