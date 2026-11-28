# SPDX-License-Identifier: GPL-3.0-or-later
"""A received mining estimate remains visible without becoming the selected score."""

import inspect
from copy import deepcopy
from pathlib import Path

import pytest

from emerit import i18n, rank_prose, sheet, terms
from emerit.app import present


@pytest.fixture(autouse=True)
def isolated_languages():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def received(*, loop=4321.0, mining_only=8642.0, checked=False, active=None):
    merit = {
        "merits_per_hour": active,
        "merits_per_hour_mining": mining_only,
        "confidence": "C",
        "tons_per_hour": {"value": 200.0, "source": "toi", "detail": "Opaque received throughput"},
        "merits_per_ton": {"value": 43.21, "source": "règles", "detail": "Opaque received unit value"},
    }
    return {
        "system_address": 1700,
        "system_name": "Synthetic Target",
        "status": "recommandable",
        "best_activity": "power_kills",
        "merits_per_hour_est": 99999.0,
        "score_confidence": "A",
        "chosen_activities": ["power_kills", "sell_mined_resources"] if checked else ["power_kills"],
        "activity_scores": [
            {"key": "power_kills", "merits_per_hour": 99999.0, "confidence": "A", "detail": "Opaque other evidence"},
            {
                "key": "sell_mined_resources",
                "merits_per_hour": loop,
                "confidence": "C",
                "detail": "Opaque mining evidence",
            },
        ],
        "merit_score": deepcopy(merit),
        "evidence": {"merit_score": deepcopy(merit)},
    }


def documents(candidate):
    section = sheet._score_section(
        candidate["evidence"]["merit_score"],
        present.exclusion_reason(candidate),
        candidate.get("activity_scores"),
        candidate.get("chosen_activities"),
        candidate,
    )
    doc = sheet.Document("Synthetic Target", "", [], [section], kind="sheet")
    return {"sheet": present.here_documents(doc, None, candidate)["sheet"]}


def project(candidate, language, docs=None):
    facets = present.here_facets(
        documents(candidate) if docs is None else docs,
        mining_candidate=candidate,
        lang=language,
    )
    score = sheet.section_by_key(facets["mining"], "score")
    assert score is not None
    return facets, score


def test_projection_inputs_are_optional_and_keyword_only():
    signature = inspect.signature(present.here_facets)
    for name in ("mining_candidate", "lang"):
        assert signature.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert signature.parameters[name].default is None


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_unchecked_mining_uses_its_own_rate_and_captured_language(ui):
    candidate = received()
    docs = documents(candidate)
    before = deepcopy((candidate, docs))
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if ui == "fr" else "fr")
    globals_before = i18n.current(), terms.current()
    facets, score = project(candidate, i18n.lang(ui), docs)
    expected = (
        "Mining estimate: ≈ 4,321 merits/h · confidence C"
        if ui == "en"
        else "Estimation du minage : ≈ 4\u202f321 mérites/h · confiance C"
    )
    text = sheet.render_text(facets["mining"])
    assert ("strong", expected) in score.blocks
    assert "no loop score selected" not in text and "aucun score de boucle retenu" not in text
    assert ("This activity is unchecked" if ui == "en" else "Activité non cochée") in text
    assert ("8,642 merits/h" if ui == "en" else "8\u202f642 mérites/h") in text
    assert ("excluding travel and selling" if ui == "en" else "hors trajet et vente") in text
    assert "99,999" not in text and "99\u202f999" not in text
    assert not any(isinstance(payload, sheet.Gap) and payload.key == "score" for _, payload in score.blocks)
    assert (candidate, docs) == before and (i18n.current(), terms.current()) == globals_before
    assert present.here_facets(docs) == present.here_facets(before[1])


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("checked", [False, True])
@pytest.mark.parametrize("value", [0.0, 8642.0])
def test_mining_only_without_a_loop_is_qualified_for_checked_and_unchecked_activity(ui, checked, value):
    candidate = received(loop=None, mining_only=value, checked=checked)
    _, score = project(candidate, i18n.lang(ui))
    text = sheet.render_text(sheet.Document("Synthetic", "", [], [score]))
    amount = i18n.lang(ui).num(value)
    expected = (
        f"Mining only: ≈ {amount} merits/h · confidence C (excluding travel and selling)."
        if ui == "en"
        else f"Minage seul : ≈ {amount} mérites/h · confiance C (hors trajet et vente)."
    )
    assert ("strong", expected) in score.blocks
    assert ("no loop score selected" if ui == "en" else "aucun score de boucle retenu") in text
    assert ("This activity is unchecked" in text or "Activité non cochée" in text) is not checked
    assert "Mining estimate:" not in text and "Estimation du minage :" not in text
    assert sum(kind == "strong" for kind, _ in score.blocks) == 1


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("reason", ["blocked", "avoided", "excluded"])
@pytest.mark.parametrize("value", [0.0, 8642.0])
@pytest.mark.parametrize("loop", [None, 4321.0])
def test_unavailable_mining_never_promises_the_partial_rate(ui, reason, value, loop):
    candidate = received(loop=loop, mining_only=value)
    if reason == "excluded":
        candidate.update(status="exclu", reasons=["Opaque exclusion"])
    else:
        candidate["activity_scores"][1][reason] = "Opaque mining restriction"
    _, score = project(candidate, i18n.lang(ui))
    assert not any(
        kind == "strong"
        and ("minage seul" in str(payload) or "mining alone" in str(payload) or "Mining only" in str(payload))
        for kind, payload in score.blocks
    )
    partial = [(kind, payload) for kind, payload in score.blocks if getattr(payload, "key", "") == "score_mining_only"]
    if reason == "avoided":
        assert not partial
        assert (
            sum(
                kind == "note" and ("minage seul" in str(payload) or "mining alone" in str(payload))
                for kind, payload in score.blocks
            )
            == 1
        )
        assert any(
            ("activity excluded from ranking" if ui == "en" else "activité écartée du classement")
            in str(payload).lower()
            for _, payload in score.blocks
        )
    else:
        assert not partial


def test_existing_score_for_avoided_activity_keeps_its_previous_document_behavior():
    candidate = received(loop=4321, mining_only=8642, checked=True, active=4321)
    candidate["activity_scores"][1]["avoided"] = "Opaque avoidance"
    score = sheet._score_section(
        candidate["merit_score"],
        None,
        candidate["activity_scores"],
        candidate["chosen_activities"],
        candidate,
        lang=i18n.lang("en"),
    )
    assert any(kind == "strong" and "4,321" in str(payload) for kind, payload in score.blocks)


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("value", [0, 43.21])
def test_blocked_mining_does_not_present_a_payable_per_ton_factor(ui, value):
    candidate = received(loop=None, mining_only=8642)
    candidate["activity_scores"][1].update(blocked="blocked", detail="Opaque mining restriction")
    candidate["merit_score"]["merits_per_ton"]["value"] = value
    candidate["merit_score"]["price"] = 115940
    candidate["merit_score"]["penalty"] = {"value": 0.5}
    candidate["merit_score"]["measured"] = {"merits_per_hour": 100, "loops": 1}
    section = sheet._score_section(
        candidate["merit_score"],
        None,
        candidate["activity_scores"],
        candidate["chosen_activities"],
        candidate,
        lang=i18n.lang(ui),
    )
    table = next(payload for kind, payload in section.blocks if kind == "table" and not payload.key)
    factor = next(row for row in table.rows if row[0] == ("value" if ui == "en" else "valeur"))
    assert factor[1] == ("unknown" if ui == "en" else "inconnu")
    assert factor[2] == "-"
    assert sum(kind == "note" and str(payload) == "Opaque mining restriction" for kind, payload in section.blocks) == 1
    assert any("115" in str(row[1]) for row in table.rows)  # quote is retained
    assert any(str(row[0]).lower().startswith("penalt" if ui == "en" else "pénalité") for row in table.rows)
    assert any("100" in str(payload) for kind, payload in section.blocks if kind == "note")  # past measurement


@pytest.mark.parametrize("blocked_first", [False, True])
def test_ambiguous_duplicate_mining_with_block_never_promises_partial_rate(blocked_first):
    candidate = received(loop=None, mining_only=8642)
    original = candidate["activity_scores"][1]
    blocked = {**original, "blocked": "Opaque restriction"}
    candidate["activity_scores"][1:] = [blocked, original] if blocked_first else [original, blocked]
    _, section = project(candidate, i18n.lang("en"))
    assert not any(getattr(payload, "key", "") == "score_mining_only" for _, payload in section.blocks)
    assert not any("mining alone" in str(payload) or "minage seul" in str(payload) for _, payload in section.blocks)


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("value", [0.0, 8642.0])
def test_avoided_mining_only_remains_visible_with_received_reason(ui, value):
    candidate = received(loop=None, mining_only=value)
    candidate["activity_scores"][1].update(avoided="followed", detail="Opaque received reason")
    section = sheet._score_section(
        candidate["merit_score"],
        None,
        candidate["activity_scores"],
        candidate["chosen_activities"],
        candidate,
        lang=i18n.lang(ui),
    )
    partial = [
        (kind, payload) for kind, payload in section.blocks if getattr(payload, "key", "") == "score_mining_only"
    ]
    assert len(partial) == 1 and partial[0][0] == "note"
    text = " ".join(str(payload) for kind, payload in section.blocks if kind in ("p", "note", "strong"))
    expected = "activity excluded from ranking" if ui == "en" else "activité écartée du classement"
    assert expected in text.lower()
    assert "Opaque received reason" in text


@pytest.mark.parametrize("document_ui,facet_ui", [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")])
def test_avoided_projection_recomposes_owned_text_in_captured_language(document_ui, facet_ui):
    candidate = received(loop=None, mining_only=8642)
    with rank_prose.structured():
        reason = rank_prose.text("state {0}", rank_prose.term("pp_state", "Fortified"))
    candidate["activity_scores"][1].update(avoided="followed", detail=reason)
    section = sheet._score_section(
        candidate["merit_score"],
        None,
        candidate["activity_scores"],
        candidate["chosen_activities"],
        candidate,
        lang=i18n.lang(document_ui),
        terms_code="fr",
    )
    doc = sheet.Document("Synthetic", "", [], [section], kind="sheet")
    before = deepcopy(doc)
    terms.install("en")
    facets = present.here_facets({"sheet": doc}, mining_candidate=candidate, lang=i18n.lang(facet_ui), terms_code="fr")
    projected = sheet.section_by_key(facets["mining"], "score")
    text = sheet.render_text(sheet.Document("Synthetic", "", [], [projected]))
    assert ("activity excluded from ranking" if facet_ui == "en" else "activité écartée du classement") in text.lower()
    assert text.count("mining alone" if facet_ui == "en" else "minage seul") == 1
    assert terms.term("pp_state", "Fortified", "fr") in text
    assert doc == before


def test_known_zero_loop_is_visible_and_does_not_use_another_activities_value():
    candidate = received(loop=0.0, mining_only=None)
    _, score = project(candidate, i18n.lang("en"))
    assert ("strong", "Mining estimate: ≈ 0 merits/h · confidence C") in score.blocks


@pytest.mark.parametrize("difference,shown", [(0.0, False), (0.5, False), (1.0, False), (1.1, True)])
def test_mining_only_secondary_value_keeps_the_existing_difference_threshold(difference, shown):
    _, score = project(received(mining_only=4321.0 + difference), i18n.lang("en"))
    assert any("Mining only:" in str(payload) for _, payload in score.blocks) is shown


@pytest.mark.parametrize(
    "case",
    [
        "checked-known-loop",
        "known-active-zero",
        "known-active-rate",
        "excluded",
        "blocked",
        "avoided",
        "missing-mining",
        "duplicate-mining",
        "unknown-rates",
        "legacy-choice",
        "inconsistent-packets",
    ],
)
def test_refusals_and_already_known_figures_leave_the_parent_projection_exact(case):
    candidate = received()
    mining = candidate["activity_scores"][1]
    if case == "checked-known-loop":
        candidate["chosen_activities"].append("sell_mined_resources")
    elif case in {"known-active-zero", "known-active-rate"}:
        value = 0.0 if case == "known-active-zero" else 4321.0
        candidate["merit_score"]["merits_per_hour"] = value
        candidate["evidence"]["merit_score"]["merits_per_hour"] = value
    elif case == "excluded":
        candidate.update(status="exclu", reasons=["Opaque received exclusion"])
    elif case == "blocked":
        mining["blocked"] = "opaque-native-block"
    elif case == "avoided":
        mining["avoided"] = "opaque-native-avoidance"
        candidate["merit_score"]["merits_per_hour_mining"] = None
        candidate["evidence"]["merit_score"]["merits_per_hour_mining"] = None
    elif case == "missing-mining":
        candidate["activity_scores"].pop()
    elif case == "duplicate-mining":
        candidate["activity_scores"].append(deepcopy(mining))
    elif case == "unknown-rates":
        mining["merits_per_hour"] = None
        candidate["merit_score"]["merits_per_hour_mining"] = None
        candidate["evidence"]["merit_score"]["merits_per_hour_mining"] = None
    elif case == "legacy-choice":
        candidate.pop("chosen_activities")
    elif case == "inconsistent-packets":
        candidate["merit_score"]["merits_per_hour_mining"] = 123.0
    docs = documents(candidate)
    before = deepcopy((candidate, docs))
    baseline = present.here_facets(docs)
    assert project(candidate, i18n.lang("en"), docs)[0] == baseline
    assert (candidate, docs) == before


def test_only_the_owned_no_score_gap_is_removed_from_the_copied_projection():
    candidate = received()
    docs = documents(candidate)
    canonical_score = sheet.section_by_key(docs["sheet"], "score")
    assert canonical_score is not None
    opaque = sheet.BlockText(str(sheet.NO_SCORE), "opaque-owned-elsewhere")
    canonical_score.p(opaque)
    owned_line = next(
        payload
        for kind, payload in canonical_score.blocks
        if kind == "strong" and getattr(payload, "key", "") == "score_mining_only"
    )
    opaque_line = sheet.BlockText(str(owned_line), "mining-owned-elsewhere")
    canonical_score.strong(opaque_line)
    before = deepcopy(docs)
    _, score = project(candidate, i18n.lang("en"), docs)
    assert ("p", opaque) in score.blocks
    assert ("strong", opaque_line) in score.blocks
    assert not any(isinstance(payload, sheet.Gap) and payload.key == "score" for _, payload in score.blocks)
    assert not any(getattr(payload, "key", "") == "score_mining_only" for _, payload in score.blocks)
    assert docs == before
    assert any(isinstance(payload, sheet.Gap) and payload.key == "score" for _, payload in canonical_score.blocks)


def test_missing_opt_in_inputs_and_other_facets_never_consult_the_new_projection(monkeypatch):
    candidate = received()
    docs = documents(candidate)
    baseline = present.here_facets(docs)

    def forbidden(*args, **kwargs):
        pytest.fail("A legacy or unrelated facet requested the mining projection")

    monkeypatch.setattr(present, "_mining_facet_estimate", forbidden)
    assert present.here_facets(docs, mining_candidate=candidate) == baseline
    assert present.here_facets(docs, lang=i18n.lang("en")) == baseline
    assert present.here_facets(docs, only="todo", mining_candidate=candidate, lang=i18n.lang("en")) == {
        "todo": baseline["todo"]
    }


def test_market_reference_and_repeated_projection_keep_their_native_owner():
    candidate = received()
    docs = documents(candidate)
    selling = sheet.Section("Synthetic selling", key="selling")
    selling.p(sheet.BlockText("Synthetic station detail", "stations"))
    docs["sheet"].sections.append(selling)
    before = deepcopy(docs)
    reference = sheet.FacetReference(1700, 7, "Synthetic markets")
    options = {"only": "mining", "selling_reference": reference, "mining_candidate": candidate, "lang": i18n.lang("en")}
    first = present.here_facets(docs, **options)
    second = present.here_facets(docs, **options)
    assert first == second and docs == before
    score = sheet.section_by_key(first["mining"], "score")
    assert sum(kind == "strong" and "Mining estimate:" in str(payload) for kind, payload in score.blocks) == 1
    projected_selling = sheet.section_by_key(first["mining"], "selling")
    assert ("facet", reference) in projected_selling.blocks
