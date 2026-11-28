"""Explicit Destinations explanations preserve shared owner facts and legacy calls."""

from copy import deepcopy
from datetime import UTC, datetime
from gettext import NullTranslations
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import bgs, candidates, i18n, rank_prose, sheet, terms
from emerit.i18n import Lang
from emerit.msg import Msg

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)


class Catalogue(NullTranslations):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.plurals = []

    def gettext(self, message):
        self.calls.append(message)
        return "UI[" + message + "]"

    def ngettext(self, singular, plural, count):
        self.plurals.append((singular, plural, count))
        return self.gettext(singular if count == 1 else plural)


@pytest.fixture(autouse=True)
def isolated_context():
    root = Path(__file__).resolve().parents[1]
    for module in (bgs, candidates, sheet):
        assert Path(module.__file__).resolve().is_relative_to(root / "src")
    previous = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


@pytest.fixture
def explicit():
    catalogue = Catalogue()
    return Lang("en", catalogue), catalogue


@pytest.mark.parametrize("key", ["recommandable", "à vérifier", "exclu", "NEXT", "foreign", None])
def test_status_keys_keep_opaque_fallback_and_capitalization(key, explicit):
    ui, catalogue = explicit
    original = candidates.status_label(key)
    value = candidates.status_label(key, ui_lang=ui)
    owned = candidates.STATUS_LABELS.get(str(key)) or candidates.VERDICT_LABELS.get(str(key))
    assert value == (f"UI[{owned}]" if owned else str(key or ""))
    assert candidates.status_title(key, ui_lang=ui) == value[:1].upper() + value[1:]
    assert candidates.status_label(key) == original
    assert catalogue.calls == ([owned, owned] if owned else [])


@pytest.mark.parametrize(
    "owner,family,known,unknown",
    [
        (candidates.ring_class_text, "ring_class", "icy", "classe inconnue"),
        (candidates.body_class_text, "body_class", "Rocky body", "classe inconnue"),
        (candidates.effect_text, "effect", "undermining", "effet inconnu"),
    ],
)
@pytest.mark.parametrize("code", ["fr", "en"])
def test_term_fallback_owner_does_not_capture_other_globals(owner, family, known, unknown, code, explicit):
    ui, catalogue = explicit
    terms.install("en" if code == "fr" else "fr")
    assert owner(None, code, ui_lang=ui) == f"UI[{unknown}]"
    assert owner(known, code, short=True, ui_lang=ui) == terms.term(family, known, code, short=True)
    assert owner("foreign-key", code, ui_lang=ui) == terms.term(family, "foreign-key", code)
    assert catalogue.calls == [unknown]
    with rank_prose.structured():
        assert rank_prose.is_owned(owner(None, code))
        assert type(owner(None, code, ui_lang=ui)) is str


@pytest.mark.parametrize(
    "value,missing", [(None, True), ("", True), ("None", False), ("Boom", False), ("foreign", False)]
)
def test_bgs_missing_is_not_the_no_state_fallback(value, missing, explicit):
    ui, catalogue = explicit
    original = bgs.state_label(value, "fr")
    result = bgs.state_label(value, "en", ui_lang=ui)
    if missing:
        assert result == "?" and not catalogue.calls
    elif value == "None":
        assert result == "UI[aucun état]" and catalogue.calls == [bgs.NO_STATE_WORDS]
    else:
        assert result == terms.term("bgs_state", value, "en") and not catalogue.calls
    assert bgs.state_label(value, "fr") == original


@pytest.mark.parametrize("values", [None, [], ["None"], ["Boom", "None", "Boom", "Bust"], ["foreign", None]])
def test_bgs_states_keep_order_dedup_and_structured_defaults(values, explicit):
    ui, catalogue = explicit
    before = deepcopy(values)
    original = bgs.states_label(values, "fr")
    states = [s for s in bgs.bgs_states(values) if s != "None"]
    expected = ", ".join(terms.term("bgs_state", s, "en") for s in states) if states else "UI[aucun état]"
    with rank_prose.structured():
        assert bgs.states_label(values, "en", ui_lang=ui) == expected
        assert rank_prose.is_owned(bgs.states_label([], "fr"))
    assert values == before and bgs.states_label(values, "fr") == original
    assert catalogue.calls == ([] if states else [bgs.NO_STATE_WORDS])


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"pp_activity": "undermining", "bonus": 0.2, "vulnerability": 1.5},
        {"pp_activity": "reinforcement", "bonus": 0},
        {"pp_activity": "reinforcement", "bonus": 0.2, "penalties_apply": False},
        {"pp_activity": "acquisition", "evidence": {"acquisition_source": {"name": "Opaque.FR, Station"}}},
        {"pp_activity": "acquisition"},
        {"frontline_distance_ly": 0.0, "frontline_state": "Stronghold", "frontline_system": "Opaque Front"},
        {"population": 0, "faction_state": "None", "station_state": "Boom", "faction_states": ["Boom", "Bust"]},
        {"ssp": "standard", "bfp": "high", "penalties_observed_at": "2026-09-14T00:00:00Z"},
        {"stale_penalties": {"observed_at": "2026-09-13T00:00:00Z", "state": "Exploited", "ssp": "high"}},
    ],
)
def test_context_source_ui_reproduces_all_existing_branch_choices(changes):
    row = {"pp_activity": "undermining", "controlling_power": "Opaque Power", "population": None, **changes}
    before = deepcopy(row)
    expected = candidates.context_text(row, "fr")
    # The French window localizes percentages while the legacy terminal keeps its original format.
    expected_ui = expected.replace("bonus +20%", "bonus +20 %")
    assert candidates.context_text(row, "fr", ui_lang=i18n.lang("fr")) == expected_ui
    assert candidates.context_text(row, "fr", ui_lang=None) == expected
    assert row == before


def test_context_explicit_shells_use_keys_and_keep_names_opaque(explicit):
    ui, catalogue = explicit
    row = {
        "pp_activity": "undermining",
        "controlling_power": "A. Opaque, Power",
        "vulnerability": 1.5,
        "bonus": 0.2,
        "frontline_distance_ly": 0,
        "frontline_system": "Opaque Front",
        "frontline_state": "Fortified",
        "population": 0,
        "faction_state": "None",
        "faction_states": ["Boom", "Bust"],
        "station_state": "Bust",
        "economy": "Industrial",
        "ssp": "moderate",
        "bfp": "high",
    }
    before = deepcopy(row)
    output = candidates.context_text(row, "en", ui_lang=ui)
    assert "A. Opaque, Power" in output and "Opaque Front" in output
    assert "×1.5" in output and "20%" in output and "population 0" in output
    assert terms.term("effect", "undermining", "en") in output
    assert terms.term("pp_state", "Fortified", "en") in output
    assert terms.term("penalty_level", "moderate", "en") in output
    assert "aucun état" in catalogue.calls
    assert "A. Opaque, Power" not in catalogue.calls and "Opaque Front" not in catalogue.calls
    assert row == before


def test_stale_penalty_mark_hook_and_date_are_preserved(explicit):
    ui, catalogue = explicit
    calls = []

    def mark(family, key, code):
        calls.append((family, key, code))
        return f"marked({family}/{key}/{code})"

    stale = {"observed_at": "2026-09-14T01:00:00Z", "ssp": "moderate", "bfp": "high", "state": "Fortified"}
    value = candidates.stale_penalties_text(stale, "en", mark=mark, ui_lang=ui)
    assert "14 Sep" in value and "marked(pp_state/Fortified/en)" in value
    assert calls == [
        ("penalty_level", "moderate", "en"),
        ("penalty_level", "high", "en"),
        ("pp_state", "Fortified", "en"),
    ]
    assert len(catalogue.calls) == 1


def reference(**changes):
    return {
        "system_factor_max": 1.5,
        "system_factor_max_focused": 1.83,
        "system_factor_max_label": "Opaque en SSP et BFP Standard",
        "evidence": {"rate_reference": {"targets": ["Z. Opaque", "A. Opaque"], "ssp": "standard", "bfp": "high"}},
        **changes,
    }


@pytest.mark.parametrize("code", ["fr", "en"])
def test_rate_reference_consumes_ssp_and_bfp_independently_without_reordering(code, explicit):
    ui, catalogue = explicit
    row = reference()
    before = deepcopy(row)
    value = candidates.rate_reference_text(row, code, ui_lang=ui)
    assert "Z. Opaque, A. Opaque" in value
    assert terms.term("penalty_level", "standard", code) in value
    assert terms.term("penalty_level", "high", code) in value
    assert "×1.50" in value and "×1.83" in value and "Opaque en SSP et BFP Standard" not in value
    assert row == before
    assert not any("Opaque" in template for template in catalogue.calls)


@pytest.mark.parametrize(
    "facts",
    [
        None,
        {},
        {"targets": []},
        {"targets": [], "ssp": "standard"},
        {"targets": "Opaque", "ssp": "standard", "bfp": "high"},
        {"targets": [1], "ssp": "standard", "bfp": "high"},
        {"targets": [" "], "ssp": "standard", "bfp": "high"},
        {"targets": [], "ssp": "unknown", "bfp": "standard"},
        {"targets": [], "ssp": "standard", "bfp": None},
    ],
)
def test_malformed_reference_keeps_the_entire_opaque_legacy_label(facts, explicit):
    ui, catalogue = explicit
    row = reference(evidence={"rate_reference": facts})
    value = candidates.rate_reference_text(row, "en", ui_lang=ui)
    assert "Opaque en SSP et BFP Standard" in value
    assert "puissance non vulnérable" not in catalogue.calls
    assert "{0} en SSP {1} et BFP {2}" not in catalogue.calls
    assert not any(template.startswith("Opaque") for template in catalogue.calls)


def test_empty_reference_targets_is_not_missing_and_zero_is_not_unknown(explicit):
    ui, catalogue = explicit
    row = reference(
        system_factor_max=0,
        system_factor_max_focused=0,
        evidence={"rate_reference": {"targets": [], "ssp": "standard", "bfp": "high"}},
    )
    value = candidates.rate_reference_text(row, "fr", ui_lang=ui)
    assert "×0.00" in value and "puissance non vulnérable" in catalogue.calls
    assert "cible Powerplay" not in value
    assert candidates.rate_reference_text(reference(system_factor_max=None), "fr", ui_lang=ui) is None


@pytest.mark.parametrize("focused,included", [(None, False), (0, False), (1.49, False), (1.5, False), (1.51, True)])
def test_reference_focused_value_keeps_the_strict_comparison(focused, included, explicit):
    ui, _ = explicit
    value = candidates.rate_reference_text(reference(system_factor_max_focused=focused), "en", ui_lang=ui)
    assert ("cible Powerplay" in value) is included


def test_reference_default_suffix_path_is_exact_and_only_owned_nodes_can_render(explicit):
    ui, catalogue = explicit
    row = reference(system_factor_max_focused=None, evidence={})
    assert candidates.rate_reference_text(row, "fr") == "au mieux ×1,50 : Opaque en SSP et BFP standard"
    assert candidates.rate_reference_text(row, "fr", ui_lang=None) == candidates.rate_reference_text(row, "fr")
    with rank_prose.structured():
        owned = rank_prose.text("effet Powerplay inconnu")
    row["system_factor_max_label"] = owned
    assert "UI[effet Powerplay inconnu]" in candidates.rate_reference_text(row, "fr", ui_lang=ui)
    catalogue.calls.clear()
    row["system_factor_max_label"] = Msg("effet Powerplay inconnu")
    assert "effet Powerplay inconnu" in candidates.rate_reference_text(row, "fr", ui_lang=ui)
    assert "effet Powerplay inconnu" not in catalogue.calls


@pytest.mark.parametrize("state", ["Boom", "None"])
@pytest.mark.parametrize("source", ["saut", "amarrage", "other"])
def test_state_price_formats_dates_faction_and_dispatch_remain_received(state, source, explicit):
    ui, catalogue = explicit
    info = {
        "confirmed_at": "2026-09-12T12:20:00-01:00",
        "state": state,
        "states": ["Bust"],
        "source": source,
        "state_at": "2026-09-14T01:00:00Z",
        "faction": "Opaque, Faction",
        "seen_price": 218313.9,
        "price": 197800.9,
        "ratio": 0.1,
    }
    before = deepcopy(info)
    default = candidates.state_price_text(info, NOW)
    french = candidates.state_price_text(info, NOW, ui_lang=i18n.lang("fr"), terms_code="fr")
    assert "Opaque, Faction" in french and "0,10" in french and "218\u202f313" in french and "14/09" in french
    value = candidates.state_price_text(info, NOW, ui_lang=ui, terms_code="en")
    assert "218,313" in value and "197,800" in value and "0.10" in value and "14 Sep" in value
    assert "Opaque, Faction" in value and "Opaque, Faction" not in catalogue.calls
    assert {"saut": "au saut", "amarrage": "à l'amarrage", "other": "disponible"}[source] in catalogue.calls
    assert value == candidates.expected_price_text(info, ui_lang=ui, terms_code="en")
    assert "12/09/2026 13:20 UTC" in french and "14/09/2026 01:00 UTC" in french
    assert "12 Sep 2026 13:20 UTC" in candidates.state_price_text(info, NOW, ui_lang=i18n.lang("en"))
    assert "Si cet état persiste" in french
    assert info == before and candidates.state_price_text(info, NOW) == default


@pytest.mark.parametrize("age,unit", [(None, "h"), (0, "h"), (23.9, "h"), (24, "j"), (47.9, "j")])
def test_price_decay_preserves_hours_day_boundary_and_rounding(age, unit, explicit):
    ui, catalogue = explicit
    info = {"age_hours": age, "seen_price": 218313, "share": 0, "price": 0}
    original = candidates.price_decay_text(info)
    value = candidates.price_decay_text(info, ui_lang=ui, terms_code="en")
    assert "{0} " + unit in catalogue.calls
    assert "218,313" in value and "{0} %" in catalogue.calls and "~0 cr/t" in value
    french = candidates.price_decay_text(info, ui_lang=i18n.lang("fr"))
    assert "0 %" in french and "(mesuré), soit" in french and "218\u202f313" in french
    assert candidates.expected_price_text(info, ui_lang=ui, terms_code="en") == value
    assert candidates.price_decay_text(info) == original


@pytest.mark.parametrize("count", [0, 1, 2])
def test_carrier_activities_keep_rule_selection_exact_and_raw_plural_count(count, explicit):
    ui, catalogue = explicit
    calls = []

    def pays(effect, power):
        calls.append((effect, power))
        return True

    activities = [SimpleNamespace(key=key, pays=pays) for key in ("bounty_hunting", "power_kills")[:count]]
    rules = SimpleNamespace(carrier_proof_activities=lambda: activities)
    original = candidates.carrier_pays_text(rules, "Opaque Power", "en")
    calls.clear()
    value = candidates.carrier_pays_text(rules, "Opaque Power", "en", ui_lang=ui)
    assert calls == [("undermining", "Opaque Power")] * count
    assert ("aucune activité" in value) is (count == 0)
    assert [p[2] for p in catalogue.plurals] == ([] if count == 0 else [count])
    assert candidates.carrier_pays_text(rules, "Opaque Power", "en") == original


@pytest.mark.parametrize(
    "row,evidence,expected",
    [
        ({"status": "exclu", "pp_activity": "reinforcement"}, {}, "système écarté par règle"),
        ({"pp_activity": "reinforcement"}, {"carrier_blocks": ["x"]}, candidates.OWN_CARRIER_TEXT),
        ({"pp_activity": "undermining"}, {}, "sans effet sur le score ici"),
    ],
)
def test_carrier_effect_keeps_exclusion_own_and_no_effect_precedence(row, evidence, expected, explicit):
    ui, _ = explicit
    assert candidates.carrier_effect(row, evidence, object()) == expected
    explicit_expected = (
        ui.tr("le tien, qui ne gêne pas ton {0}").format(terms.inline("effect", "reinforcement", "en"))
        if row.get("status") != "exclu" and row.get("pp_activity") == "reinforcement"
        else f"UI[{expected}]"
    )
    assert candidates.carrier_effect(row, evidence, object(), ui_lang=ui, terms_code="en") == explicit_expected


@pytest.mark.parametrize(
    "state,effect",
    [
        (None, None),
        ("Exploited", "reinforcement"),
        ("Stronghold", "reinforcement"),
        ("Stronghold", "acquisition"),
        ("Stronghold", "undermining"),
    ],
)
def test_carrier_moot_keeps_state_before_effect_and_marking(state, effect, explicit):
    ui, _ = explicit
    row = {"powerplay_state": state, "pp_activity": effect}
    rules = SimpleNamespace(carrier_only_in_stronghold=True)
    before = deepcopy(row)
    default = sheet.carrier_moot_text(row, rules)
    assert sheet.carrier_moot_text(row, rules, lang=i18n.lang("fr"), terms_code="fr") == default
    value = sheet.carrier_moot_text(row, rules, mark=True, lang=ui, terms_code="en")
    assert value.startswith("UI[")
    if state is not None and state != "Stronghold":
        assert sheet.marked_term("pp_state", "Stronghold", "en") in value
    assert row == before and sheet.carrier_moot_text(row, rules) == default


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("marked", [False, True])
def test_security_prefix_and_marked_term_remain_owned(code, marked, explicit):
    ui, catalogue = explicit
    word = terms.term("security", "High", code)
    shown = sheet.marked_term("security", "High", code) if marked else word
    original = sheet.security_text("High", code, mark=marked)
    value = sheet.security_text("High", code, mark=marked, ui_lang=ui)
    assert value == f"UI[Sécurité : {shown}]"
    assert catalogue.calls == ["Sécurité : {0}"]
    assert sheet.security_text("High", code, mark=marked) == original


@pytest.mark.parametrize("ui_code,client", [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")])
@pytest.mark.parametrize("branch", ["outside", "received", "stale", "unread"])
def test_context_penalty_effect_is_a_client_key_in_each_scope_branch(ui_code, client, branch):
    ui = Lang(ui_code, Catalogue())
    i18n.install("en" if ui_code == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    row = {"pp_activity": "reinforcement" if branch == "outside" else "undermining"}
    if branch == "outside":
        row["penalties_apply"] = False
    elif branch == "received":
        row.update(ssp="standard", bfp="high")
    elif branch == "stale":
        row["stale_penalties"] = {"state": "Exploited", "ssp": "high"}
    original = candidates.context_text(row, client)
    value = candidates.context_text(row, client, ui_lang=ui)
    penalty_line = value.rsplit(ui.tr(" ; "), 1)[-1]
    effect = terms.inline("effect", "undermining", client)
    assert effect in penalty_line
    if branch == "outside":
        assert penalty_line == ui.tr("pénalités de {0} : sans objet ici ({1})").format(
            effect, terms.term("effect", "reinforcement", client)
        )
    elif branch == "received":
        assert penalty_line == ui.tr("pénalités de {0} SSP {1} / BFP {2}").format(
            effect, terms.term("penalty_level", "standard", client), terms.term("penalty_level", "high", client)
        )
    elif branch == "stale":
        assert penalty_line == ui.tr("pénalités de {0} : {1}").format(
            effect, candidates.stale_penalties_text(row["stale_penalties"], client, ui_lang=ui)
        )
    else:
        assert penalty_line == ui.tr("pénalités de {0} non relevées").format(effect)
    assert candidates.context_text(row, client) == original


@pytest.mark.parametrize("ui_code,client", [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")])
def test_own_carrier_reinforcement_uses_the_client_effect(ui_code, client):
    ui = Lang(ui_code, Catalogue())
    row = {"pp_activity": "reinforcement"}
    value = candidates.carrier_effect(row, {}, object(), ui_lang=ui, terms_code=client)
    assert value == ui.tr("le tien, qui ne gêne pas ton {0}").format(terms.inline("effect", "reinforcement", client))
    assert candidates.carrier_effect(row, {}, object()) == candidates.OWN_CARRIER_TEXT


@pytest.mark.parametrize("ui_code,client", [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")])
def test_moot_carrier_uses_three_distinct_effect_keys(ui_code, client):
    ui = Lang(ui_code, Catalogue())
    row = {"pp_activity": "reinforcement", "powerplay_state": "Stronghold"}
    rules = SimpleNamespace(carrier_only_in_stronghold=True)
    original = sheet.carrier_moot_text(row, rules)
    value = sheet.carrier_moot_text(row, rules, lang=ui, terms_code=client)
    assert value == ui.tr("sans objet ici : il n'annule que la {0} de tes ennemis, pas ton {1} ni ton {2}").format(
        *(terms.inline("effect", key, client) for key in ("undermining", "reinforcement", "acquisition"))
    )
    assert sheet.carrier_moot_text(row, rules) == original
