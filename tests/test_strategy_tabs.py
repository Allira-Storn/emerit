# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""L'écran Stratégie en sous-onglets : six
sous-onglets mémorisés, Maintenant et Plan par horizon, une grille d'une, deux ou trois colonnes et deux rangées par
section, « Tout voir » en tableau (toutes les cartes, les colonnes de leur sorte, triées sur leurs valeurs nues), une
page en tableau par sous-onglet, et tout cela en anglais sans un mot de français."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

import pytest

from emerit import i18n, strategy
from emerit.config import Settings
from tests.strategy_text import french
from tests.test_fit import qapp  # noqa: F401
from tests.test_message_lang import ACCENTED, DECIMAL_COMMA, FRENCH_WORDS
from tests.test_strategy import NOW, RULES, _prefs, _universe


def _window(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any]:
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _universe(settings).close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    window = MainWindow(engine, engine.settings)
    return app, engine, window


def _close(app: Any, engine: Any, window: Any) -> None:
    window.timer.stop()
    engine.unsubscribe(window.listener)
    window.close()
    engine.stop()
    app.processEvents()


def test_unknown_power_tile_opens_the_profile_and_recovers_after_selection(settings, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, engine, window = _window(replace(settings, power=""), monkeypatch)
    try:
        window.show()
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        app.processEvents()
        card = page.summary_power
        assert card.isVisible() and card.kind == "profile_power" and card.toolTip() == "Choisir ma puissance"
        card.setFocus()
        QTest.keyClick(card, Qt.Key.Key_Space)
        assert window.profile_editor.isVisible() and window.profile_editor.power_box.currentIndex() == -1
        window.profile_editor.power_box.setCurrentText("Arissa Lavigny-Duval")
        window.profile_editor.apply()
        assert engine.flush_writes()
        page.refresh(force=True)
        app.processEvents()
        assert card.kind == "power" and card.title.text() == "Arissa Lavigny-Duval"
        assert card.parts[0][0].isVisible() and card.accessibleDescription() == card.hint
    finally:
        _close(app, engine, window)


def test_six_subtabs_each_count_its_list_and_the_choice_is_kept(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        view = page.view
        texts = [page.subtabs.tabText(i) for i in range(page.subtabs.count())]
        # « Cibles n » compte tes cibles ; « Au tick » n'a pas de compte avant que sa page soit calculée ce cycle
        assert texts == ["Maintenant", "Plan", f"Cibles {len(view['targets'])}", "Au tick", "Puissance", "Faction"]
        page.show_subtab("tick")
        rows = page.tables["tick"].table.rowCount()
        assert page.subtabs.tabText(3) == f"Au tick {rows}"
        # chaque puce de l'index compte sa section, et la mène ; la tuile de ta puissance compte les siennes
        page.show_subtab("now")
        for section in page.now_board.sections:
            chip = page.now_board.chips[str(section["key"])]
            assert chip.text().endswith(f" {len(section['cards'])}")
        defend = len(next(s["cards"] for s in view["sections"] if s["key"] == "defend_now"))
        assert page.summary_power.value_text().startswith(f"{defend} à défendre")
        # le sous-onglet choisi est retenu d'un lancement à l'autre ; l'écran d'ouverture choisit Maintenant
        page.show_subtab("faction")
        assert engine.ui_state("strategy_tab") == "faction"
        again = type(page)(window)
        assert again.current_key() == "faction" and again.current_table() is again.tables["faction"]
        again.deleteLater()
        window._show_opening("strategy")
        assert page.current_key() == "now" and page.current_table() is None
    finally:
        _close(app, engine, window)


def test_now_holds_the_urgent_sections_and_plan_the_medium_term(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.show_subtab("now")
        page.refresh(force=True)
        now = [str(s["horizon"]) for s in page.now_board.sections]
        assert now and set(now) <= {"urgent", "avant le tick"}
        # Plan ne refait ses cartes qu'à son affichage
        assert page.plan_board.stale
        page.show_subtab("plan")
        plan = [str(s["horizon"]) for s in page.plan_board.sections]
        assert plan and set(plan) == {"moyen terme"} and not page.plan_board.stale
        keys = [str(s["key"]) for s in page.now_board.sections + page.plan_board.sections]
        assert sorted(keys) == sorted(str(s["key"]) for s in page.view["sections"])
        assert "Attaques à préparer" in [page.plan_board.title(key) for key in keys]
    finally:
        _close(app, engine, window)


def test_the_grid_has_one_two_or_three_columns_and_two_rows_per_section(qapp: Any) -> None:  # noqa: F811
    from PySide6.QtWidgets import QLabel, QPushButton

    from emerit.app import strategy_board

    assert [strategy_board.columns_for(width) for width in (899, 900, 1499, 1500, 1501)] == [1, 2, 2, 2, 3]
    cards = [{"name": f"S{i}", "address": i, "severity": "élevée"} for i in range(7)]
    opened: list[str] = []
    board = strategy_board.Board(
        "now",
        make_card=lambda card: QLabel(str(card["name"])),
        see_all=opened.append,
        title=lambda key: key,
    )
    board.show_sections([{"key": "defend_now", "horizon": "avant le tick", "cards": cards}, {"key": "x", "cards": []}])
    for columns in (1, 2, 3):
        board.columns = columns
        board._show_boxes()
        box = board.section_boxes["defend_now"]
        shown = [label.text() for label in box.findChildren(QLabel) if label.text().startswith("S")]
        # deux rangées pleines : aucune carte orpheline
        assert shown == [f"S{i}" for i in range(2 * columns)], columns
        more = next(button for button in box.findChildren(QPushButton))
        assert more.text() == "Tout voir (7) ›"
    more.click()
    assert opened == ["defend_now"]
    # une section vide tient sur sa ligne de titre
    empty = board.section_boxes["x"]
    assert [label.text() for label in empty.findChildren(QLabel)] == ["x", "rien à signaler ✓"]
    board.deleteLater()


def test_see_all_lists_every_card_with_the_columns_of_its_kind(settings: Settings) -> None:
    conn = _universe(settings)
    try:
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
    finally:
        conn.close()
    sections = {str(s["key"]): s for s in view["sections"]}
    # au-delà de 60 cartes, toutes : la page n'a plus de plafond
    model = next(
        card
        for key in ("defend_now", "attack_now", "verify_now", "defend_later", "attack_later")
        for card in sections[key]["cards"]
        if any(metric[0] == "margin" for metric in card["metrics"])
    )
    many = [
        {**model, "address": 900_000 + i, "name": f"Copie {i}", "raw": {**model.get("raw", {}), "margin": float(i)}}
        for i in range(70)
    ]
    page = strategy.section_table({**view, "sections": [{"key": "defend_now", "cards": many}]}, "defend_now")
    assert page["kind"] == "section:defend_now" and len(page["rows"]) == 70
    assert french(page["columns"]) == list(strategy.SECTION_COLUMNS["powerplay"])
    margins = [row["cells"][5][1] for row in page["rows"]]
    assert margins == [float(i) for i in range(70)]  # le tri se fait sur la valeur nue, pas sur le texte
    # chaque sorte ses colonnes : l'acquisition sa course, le BGS l'influence et la deuxième ou la contrôleuse
    for key, kind in (("acquire_now", "acquisition"), ("faction_now", "bgs"), ("faction_later", "bgs")):
        if sections.get(key, {}).get("cards"):
            table = strategy.section_table(view, key)
            assert french(table["columns"]) == list(strategy.SECTION_COLUMNS[kind]), key
            assert len(table["rows"]) == len(sections[key]["cards"])
            assert all(len(row["cells"]) == len(table["columns"]) for row in table["rows"])


def test_each_page_has_its_own_table_and_a_section_page_comes_back(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import Qt

    from emerit.app.strategy_tables import StrategyTable

    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        tables = {page.tables[key].table for key in ("targets", "tick", "power", "faction")}
        assert len(tables) == 4  # fini le tableau partagé
        page.show_subtab("power")
        power = page.current_table()
        assert isinstance(power, StrategyTable) and power.kind == "power" and power.head.isVisibleTo(page)
        power.table.horizontalHeader().setSortIndicator(1, Qt.SortOrder.AscendingOrder)  # son tri reste le sien
        page.show_subtab("targets")
        assert page.tables["targets"].table.horizontalHeader().sortIndicatorSection() != 1
        page.show_subtab("power")
        assert power.table.horizontalHeader().sortIndicatorSection() == 1
        # une section de Plan : sa page dit son retour, et son sous-onglet reste coché
        key = next(str(s["key"]) for s in page.view["sections"] if s["cards"] and s["horizon"] == "moyen terme")
        page.open_table(f"section:{key}")
        section = page.current_table()
        assert section.kind == f"section:{key}" and page.current_key() == "plan"
        assert section.back_button.text() == "← Plan" and section.title.text()
        # un nouveau tableau de bord refait la page de section affichée, sur place
        page.refresh(force=True)
        assert page.current_table() is section and section.table.rowCount() > 0
        window.go_back_key()  # Alt+Gauche : son sous-onglet
        assert page.current_key() == "plan" and page.current_table() is None
    finally:
        _close(app, engine, window)


def test_a_background_dashboard_updates_the_open_section_once_on_return(settings, monkeypatch):
    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        key = next(s["key"] for s in page.view["sections"] if s["cards"])
        page.open_section(key)
        table = page.current_table()
        count = table.table.rowCount()
        window.tabs.setCurrentWidget(window.activity_page)
        sections = page.view["sections"]
        section = next(s for s in sections if s["key"] == key)
        extra = {**section["cards"][0], "key": "new-system", "address": 99, "name": "New system"}
        added = {**section, "cards": [*section["cards"], extra]}
        updated = {**page.view, "sections": [added if s is section else s for s in sections]}
        page._paint_view(updated)
        assert page.cards_of(99) == [extra] and table.table.rowCount() == count
        window.tabs.setCurrentWidget(page)
        assert page.current_table() is table and table.table.rowCount() == count + 1
        item = table.table.item(0, 0)
        page._paint_view(page.view)
        assert table.table.item(0, 0) is item
    finally:
        _close(app, engine, window)


def test_english_subtabs_status_line_index_and_section_pages_have_no_french(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QLabel, QPushButton

    i18n.install("en")
    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        names = {str(card["name"]) for s in page.view["sections"] for card in s["cards"]} | {"Maison", "Survey Union."}
        names |= {str(page.view.get("power") or ""), str(page.view.get("faction") or "")} - {""}
        texts = [page.subtabs.tabText(i) for i in range(page.subtabs.count())]
        texts.append(re.sub(r"<[^>]+>", "", page.status_line.text()))
        texts += [chip.text() for chip in page.now_board.chips.values()]
        for box in page.now_board.section_boxes.values():
            texts += [label.text() for label in box.findChildren(QLabel) if label.parent() is box]
            texts += [button.text() for button in box.findChildren(QPushButton)]
        key = next(str(s["key"]) for s in page.view["sections"] if s["cards"])
        page.open_table(f"section:{key}")
        section = page.current_table()
        texts += [section.title.text(), section.legend.text(), section.back_button.text()]
        texts += [section.table.horizontalHeaderItem(c).text() for c in range(section.table.columnCount())]
        found = []
        for text in texts:
            for name in sorted(names, key=len, reverse=True):
                text = text.replace(name, "")
            found += [m.group(0) for p in (ACCENTED, FRENCH_WORDS, DECIMAL_COMMA) for m in p.finditer(text)]
        assert found == [], (found, texts)
        assert texts[0] == "Now" and texts[1] == "Plan"
    finally:
        _close(app, engine, window)
        i18n.install("fr")


def test_your_targets_come_first_most_severe_first_and_show_without_scrolling(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scénario S4 (8.8) : la rangée « Tes cibles » de Maintenant, ★ puis ☆, la plus grave d'abord, autant de cartes que
    de colonnes ; sa première carte visible sans défilement à 1 920 × 1 009 et 1 520 × 793 ; « Toutes (n) › » ouvre
    Cibles ; sans cible, comment en poser une."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QLabel

    from tests.test_strategy import BELOW, FRAGILE, HOME

    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        engine.target_system("Sous-Plancher", "perso", BELOW)
        engine.target_system("Maison", "squad", HOME)
        engine.target_system("Fragile", "squad", FRAGILE)
        page.show_subtab("now")
        page.refresh(force=True)
        order = {severity: index for index, severity in enumerate(strategy.SEVERITIES)}
        for width, height in ((1920, 1009), (1520, 793)):
            window.resize(width, height)
            window.show()
            for _ in range(3):
                app.processEvents()
            board = page.now_board
            cards = page.targets_cards
            assert len(cards) == min(board.columns, 3), width
            kinds = [card.target["kind"] for card in cards]
            assert kinds == sorted(kinds, key=lambda kind: kind != "squad")  # ★ d'abord
            squad = [order[card.target["severity"]] for card in cards if card.target["kind"] == "squad"]
            assert squad == sorted(squad)  # la plus grave d'abord
            first = cards[0]
            where = first.mapTo(board.viewport(), QPoint(0, 0))
            assert board.verticalScrollBar().value() == 0
            assert 0 <= where.y() and where.y() + first.height() <= board.viewport().height(), (width, where.y())
            texts = [label.text() for card in cards for label in card.findChildren(QLabel)]
            assert any(text.startswith("toi, ") for text in texts)  # ta part sur la période du bilan
        needy = [card for card in page.targets_cards if card.target.get("need_cp")]
        assert needy
        for card in needy:
            # ce qu'il reste à faire : la ligne 3 de sa carte la plus grave (lot B, tranche 6), « Effort : 1 800 pts ≈ … »
            effort = card.lines.effort[-1]
            assert effort[0][0] == "Effort" and effort[0][1].startswith(strategy._num(card.target["need_cp"]))
            assert card.effort_label is not None and card.effort_label.isVisibleTo(card)
        assert page.targets_all.text() == "Toutes (3) ›"
        page.targets_all.click()
        assert page.current_key() == "targets"
        # sans cible : la phrase qui dit comment en poser une, aucune carte
        for name, address in (("Sous-Plancher", BELOW), ("Maison", HOME), ("Fragile", FRAGILE)):
            engine.target_system(name, None, address)
        page.show_subtab("now")
        page.refresh(force=True)
        assert page.targets_cards == [] and not page.targets_empty.isHidden() and page.targets_all.isHidden()
        window.hide()
    finally:
        _close(app, engine, window)


def test_the_perimeter_applies_nothing_before_apply_and_escape_forgets(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8.8, point 6 : l'encart du périmètre (la faction suivie, les adversaires suivis) ; rien n'est appliqué avant
    « Appliquer » ; Échap et un clic à côté oublient, l'encart relu à sa réouverture."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        window.resize(1520, 793)
        window.show()
        page.refresh(force=True)
        before_faction = engine.ui_state("strategy_faction")
        before_powers = set(engine.strategy_prefs().target_powers)
        chip = page.perimeter_button.text()
        assert chip.endswith(" · tous les adversaires ▾")
        editor = page.open_perimeter()
        assert editor.isVisible() and editor.faction_edit.text() == (before_faction or "")
        rival = next(power for power, box in editor.power_boxes.items() if box.isEnabled())
        editor.faction_edit.setText("Autre Faction")
        editor.power_boxes[rival].setChecked(True)
        assert editor.track_box.isEnabled()  # une puissance nouvellement suivie : la question de son historique
        # rien n'est appliqué : ni la faction, ni l'adversaire
        assert engine.ui_state("strategy_faction") == before_faction
        assert set(engine.strategy_prefs().target_powers) == before_powers
        QTest.keyClick(editor, Qt.Key.Key_Escape)  # Échap : l'encart se ferme sans rien changer
        app.processEvents()
        assert not editor.isVisible() and set(engine.strategy_prefs().target_powers) == before_powers
        editor = page.open_perimeter()  # relu : ce qui n'a pas été appliqué est oublié
        assert editor.faction_edit.text() == (before_faction or "") and not editor.power_boxes[rival].isChecked()
        editor.hide()  # un clic à côté ferme l'encart comme Échap
        assert set(engine.strategy_prefs().target_powers) == before_powers
        # « Appliquer » : un seul enregistrement, la puce suit le nouveau tableau de bord
        editor = page.open_perimeter()
        editor.power_boxes[rival].setChecked(True)
        editor.apply_button.click()
        assert not editor.isVisible() and rival in set(engine.strategy_prefs().target_powers)
        assert page.perimeter_button.text().endswith(f" · {rival} ▾")
        window.hide()
    finally:
        _close(app, engine, window)


def test_the_bar_speaks_english_and_the_help_holds_the_signs(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La barre en trois groupes, en anglais sans un mot de français : la puce du périmètre, « Radius », « Pace measured
    over », l'âge du calcul, « + Target… », « Share ▾ » et ses points de situation ; « ? » dit l'aide et la légende."""
    from PySide6.QtWidgets import QLabel, QPushButton, QToolButton

    i18n.install("en")
    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        bar = page.layout().itemAt(0).layout()
        widgets = [bar.itemAt(i).widget() for i in range(bar.count())]
        texts: list[str] = []
        for widget in widgets:
            for kind in (QLabel, QPushButton, QToolButton):
                texts += [child.text() for child in widget.findChildren(kind)]
                if isinstance(widget, kind):
                    texts.append(widget.text())
        publish = next(w for w in widgets if isinstance(w, QToolButton) and w.menu() is not None)
        texts += [action.text() for action in publish.menu().actions() if action.text()]
        texts.append(page.help_text())
        names = {str(page.view.get("faction") or ""), str(page.view.get("power") or "")} - {""}
        found = []
        for text in texts:
            for name in names:
                text = text.replace(name, "")
            found += [m.group(0) for p in (ACCENTED, FRENCH_WORDS, DECIMAL_COMMA) for m in p.finditer(text)]
        assert found == [], (found, texts)
        assert "Pace measured over" in texts and "+ Target…" in texts
        assert page.info.text() == "no ranking computed"
        assert any(line.startswith("computed at ") for line in page.info.toolTip().splitlines())
        assert any(text.startswith("Powerplay status report") for text in texts)
        assert "squadron target" in page.help_text() and "personal target" in page.help_text()
    finally:
        _close(app, engine, window)
        i18n.install("fr")


@pytest.mark.parametrize("minimize", [False, True])
def test_hidden_window_keeps_strategy_cards_and_refreshes_once_on_return(settings, monkeypatch, minimize):
    app, engine, window = _window(settings, monkeypatch)
    try:
        window.show()
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        window.timer.stop()
        app.processEvents()
        window.coalesce.stop()
        window.pending.clear()
        assert page.view is not None
        previous = page.view
        calls = []
        request = window._request_view

        def traced(name, compute, apply):
            if name.startswith("strategy"):
                calls.append(name)
            return request(name, compute, apply)

        monkeypatch.setattr(window, "_request_view", traced)
        (window.showMinimized if minimize else window.hide)()
        app.processEvents()
        for _ in range(3):
            page.last_request = 0.0
            window.refresh_periodic()
            window.pending.add("strategy")
            window.flush_pending()
        page.activity_changed()
        assert not calls and page.view is previous
        if minimize:
            window.tabs.setCurrentWidget(window.settings_page)
        (window.showNormal if minimize else window.show)()
        app.processEvents()
        if minimize:
            assert not calls
            window.tabs.setCurrentWidget(page)
        app.processEvents()
        assert calls == ["strategy", "strategy_activity"]
        assert page.view is not None and page.view["sections"] == previous["sections"]
    finally:
        _close(app, engine, window)


def test_hidden_strategy_rejects_the_interrupted_read_and_keeps_the_last_board(settings, monkeypatch):
    app, engine, window = _window(settings, monkeypatch)
    try:
        window.show()
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        app.processEvents()
        window.timer.stop()
        window.coalesce.stop()
        window.pending.clear()
        previous = page.view
        assert previous is not None
        requests = []
        original = window._request_view

        def hold_board(name, compute, apply):
            if name == "strategy":
                requests.append((compute, apply))
            else:
                original(name, compute, apply)

        monkeypatch.setattr(window, "_request_view", hold_board)
        page.refresh(force=True)
        assert len(requests) == 1
        compute, receive = requests.pop()
        reply = compute()
        window.hide()
        page.mark_stale()
        receive(reply)
        app.processEvents()
        assert page.view is previous and not requests
        window.show()
        app.processEvents()
        assert len(requests) == 1
        compute, receive = requests.pop()
        receive(compute())
        assert page.view is not previous and not requests
    finally:
        _close(app, engine, window)
