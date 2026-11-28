# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The influence terminal localizes text while preserving its original series and type boundary."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtGui import QColor

from emerit import i18n, share, terms
from emerit.app import powerplay_qt, theme
from emerit.app.charts_qt import Series

NOW = datetime(2026, 10, 8, 14, 17, tzinfo=UTC)
EARLIER = datetime(2026, 10, 7, 11, 23, tzinfo=UTC)
SPAN = (EARLIER.timestamp(), NOW.timestamp() + 3600)
STAMP = "2026-10-08T14:17:00Z"
EARLIER_STAMP = "2026-10-07T11:23:00Z"
FOLLOWED = "Followed faction <A & B> with its complete long name"


@pytest.fixture(params=["fr", "en"])
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    i18n.install(request.param)
    try:
        yield request.param
    finally:
        i18n.install("fr")


class ChartReceipt:
    """Capture the real caller's publication without constructing a window or drawing invalid data."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[Series], dict[str, Any]]] = []

    def set_data(self, series: list[Series], **options: Any) -> None:
        self.calls.append((series, options))


def project(data: dict[str, Any], receipt: ChartReceipt | None = None) -> ChartReceipt:
    target = receipt if receipt is not None else ChartReceipt()
    owner = SimpleNamespace(influence_chart=target)
    powerplay_qt.PowerplayPanel._show_influence_chart(owner, data, SPAN, NOW.timestamp())
    return target


def followed_data(value: Any) -> dict[str, Any]:
    return {
        "factions": [{"faction": FOLLOWED, "followed": True}],
        "influence_series": {FOLLOWED: [(STAMP, value)]},
    }


@pytest.mark.parametrize(
    "fraction,fr,en",
    [
        (0.0, "0,0 %", "0.0%"),
        (-0.0, "-0,0 %", "-0.0%"),
        (0.462, "46,2 %", "46.2%"),
        (0.12349, "12,3 %", "12.3%"),
        (0.12351, "12,4 %", "12.4%"),
        (-0.125, "-12,5 %", "-12.5%"),
        (-0.0001, "-0,0 %", "-0.0%"),
        (1.23456, "123,5 %", "123.5%"),
    ],
)
def test_followed_terminal_keeps_rounding_ascii_sign_and_unbounded_fraction(
    language: str, fraction: float, fr: str, en: str
) -> None:
    data = followed_data(fraction)
    before = copy.deepcopy(data)
    series, options = project(data).calls[0]
    assert len(series) == 1 and series[0].end == (fr if language == "fr" else en)
    assert series[0].segments == [[(NOW.timestamp(), fraction)]]
    assert options["x_range"] == SPAN and options["now"] == NOW.timestamp()
    assert data == before


@pytest.mark.parametrize(
    "fraction,fr,en",
    [(float("nan"), "nan %", "nan%"), (float("inf"), "inf %", "inf%"), (-float("inf"), "-inf %", "-inf%")],
)
def test_terminal_keeps_the_existing_nonfinite_format(language: str, fraction: float, fr: str, en: str) -> None:
    data = followed_data(fraction)
    series, _options = project(data).calls[0]
    assert series[0].end == (fr if language == "fr" else en)
    assert series[0].segments[0][0][1] is fraction
    assert data["influence_series"][FOLLOWED][0][1] is fraction


def test_terminal_uses_last_filtered_input_before_sort_and_keeps_other_series_and_publics(language: str) -> None:
    rival, empty = "Rival <A & B>", "Followed without history"
    others = ["Third", "Fourth", "Fifth", "Excluded seventh faction"]
    data = {
        "factions": [
            {"faction": rival, "followed": False, "allegiance": "Empire", "influence": 0.35},
            {"faction": FOLLOWED, "followed": True, "allegiance": "Independent", "influence": 0.48},
            {"faction": empty, "followed": True},
            *[{"faction": name, "followed": False} for name in others],
        ],
        "influence_series": {
            FOLLOWED: [(STAMP, 0.48), (EARLIER_STAMP, 0.463), ("invalid", 0.9)],
            rival: [(EARLIER_STAMP, 0.3), (STAMP, 0.35)],
            **{name: [(STAMP, 0.1)] for name in others},
        },
        "track": {
            "faction": FOLLOWED,
            "faction_actions": [{"at": STAMP, "field": "missions", "amount": 1}],
        },
    }
    before = copy.deepcopy(data)
    public_fr = share.influence_table(data["factions"])
    public_en = share.influence_table(data["factions"], lang=i18n.lang("en"))
    series, options = project(data).calls[0]
    assert [entry.label for entry in series] == [
        f"{FOLLOWED} ({terms.term('allegiance', 'Independent', 'fr')})",
        f"{rival} ({terms.term('allegiance', 'Empire', 'fr')})",
        *others[:3],
    ]
    followed = series[0]
    assert followed.end == ("46,3 %" if language == "fr" else "46.3%")
    assert followed.segments == [[(EARLIER.timestamp(), 0.463), (NOW.timestamp(), 0.48)]]
    assert followed.width == 2.6 and followed.color == QColor(theme.color("followed"))
    assert followed.value_at(NOW.timestamp()) == 0.48
    assert all(entry.end is None and entry.width == 1.4 for entry in series[1:])
    assert series[1].segments == [[(EARLIER.timestamp(), 0.3), (NOW.timestamp(), 0.35)]]
    colors = theme.palette().series
    assert [entry.color.name() for entry in series[1:]] == [QColor(colors[i % len(colors)]).name() for i in range(2, 6)]
    assert options["x_range"] == SPAN and options["now"] == NOW.timestamp()
    assert options["marker_color"] == theme.color("followed")
    assert options["markers"] == [
        (
            datetime(2026, 10, 8, 14, tzinfo=UTC).timestamp(),
            "08/10 14h UTC · 1 mission" if language == "fr" else "8 Oct 14:00 UTC · 1 mission",
        )
    ]
    assert options["marker_label"] == (
        f"tes actions pour {FOLLOWED}" if language == "fr" else f"your actions for {FOLLOWED}"
    )
    assert data == before
    assert share.influence_table(data["factions"]) == public_fr
    assert share.influence_table(data["factions"], lang=i18n.lang("en")) == public_en
    assert "48,0%" in public_fr and "48.0%" in public_en


def test_missing_history_and_unreadable_timestamps_publish_no_artificial_terminal(language: str) -> None:
    for data in ({}, {"factions": [{"faction": FOLLOWED, "followed": True}]}, followed_data(0.0)):
        if "influence_series" in data:
            data["influence_series"][FOLLOWED] = [("unreadable", 0.0), (None, 0.4)]
        before = copy.deepcopy(data)
        series, options = project(data).calls[0]
        assert series == []
        assert options["markers"] == [] and options["marker_label"] == ""
        assert options["x_range"] == SPAN and options["now"] == NOW.timestamp()
        assert options["empty"] == i18n.tr("historique d'influence en cours de constitution (archives EDDN)")
        assert options["tip"] == i18n.tr(powerplay_qt.INFLUENCE_TIP)
        assert data == before


def test_none_keeps_followed_type_error_and_nonfollowed_lazy_terminal(language: str) -> None:
    data = followed_data(None)
    receipt = ChartReceipt()
    with pytest.raises(TypeError):
        project(data, receipt)
    assert receipt.calls == []
    data["factions"][0]["followed"] = False
    series, _options = project(data).calls[0]
    assert series[0].end is None and series[0].segments == [[(NOW.timestamp(), None)]]
