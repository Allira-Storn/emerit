# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Collection uses its captured language for known task names and reasons."""

from __future__ import annotations

import gettext
from copy import deepcopy
from pathlib import Path

import pytest

from emerit import i18n
from emerit.app import collection_jobs_view, present
from tests import test_collection_job_detail_qt as qt_cases
from tests import test_collection_jobs_view as cases

ui = qt_cases.ui
jobs_ui = qt_cases.jobs_ui
detail_ui = qt_cases.detail_ui


def language(code: str) -> i18n.Lang:
    if code == "fr":
        return i18n.Lang("fr", gettext.NullTranslations())
    catalogue = Path(__file__).resolve().parents[1] / "src/emerit/locale/en/LC_MESSAGES/emerit.mo"
    with catalogue.open("rb") as stream:
        return i18n.Lang("en", gettext.GNUTranslations(stream))


def opposite_global(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    other = language("en" if code == "fr" else "fr")
    monkeypatch.setattr(i18n, "_active", other._catalogue)
    monkeypatch.setattr(i18n, "_language", other.code)


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("reason", ["profil", "journaux"])
def test_table_detail_and_tooltip_use_captured_language_without_mutating_facts(monkeypatch, code, reason):
    opposite_global(monkeypatch, code)
    captured = language(code)
    job = cases.job("role_context", label="paramètres des vaisseaux", requested=reason, network=False)
    original = deepcopy(job)
    name = {"fr": "paramètres des vaisseaux", "en": "ship settings"}[code]
    words = {"profil": "profile", "journaux": "journals"}
    state = f"demandée ({reason})" if code == "fr" else f"requested ({words[reason]})"

    table = collection_jobs_view.job_rows([job], cases.NOW, lang=captured)
    detail = collection_jobs_view.job_detail(job, cases.NOW, lang=captured)
    assert table[0]["key"] == "role_context"
    assert table[0]["cells"][0][0] == detail["name"] == name
    assert table[0]["cells"][1][0] == detail["fields"][0][1] == state
    assert table[0]["cells"][0][2].startswith(f"{name} (role_context)")
    assert detail["summary"] == "SYNTHETIC_SUMMARY" and job == original


@pytest.mark.parametrize(
    "reason", ["profile", "Profil", "interface", " profil ", "raison {0} – Δ", "EXTERNAL_VALUE", {"opaque": 1}]
)
def test_unknown_and_legacy_reasons_remain_opaque(reason):
    job = cases.job("unknown-task", label="opaque label", requested=reason)
    before = deepcopy(job)
    row = present.job_row(job, cases.NOW, lang=language("en"))
    assert row[0] == "opaque label" and row[1] == f"requested ({reason})"
    assert job == before


@pytest.mark.parametrize(
    ("reason", "french", "english"),
    [
        ("market selection", "choix de marché modifié", "market selection changed"),
        ("market selection local repair", "vérification du choix de marché", "market selection check"),
        (
            "market selection changed during calculation",
            "choix de marché modifié pendant le calcul",
            "market selection changed during calculation",
        ),
    ],
)
def test_pending_market_choice_is_explained_in_the_table_and_task_detail(monkeypatch, reason, french, english):
    job = cases.job("candidates", requested=reason)
    for code, expected in [("fr", f"demandée ({french})"), ("en", f"requested ({english})")]:
        opposite_global(monkeypatch, code)
        lang = language(code)
        table = collection_jobs_view.job_rows([job], cases.NOW, lang=lang)
        detail = collection_jobs_view.job_detail(job, cases.NOW, lang=lang)
        assert table[0]["cells"][1][0] == detail["fields"][0][1] == expected
    assert job["requested"] == reason


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("reason", ["profil", "journaux"])
def test_running_and_disabled_precede_a_known_pending_reason(code, reason):
    lang = language(code)
    running = cases.job("role_context", requested=reason, running=True, enabled=False)
    disabled = cases.job("role_context", requested=reason, running=False, enabled=False)
    assert present.job_row(running, cases.NOW, lang=lang)[1] == {"fr": "en cours", "en": "running"}[code]
    assert present.job_row(disabled, cases.NOW, lang=lang)[1] == {"fr": "désactivée", "en": "disabled"}[code]


@pytest.mark.parametrize("code", ["fr", "en"])
def test_legacy_default_uses_the_active_interface_language(monkeypatch, code):
    selected = language(code)
    monkeypatch.setattr(i18n, "_active", selected._catalogue)
    monkeypatch.setattr(i18n, "_language", selected.code)
    job = cases.job("role_context", requested="journaux")
    assert (
        present.job_row(job, cases.NOW)[:2]
        == {
            "fr": ["paramètres des vaisseaux", "demandée (journaux)"],
            "en": ["ship settings", "requested (journals)"],
        }[code]
    )


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("reason", ["profil", "journaux"])
def test_qt_owned_table_and_detail_keep_task_identity_and_captured_language(detail_ui, monkeypatch, code, reason):
    host, _module, app = detail_ui
    opposite_global(monkeypatch, code)
    host.selected[0] = language(code)
    job = cases.job("role_context", label="paramètres des vaisseaux", requested=reason, network=False)
    original = deepcopy(job)
    qt_cases.apply_jobs(host, [job])
    qt_cases.choose(host, "role_context")
    app.processEvents()
    table = host.jobs_table
    row = qt_cases.table_cases.key_row(table, "role_context")
    name = {"fr": "paramètres des vaisseaux", "en": "ship settings"}[code]
    translated = {"profil": "profile", "journaux": "journals"}
    state = f"demandée ({reason})" if code == "fr" else f"requested ({translated[reason]})"
    assert table.item(row, 0).text() == host.collection_job_detail.name.text() == name
    assert table.item(row, 1).text() == host.collection_job_detail.facts[0][1].text() == state
    assert table.item(row, 0).toolTip().startswith(f"{name} (role_context)")
    assert qt_cases.table_cases.selected(table) == ["role_context"] and job == original
    qt_cases.apply_jobs(host, [deepcopy(job)])
    assert qt_cases.table_cases.selected(table) == ["role_context"] and host.forbidden_calls == []
