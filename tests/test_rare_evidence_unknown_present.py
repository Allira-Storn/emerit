# SPDX-License-Identifier: GPL-3.0-or-later
"""Role evidence presents unknown dates and sources without duplicating labels."""

from copy import deepcopy

import pytest

from emerit import i18n, rare_circuit_present


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("at", [None, "", "not-a-date", "2026-09-14T20:00:00+02:00"])
@pytest.mark.parametrize("source", [None, "synthetic-source"])
def test_evidence_preserves_dates_sources_and_input_without_duplicate_unknowns(language, at, source):
    proof = {"value": 0, "unit": "t", "origin": "user", "at": at, "source": source, "reference": 0}
    before = deepcopy(proof)
    previous = i18n.current()
    try:
        i18n.install(language)
        lines = rare_circuit_present._budget_evidence("Synthetic", proof)
        line = lines[0]
        assert "0 t" in line and lines[1].endswith("0")
        assert "date date inconnue" not in line and "source source inconnue" not in line
        assert "dated unknown date" not in line and "source unknown source" not in line
        if at == "2026-09-14T20:00:00+02:00":
            assert "18:00:00 UTC" in line
            assert ("date 14/09/2026" if language == "fr" else "dated 14 Sep 2026") in line
        else:
            assert ("date inconnue" if language == "fr" else "unknown date") in line
        if source:
            assert "source synthetic-source" in line
        else:
            assert ("source inconnue" if language == "fr" else "unknown source") in line
        assert proof == before
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_neutralized_source_is_hidden_without_erasing_other_evidence(language):
    proof = {
        "value": None,
        "unit": "t",
        "origin": "unknown",
        "at": None,
        "source": "rejected_budget_evidence",
        "reference": (("event_id", 0),),
    }
    before = deepcopy(proof)
    previous = i18n.current()
    try:
        i18n.install(language)
        neutralized = rare_circuit_present._budget_evidence("Synthetic", proof, source_hidden=True)
        visible = rare_circuit_present._budget_evidence("Synthetic", proof)
        assert "rejected_budget_evidence" not in " ".join(neutralized)
        assert "rejected_budget_evidence" in visible[0]
        assert ("source inconnue" if language == "fr" else "unknown source") in neutralized[0]
        assert "event_id" in neutralized[1] and "0" in neutralized[1]
        assert proof == before
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("paired", [False, True])
def test_future_details_only_hide_the_paired_rejected_budget_marker(language, paired):
    neutral = {"value": None, "unit": "t", "origin": "unknown", "at": None, "source": "rejected_budget_evidence"}
    rejected = {"value": 200, "unit": "kg", "origin": "user", "at": None, "source": "original-source"}
    context = {
        "future_budget": {
            "capacity": neutral,
            "reserves": {"value": 0, "unit": "t", "origin": "user", "at": None, "source": None},
            "rejected_budget_evidence": (("capacity", rejected),) if paired else (),
        }
    }
    before = deepcopy(context)
    previous = i18n.current()
    try:
        i18n.install(language)
        details = rare_circuit_present._future_details(context)
        admitted = next(line for line in details if line.startswith(i18n.tr("Soute totale")))
        assert ("rejected_budget_evidence" in admitted) is not paired
        if paired:
            assert ("source inconnue" if language == "fr" else "unknown source") in admitted
            assert any("original-source" in line and "200 kg" in line for line in details)
        assert context == before
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("origin", [None, "unknown", "unrecognized-synthetic-origin"])
def test_unknown_origin_is_locally_distinct_from_unknown_source(language, origin):
    proof = {"value": None, "unit": "t", "origin": origin, "at": None, "source": None}
    before = deepcopy(proof)
    previous = i18n.current()
    try:
        i18n.install(language)
        line = rare_circuit_present._budget_evidence("Synthetic", proof)[0]
        if language == "fr":
            assert "origine inconnue · date inconnue · source inconnue" in line
        else:
            assert "unknown origin · unknown date · unknown source" in line
            assert i18n.tr("origine inconnue") == "unknown source"
            assert i18n.lang("en", strict=True).pgettext("rare-evidence-origin", "origine inconnue") == "unknown origin"
        assert proof == before
    finally:
        i18n.install(previous)


def test_known_origin_is_unchanged_by_local_unknown_origin_wording():
    proof = {"value": 1, "unit": "t", "origin": "user", "at": None, "source": "synthetic"}
    previous = i18n.current()
    try:
        i18n.install("en")
        line = rare_circuit_present._budget_evidence("Synthetic", proof)[0]
        assert "declared value · unknown date · source synthetic" in line
    finally:
        i18n.install(previous)
