# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Les clés des documents (lot B, tranche 3) : chaque fait et chaque section des trois documents (la fiche du système,
la synthèse de l'écran Ici, la fiche Stratégie) a un nom stable, unique dans son document, et une facette ; le HTML n'y
gagne que des ancres ; la fenêtre ne choisit plus rien par un mot affiché. Le texte de `emerit sheet` ne bouge pas
d'un octet (`test_here_coherence`, fichiers dorés)."""

from __future__ import annotations

import html as html_lib
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import candidates as engine
from emerit import sheet, strategy
from emerit.app import present
from emerit.config import Settings
from emerit.sheet import FACETS, Document, Fact
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _system
from tests.test_strategy import FRAGILE, HOME, RACE, TARGET, WARZONE, _history, _prefs, _universe
from tests.test_strategy import NOW as STRATEGY_NOW
from tests.test_verdict import _twin

SRC = Path(__file__).parent.parent / "src" / "emerit"
FACET_NAMES = {"todo", "mining", "powerplay", "rules", "measures", "zone"}
ID = re.compile(r"[a-z_]+(?::[a-z]+:\d+)?")  # « verdict », « targets_here », « card:pp:9000000000 »
ANCHOR = re.compile(r'<a name="[^"]*"></a>')


def _ids(doc: Document) -> list[str]:
    return [fact.key for fact in doc.facts] + [section.key for section in doc.sections]


def _sheets(conn: sqlite3.Connection, settings: Settings) -> Iterator[Document]:
    """La fiche et la synthèse des systèmes des fichiers dorés : Nu (Défendu de Zemina Torval), Twin (platine en
    hotspot, 50 t en soute), Chez Moi (Consolidé de ta puissance)."""
    _system(conn, 1300, "Nu", "Zemina Torval", "Stronghold")
    _twin(conn)
    _system(conn, 60, "Chez Moi", settings.power, "Fortified")
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "192")
    for address, name in ((1300, "Nu"), (1700, "Twin"), (60, "Chez Moi")):
        candidate = engine.evaluate_one(conn, address, name, settings, RULES, now=NOW)
        data = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)
        hold = {"platinum": 50} if address == 1700 else {}
        data["sale_plan"] = engine.sale_plan(conn, address, hold, settings, RULES, candidate, NOW) if hold else None
        data["document"] = sheet.document(data, settings, RULES, NOW)
        data["system_address"] = address
        live = {"system_address": address, "star_system": name, "cargo_count": 60 if hold else 0, "hold": hold}
        synthesis = present.synthesis(data, live, RULES)
        assert synthesis is not None
        yield data["document"]
        yield synthesis
        here = present.here_documents(data["document"], synthesis, candidate.as_row())
        yield here["sheet"]
        yield here["synthesis"]


def _strategy_sheets(settings: Settings) -> list[Document]:
    """La fiche Stratégie d'un système de la faction (Maison, Défendu de ta puissance), d'une défense (Fragile, Exploité
    déstabilisé), d'une attaque (Cible, acquisition neuve de Jerome Archer), d'une course d'acquisition (Course) et d'une guerre
    de la faction (Front)."""
    conn = _universe(settings)
    try:
        _history(conn)
        prefs = _prefs(conn)
        view = strategy.build(conn, RULES, prefs, STRATEGY_NOW)
        docs = []
        for address in (HOME, FRAGILE, TARGET, RACE, WARZONE):
            data = strategy.detail(conn, RULES, prefs, address, STRATEGY_NOW, view=view)
            assert data is not None
            docs.append(data["document"])
        return docs
    finally:
        conn.close()


def _check(doc: Document) -> None:
    """Chaque fait et chaque section : un identifiant ASCII, unique dans le document, et sa facette."""
    unnamed = [fact.label for fact in doc.facts if not fact.key]
    unnamed += [section.title for section in doc.sections if not section.key]
    assert not unnamed, (doc.kind, doc.name, unnamed)
    ids = _ids(doc)
    assert len(ids) == len(set(ids)), (doc.kind, doc.name, ids)
    for key in ids:
        assert ID.fullmatch(key), (doc.kind, doc.name, key)
        assert sheet.facet_of(doc, key) in FACET_NAMES, (doc.kind, doc.name, key)


def test_every_fact_and_section_of_the_sheets_has_an_id_and_a_facet(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    docs = list(_sheets(conn, settings))
    for doc in docs:
        _check(doc)
    seen = {(doc.kind, key) for doc in docs for key in _ids(doc)}
    # les fixtures montrent bien ce que la tranche 4 répartit : la soute, les activités, les cibles, les mesures
    assert {("sheet", "selling"), ("sheet", "hold"), ("sheet", "todo"), ("synthesis", "hold")} <= seen
    assert {("synthesis", "activities"), ("synthesis", "targets_here"), ("synthesis", "potential")} <= seen


def test_every_fact_and_section_of_the_strategy_sheets_has_an_id_and_a_facet(settings: Settings) -> None:
    docs = _strategy_sheets(settings)
    for doc in docs:
        assert doc.kind == "strategy"
        _check(doc)
    seen = {key.split(":", 1)[0] for doc in docs for key in _ids(doc)}
    assert {"card", "powerplay", "margin", "factions", "conflicts", "race"} <= seen
    # une carte garde sa clé dans la fiche : la consigne va dans « Quoi faire »
    cards = [key for doc in docs for key in _ids(doc) if key.startswith("card:")]
    assert cards and all(sheet.facet_of(docs[0], key) == "todo" for key in cards)


def test_the_html_only_gains_anchors(conn: sqlite3.Connection, settings: Settings) -> None:
    """Le HTML des documents (ceux d'Ici compris, filtrés) est celui d'avant, une ancre en plus par section, dans son
    titre : le sommaire d'une facette y mène."""
    docs = list(_sheets(conn, settings))
    for doc in docs:
        html = sheet.render_html_doc(doc)
        bare = replace(doc, sections=[replace(section, key="") for section in doc.sections])
        assert ANCHOR.sub("", html) == sheet.render_html_doc(bare), doc.name
        for section in doc.sections:
            assert f'<a name="{section.key}"></a>{html_lib.escape(section.title)}</h3>' in html


def test_the_plain_text_reads_no_anchor(conn: sqlite3.Connection, settings: Settings) -> None:
    """`emerit sheet` ne connaît pas les clés : le texte d'un document est le même avec ou sans elles."""
    for doc in _sheets(conn, settings):
        bare = replace(
            doc,
            sections=[replace(section, key="") for section in doc.sections],
            facts=[replace(fact, key="") for fact in doc.facts],
        )
        assert sheet.render_text(doc) == sheet.render_text(bare)


def test_an_id_has_one_facet_in_every_document() -> None:
    """Un identifiant que deux documents portent (verdict, soute, état Powerplay, distance) va dans la même facette :
    la fiche à facettes n'en garde qu'un ; chaque identifiant nommé par un producteur a sa facette."""
    facets: dict[str, set[str]] = {}
    for table in FACETS.values():
        for key, facet in table.items():
            assert facet in FACET_NAMES, (key, facet)
            facets.setdefault(key, set()).add(facet)
    assert {key: found for key, found in facets.items() if len(found) > 1} == {}
    # « zone » : exactement ce que les zones d'Ici montrent (et retirent des documents) ; le reste va dans une facette,
    # rien ne se perd entre les deux (le reliquat de raffinerie et le rendu après soute pleine vont avec la soute)
    for kind, owned in (
        ("sheet", present.SHEET_OWNED_FACTS | present.SHEET_OWNED_SECTIONS),
        ("synthesis", present.SYNTHESIS_OWNED_FACTS),
        ("strategy", frozenset()),
    ):
        assert {key for key, facet in FACETS[kind].items() if facet == "zone"} == owned, kind


def test_lookups_by_id() -> None:
    doc = Document(
        "Twin",
        "",
        [Fact("verdict", "Verdict", "CONTINUER"), Fact("distance", "Distance", "12 AL de Sol")],
        [sheet.Section("Où vendre ce qui est ici", key="selling")],
        kind="sheet",
    )
    assert sheet.fact_value(doc, "distance") == "12 AL de Sol" and sheet.fact_value(doc, "rate") is None
    selling = sheet.section_by_key(doc, "selling")
    assert selling is not None and selling.title == "Où vendre ce qui est ici"
    assert sheet.section_by_key(doc, "trials") is None
    assert sheet.facet_of(doc, "selling") == "mining" and sheet.facet_of(doc, "") is None
    assert sheet.facet_of(replace(doc, kind=""), "selling") is None


def test_homonymous_or_translated_fact_labels_keep_their_identity_and_style() -> None:
    """Two facts can share a displayed label without sharing a facet or colour."""
    verdict = Fact("verdict", "Same label", "Keep mining", strong=True, status_key="EXPLOITER")
    effect = Fact("effect", "Same label", "Mining effect", tone="warn")
    document = Document("Twin", "", [verdict, effect], [], kind="sheet")
    shown = present.here_documents(document, None, {})["sheet"]
    assert shown.facts == [effect]
    facets = present.here_facets({"sheet": shown})
    assert facets["mining"].facts == [effect]
    assert sheet.fact_value(document, "effect") == "Mining effect"
    html = sheet.render_html_doc(document)
    assert f'<span style="color:{sheet.HTML_COLORS["ok"]}"><b>Keep mining</b></span>' in html
    assert f'<span style="color:{sheet.HTML_COLORS["warn"]}">Mining effect</span>' in html
    renamed = replace(document, facts=[replace(fact, label="Autre libellé") for fact in document.facts])
    assert [fact.key for fact in present.here_documents(renamed, None, {})["sheet"].facts] == ["effect"]


def test_gap_identity_survives_translation_and_plain_prose_never_becomes_a_gap() -> None:
    """A literal that happens to match a missing-data sentence stays ordinary prose."""
    section = sheet.Section("Mining", key="mining")
    section.p(str(sheet.RINGS_UNKNOWN))
    section.p(sheet.Gap("Ring data is missing", "rings"))
    section.p(sheet.Gap("No usable order", "no_order"))
    section.p(sheet.Gap("No buyer here", "no_buy_order"))
    document = Document("Twin", "", [], [section], kind="sheet")
    potential = Fact("potential", "Potential", "Missing yield", gap_key="score")
    synthesis = Document("Summary", "", [potential], [], kind="synthesis")
    shown = present.here_documents(document, synthesis, {})
    assert shown["sheet"].sections[0].blocks == [("p", str(sheet.RINGS_UNKNOWN))]
    assert shown["synthesis"].facts == []
    assert [gap["kind"] for gap in shown["gaps"]] == ["rings", "orders", "score"]
    assert len(shown["gaps"][1]["phrases"]) == 2
    assert shown["gaps"][2]["phrase"] == "Missing yield"
    ordinary = replace(synthesis, facts=[replace(potential, value="pas de score : quoted text", gap_key="")])
    assert present.here_documents(None, ordinary, {})["synthesis"].facts == ordinary.facts


def test_structured_text_keeps_its_key_when_a_document_is_copied() -> None:
    from copy import deepcopy
    from dataclasses import asdict

    gap = sheet.Gap("No ring data", "rings")
    note = sheet.BlockText("Activities are ordered by score", "first_row")
    doc = Document("Twin", "", [], [sheet.Section("Score", [("p", gap), ("note", note)], key="score")])
    for copied in (deepcopy(doc).sections[0].blocks, asdict(doc)["sections"][0]["blocks"]):
        assert isinstance(copied[0][1], sheet.Gap) and copied[0][1].key == "rings"
        assert isinstance(copied[1][1], sheet.BlockText) and copied[1][1].key == "first_row"


# un titre ou un libellé comparé à un mot écrit dans le code ou à un libellé de document (« == », « != », « in (…) »,
# « startswith(…) ») : la fenêtre choisit ses faits et ses sections par identifiant (spécification du lot B, 6.4). Une
# phrase comparée à la constante de son producteur reste permise (les phrases de manque, le libellé d'un taux).
LABELS = r"(?:CHECKLIST_FACT|TODO_TITLE|FOLLOWED_FACT)"
WORD_CHOICE = re.compile(
    r"\b(?:title|label)\s*(?:==|!=)\s*[\"'A-Z]"
    r"|\b(?:title|label)\s+(?:not\s+)?in\s*[(\[{\"']"
    rf"|\b(?:title|label)\.(?:startswith|endswith)\(\s*(?:[\"']|{LABELS})"
    rf"|(?:==|!=|\bin)\s*{LABELS}\b|\b{LABELS}\s*(?:==|!=|in\b)"
    r"|\.facts\)\[[\"']"
)


@pytest.mark.parametrize(
    ("line", "caught"),
    [
        ('if state == BAD and label in ("Carrier forteresse", "Dernière vente"):', True),  # retiré par la tranche
        ('next(s for s in doc.sections if s.title == "Factions")', True),
        ('selling = next(s for s in doc.sections if s.title.startswith("Où vendre"))', True),
        ("if label == CHECKLIST_FACT:", True),
        ("if TODO_TITLE == section.title:", True),
        ('verdict = dict(doc.facts)["Verdict"]', True),
        ("if label.endswith(_RATE_LABEL_TAIL):", False),  # la constante de son producteur
        ("for key, label in contribution.PERIODS.items():", False),
        ("facts.insert(1, (FOLLOWED_FACT, warning))", False),
    ],
)
def test_the_scan_catches_a_choice_by_word(line: str, caught: bool) -> None:
    assert bool(WORD_CHOICE.search(line)) is caught


@pytest.mark.parametrize("name", ["app/present.py", "app/qt.py"])
def test_the_window_never_picks_by_a_displayed_word(name: str) -> None:
    text = (SRC / name).read_text(encoding="utf-8")
    found = [
        f"{number}: {line.strip()}" for number, line in enumerate(text.splitlines(), 1) if WORD_CHOICE.search(line)
    ]
    assert not found, found
