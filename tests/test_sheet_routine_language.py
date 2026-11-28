"""Owned routine shells preserve canonical data, native selection and independent client terms."""

from __future__ import annotations

import inspect
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from emerit import candidates, collector, i18n, powerplay, rank_prose, sheet, terms
from emerit.msg import Arg
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_candidates import NOW, RULES, _market, _ring, _site, _station, _system
from tests.test_trials import journey


@pytest.fixture(autouse=True)
def isolated_context(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    assert Path(sheet.__file__).resolve().is_relative_to(root / "src")
    assert Path(candidates.__file__).resolve().is_relative_to(root / "src")
    old_ui, old_terms = i18n.current(), terms.current()
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setattr(powerplay, "now_iso", lambda: NOW.isoformat())
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(old_ui)
    terms.install(old_terms)


def routine_data():
    """Finite pure inputs exercise task contracts without deriving observations."""
    return {
        "candidate": {
            "system_address": 1700,
            "system_name": "Opaque System",
            "status": "à vérifier",
            "site_kind": "ring",
            "best_commodity": "platinum",
            "best_station": "Opaque <Port>",
            "evidence": {
                "drop_advice": "opaque viser Conseil <Raw>",
                "alternatives": [{"commodity": "platinum", "site": "Opaque System 2 A Ring"}],
            },
        },
        "trials": {"merits_per_ton": None},
    }


def ground_candidate():
    result = routine_data()["candidate"]
    result["site_kind"] = "body"
    result["evidence"]["alternatives"] = [
        {"commodity": "osmium", "method": "planetary", "body": {"name": "Wrong ore"}},
        {"commodity": "platinum", "method": "laser", "body": {"name": "Wrong method"}},
        {"commodity": "platinum", "method": "planetary", "body": {"name": "Opaque Support A 1"}},
    ]
    return result


@pytest.mark.parametrize("code", ["fr", "en"])
def test_canonical_defaults_ignore_the_transient_node_and_preserve_call_shape(code, monkeypatch):
    data = routine_data()
    before = deepcopy(data)
    terms.install(code)
    canonical = sheet.routine_items(data, RULES)
    observed = []
    real = sheet.routine_items

    def recorded(*args, **kwargs):
        observed.append((len(args), kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(sheet, "routine_items", recorded)
    c = data["candidate"]
    default = sheet._todo_section(data, c, c["evidence"], RULES)
    ignored = sheet._todo_section(data, c, c["evidence"], RULES, terms_code="fr", routine_drop_advice=object())
    assert default == ignored and observed == [(2, {}), (2, {})]
    assert real(data, RULES, lang=None, terms_code="fr", routine_drop_advice=object()) == canonical
    assert [key for key, _text in canonical] == ["honk", "drop", "prospect", "sell", "res_note"]
    assert data == before


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_routine_and_ground_use_captured_ui_and_client_under_opposite_globals(ui_code, client):
    language = i18n.lang(ui_code)
    i18n.install("en" if ui_code == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    context = i18n.current(), terms.current()
    data = routine_data()
    original = deepcopy(data)
    found = dict(sheet.routine_items(data, RULES, lang=language, terms_code=client))
    marked = sheet.marked_term("commodity", "platinum", client)
    assert found["prospect"] == (
        f"prospect and record the {marked} content" if ui_code == "en" else f"prospecter et noter la teneur en {marked}"
    )
    assert found["drop"].endswith(original["candidate"]["evidence"]["drop_advice"])
    assert original["candidate"]["best_station"] in found["sell"]
    assert str(RULES.verification.carrier_absence_min_dwell_seconds // 60) in found["honk"]
    body = ground_candidate()
    result = sheet.ground_task(body, lang=language, terms_code=client)
    assert marked in result and "Opaque Support A 1" in result
    assert ("use the Rhino" if ui_code == "en" else "repérer au Rhino") in result
    assert language.tr("Au sol") in result
    assert sheet.TERM_OPEN in result and sheet.TERM_OPEN not in sheet.plain(result)
    assert data == original and (i18n.current(), terms.current()) == context


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_missing_client_option_uses_the_explicit_language_not_ambient(ui_code):
    terms.install("en" if ui_code == "fr" else "fr")
    language = i18n.lang(ui_code)
    data = routine_data()
    assert sheet.routine_items(data, RULES, lang=language) == sheet.routine_items(
        data, RULES, lang=language, terms_code=ui_code
    )
    assert sheet.ground_task(ground_candidate(), lang=language) == sheet.ground_task(
        ground_candidate(), lang=language, terms_code=ui_code
    )


@pytest.mark.parametrize("measured", [None, 0, 1.25])
def test_sale_unknown_is_distinct_from_a_zero_measurement(measured):
    data = routine_data()
    data["trials"]["merits_per_ton"] = measured
    for language in (None, i18n.lang("en")):
        keys = dict(sheet.routine_items(data, RULES, lang=language, terms_code="fr"))
        assert ("sell" in keys) is (measured is None)


@pytest.mark.parametrize("proof", [{"refined": {"platinum": 1}}, {"noted": ["platinum"]}])
def test_observed_ground_ore_removes_the_task_in_every_presentation(proof):
    value = ground_candidate()
    value["evidence"]["alternatives"][-1]["body"].update(proof)
    before = deepcopy(value)
    for language in (None, i18n.lang("fr"), i18n.lang("en")):
        assert sheet.ground_task(value, lang=language, terms_code="fr") is None
        keys = dict(sheet.routine_items({"candidate": value}, RULES, lang=language, terms_code="fr"))
        assert not {"ground", "prospect", "drop", "res_note"} & keys.keys()
    assert value == before


@pytest.mark.parametrize("case", ["carrier", "drop", "prospect", "res_note", "excluded"])
def test_existing_task_suppressions_do_not_depend_on_language(case):
    data = routine_data()
    c = data["candidate"]
    removed = {"carrier": "honk", "drop": "drop", "prospect": "prospect", "res_note": "res_note"}
    if case == "carrier":
        c["carrier_status"] = "absent"
    elif case == "drop":
        c["res_source"] = "drop"
    elif case == "prospect":
        c["evidence"]["prospecting"] = {candidates.ring_key("Opaque System 2 A Ring", "Opaque System"): {"count": 1}}
    elif case == "res_note":
        c["evidence"]["overlaps"] = [{"ring": "Opaque System 2 A Ring"}]
    else:
        c["status"] = "exclu"
        c["evidence"]["exclusion"] = "opaque exclusion"
    for language in (None, i18n.lang("en")):
        result = dict(sheet.routine_items(data, RULES, lang=language, terms_code="fr"))
        assert not result if case == "excluded" else removed[case] not in result


def test_unknown_names_and_zero_ground_proof_keep_their_native_meaning():
    data = routine_data()
    data["candidate"].update(best_commodity=None, best_station=None)
    data["candidate"]["evidence"]["drop_advice"] = None
    found = dict(sheet.routine_items(data, RULES, lang=i18n.lang("en"), terms_code="fr"))
    assert found["prospect"] == "prospect and record the content of the target commodity"
    assert found["sell"].startswith("sell at the selected station;")
    assert "the drop records its level and ring" in found["drop"]
    body = ground_candidate()
    body["evidence"]["alternatives"][-1]["body"] = {"refined": {"platinum": 0}}
    assert "the selected body" in sheet.ground_task(body, lang=i18n.lang("en"), terms_code="fr")
    assert sheet.ground_task(routine_data()["candidate"], lang=i18n.lang("en")) is None


class ForeignArgument(Arg):
    def render(self, _language, _code):
        raise AssertionError("Unowned argument hook must not run")


@pytest.mark.parametrize("unowned", [None, "rejoindre opaque FR", ForeignArgument(), object()])
def test_unowned_transient_arguments_do_not_replace_received_opaque_advice(unowned):
    data = routine_data()
    before = deepcopy(data)
    actual = dict(sheet.routine_items(data, RULES, lang=i18n.lang("en"), terms_code="fr", routine_drop_advice=unowned))
    assert actual["drop"] == "drop into the RES from supercruise: opaque viser Conseil <Raw>"
    assert data == before


def test_todo_translates_only_its_owned_shells_and_preserves_source_checks():
    data = routine_data()
    c = data["candidate"]
    c["checklist"] = ["Opaque prospecter et noter FR", "Opaque <second>"]
    c["evidence"]["verified"] = ["Opaque vérifié FR", "Opaque <verified>"]
    before = deepcopy(data)
    result = sheet._todo_section(data, c, c["evidence"], RULES, lang=i18n.lang("en"), terms_code="fr")
    assert result.key == "todo" and result.title == "To do on site"
    assert result.blocks[0] == ("strong", "To clear “to check on site”:")
    assert result.blocks[1] == ("checks", c["checklist"])
    assert result.blocks[2] == ("p", "Routine:")
    assert result.blocks[-1] == ("note", "Verified by you: Opaque vérifié FR; Opaque <verified>")
    assert data == before


@pytest.mark.parametrize("excluded", [False, True])
def test_empty_and_excluded_todo_sections_keep_distinct_owned_states(excluded):
    c = ground_candidate()
    c["carrier_status"] = "absent"
    c["evidence"]["alternatives"][-1]["body"]["noted"] = ["platinum"]
    data = {"candidate": c, "trials": {"merits_per_ton": 0}}
    if excluded:
        c["status"] = "exclu"
        c["evidence"]["exclusion"] = "Opaque système écarté <reason>"
    before = deepcopy(data)
    section = sheet._todo_section(data, c, c["evidence"], RULES, lang=i18n.lang("en"), terms_code="fr")
    assert section.key == "todo"
    assert section.blocks == [
        (
            "p",
            "nothing to do here for merits: system excluded (Opaque système écarté <reason>)"
            if excluded
            else "nothing: everything is verified",
        )
    ]
    assert data == before


@pytest.fixture
def native_plan(settings):
    settings = replace(settings, reference_system="Home")
    settings.journal_dir.mkdir(parents=True, exist_ok=True)
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", deepcopy(journey()[:3]))
    assert collector.run_backfill(settings) == 0
    connection = db.connect(settings.db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        _system(connection, 1700, "Twin", "Zemina Torval", "Exploited", x=30.0)
        _ring(connection, 1700, "Twin", 5, "Twin 2", [("Twin 2 A Ring", "eRingClass_Metalic")])
        _site(connection, 1700, "Twin", "2 A Ring", "High")
        repo.upsert_ring_signals(
            connection, 1700, "Twin", 6, "Twin 2 A Ring", {"platinum": 1}, "2026-09-14T16:00:00Z", "eddn"
        )
        _station(connection, 17001, 1700, "Twin Port", "L")
        _market(connection, 17001, "platinum", 200000, 3000, 2)
        connection.execute("COMMIT")
        assert all(
            connection.execute(f"SELECT count(*) FROM {table} WHERE system_address = 1700").fetchone()[0] == 0
            for table in ("system_visits", "mining_sessions", "sales")
        )
        with terms.using("fr"):
            evaluated = candidates.evaluate_one_messages(connection, 1700, "Twin", settings, RULES, now=NOW)
        node = evaluated.evidence["drop_advice"]
        assert rank_prose.is_owned(node) and isinstance(node, Arg) and type(node).__name__ == "_Joined"
        canonical = candidates.canonical_candidate(evaluated, "fr")
        assert type(canonical.evidence["drop_advice"]) is str
        data = sheet.build(connection, canonical, NOW, settings=settings, rules=RULES)
        yield data, node, settings
    finally:
        connection.close()


def test_native_joined_advice_survives_only_the_explicit_document_transport(native_plan):
    data, node, settings = native_plan
    before = deepcopy(data)
    language = i18n.lang("en")
    context = rank_prose.RankProseContext(language, "fr")
    canonical = sheet.document(data, settings, RULES, NOW)
    fallback = sheet.document(data, settings, RULES, NOW, lang=language, terms_code="fr")
    shown = sheet.document(data, settings, RULES, NOW, lang=language, terms_code="fr", routine_drop_advice=node)

    def todo_checks(document):
        section = next(section for section in document.sections if section.key == "todo")
        return next(value for key, value in section.blocks if key == "checks")

    expected = "drop into the RES from supercruise: " + rank_prose.render(node, context)
    assert expected in todo_checks(shown) and expected not in todo_checks(fallback)
    assert any(data["candidate"]["evidence"]["drop_advice"] in line for line in todo_checks(fallback))
    assert (
        sheet.marked_term("commodity", "platinum", "fr")
        in dict(sheet.routine_items(data, RULES, lang=language, terms_code="fr", routine_drop_advice=node))["prospect"]
    )
    assert asdict(canonical) == asdict(sheet.document(data, settings, RULES, NOW, routine_drop_advice=node))
    assert [section for section in shown.sections if section.key != "todo"] == [
        section for section in fallback.sections if section.key != "todo"
    ]
    assert data == before


@pytest.mark.parametrize("owner", [sheet.ground_task, sheet.routine_items, sheet._todo_section, sheet.document])
def test_context_and_transient_options_are_additive_keyword_only(owner):
    parameters = inspect.signature(owner).parameters
    for name in ("lang", "terms_code", "routine_drop_advice"):
        if name in parameters:
            assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY and parameters[name].default is None
