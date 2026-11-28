# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Partial conflict totals stay unknown in the real Strategy summary composer."""

import copy

import pytest

from emerit import i18n
from emerit.app import strategy_qt
from tests.test_strategy_window_formats import _page, _view


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    ("won", "lost", "shown_fr", "shown_en"),
    [
        (None, 3, ("?", "3"), ("?", "3")),
        (3, None, ("3", "?"), ("3", "?")),
        (None, None, ("?", "?"), ("?", "?")),
        (None, 0, ("?", "0"), ("?", "0")),
        (0, None, ("0", "?"), ("0", "?")),
        (0, 0, ("0", "0"), ("0", "0")),
        (
            9007199254740993,
            None,
            ("9\u202f007\u202f199\u202f254\u202f740\u202f993", "?"),
            ("9,007,199,254,740,993", "?"),
        ),
    ],
)
def test_real_summary_never_coerces_an_unknown_camp_or_rounds_a_known_count(
    monkeypatch, language, won, lost, shown_fr, shown_en
):
    i18n.install(language)
    try:
        page = _page(monkeypatch)
        view = _view()
        view["faction_summary"].update(days_won=won, days_lost=lost)
        before = copy.deepcopy(view)
        page._show_summaries(view)
        shown = shown_fr if language == "fr" else shown_en
        expected = i18n.tr(strategy_qt.FACTION_CONFLICTS_WORDS).format(
            "3\u202f456" if language == "fr" else "3,456",
            *shown,
            "6\u202f789" if language == "fr" else "6,789",
        )
        assert expected in page.tables["faction"].lines
        assert "None" not in " ".join(page.tables["faction"].lines)
        assert view == before
    finally:
        i18n.install("fr")
