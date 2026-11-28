"""Explicit system facts preserve canonical values and independent UI/client context."""

from __future__ import annotations

import html
import inspect
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal
from gettext import NullTranslations
from pathlib import Path

import pytest

from emerit import candidates, i18n, sheet, terms
from emerit.i18n import Lang
from tests.test_candidates import NOW, RULES


class EnglishShellCatalogue(NullTranslations):
    """Exercise the received UI shells independently of catalogue publication."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def gettext(self, message):
        self.calls.append(message)
        return {
            "Système": "System",
            "population {0}": "population {0}",
            "faction {0} : {1}": "faction {0}: {1}",
            ", en attente {0}": ", pending {0}",
            "économie {0}": "economy {0}",
            "Sécurité : {0}": "Security: {0}",
            " ; ": "; ",
            "aucun état": "no state",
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


@pytest.fixture(autouse=True)
def isolated_source_and_languages():
    root = Path(__file__).resolve().parents[1]
    assert Path(candidates.__file__).resolve().is_relative_to(root / "src")
    assert Path(sheet.__file__).resolve().is_relative_to(root / "src")
    old_ui, old_terms = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(old_ui)
    terms.install(old_terms)


def interface(code):
    catalogue = EnglishShellCatalogue()
    return Lang(code, catalogue), catalogue


def candidate(**changes):
    value = {
        "system_name": "Opaque <System> ; economy",
        "status": "exclu",
        "evidence": {"exclusion": "Opaque exclusion"},
        "population": 1_000_000,
        "controlling_faction": "Opaque <faction> : pending ; Système",
        "faction_state": "Boom",
        "faction_states": ["Boom", "CivilLiberty"],
        "faction_pending_states": ["War"],
        "economy": "Industrial",
        "security": "High",
    }
    value.update(changes)
    return value


def fact(document, key):
    return next(value for value in document.facts if value.key == key)


@pytest.mark.parametrize(
    ("value", "canonical"),
    [
        (None, "?"),
        (0, "0"),
        (999, "999"),
        (1_000, "1 k"),
        (1_499, "1 k"),
        (1_500, "2 k"),
        (999_999, "1000 k"),
        (1_000_000, "1,0 M"),
        (1_000_001, "1,0 M"),
        (1_250_000, "1,2 M"),
        (999_999_999, "1000,0 M"),
        (1_000_000_000, "1,0 G"),
        (1_000_000_001, "1,0 G"),
        (1_250_000_000, "1,2 G"),
    ],
)
def test_population_keeps_thresholds_precision_and_canonical_defaults(value, canonical):
    i18n.install("en")
    terms.install("en")
    assert candidates.fmt_population(value) == canonical
    assert candidates.fmt_population(value, lang=None) == canonical
    assert candidates.fmt_population(value, lang=interface("fr")[0]) == canonical
    assert candidates.fmt_population(value, lang=interface("en")[0]) == canonical.replace(",", ".")


@pytest.mark.parametrize(
    ("value", "expected"),
    [(False, "False"), (True, "True"), (-1, "-1"), (-1_000_000, "-1000000"), (0.5, "0.5")],
)
def test_population_does_not_normalize_other_native_numeric_inputs(value, expected):
    for language in (None, interface("fr")[0], interface("en")[0]):
        assert candidates.fmt_population(value, lang=language) == expected


def test_population_retains_decimal_input_and_native_rounding():
    value = Decimal("1250000")
    assert candidates.fmt_population(value) == "1,2 M"
    assert candidates.fmt_population(value, lang=interface("en")[0]) == "1.2 M"


@pytest.mark.parametrize("value", ["1000000", object(), complex(1, 0)])
def test_population_does_not_coerce_unsupported_inputs(value):
    for language in (None, interface("fr")[0], interface("en")[0]):
        with pytest.raises(TypeError):
            candidates.fmt_population(value, lang=language)


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_complete_system_fact_separates_ui_and_client_under_opposite_globals(ui_code, client):
    language, catalogue = interface(ui_code)
    i18n.install("en" if ui_code == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    before_context = i18n.current(), terms.current()
    value = candidate()
    before = deepcopy(value)
    result = sheet._system_fact(value, lang=language, terms_code=client)
    state = sheet.marked_state("Boom", client, ui_lang=language)
    states = sheet.marked_states(["Boom", "CivilLiberty"], client, ui_lang=language)
    pending = sheet.marked_states(["War"], client, ui_lang=language)
    economy = sheet.marked_term(sheet.economy_family("Industrial"), "Industrial", client)
    security = sheet.marked_term("security", "High", client)
    if ui_code == "en":
        expected = (
            f"population 1.0 M; faction {value['controlling_faction']}: {state} ({states}), pending {pending}"
            f"; economy {economy}; Security: {security}"
        )
        label = "System"
    else:
        expected = (
            f"population 1,0 M ; faction {value['controlling_faction']} : {state} ({states}), en attente {pending}"
            f" ; économie {economy} ; Sécurité : {security}"
        )
        label = "Système"
    assert result == sheet.Fact("system", label, expected)
    assert value == before and (i18n.current(), terms.current()) == before_context
    assert value["controlling_faction"] in sheet.plain(result.value)
    assert not set((value["controlling_faction"], "Boom", "Industrial", "High")) & set(catalogue.calls)
    rendered = sheet.render_html_doc(sheet.Document("Opaque", "?", [result], []), lang=language)
    assert html.escape(value["controlling_faction"]) in rendered
    assert sheet.TERM_OPEN not in rendered
    for family, key in (("bgs_state", "Boom"), ("bgs_state", "War"), ("security", "High")):
        assert terms.term(family, key, client) in sheet.plain(result.value)


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_missing_client_language_follows_explicit_ui_not_the_ambient(ui_code):
    language, _catalogue = interface(ui_code)
    terms.install("en" if ui_code == "fr" else "fr")
    assert sheet._system_fact(candidate(), lang=language) == sheet._system_fact(
        candidate(), lang=language, terms_code=ui_code
    )


@pytest.mark.parametrize("client", ["fr", "en"])
def test_none_ui_keeps_legacy_words_and_ignores_a_stray_client_option(client):
    terms.install(client)
    value = candidate()
    baseline = sheet._system_fact(value)
    assert baseline == sheet._system_fact(value, lang=None, terms_code="en" if client == "fr" else "fr")
    assert baseline.label == "Système"
    assert sheet.plain(baseline.value).startswith("population 1,0 M ; faction ")
    assert ", en attente " in sheet.plain(baseline.value)
    assert terms.term("bgs_state", "Boom", client) in sheet.plain(baseline.value)


@pytest.mark.parametrize(
    "changes",
    [
        {"population": None, "controlling_faction": None, "faction_state": None, "economy": None, "security": None},
        {"population": 0, "controlling_faction": None, "faction_state": "Boom"},
        {"faction_state": None, "faction_states": [], "faction_pending_states": []},
        {"faction_state": "None", "faction_states": ["None"], "faction_pending_states": []},
        {"faction_state": "OpaqueState", "faction_states": ["OpaqueState"], "faction_pending_states": []},
        {"economy": "OpaqueEconomy", "security": "OpaqueSecurity"},
    ],
)
def test_missing_and_opaque_fields_do_not_add_facts_or_mutate_their_inputs(changes):
    value = candidate(**changes)
    before = deepcopy(value)
    result = sheet._system_fact(value, lang=interface("en")[0], terms_code="fr")
    assert result.key == "system" and result.label == "System"
    assert result.strong is False and result.status_key == result.tone == result.gap_key == ""
    assert value == before
    plain = sheet.plain(result.value)
    if value["population"] is None:
        assert plain.startswith("population ?")
    if value["population"] == 0:
        assert plain.startswith("population 0;")
    if not value.get("controlling_faction") and value.get("faction_state"):
        assert "faction ?: " in plain
    if value.get("faction_state") == "None":
        assert "no state" in plain
    if value.get("faction_state") == "OpaqueState":
        assert terms.term("bgs_state", value["faction_state"], "fr") in plain and "no state" not in plain
    for key in ("economy", "security"):
        if str(value.get(key, "")).startswith("Opaque"):
            family = sheet.economy_family(value[key]) if key == "economy" else "security"
            assert terms.term(family, value[key], "fr") in plain


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_document_opt_in_changes_exactly_the_system_fact(settings, ui_code, client):
    language, _catalogue = interface(ui_code)
    value = candidate()
    data = {"candidate": value, "reference_system": "Opaque Reference"}
    before = deepcopy(data)
    default = sheet.document(data, settings, RULES, NOW)
    explicit = sheet.document(data, settings, RULES, NOW, lang=language, terms_code=client)
    assert default.name == explicit.name and default.status == explicit.status
    assert default.kind == explicit.kind == "sheet"
    assert [entry.key for entry in default.facts] == [entry.key for entry in explicit.facts]
    assert [section.key for section in default.sections] == [section.key for section in explicit.sections]
    mining = [section for section in explicit.sections if section.key == "mining"]
    assert len(mining) == 1
    separator = "; " if ui_code == "en" else " ; "
    expected_mining = sheet.Section(
        "Où miner : anneaux, hotspots, RES",
        [
            ("p", sheet.Gap("Anneaux : inconnus (scan du système sur place, ou `emerit enrich`)", "rings")),
            (
                "p",
                "RES : "
                + separator.join(
                    [
                        "aucun signal ni liste ne l'atteste",
                        "anneau du RES non identifié : le drop depuis la supercroisière l'enregistre",
                    ]
                ),
            ),
        ],
        key="mining",
    )
    assert mining[0] == expected_mining
    assert [
        (kind, type(payload), str(payload), getattr(payload, "key", None), tuple(getattr(payload, "annotations", ())))
        for kind, payload in mining[0].blocks
    ] == [
        (kind, type(payload), str(payload), getattr(payload, "key", None), tuple(getattr(payload, "annotations", ())))
        for kind, payload in expected_mining.blocks
    ]
    score = [section for section in explicit.sections if section.key == "score"]
    assert len(score) == 1
    expected_score = sheet.Section(
        "Score : mérites par heure",
        [("p", "pas de score : système écarté (Opaque exclusion)")],
        key="score",
    )
    assert score[0] == expected_score
    assert [
        (kind, type(payload), str(payload), getattr(payload, "key", None), tuple(getattr(payload, "annotations", ())))
        for kind, payload in score[0].blocks
    ] == [
        (kind, type(payload), str(payload), getattr(payload, "key", None), tuple(getattr(payload, "annotations", ())))
        for kind, payload in expected_score.blocks
    ]
    trials = [section for section in explicit.sections if section.key == "trials"]
    expected_trials = sheet.Section("Tes sessions ici", [("p", sheet.BlockText("aucun", "no_trials"))], key="trials")
    assert trials == [expected_trials]
    payload = trials[0].blocks[0][1]
    assert type(payload) is sheet.BlockText and payload.key == "no_trials" and payload.annotations == ()
    assert [section for section in default.sections if section.key not in {"mining", "score"}] == [
        section for section in explicit.sections if section.key not in {"mining", "score"}
    ]
    mining_keys = {"effect", "rate", "distance", "fortress", "notes"}
    effect_word = terms.term("effect", "undermining", client)
    effect = f"\x0eeffect\x1f{terms.canonical('effect', 'undermining')}\x1f{client}\x1e{effect_word}\x0f"
    expected_facts = [
        sheet.Fact(
            "effect",
            "Powerplay effect" if ui_code == "en" else "Effet",
            (
                "unknown (Powerplay state missing); "
                + effect
                + " penalties SSP / BFP not recorded (Powerplay panel in game, then the form on the Here screen)"
                if ui_code == "en"
                else "inconnue (état Powerplay manquant) ; pénalités de "
                + effect
                + " SSP / BFP non relevées (panneau Powerplay en jeu, puis formulaire de l'écran Ici)"
            ),
            strong=False,
            status_key="",
            tone="",
            gap_key="",
        ),
        sheet.Fact(
            "distance",
            "Distance",
            "unknown (starting point: Opaque Reference)" if ui_code == "en" else "inconnue (départ Opaque Reference)",
            strong=False,
            status_key="",
            tone="",
            gap_key="",
        ),
        sheet.Fact(
            "fortress",
            terms.term("item", "stronghold_carrier", client),
            "unknown, no check on site" if ui_code == "en" else "inconnu, aucune vérification sur place",
            strong=False,
            status_key="",
            tone="",
            gap_key="",
        ),
    ]
    received_facts = [entry for entry in explicit.facts if entry.key in mining_keys]
    assert [entry.key for entry in received_facts] == ["effect", "distance", "fortress"]
    assert received_facts == expected_facts
    assert [(asdict(entry), type(entry.label), type(entry.value)) for entry in received_facts] == [
        (asdict(entry), str, str) for entry in expected_facts
    ]
    assert [entry for entry in default.facts if entry.key not in {"system", *mining_keys}] == [
        entry for entry in explicit.facts if entry.key not in {"system", *mining_keys}
    ]
    assert fact(explicit, "system") == sheet._system_fact(value, lang=language, terms_code=client)
    assert asdict(default) == asdict(sheet.document(data, settings, RULES, NOW, lang=None, terms_code="en"))
    assert data == before


def test_document_keeps_legacy_call_shape_and_only_forwards_explicit_context(monkeypatch, settings):
    observed = []
    real_facts = sheet._facts

    def record(*args, **kwargs):
        observed.append((len(args), dict(kwargs)))
        return real_facts(*args, **kwargs)

    monkeypatch.setattr(sheet, "_facts", record)
    data = {"candidate": candidate()}
    sheet.document(data, settings, RULES, NOW)
    sheet.document(data, settings, RULES, NOW, lang=None, terms_code="en")
    language = interface("en")[0]
    sheet.document(data, settings, RULES, NOW, lang=language, terms_code="fr")
    assert observed == [(6, {}), (6, {}), (6, {"lang": language, "terms_code": "fr"})]


@pytest.mark.parametrize("owner", [candidates.fmt_population, sheet._facts, sheet.document])
def test_new_context_arguments_remain_optional_and_keyword_only(owner):
    parameters = inspect.signature(owner).parameters
    for name in ("lang", "terms_code"):
        if name in parameters:
            assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
            assert parameters[name].default is None
