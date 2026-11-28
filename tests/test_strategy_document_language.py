"""Explicit Strategy documents retain canonical defaults, keys and captured term context."""

import html
import inspect
from copy import deepcopy
from dataclasses import asdict
from datetime import timedelta
from gettext import NullTranslations
from pathlib import Path

import pytest

from emerit import candidates, i18n, sheet, strategy, terms
from emerit.i18n import Lang
from emerit.msg import Msg, Num, Term
from emerit.powerplay import cycle_id, iso_utc
from tests.test_powerplay_detail_coherence import RACE, _seed
from tests.test_strategy import ALD, NOW, RULES


class RecordingCatalogue(NullTranslations):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.plurals = []

    def gettext(self, message):
        self.calls.append(message)
        return f"ui[{message}]"

    def ngettext(self, singular, plural, count):
        self.plurals.append((singular, plural, count))
        return self.gettext(singular if count == 1 else plural)


@pytest.fixture(autouse=True)
def isolated_context():
    root = Path(__file__).resolve().parents[1]
    assert Path(strategy.__file__).resolve().is_relative_to(root / "src")
    assert Path(sheet.__file__).resolve().is_relative_to(root / "src")
    old = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(old[0])
    terms.install(old[1])


def interface(code="en"):
    catalogue = RecordingCatalogue()
    return Lang(code, catalogue), catalogue


def packet(**changes):
    value = {
        "name": "Opaque <system>",
        "power": ALD,
        "state": "Stronghold",
        "population": 0,
        "distance_ly": 0,
        "progress": 0,
        "reading": {
            "margin": 0,
            "band": 350000,
            "current": True,
            "pace": 0,
            "projected": 0,
            "age_hours": 1 + 43 / 60,
            "undermining": 0,
            "erosion": 0,
            "bound": False,
        },
        "reinforcement": 0,
        "cards": [
            {
                "key": "opaque",
                "severity": "watch",
                "headline": "Opaque headline Marge",
                "metrics": [
                    ("opaque", "Opaque label", "Opaque value"),
                    ("structured", Msg("Quantité : {0}", Term("pp_state", "Stronghold")), Num(1234)),
                ],
                "reasons": [],
                "actions": ["Opaque action"],
                "warnings": [],
            }
        ],
        "windows": [{"hours": 6, "estimated": True, "undermining": 0, "reinforcement": 0, "pace": 0, "projected": 0}],
        "cycles": [{"cycle": 1, "power": None, "undermining": 0, "erosion": None, "reinforcement": 0}],
        "supporters": [{"name": "Opaque A", "distance_ly": 0}],
        "dependents": [{"name": "Opaque B", "distance_ly": 20}],
        "conflict_progress": {"Opaque power": 0.1},
        "factions": [
            {
                "faction": "Opaque faction",
                "allegiance": "Federation",
                "government": "Democracy",
                "influence": 0,
                "delta_tick": 0,
                "delta_week": None,
                "active": [],
                "pending": [],
                "controlling": True,
                "followed": True,
            }
        ],
        "conflicts": [
            {
                "war_type": "war",
                "status": "active",
                "faction1": "Opaque faction",
                "faction2": "Opaque rival",
                "won_days1": 0,
                "won_days2": 0,
                "stake1": None,
                "stake2": "Opaque stake",
            }
        ],
    }
    value.update(changes)
    return value


def fact(document, key):
    return next(item for item in document.facts if item.key == key)


def section(document, key):
    return next(item for item in document.sections if item.key == key)


def table(document, key):
    return next(payload for kind, payload in section(document, key).blocks if kind == "table")


def test_the_canonical_document_and_renderers_keep_their_exact_default_words():
    data = {
        "name": "Opaque",
        "state": "Stronghold",
        "power": ALD,
        "progress": 0,
        "reading": {"margin": 0, "band": 350000, "current": False, "age_hours": None},
    }
    i18n.install("en")
    terms.install("en")
    doc = strategy.detail_document(data, RULES, NOW)
    assert [item.key for item in doc.facts] == ["powerplay", "margin", "reading"]
    assert sheet.plain(fact(doc, "powerplay").value) == "Défendu d'Arissa Lavigny-Duval"
    assert fact(doc, "margin").value == "0 pts (0,0 % de la bande de 350 000)"
    assert fact(doc, "reading").value == "? (cycle précédent)"
    assert sheet.render_text(doc) == (
        "FICHE D'ESSAI : Opaque\nPowerplay : Défendu d'Arissa Lavigny-Duval\n"
        "Marge : 0 pts (0,0 % de la bande de 350 000)\nRelevé : ? (cycle précédent)"
    )
    assert strategy.detail_document(data, RULES, NOW, lang=None, terms_code="en") == doc
    assert sheet.render_html_doc(doc, lang=None) == sheet.render_html_doc(doc)
    assert sheet.render_text(doc, lang=None) == sheet.render_text(doc)


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_the_two_explicit_languages_survive_opposite_globals_without_mutating_facts(ui_code, client):
    ui, _catalogue = interface(ui_code)
    data = packet()
    before = deepcopy(data)
    canonical = strategy.detail_document(data, RULES, NOW)
    i18n.install("fr" if ui_code == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    doc = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code=client)
    assert data == before
    assert [item.key for item in doc.facts] == [item.key for item in canonical.facts]
    assert [item.key for item in doc.sections] == [item.key for item in canonical.sections]
    assert fact(doc, "margin").label == ui.tr("Marge")
    assert terms.term("pp_state", "Stronghold", client) in sheet.plain(fact(doc, "powerplay").value)
    assert ui.of(ALD) in sheet.plain(fact(doc, "powerplay").value)
    assert terms.term("effect", "undermining", client) in sheet.plain(fact(doc, "counters").value)
    assert terms.term("effect", "reinforcement", client) in sheet.plain(fact(doc, "counters").value)
    assert table(doc, "past_cycles").rows == table(canonical, "past_cycles").rows
    assert table(doc, "race") == sheet.Table(
        (ui.tr("Puissance"), ui.tr("Progression"), ui.tr("PC")),
        [["Opaque power", "10%", "12,000"]] if ui_code == "en" else [["Opaque power", "10 %", "12 000"]],
        numeric=frozenset({1, 2}),
    )
    assert table(doc, "factions").highlight == table(canonical, "factions").highlight
    assert table(doc, "conflicts").rows[0][2:] == table(canonical, "conflicts").rows[0][2:]


@pytest.mark.parametrize("client", ["fr", "en"])
def test_metrics_render_only_structured_messages_and_keep_opaque_strings(client):
    ui, catalogue = interface()
    data = packet()
    metrics = strategy.metrics_sections(data["cards"], lang=ui, code=client)
    rows = metrics[0].blocks[0][1].rows
    assert metrics[0].key == "metrics:opaque"
    assert rows[0] == ["Opaque label", "Opaque value"]
    assert rows[1][0] == f"ui[Quantité : {terms.term('pp_state', 'Stronghold', client)}]"
    assert rows[1][1] == "1,234"
    assert "Opaque label" not in catalogue.calls and "Opaque headline Marge" not in catalogue.calls
    assert "Chiffres : {0}" in catalogue.calls
    assert strategy.metrics_sections(data["cards"])[0].blocks[0][1].rows[1][1] == "1 234"


@pytest.mark.parametrize("key", ["decoded", "recomputed", "clamped", "unreadable"])
@pytest.mark.parametrize("count", [1, 2])
def test_each_owned_decoding_sentence_uses_the_actual_plural_count(key, count):
    ui, catalogue = interface()
    data = packet(track={key: count})
    before = deepcopy(data)
    doc = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code="fr")
    decoding = fact(doc, "decoding").value
    assert str(count) in decoding and "relevé(s)" not in decoding
    assert any(n == count and "relevé" in singular for singular, _plural, n in catalogue.plurals)
    assert any("jour" in singular for singular, _plural, _n in catalogue.plurals)
    assert data == before
    assert "relevé(s)" in fact(strategy.detail_document(data, RULES, NOW), "decoding").value


@pytest.mark.parametrize("count", [0, None, False])
def test_missing_or_zero_decoding_does_not_become_a_reading_count(count):
    ui, catalogue = interface()
    doc = strategy.detail_document(packet(track={"decoded": count}), RULES, NOW, lang=ui, terms_code="en")
    assert "decoding" not in {item.key for item in doc.facts}
    assert not any("relevé" in singular for singular, _plural, _n in catalogue.plurals)


@pytest.mark.parametrize("pace", [None, 0, -12, 12])
def test_window_pace_keeps_none_zero_sign_and_the_game_term_key(pace):
    ui, _catalogue = interface()
    data = packet(
        windows=[{"hours": 6, "estimated": False, "undermining": 0, "reinforcement": 0, "pace": pace, "projected": 0}]
    )
    doc = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code="en")
    row = table(doc, "recent").rows[0]
    if pace is None:
        assert row[3] == "?"
    else:
        key = "undermining" if pace > 0 else "reinforcement"
        assert terms.term("effect", key, "en") in sheet.plain(row[3])
        assert str(abs(pace)) in sheet.plain(row[3])
    assert row[1:3] == ["0", "0"]


@pytest.mark.parametrize("current", [True, False])
@pytest.mark.parametrize("age", [None, 0, 1 + 43 / 60])
def test_age_rounding_and_unknown_are_owned_without_falling_back_to_globals(current, age):
    ui, catalogue = interface()
    data = packet()
    data["reading"].update(current=current, age_hours=age)
    data.update(observed_at=iso_utc(NOW - timedelta(days=15)), cycle={"cycle": cycle_id(NOW)})
    doc = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code="fr")
    shown = fact(doc, "reading").value
    assert "?" in shown if age is None else "ui[il y a" in shown
    if not current:
        assert any("cycle" in singular for singular, _plural, _n in catalogue.plurals)
    if current and age is not None:
        assert "1 h 43" in shown if age else "0 min" in shown


def test_missing_client_defaults_to_the_supplied_ui_not_the_active_game_terms():
    ui, _catalogue = interface()
    terms.install("fr")
    doc = strategy.detail_document(packet(), RULES, NOW, lang=ui)
    assert "Stronghold" in sheet.plain(fact(doc, "powerplay").value)
    assert "Undermining" in sheet.plain(fact(doc, "counters").value)
    assert sheet.plain(sheet.marked_state("Boom", ui_lang=ui)) == terms.term("bgs_state", "Boom", "en")
    assert "ui[aucun état]" == sheet.marked_states([], ui_lang=ui)


def test_an_opaque_name_or_action_never_becomes_a_translation_key():
    ui, catalogue = interface()
    data = packet()
    doc = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code="fr")
    values = sheet.render_text(doc)
    assert data["name"] in values and "Opaque action" in values and "Opaque headline Marge" in values
    assert not any(message.startswith("Opaque") for message in catalogue.calls)


@pytest.mark.parametrize("client", ["fr", "en"])
@pytest.mark.parametrize("mode", ["html", "text", "tips"])
def test_shared_renderers_use_the_captured_ui_and_the_client_stored_in_each_marker(client, mode):
    ui, _catalogue = interface()
    fragment = sheet.marked_term("pp_state", "Stronghold", client)
    i18n.install("fr")
    terms.install("en" if client == "fr" else "fr")
    doc = sheet.Document("Opaque", "EXCLU", [sheet.Fact("pp", "Opaque label", fragment)], [])
    section_ = sheet.Section("Opaque section", key="opaque")
    section_.table(sheet.Table(("Opaque column",), [[fragment]]))
    section_.p(fragment)
    section_.bullets([fragment])
    section_.checks([fragment])
    doc.sections.append(section_)
    wanted = terms.tip("pp_state", "Stronghold", client, translate=ui.tr)
    if mode == "html":
        rendered = sheet.render_html_doc(doc, lang=ui)
        assert html.escape(wanted, quote=True).replace("\n", "&#10;") in rendered
        assert terms.term("pp_state", "Stronghold", client) in rendered
        assert candidates.status_label("EXCLU", ui_lang=ui) in rendered
        assert '<a name="opaque"></a>Opaque section' in rendered
    elif mode == "text":
        rendered = sheet.render_text(doc, heading="Opaque heading", lang=ui)
        assert terms.term("pp_state", "Stronghold", client) in rendered and sheet.TERM_OPEN not in rendered
        assert "Opaque heading" in rendered and candidates.status_label("EXCLU", ui_lang=ui) in rendered
    else:
        assert sheet.term_tips(fragment + fragment, lang=ui) == wanted
        assert sheet.tipped(html.escape(fragment), lang=ui).count("<span title=") == 1


def test_explicit_tooltip_callbacks_do_not_consult_the_global_interface(monkeypatch):
    ui, _catalogue = interface()
    fragment = sheet.marked_term("pp_state", "Stronghold", "fr")
    received = []
    real_tip = terms.tip

    def tip(*args, **kwargs):
        received.append((args[2], kwargs.get("translate")))
        return real_tip(*args, **kwargs)

    monkeypatch.setattr(terms, "tip", tip)
    sheet.tipped(html.escape(fragment), lang=ui)
    sheet.term_tips(fragment, lang=ui)
    assert len(received) == 2
    assert all(code == "fr" and callback.__self__ is ui for code, callback in received)


@pytest.mark.parametrize("kind", ["defense", "attack", "acquisition"])
def test_the_real_reader_only_changes_its_document_in_opt_in_mode(conn, kind):
    prefs = _seed(conn, kind)
    view = strategy.build(conn, RULES, prefs, NOW)
    before = strategy.detail(conn, RULES, prefs, RACE, NOW, view=view)
    ui, _catalogue = interface()
    after = strategy.detail(conn, RULES, prefs, RACE, NOW, view=view, lang=ui, terms_code="en")
    assert before is not None and after is not None
    assert {key: value for key, value in before.items() if key != "document"} == {
        key: value for key, value in after.items() if key != "document"
    }
    assert [item.key for item in before["document"].facts] == [item.key for item in after["document"].facts]
    assert [item.key for item in before["document"].sections] == [item.key for item in after["document"].sections]
    assert asdict(before["document"]) != asdict(after["document"])


def test_the_additive_signatures_preserve_positional_contracts_and_named_options():
    expected = {
        strategy.detail: ("lang", "terms_code"),
        strategy.detail_document: ("lang", "terms_code"),
        strategy.metrics_sections: ("lang", "code"),
        sheet.render_text: ("lang",),
        sheet.render_html_doc: ("lang",),
        sheet.tipped: ("lang",),
        sheet.term_tips: ("lang",),
        sheet.marked_state: ("ui_lang",),
        sheet.marked_states: ("ui_lang",),
    }
    for function, names in expected.items():
        parameters = inspect.signature(function).parameters
        assert all(
            parameters[name].kind is inspect.Parameter.KEYWORD_ONLY and parameters[name].default is None
            for name in names
        )
    assert inspect.signature(strategy.detail).parameters["view"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert inspect.signature(sheet.render_text).parameters["heading"].default == "FICHE D'ESSAI"


@pytest.mark.parametrize("count", [True, "opaque count", 2.5])
def test_a_noninteger_decoding_count_never_claims_a_reading_or_emits_an_empty_fact(count):
    ui, catalogue = interface()
    doc = strategy.detail_document(packet(track={"decoded": count}), RULES, NOW, lang=ui, terms_code="fr")
    assert "decoding" not in {item.key for item in doc.facts}
    assert not any("relevé" in singular for singular, _plural, _n in catalogue.plurals)
    # Canonical historical rendering stays unchanged even for a foreign old packet.
    assert "decoding" in {
        item.key for item in strategy.detail_document(packet(track={"decoded": count}), RULES, NOW).facts
    }
