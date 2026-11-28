# SPDX-License-Identifier: GPL-3.0-or-later
"""Whole activity comparisons retain their owners and captured display context."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import candidates, i18n, rank_prose, sheet, terms
from emerit.app import present
from emerit.app.system_sheet import SystemSheet
from tests.test_candidates import RULES
from tests.test_here_screen import _candidate

CONTEXTS = [(ui, client) for ui in ("fr", "en") for client in ("fr", "en")]
MINING = "sell_mined_resources"
TRANSPORT = "transport_power_commodities"
FLOOD = "flood_markets"
COMBINED = "transport_flood_loop"
CANONICAL_NOTE = {
    "fr": "Le verdict du bandeau et le rendement estimé ici sont ceux de la première ligne cochée. Les activités non"
    " cochées sont là pour dire ce qu'elles vaudraient : coche-les dans « Ce que j'évalue » de l'écran"
    " Destinations pour qu'elles comptent.",
    "en": "The first ticked row determines the banner verdict and the estimated yield here. Unticked activities show"
    " what they could yield: tick them in “What I evaluate” on the Destinations screen to include them.",
}
OBSERVED_NOTE = {
    "fr": "Le conseil pour ce système et son rendement estimé suivent la première ligne cochée. Les activités non"
    " cochées sont des estimations : coche-les dans « Ce que j’évalue » de l’écran Destinations pour qu’elles comptent.",
    "en": "The first ticked row determines the advice for this system and its estimated yield. Estimates are shown"
    " for unticked activities: tick them in “What I evaluate” on the Destinations screen to include them.",
}
LOCAL_NOTE = {
    "fr": "Dans le tableau d'évaluation ci-dessus, la première ligne cochée donne le verdict du bandeau. Les autres"
    " activités de ce tableau suivent « Ce que j'évalue » de l'écran Destinations.",
    "en": "In the evaluation table above, the first ticked row determines the banner verdict. The other activities"
    " in this table follow “What I evaluate” on the Destinations screen.",
}


@pytest.fixture(autouse=True)
def restore_languages_and_check_imports():
    root = Path(__file__).resolve().parents[1] / "src"
    assert Path(present.__file__).resolve().is_relative_to(root)
    assert Path(candidates.__file__).resolve().is_relative_to(root)
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def captured(ui, client):
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    return i18n.lang(ui, strict=True)


def mark(key, client, *, short=False):
    """Receive the existing marker protocol independently of its compositor."""
    word = terms.term("activity", key, client, short=short)
    canonical = terms.canonical("activity", key)
    if canonical is None:
        return word
    code = client + (sheet.SHORT_FLAG if short else "")
    return f"\x0eactivity\x1f{canonical}\x1f{code}\x1e{word}\x0f"


def received():
    return _candidate(
        chosen_activities=[MINING, TRANSPORT],
        activity_scores=[
            {"key": TRANSPORT, "label": "Stored transport", "merits_per_hour": None, "detail": "Unknown rate"},
            {"key": "opaque-zero", "label": "Opaque & <zero>", "merits_per_hour": 0, "confidence": 0},
            {
                "key": MINING,
                "label": "Stored mining",
                "merits_per_hour": 1234.5,
                "confidence": "B",
                "detail": "Source A",
            },
            {
                "key": COMBINED,
                "label": "Stored combined",
                "parts": [TRANSPORT, FLOOD],
                "merits_per_hour": 3200.2,
                "confidence": "C",
                "detail": "Source B",
            },
            {"key": "opaque-tie", "label": "Stable tie", "merits_per_hour": 0, "confidence": False},
            {"key": "opaque-unknown", "merits_per_hour": None, "detail": "Opaque last"},
        ],
    )


def expected_table(ui, client):
    unchecked = " (non cochée)" if ui == "fr" else " (unchecked)"
    missing = (
        f" (coche aussi {mark(FLOOD, client, short=True)})"
        if ui == "fr"
        else f" (check {mark(FLOOD, client, short=True)} too)"
    )
    return sheet.Table(
        ("Activité", "Mérites/h", "Conf.", "D'où vient le chiffre")
        if ui == "fr"
        else ("Activity", "Merits/h", "Conf.", "Where the figure comes from"),
        [
            [mark(MINING, client), "1\u202f234", "B", "Source A"],
            [mark(TRANSPORT, client), "-", "-", "Unknown rate"],
            [mark(COMBINED, client) + missing, "3\u202f200", "C", "Source B"],
            ["Opaque & <zero>" + unchecked, "0", "-", ""],
            ["Stable tie" + unchecked, "0", "-", ""],
            ["opaque-unknown" + unchecked, "-", "-", "Opaque last"],
        ],
        numeric=frozenset({1}),
        strong=frozenset({0}),
    )


def title(ui, automatic=False):
    if automatic:
        return "Activités ici" if ui == "fr" else "Activities here"
    return "Activités ici, par mérites/h" if ui == "fr" else "Activities here, by merits/h"


def expected_local_blocks(ui, kind):
    if ui == "fr":
        strong = (
            "Évaluations locales et repères personnels — hors classement"
            if kind == "evaluation"
            else "Repères personnels — hors classement"
        )
        columns = (
            ("Activité", "Estimation", "Nature et effort", "Conditions et origine du chiffre")
            if kind == "evaluation"
            else ("Activité", "Repère (mérites/h)", "Confiance", "Conditions et origine du chiffre")
        )
        note = "Les repères personnels restent locaux : ils ne changent pas le classement ni le bandeau."
    else:
        strong = (
            "Local evaluations and personal references — outside the ranking"
            if kind == "evaluation"
            else "Personal references — outside the ranking"
        )
        columns = (
            ("Activity", "Estimate", "Type and effort", "Conditions and source of the figure")
            if kind == "evaluation"
            else ("Activity", "Reference (merits/h)", "Confidence", "Conditions and source of the figure")
        )
        note = "Personal references stay local: they do not affect the ranking or the banner."
    return [
        ("strong", strong),
        (
            "table",
            sheet.Table(
                columns,
                [["Opaque local", "Local rate", "Local kind", "Local source"]],
                numeric=frozenset({1}),
                strong=frozenset({0}),
                key="local_activities",
            ),
        ),
        ("note", note),
    ]


def opaque_local_rows(monkeypatch):
    calls = []

    def rows(local, **kwargs):
        calls.append((local, kwargs))
        return [["Opaque local", "Local rate", "Local kind", "Local source"]]

    monkeypatch.setattr(present.local_activity_present, "rows", rows)
    return calls


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("kind", ["none", "reference", "evaluation"])
@pytest.mark.parametrize("observed", [False, True])
def test_complete_canonical_table_notes_and_strict_local_complement(monkeypatch, ui, client, kind, observed):
    language = captured(ui, client)
    row = received()
    local = [{"opaque": "reference"}] if kind == "reference" else []
    evaluations = [{"automatic": None}] if kind == "evaluation" else []
    calls = opaque_local_rows(monkeypatch)
    before = deepcopy((row, local, evaluations))
    canonical = present.activities_section(row, local=local, evaluations=evaluations, observed=observed)
    shown = present.activities_section(
        row, local=local, evaluations=evaluations, observed=observed, lang=language, terms_code=client
    )
    blocks = expected_local_blocks(ui, kind) if kind != "none" else []
    if local:
        blocks.append(("strong", "Évaluation des destinations" if ui == "fr" else "Destination evaluation"))
    blocks.extend(
        [
            ("table", expected_table(ui, client)),
            ("note", OBSERVED_NOTE[ui] if observed else LOCAL_NOTE[ui] if local else CANONICAL_NOTE[ui]),
        ]
    )
    assert shown == sheet.Section(title(ui, automatic=bool(evaluations)), blocks, key="activities")
    if kind != "none":
        global_ui = "en" if ui == "fr" else "fr"
        assert canonical.blocks[:3] == expected_local_blocks(global_ui, kind)
        assert shown.blocks[:3] == expected_local_blocks(ui, kind)
        assert calls == [
            (local, {"evaluations": evaluations, "lang": None, "terms_code": None}),
            (local, {"evaluations": evaluations, "lang": language, "terms_code": client}),
        ]
    else:
        assert calls == []
    assert (row, local, evaluations) == before
    assert i18n.current() != ui and terms.current() != client
    html = sheet.render_html_doc(sheet.Document("", "", [], [shown]), lang=language)
    assert "Opaque &amp; &lt;zero&gt;" in html and "\x0e" not in html


@pytest.mark.parametrize("global_ui", ["fr", "en"])
@pytest.mark.parametrize("chosen", [None, []])
def test_legacy_empty_choice_keeps_all_rows_and_exact_terms_only_inertness(global_ui, chosen):
    i18n.install(global_ui)
    terms.install("fr")
    row = received()
    row["chosen_activities"] = chosen
    result = present.activities_section(row)
    assert result == present.activities_section(row, terms_code="en")
    assert result == sheet.Section(
        "Activités ici, par mérites/h",
        [
            (
                "table",
                sheet.Table(
                    ("Activité", "Mérites/h", "Conf.", "D'où vient le chiffre"),
                    [
                        ["Stored combined", "3\u202f200", "C", "Source B"],
                        ["Stored mining", "1\u202f234", "B", "Source A"],
                        ["Opaque & <zero>", "0", "-", ""],
                        ["Stable tie", "0", "-", ""],
                        ["Stored transport", "-", "-", "Unknown rate"],
                        ["opaque-unknown", "-", "-", "Opaque last"],
                    ],
                    numeric=frozenset({1}),
                    strong=frozenset({0}),
                ),
            ),
            ("note", CANONICAL_NOTE["fr"]),
        ],
        key="activities",
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_owned_detail_and_stored_role_are_received_before_conversion(monkeypatch, ui, client):
    language = captured(ui, client)
    with rank_prose.structured():
        owned = rank_prose.text("pas de score")
    role = {
        "role": "laser_mining",
        "mode": "custom",
        "fields": {"useful_capacity": {"value": 80}, "pad": {"value": "L"}, "model": {"value": "OpaqueShip"}},
    }
    score = {"key": MINING, "label": "Stored", "detail": owned, "role_context": role}
    before = deepcopy(score)
    actual = present.activities_section({"activity_scores": [score]}, lang=language, terms_code=client)
    expected = (
        "no score Configuration used for this calculation: Ring mining · Declared configuration · OpaqueShip · 80 t · pad L."
        if ui == "en"
        else "pas de score Configuration du calcul : Minage en anneau · Configuration déclarée · OpaqueShip · 80 t · pad L."
    )
    assert actual == sheet.Section(
        title(ui),
        [
            (
                "table",
                sheet.Table(
                    expected_table(ui, client).columns,
                    [[mark(MINING, client), "-", "-", expected]],
                    numeric=frozenset({1}),
                    strong=frozenset({0}),
                ),
            ),
            ("note", CANONICAL_NOTE[ui]),
        ],
        key="activities",
    )
    assert score == before and rank_prose.is_owned(score["detail"])


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_tick_existing_api_and_new_callback_keep_distinct_client_fallbacks(ui, client):
    language = captured(ui, client)
    combined = {"key": COMBINED, "parts": [TRANSPORT, FLOOD]}
    # Existing terms_code-only still acts, while Lang-only keeps the global client.
    assert candidates.tick_suffix(combined, [TRANSPORT], terms_code=client) == (
        f" (check {terms.term('activity', FLOOD, client, short=True)} too)"
        if ui == "fr"
        else f" (coche aussi {terms.term('activity', FLOOD, client, short=True)})"
    )
    assert candidates.tick_suffix(combined, [TRANSPORT], lang=language) == (
        f" (coche aussi {terms.term('activity', FLOOD, short=True)})"
        if ui == "fr"
        else f" (check {terms.term('activity', FLOOD, short=True)} too)"
    )

    def forbidden(_key):
        pytest.fail("Callback must be ignored without an explicit Lang")

    assert candidates.tick_suffix(combined, [TRANSPORT], terms_code=client, part_text=forbidden) == (
        candidates.tick_suffix(combined, [TRANSPORT], terms_code=client)
    )
    calls = []

    def name(key):
        calls.append(key)
        return f"Name({key})"

    combined["parts"] = [TRANSPORT, FLOOD, FLOOD, 91]
    assert candidates.tick_suffix(combined, [TRANSPORT], lang=language, part_text=name) == (
        " (coche aussi Name(flood_markets), Name(flood_markets) et Name(91))"
        if ui == "fr"
        else " (check Name(flood_markets), Name(flood_markets) and Name(91) too)"
    )
    assert calls == [FLOOD, FLOOD, "91"]
    calls.clear()
    combined["parts"] = [TRANSPORT, FLOOD]
    assert candidates.tick_suffix(combined, ["opaque"], lang=language, part_text=name) == (
        " (coche Name(transport_power_commodities) et Name(flood_markets))"
        if ui == "fr"
        else " (check Name(transport_power_commodities) and Name(flood_markets))"
    )
    assert calls == [TRANSPORT, FLOOD]
    calls.clear()
    assert candidates.tick_suffix(combined, [TRANSPORT, FLOOD], lang=language, part_text=name) == ""
    assert candidates.tick_suffix(combined, None, lang=language, part_text=name) == ""
    assert candidates.tick_suffix({"key": "ordinary"}, [TRANSPORT], lang=language, part_text=name) == (
        " (non cochée)" if ui == "fr" else " (unchecked)"
    )
    assert calls == []


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_new_compositor_client_fallback_is_the_captured_ui(ui, client):
    language = captured(ui, client)
    result = present.activities_section(received(), lang=language)
    assert result == sheet.Section(
        title(ui),
        [("table", expected_table(ui, ui)), ("note", CANONICAL_NOTE[ui])],
        key="activities",
    )


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("terms_only", [False, True])
def test_child_call_shapes_and_captured_callback_remain_at_their_owners(monkeypatch, explicit, terms_only):
    language = captured("en", "fr")
    row = {"activity_scores": [{"key": MINING, "label": "Stored", "detail": "Opaque"}]}
    originals = [present.tick_suffix, present.sheet.activity_detail, present.option_role_text]
    calls = [[], [], []]

    def wrap(index):
        def receive(*args, **kwargs):
            calls[index].append((args, kwargs))
            return originals[index](*args, **kwargs)

        return receive

    monkeypatch.setattr(present, "tick_suffix", wrap(0))
    monkeypatch.setattr(present.sheet, "activity_detail", wrap(1))
    monkeypatch.setattr(present, "option_role_text", wrap(2))
    kwargs = {"terms_code": "fr"} if terms_only else {}
    if explicit:
        kwargs["lang"] = language
    present.activities_section(row, **kwargs)
    score = row["activity_scores"][0]
    assert calls[0][0][0] == (score, None)
    assert calls[1][0][0] == calls[2][0][0] == (score,)
    if explicit:
        code = "fr" if terms_only else "en"
        suffix_kwargs = calls[0][0][1]
        assert set(suffix_kwargs) == {"lang", "terms_code", "part_text"}
        assert suffix_kwargs["lang"] is language and suffix_kwargs["terms_code"] == code
        assert suffix_kwargs["part_text"](FLOOD) == mark(FLOOD, code, short=True)
        assert calls[1][0][1] == {"lang": language, "terms_code": code}
        assert calls[2][0][1] == {"lang": language}
    else:
        assert [part[0][1] for part in calls] == [{}, {}, {}]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_synthesis_receives_whole_section_before_restoring_strict_document_complement(monkeypatch, ui, client):
    language = captured(ui, client)
    row = received()
    guide, live = {"candidate": row}, {"hold_known": False}
    before = deepcopy((guide, live))
    shown = present.synthesis(guide, live, RULES, lang=language, terms_code=client)
    section = sheet.section_by_key(shown, "activities")
    assert section == sheet.Section(
        title(ui), [("table", expected_table(ui, client)), ("note", CANONICAL_NOTE[ui])], key="activities"
    )
    original = present.activities_section
    calls = []

    def canonical(*args, **kwargs):
        calls.append(kwargs.copy())
        kwargs.pop("lang", None)
        kwargs.pop("terms_code", None)
        return original(*args, **kwargs)

    monkeypatch.setattr(present, "activities_section", canonical)
    control = present.synthesis(guide, live, RULES, lang=language, terms_code=client)
    assert calls[0]["lang"] is language and calls[0]["terms_code"] == client
    shown.sections[shown.sections.index(section)] = sheet.section_by_key(control, "activities")
    assert shown == control and (guide, live) == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("with_key", [True, False])
def test_scenario_recomposition_receives_whole_table_and_preserves_no_key_shape(monkeypatch, ui, client, with_key):
    captured(ui, client)
    opaque_local_rows(monkeypatch)
    detail_calls = []

    def receive_details(items, **kwargs):
        detail_calls.append((items, kwargs))
        return []

    monkeypatch.setattr(present.activity_scenario_present, "details", receive_details)
    row, evaluations = received(), [{"activity_key": "opaque", "automatic": None}]
    old = sheet.Section("Old", [], key="activities")
    unrelated = sheet.Section("Opaque other", [("p", "Unchanged")], key="unrelated")
    doc = sheet.Document("Opaque", "", [], [old, unrelated], kind="synthesis")
    docs, shown, calls = {"synthesis": doc}, [], []
    original = present.activities_section

    def receive(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(present, "activities_section", receive)
    owner = SimpleNamespace(
        main=SimpleNamespace(_market_strict_verification_required=False),
        _scenario_synthesis=doc,
        _local_activity_evaluations=evaluations,
        _scenario_memory=SimpleNamespace(context=("A",), overlay=lambda items: items),
        _scenario_live_context=lambda: ("A",),
        _local_activity_data=[],
        _guide_candidate=row,
        _documents=docs,
        _local_consignes_projection=None,
        _show_facet=lambda *args: shown.append(args),
    )
    if with_key:
        owner._cache_active_key = SimpleNamespace(language=ui, terms_language=client)
    before = deepcopy((row, evaluations, doc))
    SystemSheet._render_scenarios(owner)
    assert calls[0][0] == (row, None)
    kwargs = calls[0][1]
    assert kwargs["local"] == [] and kwargs["evaluations"] is evaluations and kwargs["observed"] is True
    if with_key:
        assert set(kwargs) == {"local", "evaluations", "observed", "lang", "terms_code"}
        assert kwargs["lang"].code == ui and kwargs["terms_code"] == client
        assert detail_calls == [(evaluations, {"lang": kwargs["lang"], "terms_code": client})]
        expected = sheet.Section(
            title(ui, automatic=True),
            [
                *expected_local_blocks(ui, "evaluation"),
                ("table", expected_table(ui, client)),
                ("note", OBSERVED_NOTE[ui]),
            ],
            key="activities",
        )
    else:
        assert kwargs == {"local": [], "evaluations": evaluations, "observed": True}
        assert detail_calls == [(evaluations, {})]
        expected = original(row, evaluations=evaluations, observed=True)
    assert docs["synthesis"] == sheet.Document("Opaque", "", [], [expected, unrelated], kind="synthesis")
    assert len(shown) == 1 and shown[0][0] == "todo"
    assert (row, evaluations, doc) == before
    hidden = []
    owner._local_basket_bar = SimpleNamespace(hide=lambda: hidden.append("basket"))
    owner.scenario_bar = SimpleNamespace(hide=lambda: hidden.append("scenario"))
    owner.main._market_strict_verification_required = True
    stable_documents = deepcopy(docs)
    counts = len(calls), len(detail_calls), len(shown)
    SystemSheet._render_scenarios(owner)
    assert hidden == ["basket", "scenario"]
    assert docs == stable_documents
    assert (len(calls), len(detail_calls), len(shown)) == counts


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_no_candidate_local_only_and_excluded_states_keep_their_owners(monkeypatch, ui, client):
    language = captured(ui, client)
    opaque_local_rows(monkeypatch)
    detail_calls = []

    def details(items, *, lang, terms_code):
        assert lang is language and terms_code == client
        detail_calls.append(items)
        return []

    monkeypatch.setattr(present.local_activity_present, "details", details)
    local = [{"opaque": "local"}]
    canonical = present.activities_section({}, local=local)
    global_ui = "en" if ui == "fr" else "fr"
    assert canonical == sheet.Section(title(global_ui), expected_local_blocks(global_ui, "reference"), key="activities")
    expected = sheet.Section(title(ui), expected_local_blocks(ui, "reference"), key="activities")
    guide = {"local_activities": local}
    actual = present.synthesis(guide, None, RULES, lang=language, terms_code=client)
    assert actual == sheet.Document("Synthèse", "", [], [expected], kind="synthesis")
    assert detail_calls == [local]
    assert present.activities_section({}, lang=language, terms_code=client) is None
    assert present.activities_section(received(), "Opaque exclusion", lang=language, terms_code=client) is None
    assert (
        present.activities_section(received(), "Opaque exclusion", local=local, lang=language, terms_code=client)
        == expected
    )
