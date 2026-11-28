# SPDX-License-Identifier: GPL-3.0-or-later
"""A useful local estimate qualifies the ranking's separate scope."""

from copy import deepcopy

from emerit.app import present
from emerit.i18n import lang
from emerit.sheet import Document, Fact


def test_scope_is_explicit_without_discarding_verdict_or_jurisdiction():
    document = Document(
        "synthetic",
        "",
        [
            Fact("verdict", "Verdict", "Original calculation", strong=True, status_key="empty"),
            Fact("followed", "Scope", "Original jurisdiction"),
        ],
        [],
    )
    before = deepcopy(document)
    evaluation = {
        "activity_key": "sell_rare_goods",
        "automatic": {"forecast": {"status": "conditional", "duration_seconds": 960}},
    }
    result = present.qualify_local_advice_verdict(document, [evaluation], lang=lang("en"))
    assert "local estimates" in result.facts[0].label
    assert result.facts[0].value == document.facts[0].value
    assert result.facts[0].status_key == "empty" and not result.facts[0].strong
    assert result.facts[1] == document.facts[1]
    assert document == before
    evaluation["automatic"]["stale"] = True
    assert present.qualify_local_advice_verdict(document, [evaluation]) is document
    evaluation["automatic"]["stale"] = False
    evaluation["conditions"] = {"status": "blocked"}
    assert present.qualify_local_advice_verdict(document, [evaluation]) is document
