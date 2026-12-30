# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Test the English and French rendering of Strategy cards."""

from __future__ import annotations

import copy
import gettext
import html
import json
import re
import sqlite3
from typing import Any

import pytest

from emerit import alerts, i18n, share, strategy, terms
from emerit.config import Settings
from emerit.i18n import Lang
from emerit.msg import (
    FRENCH,
    Ago,
    Bound,
    Cap,
    Dur,
    Join,
    Msg,
    Names,
    Num,
    Of,
    Ordinal,
    Pct,
    Plural,
    Pts,
    Sentence,
    Signed,
    States,
    Term,
    say,
)
from tests.test_alerts import _scope, _targets
from tests.test_message_lang import ACCENTED, DECIMAL_COMMA, FRENCH_WORDS, french_left
from tests.test_strategy import (
    ALD,
    FAR,
    NOW,
    RULES,
    _cards,
    _history,
    _jurisdiction_universe,
    _prefs,
    _universe,
)

ENGLISH = i18n.lang("en", strict=True)
FRENCH_SPACING = re.compile(r"\s[:;!?](?=\s|$)")
LIGHT_YEARS = re.compile(r"\d\s?al\b")


@pytest.fixture(autouse=True)
def _french_after() -> Any:
    yield
    i18n.install("fr")
    terms.install("fr")


def _names(conn: sqlite3.Connection) -> set[str]:
    """Les noms propres de l'univers d'essai : systèmes, factions, puissances, enjeux des conflits, stations."""
    names = {ALD, "Jerome Archer", "Aisling Duval", "Yuri Grom", "Archon Delaine"}
    queries = (
        "SELECT name FROM systems",
        "SELECT faction FROM system_factions",
        "SELECT controlling_faction FROM systems",
        "SELECT stake1 FROM conflict_history",
        "SELECT stake2 FROM conflict_history",
        "SELECT faction1 FROM conflict_history",
        "SELECT faction2 FROM conflict_history",
        "SELECT name FROM stations",
    )
    for query in queries:
        try:
            names |= {str(row[0]) for row in conn.execute(query) if row[0]}
        except sqlite3.OperationalError:
            continue
    return names


def _french_in(texts: list[str], names: set[str]) -> list[str]:
    """Ce qui reste de français dans des textes de la fenêtre, les noms propres retirés (le détecteur de C3)."""
    found = []
    for text in texts:
        # un saut de ligne pour <br>, rien pour une balise de style : « <span>Effort</span>: » se lit « Effort: »
        # (lot B, tranche 6), jamais « Effort : »
        text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", text)))
        for name in sorted(names, key=len, reverse=True):
            text = text.replace(name, "Name")  # un mot à sa place : « of Name: », jamais « of : »
        # la ponctuation espacée du français (« Chorote : … ») et ses années-lumière (« 33 al »)
        for pattern in (ACCENTED, FRENCH_WORDS, DECIMAL_COMMA, FRENCH_SPACING, LIGHT_YEARS):
            found += [f"{match.group(0)!r} in {text[:90]!r}" for match in pattern.finditer(text)]
        if " " in text:
            found.append(f"U+202F in {text[:90]!r}")
        found += re.findall(r"⟦[^⟧]*⟧", text)
    return found


# --- 1. le message et ses arguments -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value,signed,french,english",
    [
        (None, True, "?", "?"),
        (0.0, True, "0,0 pt infl.", "0.0 inf. pts"),
        (0.0001, True, "+0,0 pt infl.", "+0.0 inf. pts"),
        (-0.0001, True, "−0,0 pt infl.", "−0.0 inf. pts"),
        (0.031, True, "+3,1 pt infl.", "+3.1 inf. pts"),
        (-0.031, True, "−3,1 pt infl.", "−3.1 inf. pts"),
        (-0.031, False, "3,1 pt infl.", "3.1 inf. pts"),
    ],
)
def test_influence_points_keep_their_original_sign_and_rounding(value, signed, french, english) -> None:
    assert say(Pts(value, signed), FRENCH) == french
    assert say(Pts(value, signed), ENGLISH) == english


def test_a_message_is_written_in_the_language_of_who_shows_it() -> None:
    rhythm = Msg(strategy.RHYTHM_WORDS[("window", True)], Num(1200), "24 h")
    headline = Msg(strategy.FALLS_IN_WORDS, Dur(34), rhythm)
    # `str()` : le français d'avant les messages, avec les termes du client français
    assert str(headline) == "tombe dans 34 h au rythme des 24 h (déstabilisation nette 1 200 pts/h)"
    assert headline.render(ENGLISH) == "falls in 34 h at the pace of the last 24 h (net undermining 1,200 pts/h)"
    values = (
        Num(1234567),
        Signed(-1234),
        Pct(-0.4621),
        Pct(0.5, 0),
        Pts(0.031),
        Pts(-0.02, signed=False),
        Dur(50),
        Ago(3),
        Ago(1.72, fine=True),
        Ago(None),
        Of("Arissa"),
        Ordinal(2),
    )
    assert [say(value) for value in values] == [
        "1 234 567",
        "−1 234",
        "−46,2 %",
        "50 %",
        "+3,1 pt infl.",
        "2,0 pt infl.",
        "2 j 2 h",
        "il y a 3 h",
        "il y a 1 h 43",
        "?",
        "d'Arissa",
        "2e",
    ]
    assert [say(value, ENGLISH) for value in values] == [
        "1,234,567",
        "−1,234",
        "−46.2%",
        "50%",
        "+3.1 inf. pts",
        "2.0 inf. pts",
        "2 d 2 h",
        "3 h ago",
        "1 h 43 ago",
        "?",
        "of Arissa",
        "2nd",
    ]
    assert say(Bound(Signed(-5000), "most", True)) == "au plus −5 000"
    assert say(Bound(Num(12000), "least", True), ENGLISH) == "at least 12,000"
    assert say(Bound(Num(12000), "least", False), ENGLISH) == "12,000"
    assert say(Names(list("ABCDE"))) == "A, B, C et 2 autre(s)"
    assert say(Names(list("ABCD")), ENGLISH) == "A, B, C and 1 other"
    assert say(Join([Term("pp_state", "Stronghold"), 3], " ")) == "Défendu 3"
    assert say(Join([Term("pp_state", "Stronghold"), 3], " "), ENGLISH) == "Stronghold 3"
    assert say(States(["War", "Boom"]), ENGLISH, "en") == "War, Boom" and say(States([]), ENGLISH) == "no state"
    assert (
        say(Sentence(Cap(Msg(strategy.CAPITAL_WORDS, Of(ALD)))))
        == "Capitale d'Arissa Lavigny-Duval : ni renforcée ni déstabilisée."
    )
    # les pluriels suivent la langue : le singulier français pour 0 et 1, l'anglais pour 1 seulement
    sole = [Plural(*strategy.SOLE_WORDS, n, n) for n in (1, 2)]
    assert [str(m) for m in sole] == ["soutient seul 1 Exploité(s)", "soutient seul 2 Exploité(s)"]
    assert [m.render(ENGLISH) for m in sole] == [
        "sole support of 1 Exploited system",
        "sole support of 2 Exploited systems",
    ]
    # une phrase française avec les termes du client anglais (le réglage « Termes du jeu »)
    below = Msg(strategy.BELOW_DOWN_WORDS, Term("pp_state", "Exploited"))
    assert below.render(FRENCH, "en") == "sous son plancher : descend en Exploited au tick"
    # un message ne change pas : sa copie est lui, il se compare et se range par valeur ; un format le rend en français
    assert copy.deepcopy(headline) is headline and copy.copy(headline) is headline
    twin = Msg(strategy.FALLS_IN_WORDS, Dur(34), Msg(strategy.RHYTHM_WORDS[("window", True)], Num(1200), "24 h"))
    assert twin == headline and hash(twin) == hash(headline) and twin != below
    assert f"{headline}" == str(headline)
    # les gabarits nommés (l'avertissement de la faction suivie)
    warning = strategy.jurisdiction_msg("Survey Union.", "Aisling Duval")
    assert str(warning).startswith("⚠ Survey Union. fait la loi ici : ne tire que sur les agents d'Aisling Duval")
    assert warning.render(ENGLISH).startswith("⚠ Survey Union. holds jurisdiction here: shoot Aisling Duval's agents")


def test_a_translation_that_lost_its_placeholders_gives_the_french_never_an_error() -> None:
    class Broken(gettext.NullTranslations):
        def gettext(self, message: str) -> str:
            return "{7} perdu" if message == strategy.FALLS_IN_WORDS else message

    broken = Lang("en", Broken())
    headline = Msg(strategy.FALLS_IN_WORDS, Dur(34), Msg(strategy.RHYTHM_UNKNOWN))
    assert headline.render(broken) == "tombe dans 34 h au rythme inconnu"


# --- 2. rien de privé ne part, dans aucune langue -------------------------------------------------------------------

PRIVATE = {
    "fr": ("Lointain", "★", "☆", "Effort", "Cible épinglée", "Cible perso"),
    "en": ("Lointain", "★", "☆", "Effort", "Pinned target", "Personal target", "Squadron target"),
}


@pytest.mark.parametrize("code", ["fr", "en"])
def test_nothing_private_leaves_in_either_language(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    """Une cible perso, l'effort à ton rythme et les raisons de cible restent dans la fenêtre : reconnus à la clé du
    chiffre et à la sorte de la raison, ils ne partent pas plus en anglais qu'en français (test_alerts rejoué)."""
    lang = share.FRENCH if code == "fr" else ENGLISH
    monkeypatch.setattr(share, "channel_lang", lambda kind, language=None: lang)  # Lang strict du test
    conn = _universe(settings)
    _history(conn)
    names = _names(conn)
    config = {
        "powerplay": alerts.PowerplayAuto(alerts=True, report=True, radius_ly=200.0),
        "bgs": alerts.BgsAuto(alerts=True, report=True),
    }
    _targets(conn, ("perso", FAR, "Lointain"))
    for kind in share.KINDS:
        seen = alerts.preview(conn, RULES, _scope(conn, config), config, kind, NOW)
        payloads = [payload for payload in (seen["alerts"], seen["report"]) if payload]
        assert payloads
        text = json.dumps(payloads, ensure_ascii=False)
        for word in PRIVATE[code]:
            assert word not in text, (kind, word)
        if code == "en":  # et pas un mot de français dans tout ce qui partirait
            for payload in payloads:
                assert french_left(payload, names) == [], kind
    # le partage d'une carte à la main : la carte de la cible perso et celle d'un système sapé, chiffrée par l'effort
    view = strategy.build(conn, RULES, _prefs(conn, target_systems=frozenset({FAR})), NOW)
    for card in (c for section in view["sections"] for c in section["cards"]):
        message = json.dumps(share.card_message(card, lang=lang), ensure_ascii=False)
        for word in PRIVATE[code][3:]:
            assert word not in message, (card["name"], word)
    lointain = next(c for section in view["sections"] for c in section["cards"] if c["name"] == "Lointain")
    assert [reason.kind for reason in lointain["reasons"]][-1] == "perso_target"  # la fenêtre, elle, le dit
    conn.close()


def test_the_effort_and_target_reasons_are_known_by_key_and_kind(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit import candidates
    from emerit.app.engine import AppEngine
    from emerit.storage import repo
    from tests.test_destinations import _publish_synthetic_ranking

    conn = _jurisdiction_universe(settings)
    try:
        prefs = _prefs(conn, target_systems=frozenset({FAR}))
        legacy = repo.latest_candidate_run(conn)
        row = conn.execute("SELECT * FROM candidates WHERE run_id = ?", (legacy["run_id"],)).fetchone()
        evidence = json.loads(row["evidence"])
        candidate = candidates.Candidate(
            system_address=row["system_address"],
            system_name=row["system_name"],
            status=row["status"],
            activity_scores=evidence["activity_scores"],
            chosen_activities=evidence["chosen_activities"],
            best_activity=evidence["best_activity"],
            best_activity_label=evidence["best_activity_label"],
            merits_per_hour_est=evidence["merits_per_hour_est"],
            pp_activity=evidence["pp_activity"],
        )
        no_admission = strategy.build(conn, RULES, prefs, NOW)
        assert "effort" not in [metric.key for metric in _cards(no_admission, "attack_now")["Cible"]["metrics"]]
    finally:
        conn.close()
    app_engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        app_engine.set_activities(set(candidate.chosen_activities))
        assert app_engine.flush_writes()
        _publish_synthetic_ranking(app_engine, monkeypatch, [candidate])
        acquired = app_engine._ranking_acquire("automatic")
        assert acquired is not None
        stack, current, decision, epoch, publication = acquired
        try:
            assert decision.state == "current" and current.head.run_id != legacy["run_id"]
            view = strategy.build(
                current.reader.connection, RULES, prefs, NOW, admitted_ranking_run=current.head.run_id
            )
            assert app_engine._ranking_finish(current, epoch, publication, "automatic").state == "current"
            card = _cards(view, "attack_now")["Cible"]
            assert [metric.key for metric in card["metrics"]] == ["margin", "recent", "cycle", "undermine", "effort"]
            english = share.card_message(card, lang=ENGLISH)
            fields = [field["name"] for field in english["embeds"][0]["fields"]]
            assert fields[:4] == ["Margin", "Recent undermining", "Cycle", "To undermine"] and "Effort" not in fields
            assert all(reason.kind in strategy.REASON_KINDS for reason in card["reasons"])
            independent = _cards(no_admission, "attack_now")["Cible"]
            for language in (ENGLISH, i18n.lang("fr", strict=True)):
                assert share.card_message(card, lang=language) == share.card_message(independent, lang=language)
            app_engine.set_activities({"bounty_hunting"})
            assert app_engine.flush_writes()
            assert app_engine._ranking_finish(current, epoch, publication, "automatic").state != "current"
        finally:
            stack.close()
    finally:
        app_engine.stop()


# --- 3. l'interface anglaise, hors écran : pas un mot de français sur les cartes et les pages ------------------------


def _card_texts(card: dict[str, Any]) -> list[str]:
    from PySide6.QtWidgets import QLabel

    from emerit.app.strategy_qt import CardWidget

    widget = CardWidget(card)
    try:
        texts = [label.text() for label in widget.findChildren(QLabel)]
        # l'explication de l'avertissement, en infobulle ; celle des badges dit le terme de l'autre client, à dessein
        texts += [label.toolTip() for label in widget.findChildren(QLabel) if label.text().startswith("⚠")]
        texts.append(widget.toolTip())
        return texts
    finally:
        widget.deleteLater()


def _table_texts(table: dict[str, Any]) -> list[str]:
    from emerit.app.strategy_qt import _say

    texts = [_say(table["title"]), _say(table["subtitle"])]
    texts += [_say(column) for column in table["columns"]]
    texts += [_say(cell[0]) for row in table["rows"] for cell in row["cells"]]
    return texts


@pytest.mark.parametrize("universe", ["plain", "jurisdiction"])
def test_the_english_window_shows_no_french_on_the_cards_and_pages(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, universe: str
) -> None:
    """L'univers d'essai (défense, attaque, acquisition, faction suivie, cibles) et celui de la juridiction de la faction
    suivie (ses motifs et ses sources viennent du fichier de règles, traduits par le catalogue)."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication([])
    if universe == "plain":
        conn = _universe(settings)
        _history(conn)
    else:
        conn = _jurisdiction_universe(settings)
    names = _names(conn)
    i18n.install("en")
    terms.install("en")
    prefs = _prefs(conn, target_systems=frozenset({FAR}))
    view = strategy.build(conn, RULES, prefs, NOW)
    cards = [c for section in view["sections"] for c in section["cards"]]
    found = [text for card in cards for text in _french_in(_card_texts(card), names)]
    for kind in strategy.TABLE_KINDS:
        found += _french_in(_table_texts(strategy.table(conn, RULES, prefs, kind, NOW, view=view)), names)
    conn.close()
    assert len(cards) >= 5
    assert found == []


# --- 4. les termes du client anglais dans l'interface française ---------------------------------------------------

ENGLISH_TERMS = r"(?:Exploited|Fortified|Stronghold|Unoccupied|War|Civil War|Election|Undermining|Reinforcement)"
ARTICLE_BEFORE_TERM = re.compile(
    rf"(?<![\w'])(?:le|la|les|un|une|du|des|de|aucun|aucune|ce|cette)\s+{ENGLISH_TERMS}\b|(?<![\w])d'{ENGLISH_TERMS}\b",
    re.IGNORECASE,
)


@pytest.mark.parametrize("code", ["fr", "en"])
def test_ambiguous_forecast_fits_in_the_cards_reasons(settings, monkeypatch, code):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app.strategy_board import Board
    from emerit.app.strategy_qt import CardWidget
    from tests.test_strategy import DETAILS

    app = QApplication.instance() or QApplication([])
    i18n.install(code)
    terms.install(code)
    monkeypatch.setitem(DETAILS, "Rivale", ("Empire", "Theocracy"))
    conn = _universe(settings)
    try:
        _history(conn)
        card = _cards(strategy.build(conn, RULES, _prefs(conn), NOW), "faction_now")["Maison"]
    finally:
        conn.close()
    expected = "élection ou guerre" if code == "fr" else "election or war"
    for width in (944, 1920):
        board = Board("now", make_card=CardWidget, see_all=lambda key: None, title=lambda key: "BGS")
        try:
            board.resize(width, 850)
            board.show()
            board.show_sections([{"key": "faction_now", "cards": [card]}])
            app.processEvents()
            widget = board.section_boxes["faction_now"].findChild(CardWidget)
            label = widget.reasons_label
            assert not label.isVisible() and expected in widget.more_button.toolTip()
            widget.more_button.click()
            app.processEvents()
            assert label.isVisible() and expected in label.text()
            assert label.height() >= label.heightForWidth(label.width()) > 0
            widget.more_button.click()
            assert not label.isVisible()
        finally:
            board.close()
            board.deleteLater()


def test_the_french_window_says_the_english_clients_terms_without_an_article(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """« Termes du jeu : client anglais » dans l'interface française : la carte dit « Stronghold » dans une phrase
    française, jamais « une Stronghold » ni « d'Undermining » (l'élision passe par `Of`, qui ne vaut que pour un nom)."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication([])
    conn = _universe(settings)
    _history(conn)
    view = strategy.build(conn, RULES, _prefs(conn), NOW)
    conn.close()
    cards = [c for section in view["sections"] for c in section["cards"]]
    below = next(card for card in cards if card["name"] == "Sous-Plancher")
    assert say(below["headline"], FRENCH, "en") == "sous son plancher : descend en Exploited au tick"
    assert say(below["badges"][0], FRENCH, "en") == "Fortified"
    texts: list[str] = []
    for card in cards:
        texts += [say(card["headline"], FRENCH, "en"), *(say(badge, FRENCH, "en") for badge in card["badges"])]
        texts += [say(metric.value, FRENCH, "en") for metric in card["metrics"]]
        texts += [say(reason.text, FRENCH, "en") for reason in card["reasons"]]
        texts += [say(action, FRENCH, "en") for action in card["actions"]]
    joined = "\n".join(texts)
    assert "Stronghold" in joined or "Fortified" in joined
    assert ARTICLE_BEFORE_TERM.findall(joined) == []
    no_support = Msg(strategy.NO_SUPPORT_REASON, Term("pp_state", "Fortified"), Term("pp_state", "Stronghold"))
    assert no_support.render(FRENCH, "en") == (
        "Aucun soutien connu, ni Fortified à 20 al ni Stronghold à 30 al : il redevient inoccupé au tick."
    )
    lead = Msg(strategy.LEAD_REASON, "+3", "X", "+15")
    forecast = Msg(strategy.FORECAST_REASON, lead, strategy.conflict_msg("war"))
    assert ARTICLE_BEFORE_TERM.findall(forecast.render(FRENCH, "en")) == []
    # la fenêtre française avec ces termes : la carte les montre
    from emerit.app.strategy_qt import CardWidget

    terms.install("en")
    from PySide6.QtWidgets import QLabel

    widget = CardWidget(below)
    labels = [label.text() for label in widget.findChildren(QLabel)]
    widget.deleteLater()
    assert "sous son plancher : descend en Exploited au tick" in labels
    assert any(text.startswith("Fortified · ") for text in labels)


# --- 5. les lignes « Au tick » du rapport, lues des clés de la page ----------------------------------------------


def test_the_tick_lines_are_read_from_the_codes_of_the_page(settings: Settings) -> None:
    conn = _universe(settings)
    prefs = _prefs(conn)
    rows = alerts.tick_rows(conn, RULES, prefs, NOW)
    page = strategy.table(conn, RULES, prefs, "tick", NOW)
    conn.close()
    # des clés, aucun texte de la page : la puissance (None : inoccupé), l'état, le changement
    assert {key for row in rows for key in row} <= {
        "address",
        "name",
        "power",
        "state_key",
        "change_key",
        "to_state",
        "leader",
        "order",
    }
    assert [(row["name"], row["change_key"], row.get("to_state"), row.get("leader")) for row in rows] == [
        ("Sous-Plancher", "down", "Exploited", None),
        ("Fragile", "lost", None, None),
        ("Course", "acquired", None, ALD),
    ]
    # les lignes d'avant C2 (l'image de référence), à la parenthèse vide d'une acquisition près
    assert share._tick_lines(rows, ALD, lang=share.FRENCH) == (
        "▼ **Sous-Plancher** (Consolidé) descend en Exploité\n▼ **Fragile** (Exploité) redevient inoccupé\n"
        f"✚ **Course** acquis par {ALD}"
    )
    assert share._tick_lines(rows, ALD, lang=ENGLISH) == (
        "▼ **Sous-Plancher** (Fortified) drops to Exploited\n▼ **Fragile** (Exploited) drops to unoccupied\n"
        f"✚ **Course** acquired by {ALD}"
    )
    # et la page dit le même changement que le rapport, dans la langue de qui la montre
    changes = {str(row["cells"][0][0]): row["cells"][3][0] for row in page["rows"]}
    assert str(changes["Sous-Plancher"]) == "descend en Exploité" and say(changes["Course"], ENGLISH) == (
        f"acquired by {ALD}"
    )
    # une ligne d'avant les clés (un rapport rejoué) se lit encore par son texte ; son mot d'état d'alors (« Fortifié »)
    # est un alias de sa clé depuis D219 : il se dit dans les termes du client d'aujourd'hui
    legacy = [{"address": 1, "name": "Ancien", "power": ALD, "state": "Fortifié", "change": "descend en Exploité"}]
    assert share._tick_lines(legacy, ALD, lang=share.FRENCH) == "• **Ancien** (Consolidé) descend en Exploité"


def test_strategy_display_debt_is_registered_without_hiding_the_shared_document() -> None:
    """E0 registers the shared document's remaining debt; only the terminal report is exempt."""
    import messages  # tools/messages.py

    current = messages.lint_snapshot(("src/emerit/strategy.py",))
    assert messages.registry_violations(current, messages.read_registry()) == []
    assert messages.FRENCH_BY_DESIGN["src/emerit/strategy.py"] == {"text_report"}
