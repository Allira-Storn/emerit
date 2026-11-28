"""The Powerplay fallback keeps native age formatting and captured UI/client context."""

from __future__ import annotations

import html
import inspect
from copy import deepcopy
from dataclasses import asdict
from datetime import timedelta
from gettext import NullTranslations
from pathlib import Path

import pytest

from emerit import candidates, i18n, sheet, terms
from emerit.i18n import Lang
from emerit.powerplay import cycle_id, iso_utc
from tests.test_candidates import NOW, RULES


class ShellCatalogue(NullTranslations):
    def __init__(self):
        super().__init__()
        self.calls = []

    def gettext(self, message):
        self.calls.append(message)
        return {
            "{0} / {1}, {2} ; cycle courant {3}": "{0} / {1}, {2}; current cycle {3}",
            "date inconnue": "unknown date",
            "il y a moins d'une heure": "less than an hour ago",
            "il y a {0} h": "{0} h ago",
            "il y a {0} j": "{0} d ago",
            "Système": "System",
            "population {0}": "population {0}",
            " ; ": "; ",
            "inconnue (état Powerplay manquant)": "unknown (Powerplay state missing)",
            "pénalités de {0} SSP / BFP non relevées (panneau Powerplay en jeu, puis formulaire de l'écran Ici)": (
                "{0} penalties SSP / BFP not recorded (Powerplay panel in game, then the form on the Here screen)"
            ),
            "inconnue (départ {0})": "unknown (starting point: {0})",
            "inconnu, aucune vérification sur place": "unknown, no check on site",
        }.get(message, message)

    def pgettext(self, context, message):
        self.calls.append((context, message))
        return {("mining facts", "Effet"): "Powerplay effect"}.get((context, message), message)


class FalseFormatter:
    """A supplied callable must be selected even when its truth value is false."""

    def __init__(self):
        self.calls = []

    def __bool__(self):
        return False

    def __call__(self, value):
        self.calls.append(value)
        return f"native<{value}>"


@pytest.fixture(autouse=True)
def isolated_context():
    root = Path(__file__).resolve().parents[1]
    assert Path(sheet.__file__).resolve().is_relative_to(root / "src")
    before = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(before[0])
    terms.install(before[1])


def language(code):
    catalogue = ShellCatalogue()
    return Lang(code, catalogue), catalogue


def marker(family, key, client):
    """Compose the received marker protocol independently of the sheet composer."""
    word = terms.term(family, key, client)
    canonical = terms.canonical(family, key)
    if canonical is None:
        return word
    return f"\x0e{family}\x1f{canonical}\x1f{terms.language(client)}\x1e{word}\x0f"


def candidate(**changes):
    value = {
        "system_name": "Opaque <system>",
        "status": "exclu",
        "evidence": {"exclusion": "Opaque exclusion"},
        "population": 0,
        "controlling_power": "Opaque <power> ; cycle courant {3}",
        "powerplay_state": "Stronghold",
        "pp_observed_at": iso_utc(NOW - timedelta(hours=24_000)),
    }
    value.update(changes)
    return value


def facts(value, settings, *, ui=None, client=None):
    data = {"candidate": value, "reference_system": "Opaque Reference"}
    if ui is None:
        return sheet._facts(data, value, value["evidence"], settings, RULES, NOW)
    return sheet._facts(data, value, value["evidence"], settings, RULES, NOW, lang=ui, terms_code=client)


def expected_powerplay(value, ui_code, client, age):
    power = value.get("controlling_power") or "?"
    state = marker("pp_state", value.get("powerplay_state"), client)
    cycle = str(cycle_id(NOW))
    text = (
        f"{power} / {state}, {age}; current cycle {cycle}"
        if ui_code == "en"
        else f"{power} / {state}, {age} ; cycle courant {cycle}"
    )
    return sheet.Fact("powerplay", "Powerplay", text, strong=False, status_key="", tone="", gap_key="")


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize(
    ("hours", "french", "english"),
    [
        (-1, "il y a moins d'une heure", "less than an hour ago"),
        (0, "il y a moins d'une heure", "less than an hour ago"),
        (0.999, "il y a moins d'une heure", "less than an hour ago"),
        (1, "il y a 1 h", "1 h ago"),
        (1.5, "il y a 2 h", "2 h ago"),
        (2.5, "il y a 2 h", "2 h ago"),
        (47.5, "il y a 48 h", "48 h ago"),
        (48, "il y a 2 j", "2 d ago"),
        (24_000, "il y a 1000 j", "1000 d ago"),
    ],
)
def test_fallback_age_keeps_raw_branch_boundaries_and_native_rounding(monkeypatch, ui_code, hours, french, english):
    ui, _catalogue = language(ui_code)
    stamp = iso_utc(NOW - timedelta(hours=hours))
    observed = []
    original = sheet.age_hours

    def read(now, timestamp):
        observed.append((now, timestamp))
        return original(now, timestamp)

    monkeypatch.setattr(sheet, "age_hours", read)
    result = sheet._age(NOW, stamp, lang=ui, number_of=lambda value: f"{value:.0f}")
    assert result == (english if ui_code == "en" else french)
    assert observed == [(NOW, stamp)]


@pytest.mark.parametrize("stamp", [None, "", "invalid timestamp"])
@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_unknown_age_does_not_call_the_number_formatter(stamp, ui_code):
    ui, _catalogue = language(ui_code)

    def forbidden(_value):
        pytest.fail("An unknown date has no numeric age")

    assert sheet._age(NOW, stamp, lang=ui, number_of=forbidden) == (
        "unknown date" if ui_code == "en" else "date inconnue"
    )


@pytest.mark.parametrize("hours", [-1, 0, 0.5])
def test_less_than_an_hour_does_not_call_the_number_formatter(hours):
    def forbidden(_value):
        pytest.fail("The less-than-one-hour branch has no numeric placeholder")

    assert (
        sheet._age(NOW, iso_utc(NOW - timedelta(hours=hours)), lang=language("en")[0], number_of=forbidden)
        == "less than an hour ago"
    )


@pytest.mark.parametrize(
    ("hours", "received", "expected"), [(1.5, 1.5, "native<1.5> h ago"), (48, 2.0, "native<2.0> d ago")]
)
def test_a_false_callable_is_used_with_the_unrounded_value(hours, received, expected):
    formatter = FalseFormatter()
    assert (
        sheet._age(NOW, iso_utc(NOW - timedelta(hours=hours)), lang=language("en")[0], number_of=formatter) == expected
    )
    assert formatter.calls == [received]


@pytest.mark.parametrize(
    "stamp",
    [
        None,
        "invalid timestamp",
        iso_utc(NOW),
        iso_utc(NOW - timedelta(hours=1.5)),
        iso_utc(NOW - timedelta(hours=24_000)),
    ],
)
def test_none_language_ignores_even_a_trapped_formatter(stamp):
    def forbidden(_value):
        pytest.fail("Canonical None must ignore the optional numeric callback")

    assert sheet._age(NOW, stamp, lang=None, number_of=forbidden) == sheet._age(NOW, stamp)


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_existing_explicit_age_callers_keep_their_grouping(ui_code):
    ui, _catalogue = language(ui_code)
    assert ui.num(1000) != "1000"
    assert sheet._age(NOW, iso_utc(NOW - timedelta(hours=24_000)), lang=ui) == (
        f"{ui.num(1000)} d ago" if ui_code == "en" else f"il y a {ui.num(1000)} j"
    )


@pytest.mark.parametrize("ui", [None, "en"])
def test_age_preserves_native_type_errors(ui):
    with pytest.raises(TypeError):
        sheet._age(NOW.replace(tzinfo=None), iso_utc(NOW), lang=language(ui)[0] if ui else None)


def test_age_addition_is_optional_and_keyword_only():
    parameter = inspect.signature(sheet._age).parameters["number_of"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY and parameter.default is None
    with pytest.raises(TypeError):
        sheet._age(NOW, None, language("en")[0])


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
@pytest.mark.parametrize(
    ("changes", "french_age", "english_age"),
    [
        ({}, "il y a 1000 j", "1000 d ago"),
        ({"pp_observed_at": None}, "date inconnue", "unknown date"),
        ({"pp_observed_at": "invalid timestamp"}, "date inconnue", "unknown date"),
        ({"pp_observed_at": iso_utc(NOW + timedelta(hours=1))}, "il y a moins d'une heure", "less than an hour ago"),
        ({"controlling_power": None, "powerplay_state": None}, "il y a 1000 j", "1000 d ago"),
        ({"controlling_power": None}, "il y a 1000 j", "1000 d ago"),
        ({"powerplay_state": "OpaqueState"}, "il y a 1000 j", "1000 d ago"),
    ],
)
def test_complete_fallback_uses_captured_context_and_preserves_its_metadata(
    settings, ui_code, client, changes, french_age, english_age
):
    ui, catalogue = language(ui_code)
    i18n.install("fr" if ui_code == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    value = candidate(**changes)
    before = deepcopy(value)
    context = i18n.current(), terms.current()
    result = next(item for item in facts(value, settings, ui=ui, client=client) if item.key == "powerplay")
    expected = expected_powerplay(value, ui_code, client, english_age if ui_code == "en" else french_age)
    assert result == expected
    assert (asdict(result), type(result.label), type(result.value)) == (asdict(expected), str, str)
    assert value == before and (i18n.current(), terms.current()) == context
    assert value.get("controlling_power") not in catalogue.calls
    assert value.get("powerplay_state") not in catalogue.calls
    plain = sheet.plain(result.value)
    assert plain == sheet.plain(expected.value) and sheet.TERM_OPEN not in plain
    document = sheet.Document("Opaque", "?", [result], [], kind="sheet")
    rendered = sheet.render_html_doc(document, lang=ui)
    assert html.escape(value.get("controlling_power") or "?") in rendered and sheet.TERM_OPEN not in rendered
    state = value.get("powerplay_state")
    if terms.canonical("pp_state", state) is not None:
        tip = terms.tip("pp_state", state, client, translate=ui.tr)
        assert sheet.term_tips(result.value, lang=ui) == tip
        assert html.escape(tip, quote=True).replace("\n", "&#10;") in rendered
    else:
        assert sheet.TERM_OPEN not in result.value and sheet.term_tips(result.value, lang=ui) == ""


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_fallback_change_keeps_the_complete_parent_complement_in_the_same_context(settings, ui_code, client):
    ui, _catalogue = language(ui_code)
    value = candidate(powerplay_state=None)
    received = facts(value, settings, ui=ui, client=client)
    effect = marker("effect", "undermining", client)
    expected_effect = (
        "unknown (Powerplay state missing); "
        + effect
        + " penalties SSP / BFP not recorded (Powerplay panel in game, then the form on the Here screen)"
        if ui_code == "en"
        else "inconnue (état Powerplay manquant) ; pénalités de "
        + effect
        + " SSP / BFP non relevées (panneau Powerplay en jeu, puis formulaire de l'écran Ici)"
    )
    expected = [
        sheet.Fact("status", "Statut", f"{candidates.status_label('exclu')} : Opaque exclusion", strong=True),
        expected_powerplay(value, ui_code, client, "1000 d ago" if ui_code == "en" else "il y a 1000 j"),
        sheet.Fact("effect", "Powerplay effect" if ui_code == "en" else "Effet", expected_effect),
        sheet.Fact("system", "System" if ui_code == "en" else "Système", "population 0"),
        sheet.Fact(
            "distance",
            "Distance",
            "unknown (starting point: Opaque Reference)" if ui_code == "en" else "inconnue (départ Opaque Reference)",
        ),
        sheet.Fact(
            "fortress",
            terms.term("item", "stronghold_carrier", client),
            "unknown, no check on site" if ui_code == "en" else "inconnu, aucune vérification sur place",
        ),
    ]
    assert received == expected
    assert [(asdict(item), type(item.label), type(item.value)) for item in received] == [
        (asdict(item), str, str) for item in expected
    ]


def test_none_fallback_keeps_its_call_shape_and_terms_only_is_inert(settings, monkeypatch):
    value = candidate()
    calls = []
    original = sheet._age

    def observe(*args, **kwargs):
        calls.append((args, dict(kwargs)))
        return original(*args, **kwargs)

    monkeypatch.setattr(sheet, "_age", observe)
    baseline = facts(value, settings)
    data = {"candidate": value, "reference_system": "Opaque Reference"}
    explicit_none = sheet._facts(data, value, value["evidence"], settings, RULES, NOW, lang=None, terms_code="en")
    assert explicit_none == baseline
    assert calls == [((NOW, value["pp_observed_at"]), {}), ((NOW, value["pp_observed_at"]), {})]
    result = next(item for item in baseline if item.key == "powerplay")
    expected = expected_powerplay(value, "fr", "fr", "il y a 1000 j")
    assert result == expected
    ui, _catalogue = language("en")
    facts(value, settings, ui=ui, client="fr")
    args, kwargs = calls[-1]
    assert args == (NOW, value["pp_observed_at"]) and kwargs["lang"] is ui
    assert set(kwargs) == {"lang", "number_of"} and kwargs["number_of"](1000.0) == "1000"


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_missing_client_defaults_to_explicit_ui_and_empty_client_is_forwarded(settings, monkeypatch, ui_code):
    ui, _catalogue = language(ui_code)
    terms.install("fr" if ui_code == "en" else "en")
    value = candidate()
    received = next(item for item in facts(value, settings, ui=ui) if item.key == "powerplay")
    assert received == expected_powerplay(value, ui_code, ui_code, "1000 d ago" if ui_code == "en" else "il y a 1000 j")
    observed = []
    original = sheet.marked_term

    def mark(family, key, code=None, **kwargs):
        if family == "pp_state":
            observed.append(code)
        return original(family, key, code, **kwargs)

    monkeypatch.setattr(sheet, "marked_term", mark)
    with pytest.raises(ValueError, match="langue des termes inconnue"):
        facts(value, settings, ui=ui, client="")
    assert observed == [""]
