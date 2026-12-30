# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise Strategy card layout and navigation."""

from __future__ import annotations

import copy
import html
import re
import sqlite3
from datetime import timedelta
from pathlib import Path
from string import Formatter
from typing import Any

import pytest

from emerit import i18n, share, sheet, strategy, terms
from emerit.app import card_view, tables_view, units
from emerit.candidates import carrier_msg
from emerit.config import Settings
from emerit.msg import Bound, Cap, Dur, Join, Msg, Num, Of, Pct, Sentence, Signed, Term, say
from tests.test_cards_lang import _french_in, _names
from tests.test_strategy import (
    ALD,
    ARCHER,
    BASE,
    FAR,
    FORTRESS,
    NOW,
    RULES,
    _cards,
    _history,
    _jurisdiction_universe,
    _prefs,
    _system,
    _universe,
)
from tests.test_strategy_tabs import _close, _window

STALE = RULES.strategy.stale_hours
ZERO = BASE + 20  # une course où deux rivales n'ont pas un point
SPACES = re.compile(r"[  ]")


@pytest.fixture(autouse=True)
def _french_after() -> Any:
    yield
    i18n.install("fr")
    terms.install("fr")


def _settings(tmp_path: Path, name: str) -> Settings:
    root = tmp_path / name
    (root / "journal").mkdir(parents=True)
    return Settings(
        journal_dir=root / "journal",
        data_dir=root / "data",
        eddn_enabled=False,
        journal_poll_seconds=0.01,
        power=ALD,
        reference_system="Kamadhenu",
    )


def _zero_race(conn: sqlite3.Connection) -> None:
    """Une course à Zéro : Arissa à 50 %, Aisling Duval et Yuri Grom sans un point, Archon Delaine à 0,1 %."""
    conn.execute("BEGIN")
    _system(
        conn,
        ZERO,
        "Zéro",
        20.0,
        conflict=[
            {"Power": ALD, "ConflictProgress": 0.5},
            {"Power": "Aisling Duval", "ConflictProgress": 0.0},
            {"Power": "Yuri Grom", "ConflictProgress": 0.0},
            {"Power": "Archon Delaine", "ConflictProgress": 0.001},
        ],
    )
    conn.execute("COMMIT")


def _views(tmp_path: Path) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """Les tableaux de bord des variantes, et les noms propres de leurs univers : l'univers d'essai (défenses, attaque,
    acquisition, faction suivie, une cible perso), le même 30 h plus tard (des relevés vieux), celui de la juridiction
    (l'avertissement, les activités écartées, l'effort chiffré sur la dernière table de candidats), une forteresse
    ciblée (son porte-vaisseaux) et une course à rivales sans un point."""
    views: dict[str, dict[str, Any]] = {}
    names: set[str] = set()
    conn = _universe(_settings(tmp_path, "plain"))
    _history(conn)
    _zero_race(conn)
    prefs = _prefs(conn, target_systems=frozenset({FAR, FORTRESS}))
    views["plain"] = strategy.build(conn, RULES, prefs, NOW)
    views["later"] = strategy.build(conn, RULES, prefs, NOW + timedelta(hours=30))
    names |= _names(conn)
    conn.close()
    conn = _jurisdiction_universe(_settings(tmp_path, "jurisdiction"))
    views["jurisdiction"] = strategy.build(conn, RULES, _prefs(conn), NOW)
    names |= _names(conn)
    conn.close()
    return views, names | {"Zéro"}


def _all_cards(view: dict[str, Any]) -> list[dict[str, Any]]:
    return [card for section in view["sections"] for card in section["cards"]]


def _text(label: Any) -> str:
    """Le texte d'une étiquette tel qu'il se lit : sans balises, les espaces insécables en espaces."""
    if label is None:
        return ""
    text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", label.text())))
    return SPACES.sub(" ", text)


def _flat(text: str) -> str:
    return SPACES.sub(" ", text)


def _qt(monkeypatch: pytest.MonkeyPatch) -> Any:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


# --- le moteur : les sortes de raisons nouvelles ------------------------------------------------------------------


def test_the_warning_reasons_have_their_kind_and_keep_their_text_and_place(tmp_path: Path) -> None:
    """`stale`, `carrier`, `avoided` naissent là où naissent ces raisons ; leur texte et leur rang dans la liste ne
    changent pas : Discord, qui lit les raisons par leur texte, reçoit la même liste."""
    views, _names_seen = _views(tmp_path)
    below = _cards(views["later"], "defend_now")["Sous-Plancher"]
    stale = [reason for reason in below["reasons"] if reason.kind == "stale"]
    assert [str(reason.text) for reason in stale] == ["Relevé vieux de 31 h : à confirmer sur place."]
    attack = _cards(views["later"], "attack_now")["Cible"]
    assert [str(reason.text) for reason in attack["reasons"] if reason.kind == "stale"] == [
        "Relevé vieux de 31 h : la défense a pu bouger depuis."
    ]
    fortress = next(card for card in _all_cards(views["plain"]) if card["name"] == "Forteresse")
    carrier = [reason for reason in fortress["reasons"] if reason.kind == "carrier"]
    # la phrase du porte-vaisseaux, telle que les Destinations la disent (`carrier_msg`), en tête de phrase
    assert len(carrier) == 1 and str(carrier[0].text) == str(Sentence(Cap(carrier_msg(RULES, ARCHER))))
    cible = _cards(views["jurisdiction"], "attack_now")["Cible"]
    avoided = [str(reason.text) for reason in cible["reasons"] if reason.kind == "avoided"]
    assert avoided == [
        "Piratage d'écrans holographiques : écartée ici, le port appartient à M.A. Faction Corp., et chaque écran piraté"
        " coûte de la réputation auprès d'elle.",
        "Commettre des crimes : écartée ici, les victimes seraient la police ou les vaisseaux de M.A. Faction Corp.",
    ]
    for card in (below, attack, fortress, cible):
        assert all(reason.kind in strategy.REASON_KINDS for reason in card["reasons"])
        public = [str(r.text) for r in card["reasons"] if r.kind not in share.PRIVATE_REASONS]
        assert share._public_reasons(card, share.FRENCH) == public  # même texte, même ordre
        warned, others = strategy.split_reasons(card)
        assert [r.kind for r in warned] == [r.kind for r in card["reasons"] if r.kind in strategy.WARNING_REASON_KINDS]
        assert len(warned) + len(others) == len(card["reasons"])
    # une raison relue en JSON (sa paire) ou d'avant les sortes (son texte) se range aussi
    assert strategy.split_reasons({"reasons": [["stale", "vieux"], "texte"]}) == (
        [strategy.Reason("stale", "vieux")],
        [strategy.Reason("other", "texte")],
    )


def test_the_warning_reasons_join_the_warnings_of_what_to_do_and_of_the_section_page(tmp_path: Path) -> None:
    """La facette « Quoi faire » (`card_sections`) les montre avec l'avertissement, en entier, plus parmi les autres
    raisons ; la page « Tout voir » de la section aussi, dans sa colonne « Avertissements »."""
    views, _names_seen = _views(tmp_path)
    view = views["jurisdiction"]
    cible = _cards(view, "attack_now")["Cible"]
    section = strategy.card_sections([cible])[0]
    strong = [text for kind, text in section.blocks if kind == "strong"]
    warning = strategy.card_warnings(cible)[0]
    assert strong[:3] == [
        warning,
        "⚠ Piratage d'écrans holographiques : écartée ici, le port appartient à M.A. Faction Corp., et chaque écran"
        " piraté coûte de la réputation auprès d'elle.",
        "⚠ Commettre des crimes : écartée ici, les victimes seraient la police ou les vaisseaux de M.A. Faction Corp.",
    ]
    bullets = next(items for kind, items in section.blocks if kind == "bullets")
    assert not any("écartée ici" in item for item in bullets)
    assert len(bullets) == len(strategy.split_reasons(cible)[1])
    page = strategy.section_table(view, "attack_now")
    column = [say(c) for c in page["columns"]].index("Avertissements")
    row = next(row for row in page["rows"] if row["address"] == cible["address"])
    cell, count = row["cells"][column]
    assert count == 3 and say(cell).split(" ; ")[0] == warning and say(cell).count("⚠") == 3
    # la fiche du terminal (`emerit strategy show`) les range de même
    document = strategy.detail_document({"name": "Cible", "cards": [cible]}, RULES, NOW)
    assert "⚠ Commettre des crimes : écartée ici" in sheet.render_text(document)


# --- 9.2, point 1 : chaque chiffre, l'effort toujours, la consigne, les avertissements, « + n raisons » ------------


@pytest.mark.parametrize("code,unit", [("fr", "PC"), ("en", "CP")])
def test_control_units_are_local_to_the_window_and_keep_column_keys(code: str, unit: str) -> None:
    lang = i18n.lang(code, strict=True)
    ui = units.control_units(lang)
    for original, displayed in units.CONTROL_TEMPLATES.items():
        original_fields = [field for _, field, _, _ in Formatter().parse(original) if field is not None]
        shown_fields = [field for _, field, _, _ in Formatter().parse(displayed) if field is not None]
        assert original_fields == shown_fields
        assert ui.tr(original) == lang.tr(displayed) and "⟦" not in ui.tr(original)
    nested = Msg(strategy.AT_TICK_WORDS, Num(120), Msg(strategy.RHYTHM_WORDS[("cycle", True)], Num(30)))
    card = {"metrics": [("at_tick", Msg("Au tick"), nested)]}
    before = share._public_metrics(card, lang)
    assert f"{unit}/h" in say(nested, ui) and "pts/h" in say(nested, lang)
    assert share._public_metrics(card, lang) == before and "pts" in before[0][2]
    assert tables_view.column_key(Msg(strategy.POWER_COLUMNS[2])) == "Marge (pts)"
    assert tables_view.column_key(Msg(strategy.POWER_COLUMNS[7])) == "Au tick (pts)"
    assert unit in say(Msg(strategy.POWER_COLUMNS[2]), ui)


@pytest.mark.parametrize("code", ["fr", "en"])
def test_each_card_shows_every_figure_its_effort_first_advice_and_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    _app = _qt(monkeypatch)
    from emerit.app.strategy_qt import CardWidget

    views, _names_seen = _views(tmp_path)
    i18n.install(code)
    terms.install(code)
    lang = i18n.interface()
    ui = units.control_units(lang)
    kinds: set[str] = set()
    warnings_seen: set[str] = set()
    for view in views.values():
        for card in _all_cards(view):
            widget = CardWidget(card, stale_hours=STALE)
            try:
                lines = widget.lines
                kinds.add(str(card["kind"]))
                metrics = [strategy.Metric(*metric) for metric in card["metrics"]]
                # chaque chiffre une fois, sur la ligne 3 ou la ligne 6 ; ce qu'il reste à faire et l'effort sur la 3
                assert sorted(lines.placed) == list(range(len(metrics))), card["name"]
                effort, context = _text(widget.effort_label), _text(widget.context_label)
                for index, metric in enumerate(metrics):
                    shown = effort if lines.placed[index] == card_view.EFFORT_LINE else context
                    if metric.key == "race" and strategy.race_share(metric) == 0.0:
                        assert say(metric.label, lang) in context, card["name"]
                    else:
                        assert _flat(say(metric.value, ui, code)) in shown, (card["name"], metric.key)
                    if metric.key in (*card_view.NEED_KEYS, "effort", "influence", "second", "controller"):
                        assert lines.placed[index] == card_view.EFFORT_LINE, (card["name"], metric.key)
                if card["kind"] == "acquisition":
                    assert lines.effort[0][0][0] == lang.tr(card_view.RACE_LABEL)
                    assert lines.effort[0][0][1].startswith(ALD)  # ta puissance d'abord
                elif card["kind"] == "bgs":
                    assert lines.effort[0][0][0] == say(Msg(strategy.INFLUENCE_LABEL), lang)
                if any(m.key in (*card_view.NEED_KEYS, "effort") for m in metrics):
                    assert lines.effort[-1][0][0] == lang.tr(strategy.EFFORT_LABEL)
                # la première consigne
                actions = list(card["actions"])
                if actions:
                    assert widget.action_label is not None
                    assert widget.action_label.text() == f"→ {say(actions[0], ui, code)}"
                else:
                    assert widget.action_label is None
                # tous les avertissements, chacun sa ligne, jamais coupés : la juridiction, puis les raisons qui
                # avertissent, dans leur ordre
                warned, others = strategy.split_reasons(card)
                expected = strategy.card_warnings(card, ui, code) + [
                    f"⚠ {say(reason.text, ui, code)}" for reason in warned
                ]
                assert [label.text() for label in widget.warning_labels] == expected
                assert all(label.wordWrap() for label in widget.warning_labels)
                warnings_seen |= set(lines.warning_kinds)
                # « + n raisons » compte les autres raisons, les liste en infobulle, les déplie sur place
                if others:
                    count = len(others)
                    assert widget.more_button is not None and widget.reasons_label is not None
                    assert widget.more_button.text() == lang.ntr(*card_view.MORE_REASONS_WORDS, count).format(count)
                    listed = [line for line in _text(widget.reasons_label).split("\n") if line]
                    assert listed == [_flat(f"· {say(reason.text, ui, code)}") for reason in others]
                    assert [_flat(line) for line in widget.more_button.toolTip().splitlines()] == listed
                    assert not widget.reasons_label.isVisibleTo(widget)
                    widget.set_unfolded(True)
                    assert widget.reasons_label.isVisibleTo(widget)
                    assert widget.more_button.text() == lang.ntr(*card_view.FEWER_REASONS_WORDS, count).format(count)
                else:
                    assert widget.more_button is None
                assert not any(_flat(say(r.text, ui, code)) in _text(widget.reasons_label) for r in warned)
            finally:
                widget.deleteLater()
    assert kinds == {"powerplay", "acquisition", "bgs"}
    assert warnings_seen == {card_view.JURISDICTION, "stale", "carrier", "avoided"}


def test_rivals_without_a_point_are_grouped_and_the_others_keep_theirs(tmp_path: Path) -> None:
    views, _names_seen = _views(tmp_path)
    zero = _cards(views["plain"], "acquire_now")["Zéro"]
    lines = card_view.card_lines(zero, stale_hours=STALE)
    # la course : ta puissance, puis les rivales qui ont des points (« 0 % (120 pts) » garde les siens)
    assert (
        _flat(card_view.row_text(lines.effort[0])) == f"Course : {ALD} 50 % (60 000 PC) · Archon Delaine 0 % (120 PC)"
    )
    assert _flat(lines.context[-1]) == "Aisling Duval, Yuri Grom : 0 %"  # sans un point : regroupées, rien de perdu
    assert _flat(card_view.row_text(lines.effort[1])).startswith("Effort : 60 000 PC ≈ ")
    assert sorted(lines.placed) == list(range(len(zero["metrics"])))


# --- 9.2, point 4 : en anglais et avec les termes du client, `Bound`, `Term` et `Of` rendus ---------------------


def _bound_card() -> dict[str, Any]:
    """Une défense dont la marge est un majorant (« au plus ») et l'effort un minorant (« au moins »), ses termes du
    jeu (l'état, l'activité de la consigne) et un possessif (l'éthos de ta puissance), un relevé de 30 h."""
    return strategy.Card(
        key="pp:1",
        section="defend_now",
        address=BASE + 30,
        name="Sous-Plancher",
        severity="critique",
        priority=1.0,
        headline=Msg(strategy.BELOW_DOWN_WORDS, Term("pp_state", "Exploited")),
        badges=[Term("pp_state", "Fortified"), ALD],
        metrics=[
            strategy.Metric(
                "margin",
                Msg(strategy.MARGIN_LABEL),
                Msg(strategy.MARGIN_WORDS, Bound(Signed(-5000), "most", True), Bound(Pct(-1.0), "most", True)),
            ),
            strategy.Metric(
                "reinforce",
                Msg(strategy.REINFORCE_LABEL),
                Msg(strategy.NEED_WORDS, Bound(Num(6500), "least", True), Num(26000)),
            ),
        ],
        reasons=[
            strategy.Reason("stale", Msg(strategy.OLD_VERIFY_WORDS, Dur(30))),
            strategy.Reason("other", Msg(strategy.EMERGENCY_WORDS)),
        ],
        actions=[Msg(strategy.REINFORCE_ETHOS_WORDS, Join([Term("activity", "power_kills")]), Of(ALD))],
        distance_ly=100.0,
        age_hours=30.0,
        state="Fortified",
        power=ALD,
    ).as_dict()


def _widget_texts(widget: Any) -> list[str]:
    from PySide6.QtWidgets import QLabel, QToolButton

    texts = [label.text() for label in widget.findChildren(QLabel)]
    texts += [label.toolTip() for label in widget.findChildren(QLabel) if label.text().startswith("⚠")]
    texts += [button.text() for button in widget.findChildren(QToolButton)]
    texts += [button.toolTip() for button in widget.findChildren(QToolButton)]
    return [*texts, widget.toolTip()]


def test_the_english_card_has_no_french_and_renders_bounds_terms_and_possessives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app = _qt(monkeypatch)
    from emerit.app.strategy_qt import CardWidget, TargetCard

    views, names = _views(tmp_path)
    i18n.install("en")
    terms.install("en")
    widget = CardWidget(_bound_card(), stale_hours=STALE)
    try:
        assert widget.headline_label.text() == "below its floor: drops to Exploited at the tick"
        assert _text(widget.effort_label) == "Effort: at least 6,500 CP ≈ 26,000 merits"
        assert _text(widget.context_label).startswith(
            f"Fortified · {ALD} · Margin: at most −5,000 CP (at most −100.0% of the band)"
        )
        assert widget.action_label is not None and f"of {ALD}" in widget.action_label.text()
        assert terms.term("activity", "power_kills", "en") in widget.action_label.text()
        assert widget.lines.stale and widget.lines.age == "read 30 h ago"
        assert _french_in(_widget_texts(widget), names) == []
    finally:
        widget.deleteLater()
    # toutes les cartes des univers d'essai, et leur carte compacte de « Tes cibles »
    found: list[str] = []
    for view in views.values():
        for card in _all_cards(view):
            full = CardWidget(card, stale_hours=STALE)
            compact = TargetCard({"name": card["name"], "kind": "squad", "address": card["address"]}, "", card=card)
            found += _french_in(_widget_texts(full) + _widget_texts(compact), names)
            full.deleteLater()
            compact.deleteLater()
    assert found == []
    # l'interface française avec les termes du client anglais : ses termes, sans article devant
    i18n.install("fr")
    terms.install("en")
    widget = CardWidget(_bound_card(), stale_hours=STALE)
    try:
        assert widget.headline_label.text() == "sous son plancher : descend en Exploited au tick"
        assert _text(widget.context_label).startswith(f"Fortified · {ALD} · Marge : au plus −5 000 PC")
        assert _text(widget.effort_label) == "Effort : au moins 6 500 PC ≈ 26 000 mérites"
        assert f"d'{ALD}" in widget.action_label.text() and "Power Kills" in widget.action_label.text()
    finally:
        widget.deleteLater()


# --- 9.2, point 5 : trois cartes d'une rangée de même hauteur, pied calé en bas, rien de coupé -------------------


def test_three_cards_of_a_row_have_one_height_and_their_foot_at_the_bottom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _qt(monkeypatch)
    from PySide6.QtWidgets import QLabel

    from emerit.app import strategy_board
    from emerit.app.strategy_qt import CardWidget

    views, _names_seen = _views(tmp_path)
    view = views["jurisdiction"]
    cards = [
        _cards(view, "attack_now")["Cible"],  # la plus longue : avertissements, effort chiffré, consigne
        _cards(view, "acquire_now")["Course"],
        _cards(view, "faction_now")["Maison"],  # la plus courte
    ]
    board = strategy_board.Board(
        "now", make_card=lambda card: CardWidget(card, stale_hours=STALE), see_all=lambda _key: None, title=str
    )
    board.resize(1760, 900)
    board.show()
    board.show_sections([{"key": "attack_now", "horizon": "urgent", "cards": cards}])
    try:
        for unfold in (False, True):
            for _ in range(3):
                app.processEvents()
            widgets = sorted(board.section_boxes["attack_now"].findChildren(CardWidget), key=lambda w: w.x())
            assert board.columns == 3 and len(widgets) == 3
            assert len({widget.height() for widget in widgets}) == 1, [widget.height() for widget in widgets]
            assert len({widget.y() for widget in widgets}) == 1
            for widget in widgets:
                margins = widget.layout().contentsMargins()
                last = widget.reasons_label if widget.unfolded else widget.more_button
                assert last is not None
                # le pied (« + n raisons », ou les raisons dépliées sous lui) touche le bas de la carte
                assert abs(last.geometry().bottom() + 1 + margins.bottom() - widget.height()) <= 1, widget.key
                for label in widget.findChildren(QLabel):
                    if not label.isVisibleTo(widget):
                        continue
                    # rien de coupé : chaque texte a la hauteur que demande sa largeur, et tient dans la carte
                    if label.wordWrap():
                        assert label.height() >= label.heightForWidth(label.width()), (widget.key, label.text())
                    assert label.geometry().right() <= widget.width() - margins.right() + 1, label.text()
            if not unfold:
                widgets[2].set_unfolded(True)  # la plus courte grandit : sa rangée la suit, les pieds restent en bas
    finally:
        board.deleteLater()


def test_preview_updates_age_in_place_and_uses_the_latest_hidden_cards_when_widened(monkeypatch):
    app = _qt(monkeypatch)
    from emerit.app import strategy_board
    from emerit.app.strategy_qt import CardWidget

    cards = [{**_bound_card(), "key": str(i), "address": i + 1, "age_hours": 23.5} for i in range(4)]
    board = strategy_board.Board(
        "now", make_card=lambda card: CardWidget(card, stale_hours=24), see_all=lambda _key: None, title=str
    )
    section = {"key": "attack_now", "cards": cards}
    board.resize(700, 800)
    board.show()
    try:
        app.processEvents()
        board.show_sections([section])
        first, second = board.section_boxes["attack_now"].findChildren(CardWidget)
        first.set_unfolded(True)
        first.menu_button.setFocus()
        original_style = first.age_label.styleSheet()
        revision = board.render_revision
        received = copy.deepcopy(cards)
        received[2]["name"] = "Recently surveyed"
        board.show_sections([{**section, "cards": received}])
        assert board.render_revision == revision and first.menu_button.hasFocus()
        older = {**received[0], "age_hours": 25}
        corrected = {**received[1], "headline": "New observation"}
        board.show_sections([{**section, "cards": [older, corrected, *received[2:]]}])
        assert first.card is older and first.menu_button.hasFocus() and first.unfolded
        assert first.lines.stale and first.age_label.styleSheet() != original_style
        assert first.age_label.text() == card_view.card_lines(older, stale_hours=24).age
        assert second.retired
        assert any(w.headline_label.text() == "New observation" for w in board.findChildren(CardWidget))
        board.resize(1420, 800)
        app.processEvents()
        assert [w.lines.name for w in board.section_boxes["attack_now"].findChildren(CardWidget)][
            2
        ] == "Recently surveyed"
    finally:
        board.close()
        board.deleteLater()


# --- 9.2, point 2 : les boutons de la carte compacte reçoivent leurs clics, le reste l'ouvre ----------------------


def test_a_preview_menu_expires_when_its_source_changes_and_changes_back(monkeypatch):
    _qt(monkeypatch)
    from types import SimpleNamespace

    from emerit.app.strategy_qt import CardWidget, StrategyPage

    source = _bound_card()
    widget = CardWidget(source, stale_hours=24)
    copied = []
    page = SimpleNamespace(cards_of=lambda _address: [widget.card], target_kind=lambda _address: None, view={})
    page.main = SimpleNamespace(
        strategy_page=page, engine=SimpleNamespace(squadron=lambda: {}), _copy_name=copied.append
    )
    widget.menu_builder = lambda: StrategyPage._preview_card_menu(page, widget)
    try:
        menu = widget.menu()
        old_copy = menu.actions()[1]
        old_copy.trigger()
        assert copied == [source["name"]]
        assert widget.refresh_card({**source, "raw": {**source["raw"], "effort": 123}}) is False
        assert widget.refresh_card(source) is False
        old_copy.trigger()
        assert copied == [source["name"]]
        fresh = widget.menu()
        fresh.actions()[1].trigger()
        assert copied == [source["name"], source["name"]]
        widget.retire_card()
        fresh.actions()[1].trigger()
        assert len(copied) == 2
    finally:
        widget.deleteLater()


def test_bgs_preview_accepts_only_the_detail_requested_by_the_current_click(monkeypatch):
    from types import SimpleNamespace

    from emerit.app.strategy_qt import StrategyPage

    work, previews = [], []
    owner = SimpleNamespace(
        engine=SimpleNamespace(
            strategy_detail=lambda address: {"address": address},
            public_destination=lambda kind: SimpleNamespace(kind=kind, language="fr"),
        ),
        main=SimpleNamespace(_request_view=lambda key, compute, show: work.append((compute, show))),
        _open_preview=lambda destination, payload: previews.append((destination.kind, payload)),
    )
    monkeypatch.setattr(share, "card_message", lambda card, detail, *, lang: (card["address"], detail))
    for address in (100, 101):
        StrategyPage.share_card(owner, {"address": address, "kind": "bgs"})
    first, second = work
    second[1](first[0]())
    first[1](first[0]())
    assert not previews
    second[1](second[0]())
    assert previews == [("bgs", (101, {"address": 101}))]


def test_the_compact_card_keeps_lines_one_to_four_and_its_buttons_their_clicks(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from tests.test_destinations_first_paint_20261112 import wait_for
    from tests.test_strategy import FRAGILE

    app, engine, window = _window(settings, monkeypatch)
    try:
        window.timer.stop()
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        engine.target_system("Fragile", "squad", FRAGILE)
        page.show_subtab("now")
        window.resize(1520, 793)
        window.show()
        page.refresh(force=True)
        for _ in range(3):
            app.processEvents()
        card = page.targets_cards[0]
        worst = page._card_by_key(card.target["card"])
        assert worst is not None and card.lines.headline == say(
            worst["headline"], units.control_units(i18n.interface())
        )
        # les lignes 1 à 4, et ta part entre l'effort et la consigne ; ni avertissements, ni contexte, ni raisons
        assert card.priority_label.text() == "CRITIQUE" and card.name_label.text() == "★ Fragile"
        assert card.effort_label is not None and card.action_label is not None and card.you_label is not None
        assert card.you_label.text().startswith("toi, ")
        order = [card.effort_label, card.you_label, card.action_label]
        assert [w.y() for w in order] == sorted(w.y() for w in order)
        assert card.warning_labels == [] and card.context_label is None and card.more_button is None

        def visible_target():
            return next(widget for widget in page.targets_cards if widget.address == FRAGILE)

        def click(attribute):
            def hit_target():
                card = visible_target()
                widget = getattr(card, attribute)
                where = widget.mapTo(window, widget.rect().center())
                # The headline forwards clicks to its parent card; each button owns its hit area.
                expected = card if attribute == "headline_label" else widget
                return widget.isVisible() and window.childAt(where) is expected

            wait_for(hit_target)
            widget = getattr(visible_target(), attribute)
            where = widget.mapTo(window, widget.rect().center())
            QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, where)
            app.processEvents()

        click("copy_button")
        assert window.tabs.currentWidget() is page and QApplication.clipboard().text() == "Fragile"
        # A fresh dashboard can arrive between the two gestures.
        page.refresh(force=True)
        app.processEvents()
        click("menu_button")
        assert window.tabs.currentWidget() is page
        card = visible_target()
        assert card.open_menu is not None and card.open_menu.isVisible()
        menu = card.open_menu
        page._show_summaries(page.view)
        previous_part = card.you_label.text()
        page._apply_activity({"activity": {**page._activity, "period_label": "période témoin"}})
        assert visible_target().open_menu is menu and menu.isVisible()
        assert visible_target().you_label.text() != previous_part and "période témoin" in card.you_label.text()
        card.open_menu.hide()
        click("headline_label")
        assert window.tabs.currentWidget() is window.consulted and window.consulted.followed[0] == FRAGILE
        assert window.consulted.facet() == "powerplay"
        window.tabs.setCurrentWidget(page)
        menu = visible_target().show_menu()
        old_copy = menu.actions()[1]
        bgs_offer = next(action for action in menu.actions() if "BGS" in action.text())
        replies, previews = [], []
        request = window._request_view

        def hold_details(key, compute, receive):
            if key == "share_detail":
                replies.append(lambda: receive(compute()))
            else:
                request(key, compute, receive)

        monkeypatch.setattr(engine, "strategy_detail", lambda _address: None)
        monkeypatch.setattr(window, "_request_view", hold_details)
        monkeypatch.setattr(page, "_open_preview", lambda destination, payload: previews.append(destination.kind))
        bgs_offer.trigger()
        replies.pop()()
        assert previews == ["bgs"]
        bgs_offer.trigger()
        changed = copy.deepcopy(page.view)
        section = next(s for s in changed["sections"] if any(c["address"] == FRAGILE for c in s["cards"]))
        extra = next(c for c in section["cards"] if c["address"] == FRAGILE)
        section["cards"].append({**extra, "key": "another-action"})
        page._paint_view(changed)
        assert visible_target().open_menu is None and not menu.isVisible()
        replies.pop()()
        assert previews == ["bgs"]
        QApplication.clipboard().setText("unchanged")
        old_copy.trigger()
        assert QApplication.clipboard().text() == "unchanged"
        menu = visible_target().show_menu()
        page._paint_view({**page.view, "targets": []})
        assert not page.targets_cards and not menu.isVisible()
        window.hide()
        # une cible sans carte au tableau de bord : ce qu'elle sait d'elle (son constat, sa gravité, sa distance)
        from emerit.app.strategy_qt import TargetCard

        bare = {
            "address": BASE + 40,
            "name": "Lointain",
            "kind": "perso",
            "severity": "info",
            "status": Msg(strategy.NOTHING_TO_REPORT),
            "card": None,
            "action": None,
            "distance_ly": 400.0,
        }
        lone = TargetCard(bare, "toi, ce cycle : rien ici")
        try:
            assert lone.lines.priority == "INFO" and lone.name_label.text() == "☆ Lointain"
            assert lone.headline_label.text() == "rien à signaler" and lone.distance_label.text() == "400 al"
            assert lone.effort_label is None and lone.action_label is None and lone.lines.age == ""
            assert lone.you_label is not None and lone.more_button is None and lone.context_label is None
        finally:
            lone.deleteLater()
    finally:
        _close(app, engine, window)


def test_a_transparent_label_keeps_its_tooltip_on_the_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Transparente au clic, l'étiquette d'un avertissement ne recevait plus l'évènement d'infobulle : son explication
    ne se lisait jamais. Le cadre la montre pour elle, et la sienne ailleurs."""
    _app = _qt(monkeypatch)
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QToolTip

    from emerit.app.strategy_qt import CardWidget

    views, _names_seen = _views(tmp_path)
    cible = _cards(views["jurisdiction"], "attack_now")["Cible"]
    widget = CardWidget(cible, stale_hours=STALE)
    widget.resize(540, 400)
    widget.show()
    try:
        warning = widget.warning_labels[0]
        assert warning.toolTip() == say(cible["jurisdiction_help"])
        inside = warning.mapTo(widget, warning.rect().center())
        assert widget.tip_at(inside) == warning.toolTip()
        assert widget.tip_at(QPoint(widget.width() - 2, widget.height() - 2)) == ""  # ailleurs : celle de la carte
        # l'évènement d'infobulle, tel que la fenêtre l'envoie à la carte sous le pointeur
        for where, expected in ((inside, warning.toolTip()), (QPoint(widget.width() - 2, 2), widget.toolTip())):
            QToolTip.hideText()
            assert widget.event(QHelpEvent(QEvent.Type.ToolTip, where, widget.mapToGlobal(where)))
            assert QToolTip.text() == expected
        QToolTip.hideText()
    finally:
        widget.deleteLater()
