# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""La zone F de la fiche en facettes : chaque fait et chaque
section des documents va dans une seule facette, rien n'y apparaît deux fois, rien ne se perd hors de ce que la fiche
laisse de côté en le disant ; « Powerplay et BGS » ne se calcule que montrée."""

from __future__ import annotations

import sqlite3
import time
from typing import Any

import pytest

from emerit import sheet, strategy
from emerit.app import present
from emerit.config import Settings
from emerit.sheet import FACETS, Document, Fact, Section, Table
from tests.test_candidates import RULES
from tests.test_here_coherence import _twin_guide
from tests.test_here_screen import _arrive, _follow, window  # noqa: F401
from tests.test_strategy import HOME, _history, _prefs, _universe
from tests.test_strategy import NOW as STRATEGY_NOW

LAYOUT = (present.FACET_FACTS, present.FACET_SECTIONS)


def _places(kind: str, key: str) -> list[str]:
    """Les facettes où la composition range l'identifiant `key` du document `kind`."""
    found = [
        facet
        for table in LAYOUT
        for facet, entries in table.items()
        for kinds, entry in entries
        if entry == key and kind in kinds
    ]
    found += ["todo" for kinds, entry in present.FACET_LANDMARK_FACTS if entry == key and kind in kinds]
    return found


def _texts(doc: Document) -> set[Any]:
    """Ce qu'une facette montre, bloc par bloc : la valeur de chaque fait, chaque phrase, chaque table."""
    out: set[Any] = {sheet.plain(value) for _label, value in doc.facts}
    for section in doc.sections:
        for _kind, payload in section.blocks:
            if isinstance(payload, Table):
                out.add(
                    (tuple(payload.columns), tuple(tuple(sheet.plain(str(c)) for c in row) for row in payload.rows))
                )
            elif isinstance(payload, list):
                out.update(sheet.plain(str(item)) for item in payload)
            else:
                out.add(sheet.plain(str(payload)))
    return out


def _documents(conn: sqlite3.Connection, settings: Settings) -> dict[str, Document | None]:
    """Les documents de Twin (platine en hotspot, 50 t en soute) tels qu'Ici les filtre, et la fiche Stratégie d'un
    système de la faction (Maison) : de quoi remplir les quatre facettes."""
    guide = _twin_guide(conn, settings, {"platinum": 50})
    live = {"system_address": 1700, "star_system": "Twin", "cargo_count": 60, "hold": {"platinum": 50}}
    synthesis = present.synthesis(guide, live, RULES)
    shown = present.here_documents(guide["document"], synthesis, guide["candidate"])
    universe = _universe(settings)
    try:
        _history(universe)
        prefs = _prefs(universe)
        view = strategy.build(universe, RULES, prefs, STRATEGY_NOW)
        detail = strategy.detail(universe, RULES, prefs, HOME, STRATEGY_NOW, view=view)
    finally:
        universe.close()
    assert detail is not None
    return {"sheet": shown["sheet"], "synthesis": shown["synthesis"], "strategy": detail["document"]}


# --- la composition, sans Qt ----------------------------------------------------------------------------------------


def test_every_id_has_one_place_or_a_reason() -> None:
    """Map public facts once, allowing only the two explicit transfers in the observed GUI."""
    observed_gui = {("synthesis", "verdict"): "todo", ("synthesis", "followed"): "todo"}
    assert all(FACETS[kind][key] == "zone" for kind, key in observed_gui)
    for kind, table in FACETS.items():
        for key, facet in table.items():
            if (kind, key) in observed_gui:
                assert _places(kind, key) == [observed_gui[(kind, key)]], (kind, key)
                continue
            if facet == "zone":
                assert not _places(kind, key), (kind, key)
                continue
            places = _places(kind, key)
            if (kind, key) in present.FACET_LEFT_OUT:
                assert not places, (kind, key, places)
            else:
                assert places == [facet], (kind, key, places)
    # et la composition ne range rien que les documents ne nomment pas
    for table in LAYOUT:
        for facet, entries in table.items():
            for kinds, key in entries:
                assert all(observed_gui.get((kind, key), FACETS[kind].get(key)) == facet for kind in kinds), (
                    facet,
                    kinds,
                    key,
                )


def test_no_block_shows_in_two_facets(conn: sqlite3.Connection, settings: Settings) -> None:
    facets = present.here_facets(_documents(conn, settings))
    assert list(facets) == list(present.FACET_ORDER)
    seen: dict[Any, str] = {}
    for facet, doc in facets.items():
        for text in _texts(doc):
            assert text not in seen, (text, seen.get(text), facet)
            seen[text] = facet
    assert all(doc.facts or doc.sections for doc in facets.values())


def test_the_facets_hold_what_the_spec_puts_in_them(conn: sqlite3.Connection, settings: Settings) -> None:
    facets = present.here_facets(_documents(conn, settings))
    sections = {facet: [section.key for section in doc.sections] for facet, doc in facets.items()}
    facts = {facet: [fact.key for fact in doc.facts] for facet, doc in facets.items()}
    assert sections["todo"][:2] == ["activities", "hold"]
    assert sections["mining"][:2] == ["mining", "selling"] and "score" in sections["mining"]
    # Twin n'a pas de score : son potentiel est dans « Ce qui manque » (zone E), pas dans la facette
    assert facts["mining"][:2] == ["effect", "rate"] and "potential" not in facts["mining"]
    assert facts["powerplay"][0] == "powerplay" and "faction" in facts["powerplay"]
    assert "factions" in sections["powerplay"] and sections["measures"] == ["trials"]
    # l'état Powerplay de Stratégie, un seul : celui de la fiche part ; la distance de la fiche, une seule
    powerplay = [sheet.plain(value) for label, value in facets["powerplay"].facts if label == "Powerplay"]
    assert len(powerplay) == 1 and "Arissa Lavigny-Duval" in powerplay[0] and "cycle courant" not in powerplay[0]
    assert [fact.key for doc in facets.values() for fact in doc.facts].count("distance") == 1


def test_the_score_leaves_its_activity_table_to_what_to_do(conn: sqlite3.Connection, settings: Settings) -> None:
    documents = _documents(conn, settings)
    original = sheet.section_by_key(documents["sheet"], "score")
    assert original is not None and any(
        kind == "table" and payload.key == sheet.ACTIVITIES_TABLE for kind, payload in original.blocks
    )
    facets = present.here_facets(documents)
    score = sheet.section_by_key(facets["mining"], "score")
    assert score is not None
    assert not any(kind == "table" and payload.key == sheet.ACTIVITIES_TABLE for kind, payload in score.blocks)
    assert ("note", sheet.FIRST_ROW_NOTE) not in score.blocks
    assert any(kind == "table" for kind, _payload in score.blocks)  # ses facteurs restent
    activities = sheet.section_by_key(facets["todo"], "activities")
    assert activities is not None and activities.blocks[0][1].columns[0] == "Activité"


def test_the_hold_sale_is_one_table_with_a_hold_only(conn: sqlite3.Connection, settings: Settings) -> None:
    documents = _documents(conn, settings)
    facets = present.here_facets(documents)
    hold = sheet.section_by_key(facets["todo"], "hold")
    assert hold is not None and hold.title == "Soute : où vendre"
    tables = [payload for kind, payload in hold.blocks if kind == "table"]
    assert len(tables) == 1
    assert tables[0].columns == ("Marchandise", "t", "Destination", "Demande", "Vendable (t)", "Mérites ≈")
    assert all("Vendre ta soute" not in section.title for doc in facets.values() for section in doc.sections)
    notes = [str(payload) for kind, payload in hold.blocks if kind == "note"]
    assert any("bonus et vulnérabilité compris, pénalités non comptées" in note for note in notes)
    # sans soute : pas de section, le bandeau dit la soute vide
    empty = Section("Soute : où vendre", key="hold")
    empty.p("soute vide de minerai")
    synthesis = Document("Synthèse", "", [], [empty], kind="synthesis")
    assert sheet.section_by_key(present.here_facets({"synthesis": synthesis})["todo"], "hold") is None


def test_measures_invite_to_measure_when_nothing_was(conn: sqlite3.Connection, settings: Settings) -> None:
    trials = Section("Tes sessions ici", key="trials")
    trials.p(sheet.NO_TRIALS)
    trials.p("Passages : 1 récent(s)")
    doc = Document("Twin", "", [], [trials], kind="sheet")
    measures = present.here_facets({"sheet": doc})["measures"]
    assert measures.sections[0].blocks == [("p", present.NO_MEASURES), ("p", "Passages : 1 récent(s)")]


def test_your_cycle_and_time_close_the_landmarks() -> None:
    facts = [
        Fact("cycle", "Cycle", "cycle 2958 : +12 mérites"),
        Fact("time", "Temps", "minage 1 h"),
        Fact("ignore", "À ignorer", "eau"),
    ]
    synthesis = Document("Synthèse", "", facts, [], kind="synthesis")
    todo = present.here_facets({"synthesis": synthesis})["todo"]
    assert todo.facts == [Fact("ignore", "À ignorer", "eau")]
    marks = sheet.section_by_key(todo, "landmarks")
    assert marks is not None and marks.title == "Repères"
    assert marks.blocks == [("p", "Cycle : cycle 2958 : +12 mérites"), ("p", "Temps : minage 1 h")]


def test_facets_use_paragraph_keys_independently_of_their_wording() -> None:
    trials = Section("Measurements", key="trials")
    trials.p(sheet.BlockText("No measurement", "no_trials"))
    trials.p(str(sheet.NO_TRIALS))
    score = Section("Score", key="score")
    score.note(sheet.BlockText("The best activity comes first", "first_row"))
    score.note(str(sheet.FIRST_ROW_NOTE))
    doc = Document("Twin", "", [], [trials, score], kind="sheet")
    facets = present.here_facets({"sheet": doc})
    assert facets["measures"].sections[0].blocks == [("p", present.NO_MEASURES), ("p", "aucun")]
    assert facets["mining"].sections[0].blocks == [("note", str(sheet.FIRST_ROW_NOTE))]


def test_the_summary_leads_to_the_anchors(conn: sqlite3.Connection, settings: Settings) -> None:
    facets = present.here_facets(_documents(conn, settings))
    mining = present.facet_html(facets["mining"], "mining")
    assert '<a href="#mining" style="color:' in mining and ">Miner</a>" in mining and '<a name="mining"></a>' in mining
    assert [key for key, _label in present.facet_summary(facets["mining"], "mining")][:2] == ["mining", "selling"]
    # une seule section : pas de sommaire
    assert present.facet_summary(facets["measures"], "measures") == []
    empty = Document("", "", [], [], kind="facet")
    assert (
        present.facet_html(empty, "powerplay")
        == "<p>" + present.FACET_EMPTY["powerplay"].replace("'", "&#x27;") + "</p>"
    )


# --- la fenêtre, hors écran -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("here", (False, True))
def test_mining_profile_in_system_facets_preserves_the_market_filter(window: Any, here: bool) -> None:  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app.markets_qt import SCOPE_KEY

    window.show()
    window._profile_applied(window.engine.set_profile(activities={"bounty_hunting"}))
    assert window.engine.flush_writes()
    if here:
        _arrive(window, 1700, "Twin")
        panel = window.here
    else:
        window.open_system(1700, "Twin", facet="mining", allow_enrichment=False)
        panel = window.consulted
    market = panel.markets_panel
    market.set_scope("local")
    for facet in ("ground", "mining", "markets"):
        panel.show_facet(facet)
        QApplication.processEvents()
        assert panel.mining_profile_note.isVisible() and panel.edit_mining_profile.isEnabled()
        assert panel.all_market_goods.isVisible() == (facet == "markets")
    assert market.scope == window._ui_state(SCOPE_KEY) == "local"
    QTest.keyClick(panel.edit_mining_profile, Qt.Key.Key_Space)
    editor = window.profile_editor
    assert editor.isVisible() and not editor.activity_boxes[present.MINING_ACTIVITY].isChecked()
    editor.activity_boxes[present.MINING_ACTIVITY].setChecked(True)
    editor.apply()
    assert window.engine.flush_writes()
    QApplication.processEvents()
    assert panel.mining_profile_note.isHidden() and market.scope == "local"
    window._profile_applied(window.engine.set_profile(activities={"bounty_hunting"}))
    assert window.engine.flush_writes()
    QApplication.processEvents()
    panel.all_market_goods.setFocus()
    QTest.keyClick(panel.all_market_goods, Qt.Key.Key_Space)
    assert market.scope == window._ui_state(SCOPE_KEY) == "all"
    assert panel.all_market_goods.isHidden() and window.focusWidget() is market.scope_box
    panel.show_facet("measures")
    assert panel.mining_profile_note.isHidden()


def test_activity_target_link_opens_its_rule_and_expires_with_the_local_evaluation(window: Any) -> None:  # noqa: F811
    from PySide6.QtCore import Qt, QUrl
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    window.resize(944, 600)
    window.show()
    window.open_system(1700, "Twin", facet="todo", allow_enrichment=False)
    panel = window.consulted
    QApplication.processEvents()
    links = panel._activity_rule_links
    href, receipt = next(
        (href, rule) for href, rule in links.actions.items() if rule.activity == "sell_mined_resources"
    )
    view = panel.facet_texts["todo"]
    assert href in view.toHtml() and panel.activity_rule_current(receipt)
    view.setFocus()
    for _ in range(24):
        QTest.keyClick(view, Qt.Key.Key_Tab)
        QApplication.processEvents()
        if view.textCursor().charFormat().anchorHref() == href:
            break
    assert view.hasFocus() and view.textCursor().charFormat().anchorHref() == href
    outer = panel._guide_scroll.viewport()

    def link_visible() -> bool:
        point = view.viewport().mapTo(outer, view.cursorRect().center())
        return outer.rect().contains(point)

    assert link_visible()
    QTest.keyClick(view, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert window.tabs.currentWidget() is window.rules_page
    assert "Twin" in window.rules_view.toPlainText()
    QTest.keyClick(window, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    QApplication.processEvents()
    assert window.tabs.currentWidget() is panel and panel.facet() == "todo" and panel.guide_address == 1700
    assert view.hasFocus() and link_visible()
    panel.invalidate_cache(1700, sections=("guide",))
    view.anchorClicked.emit(QUrl(href))
    assert window.tabs.currentWidget() is panel and not panel.activity_rule_current(receipt)
    assert href not in view.toHtml()


@pytest.mark.parametrize("here", [False, True])
def test_activity_reading_can_be_opened_and_closed_from_its_row_by_keyboard(window, monkeypatch, here):  # noqa: F811
    from PySide6.QtCore import Qt, QUrl
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    window.resize(944, 650)
    window.show()
    if here:
        _arrive(window, 1700, "Twin")
        panel = window.here
    else:
        window.open_system(1700, "Twin", facet="todo", allow_enrichment=False)
        panel = window.consulted
    QApplication.processEvents()
    links = panel._activity_rule_links
    href, key = next(iter(links.readings.items()))
    view = panel.facet_texts["todo"]
    panel.show_facet("rules")
    panel.facet_bar.setFocus()
    panel.show_facet("todo")
    QApplication.processEvents()
    view.setFocus()
    for _ in range(45):
        QTest.keyClick(view, Qt.Key.Key_Tab)
        QApplication.processEvents()
        if view.textCursor().charFormat().anchorHref() == href:
            break
    assert view.textCursor().charFormat().anchorHref() == href
    reads = []
    guide = window.engine.guide
    monkeypatch.setattr(window.engine, "guide", lambda *a, **kw: (reads.append(1), guide(*a, **kw))[1])
    QTest.keyClick(view, Qt.Key.Key_Return)
    QApplication.processEvents()
    selector = panel.activity_selector
    assert panel.facet() == "rules" and selector.box.hasFocus() and selector.box.currentData() == key
    assert panel._facet_html["rules"] == selector.pages[key].html
    assert selector.box.count() > 1
    QTest.keyClick(selector.box, Qt.Key.Key_End if selector.box.currentIndex() == 0 else Qt.Key.Key_Home)
    assert selector.box.currentData() != key
    assert panel._facet_html["rules"] == selector.pages[selector.box.currentData()].html
    assert not reads
    QTest.keyClick(window, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    QApplication.processEvents()
    assert window.tabs.currentWidget() is panel and panel.facet() == "todo" and view.hasFocus()
    assert view.textCursor().block().text()
    panel.invalidate_cache(1700, sections=("guide",))
    view.anchorClicked.emit(QUrl(href))
    assert panel.facet() == "todo" and href not in view.toHtml()


def test_the_chosen_facet_is_kept_from_one_launch_to_the_next(window: Any, settings: Settings) -> None:  # noqa: F811
    from emerit.app.qt import MainWindow

    assert window.here.facet() == "todo"  # « Quoi faire » au départ
    window.here.show_facet("mining")
    assert window.engine.ui_state("here_facet") == "mining"
    current = window.here.facet_stack.currentWidget()
    assert window.here.facet_texts["mining"].isVisibleTo(current)
    again = MainWindow(window.engine, settings)
    try:
        assert again.here.facet() == "mining"
    finally:
        again.timer.stop()
        window.engine.unsubscribe(again.listener)
        again.close()


def test_powerplay_is_computed_only_when_shown(window: Any, monkeypatch: Any) -> None:  # noqa: F811
    asked: list[int] = []
    real = window.engine.strategy_detail
    monkeypatch.setattr(
        window.engine, "strategy_detail", lambda address, **kwargs: (asked.append(address), real(address, **kwargs))[1]
    )
    window.tabs.setCurrentWidget(window.here)
    _follow(window, 1700, "Twin")
    assert asked == [] and window.consulted.facet() == "todo"  # une facette cachée ne se calcule jamais
    window.consulted.show_facet("powerplay")
    assert asked == [1700]
    window.consulted.show_facet("todo")
    window.consulted.show_facet("powerplay")
    assert asked == [1700]  # gardée pour ce système jusqu'à la donnée suivante
    window.consulted.powerplay_stale()  # une tâche Powerplay a fini : la facette montrée se refait
    assert asked == [1700, 1700]
    text = window.consulted.powerplay_panel.detail_text.toPlainText()
    assert "Powerplay" in text and time.monotonic() > 0
