# SPDX-License-Identifier: GPL-3.0-or-later
"""Decision facets keep compact combat references and leave full reports intact."""

from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest

from emerit import combat, combat_present, i18n, local_activity_present, sheet, terms
from emerit.app import present
from emerit.rules import load_rules
from tests.test_combat import POWER, START, ZONE, common, row, sequence


@pytest.fixture(autouse=True)
def isolated_languages():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def received_facts():
    events = sequence(
        *common(),
        row(0, "SupercruiseDestinationDrop", Type=ZONE),
        row(5, "FactionKillBond", Reward=250),
        row(6, "PowerplayMerits", Power=POWER, MeritsGained=15, TotalMerits=115),
        row(30, "SupercruiseEntry"),
        row(40, "Powerplay", Power=POWER, Merits=115),
    )
    data = combat.derive(
        events,
        load_rules(),
        start=START,
        end=START + timedelta(seconds=80),
        now=START + timedelta(seconds=80),
        power=POWER,
        system_address=100,
    )
    local = combat.local_estimate(data, system_address=100, power=POWER)
    local["detail_data"] = data
    return [
        {"activity_key": "sell_rare_goods", "groups": [], "proposal": {}, "power": POWER, "system_address": 100},
        local,
    ]


def test_todo_keeps_its_reference_without_building_a_technical_combat_report(monkeypatch):
    facts = received_facts()
    before = deepcopy(facts)
    complete = combat_present.document(facts[1]["detail_data"])
    coverage = sheet.section_by_key(complete, "combat-coverage")
    assert coverage is not None and any(kind == "table" for kind, _ in coverage.blocks)

    def forbidden(*args, **kwargs):
        pytest.fail("Quoi faire built the full technical combat report")

    with monkeypatch.context() as patch:
        patch.setattr(combat_present, "document", forbidden)
        synthesis = present.synthesis({"local_activities": facts}, None, load_rules())
        todo = present.here_facets({"synthesis": synthesis})["todo"]
    text = sheet.render_text(todo)
    assert not any(section.key.startswith("activities:local:combat:") for section in todo.sections)
    assert "Couverture et rapprochement des compteurs" not in text
    assert "effective_participants_unknown" not in text and "exclusive_combat_payment_unknown" not in text
    assert "1\u202f800" in text and "origine exclusivement combat reste inconnue" in text
    assert "Mes mesures" in text and "Observations du" in text
    assert facts == before
    assert combat_present.document(facts[1]["detail_data"]) == complete


def test_dense_counter_and_passage_provenance_do_not_expand_the_decision_detail():
    facts = received_facts()
    data = facts[1]["detail_data"]
    data["coverage"]["counter_checks"] *= 1024
    facts[1]["selection"]["passage_ids"] = [f"opaque-native-identity-{index}" for index in range(5000)]
    before = deepcopy(facts)
    sections = local_activity_present.details(facts)
    text = sheet.render_text(sheet.Document("Synthetic", "", [], sections))
    assert len(sections) == 1 and len(text) < 5000
    assert "5\u202f000 passages retenus pour ce repère." in text
    assert "opaque-native-identity" not in text and "Variation du compteur" not in text
    assert "Écart non attribué" not in text
    assert facts == before and len(data["coverage"]["counter_checks"]) == 1024


@pytest.mark.parametrize(
    "ui,count,expected",
    [
        ("fr", 0, "0 passages retenus pour ce repère."),
        ("fr", 1, "1 passage retenu pour ce repère."),
        ("fr", 2, "2 passages retenus pour ce repère."),
        ("en", 0, "0 combat intervals used for this reference."),
        ("en", 1, "1 combat interval used for this reference."),
        ("en", 2, "2 combat intervals used for this reference."),
    ],
)
def test_retained_interval_count_uses_the_received_list_and_ui_plural(ui, count, expected):
    facts = received_facts()
    facts[1]["selection"]["passage_ids"] = [f"private-synthetic-{index}" for index in range(count)]
    i18n.install(ui)
    text = sheet.render_text(sheet.Document("Synthetic", "", [], local_activity_present.details(facts)))
    assert expected in text and "private-synthetic-" not in text


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_missing_interval_list_stays_unknown_instead_of_zero(ui):
    facts = received_facts()
    facts[1]["selection"].pop("passage_ids")
    i18n.install(ui)
    text = sheet.render_text(sheet.Document("Synthetic", "", [], local_activity_present.details(facts)))
    expected = (
        "Combat intervals used for this reference: unknown."
        if ui == "en"
        else "Nombre de passages retenus pour ce repère : inconnu."
    )
    assert expected in text
    assert "0 passage" not in text and "0 combat interval" not in text


def test_rare_blocks_and_compact_combat_activity_rows_keep_their_existing_sources():
    facts = received_facts()
    rare = sheet.Section("Synthetic", key=local_activity_present.DETAIL_KEY)
    local_activity_present._rare_details(facts[0], rare)
    rows = local_activity_present.rows(facts)
    details = local_activity_present.details(facts)
    assert details[0].blocks[: len(rare.blocks)] == rare.blocks
    assert local_activity_present.rows(facts) == rows
