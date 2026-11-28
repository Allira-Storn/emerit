"""Captured RES text preserves native note facts and canonical reading contracts."""

from __future__ import annotations

import inspect
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest

from emerit import i18n, terms
from emerit.app import present

NOW = datetime(2026, 9, 14, 20, 0, tzinfo=UTC)
MINING = frozenset({"sell_mined_resources"})


@pytest.fixture(autouse=True)
def isolated_languages():
    """Keep pure tests isolated without replacing parser or codec datetime types."""
    root = Path(__file__).resolve().parents[1]
    assert Path(present.__file__).resolve().is_relative_to(root / "src")
    old_ui, old_terms = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(old_ui)
    terms.install(old_terms)


def note_candidate():
    """Finite pure facts are distinct from a native database or injected guide."""
    return {
        "system_address": 1700,
        "system_name": "Opaque",
        "penalties_apply": True,
        "pp_activity": "undermining",
        "evidence": {
            "sites": [
                {
                    "ring": "Opaque 2 A Ring",
                    "res_class": "res_high",
                    "no_res": False,
                    "sources": [
                        {"kind": "catalog", "material": "osmium"},
                        {"kind": "note", "material": "platinum", "at": "2026-09-14T20:00:00Z"},
                    ],
                },
                {
                    "ring": "Opaque 3 B Ring",
                    "res_class": None,
                    "no_res": True,
                    "sources": [{"kind": "note", "material": "", "at": "2026-09-14T20:00:00Z"}],
                },
            ]
        },
    }


def expected_notes(ui_code, client):
    level = terms.term("site", "res_high", client, short=True)
    commodity = terms.term("commodity", "platinum", client)
    if ui_code == "en":
        return (
            f"your notes: {level} on 2 A Ring, {commodity} hotspot (recorded on 14 Sep); "
            "no RES on 3 B Ring (recorded on 14 Sep)"
        )
    return (
        f"tes notes : {level} sur 2 A Ring, hotspot {commodity} (noté le 14/09) ; "
        "aucun RES sur 3 B Ring (noté le 14/09)"
    )


def test_context_options_are_keyword_only_and_do_not_change_required_inputs():
    for function in (present.res_notes_text, present.readings_state):
        parameters = inspect.signature(function).parameters
        for name in ("lang", "terms_code"):
            assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
            assert parameters[name].default is None
    parameters = inspect.signature(present.readings_state).parameters
    assert list(parameters) == ["c", "in_system", "activities", "now", "lang", "terms_code"]
    assert all(parameters[name].default is inspect.Parameter.empty for name in ("in_system", "activities", "now"))


@pytest.mark.parametrize("client", ["fr", "en"])
def test_canonical_notes_packet_and_call_shape_ignore_client_option(client, monkeypatch):
    candidate = note_candidate()
    before = deepcopy(candidate)
    terms.install(client)
    expected = expected_notes("fr", client)
    assert present.res_notes_text(candidate) == expected
    assert present.res_notes_text(candidate, lang=None, terms_code="unreceived-client") == expected
    real = present.res_notes_text
    calls = []

    def observed(*args, **kwargs):
        calls.append((len(args), kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(present, "res_notes_text", observed)
    found = present.readings_state(candidate, in_system=True, activities=MINING, now=NOW, terms_code="en")
    assert calls == [(1, {})]
    assert found == {
        "penalties_offered": True,
        "penalties_entered": False,
        "penalties_stale": False,
        "urgent": True,
        "res_offered": True,
        "res_text": expected,
        "summary": "Pénalités de déstabilisation : non relevées : lis le panneau Powerplay du système en jeu"
        " · Site d'extraction : " + expected,
    }
    assert candidate == before


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_captured_notes_and_two_reading_restitutions_ignore_opposite_globals(ui_code, client):
    language = i18n.lang(ui_code)
    i18n.install("en" if ui_code == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    globals_before = i18n.current(), terms.current()
    candidate = note_candidate()
    before = deepcopy(candidate)
    canonical = present.readings_state(candidate, in_system=False, activities=MINING, now=NOW)
    expected = expected_notes(ui_code, client)
    label = ("Extraction site: " if ui_code == "en" else "Site d'extraction : ") + expected
    notes = present.res_notes_text(candidate, lang=language, terms_code=client)
    found = present.readings_state(
        candidate, in_system=False, activities=MINING, now=NOW, lang=language, terms_code=client
    )
    assert notes == found["res_text"] == expected
    assert found["res_label"] == label and type(found["res_label"]) is str
    received_info = (
        "not noted: read the system's Powerplay panel in game"
        if ui_code == "en"
        else "non relevées : lis le panneau Powerplay du système en jeu"
    )
    effect = terms.term("effect", "undermining", client)
    received_prefix = (
        f"{effect} penalties: {received_info}" if ui_code == "en" else f"Pénalités de {effect} : {received_info}"
    )
    assert found["summary"] == received_prefix + " · " + label
    # The legacy packet retains its opposite global UI; it is not the captured prefix oracle.
    canonical_prefix = (
        "Undermining penalties: not noted: read the system's Powerplay panel in game"
        if ui_code == "fr"
        else "Pénalités de déstabilisation : non relevées : lis le panneau Powerplay du système en jeu"
    )
    assert canonical["summary"].rsplit(" · ", 1)[0] == canonical_prefix
    assert {key: value for key, value in found.items() if key not in {"res_text", "summary", "res_label"}} == {
        key: value for key, value in canonical.items() if key not in {"res_text", "summary"}
    }
    assert candidate == before and (i18n.current(), terms.current()) == globals_before


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_explicit_language_supplies_the_missing_client_code(ui_code):
    language = i18n.lang(ui_code)
    terms.install("en" if ui_code == "fr" else "fr")
    candidate = note_candidate()
    assert present.res_notes_text(candidate, lang=language) == expected_notes(ui_code, ui_code)
    assert present.readings_state(
        candidate, in_system=False, activities=MINING, now=NOW, lang=language
    ) == present.readings_state(
        candidate, in_system=False, activities=MINING, now=NOW, lang=language, terms_code=ui_code
    )


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("kind", [None, "drop", "catalog"])
def test_no_manual_note_is_distinct_from_an_explicit_no_res(ui_code, kind):
    candidate = note_candidate()
    candidate["evidence"]["sites"] = (
        []
        if kind is None
        else [
            {
                "ring": "Opaque 2 A Ring",
                "res_class": "res_high",
                "sources": [{"kind": kind, "at": "2026-09-14T20:00:00Z"}],
            }
        ]
    )
    expected = (
        "no notes; a drop already records the ring and RES level"
        if ui_code == "en"
        else "aucune note ; un drop enregistre déjà l'anneau et le niveau du RES"
    )
    assert present.res_notes_text(candidate, lang=i18n.lang(ui_code), terms_code="fr") == expected
    assert present.res_notes_text(None, lang=i18n.lang(ui_code), terms_code="fr") == expected


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("level", [None, 0, "unreceived-site-key"])
def test_unknown_level_keeps_the_owner_fallback_not_no_res(ui_code, level):
    candidate = note_candidate()
    site = candidate["evidence"]["sites"][0]
    site["res_class"] = level
    candidate["evidence"]["sites"] = [site]
    expected_level = "?" if level in (None, 0) else terms.term("site", level, "fr", short=True)
    found = present.res_notes_text(candidate, lang=i18n.lang(ui_code), terms_code="fr")
    assert found.startswith(("your notes: " if ui_code == "en" else "tes notes : ") + expected_level)
    assert "no RES" not in found and "aucun RES" not in found
    assert site["res_class"] == level and site["no_res"] is False


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize(
    "stamp, french, english", [(None, "?", "?"), ("not-a-date", "?", "?"), ("2026-06-03T23:59:00Z", "03/06", "3 Jun")]
)
def test_note_dates_keep_the_received_day_or_unknown(ui_code, stamp, french, english):
    candidate = note_candidate()
    site = candidate["evidence"]["sites"][0]
    site["sources"][-1]["at"] = stamp
    candidate["evidence"]["sites"] = [site]
    found = present.res_notes_text(candidate, lang=i18n.lang(ui_code), terms_code="fr")
    assert found.endswith(f"(recorded on {english})" if ui_code == "en" else f"(noté le {french})")
    assert site["sources"][-1]["at"] == stamp


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_site_order_first_noted_hotspot_and_last_source_date_stay_received(ui_code):
    candidate = note_candidate()
    sites = candidate["evidence"]["sites"]
    sites[0]["sources"].append({"kind": "note", "material": "tritium", "at": "2026-09-13T20:00:00Z"})
    sites.reverse()
    before = deepcopy(candidate)
    found = present.res_notes_text(candidate, lang=i18n.lang(ui_code), terms_code="fr")
    assert found.index("3 B Ring") < found.index("2 A Ring")
    assert found.endswith("(recorded on 13 Sep)" if ui_code == "en" else "(noté le 13/09)")
    assert terms.term("commodity", "platinum", "fr") in found
    assert terms.term("commodity", "tritium", "fr") not in found
    assert candidate == before


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("availability", ["unknown_rings", "unselected_activity"])
def test_availability_uses_the_same_captured_label_and_preserves_offered_rules(ui_code, availability):
    candidate = note_candidate()
    activities = MINING
    if availability == "unknown_rings":
        candidate["evidence"] = {}
        expected = (
            "rings unknown: a note will be possible after a scan"
            if ui_code == "en"
            else "anneaux inconnus : la note sera possible après un scan"
        )
    else:
        activities = frozenset({"power_kills"})
        expected = (
            "not applicable: neither mining nor bounty hunting is checked"
            if ui_code == "en"
            else "sans objet : ni le minage ni la chasse aux primes ne sont cochés"
        )
    i18n.install("en" if ui_code == "fr" else "fr")
    found = present.readings_state(
        candidate, in_system=False, activities=activities, now=NOW, lang=i18n.lang(ui_code), terms_code="fr"
    )
    assert found["res_offered"] is False and found["res_text"] == expected
    assert found["res_label"] == ("Extraction site: " if ui_code == "en" else "Site d'extraction : ") + expected
    assert found["summary"].endswith(" · " + found["res_label"])


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize(
    "inside, changes",
    [
        (True, {}),
        (False, {"ssp": "standard"}),
        (
            True,
            {
                "stale_penalties": {
                    "observed_at": "2026-09-13T20:00:00Z",
                    "ssp": "standard",
                    "bfp": "high",
                    "state": "Exploited",
                }
            },
        ),
        (True, {"penalties_apply": False, "pp_activity": "reinforcement"}),
    ],
)
def test_penalty_text_flags_and_urgency_are_exactly_outside_this_opt_in(ui_code, inside, changes):
    candidate = {**note_candidate(), **changes}
    before = deepcopy(candidate)
    i18n.install("en" if ui_code == "fr" else "fr")
    canonical = present.readings_state(candidate, in_system=inside, activities=MINING, now=NOW)
    found = present.readings_state(
        candidate, in_system=inside, activities=MINING, now=NOW, lang=i18n.lang(ui_code), terms_code=ui_code
    )
    # The historical test name now excludes only flags and rules from this text opt-in.
    language = i18n.lang(ui_code)
    info = present.penalties_info_text(candidate, NOW, lang=language, terms_code=ui_code)
    expected = (
        language.tr("Pénalités de {0} : {1}").format(present.effect_word("undermining", terms_code=ui_code), info)
        if found["penalties_offered"]
        else info
    )
    assert found["summary"].rsplit(" · ", 1)[0] == expected
    assert found["summary"].rsplit(" · ", 1)[0] != canonical["summary"].rsplit(" · ", 1)[0]
    for key in ("penalties_offered", "penalties_entered", "penalties_stale", "urgent", "res_offered"):
        assert found[key] == canonical[key]
    assert candidate == before
