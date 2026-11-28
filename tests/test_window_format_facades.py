# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Window format facades keep their original quantities, rounding and clock ownership."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from PySide6.QtGui import QColor, QFont, QFontInfo, QFontMetrics, QPalette
from PySide6.QtWidgets import QApplication

from emerit import candidates, i18n, score, share, strategy, trials
from emerit.app import charts_qt, frame_view, theme, track_view
from emerit.powerplay import cycle_id

NOW = datetime(2026, 10, 8, 14, 17, tzinfo=UTC)


@pytest.fixture(params=["fr", "en"])
def language(request: pytest.FixtureRequest):
    i18n.install(request.param)
    try:
        yield request.param
    finally:
        i18n.install("fr")


@pytest.mark.parametrize(
    "value,integer,signed",
    [
        (None, "?", "?"),
        (0, "0", "0"),
        (-0.49, "0", "0"),
        (0.49, "0", "0"),
        (-0.51, "-1", "−1"),
        (0.51, "1", "+1"),
        (2.5, "2", "+2"),
        (12345.5, "12|346", "+12|346"),
        (-12345.5, "-12|346", "−12|346"),
    ],
)
def test_integer_facades_keep_distinct_sentinels_and_sign_after_rounding(
    language: str, value: Any, integer: str, signed: str
) -> None:
    separator = "\u202f" if language == "fr" else ","
    assert track_view.num(value) == integer.replace("|", separator)
    assert track_view.signed(value) == signed.replace("|", separator)
    assert frame_view.thousands(value) == ("0" if value is None else integer.replace("|", separator))
    if value is not None:
        assert charts_qt._points_text(value) == integer.replace("|", separator)


@pytest.mark.parametrize(
    "fraction,digits,sign,fr,en",
    [
        (None, 1, False, "?", "?"),
        (0.0, 1, True, "0,0 %", "0.0%"),
        (-0.0001, 1, True, "0,0 %", "0.0%"),
        (-0.0006, 1, False, "−0,1 %", "−0.1%"),
        (0.0006, 1, True, "+0,1 %", "+0.1%"),
        (0.125, 0, True, "+12 %", "+12%"),
        (-0.125, 2, False, "−12,50 %", "−12.50%"),
        (0.125, 2, False, "12,50 %", "12.50%"),
    ],
)
def test_track_percent_keeps_precision_and_rounded_zero_policy(
    language: str, fraction: float | None, digits: int, sign: bool, fr: str, en: str
) -> None:
    assert track_view.pct(fraction, digits, sign=sign) == (fr if language == "fr" else en)


def test_chart_small_negative_retains_its_historical_policy(language: str) -> None:
    assert charts_qt._percent_text(-0.0001) == ("−0,0 %" if language == "fr" else "−0.0%")
    assert track_view.pct(-0.0001) == ("0,0 %" if language == "fr" else "0.0%")
    assert charts_qt._percent_text(0.125) == ("12,5 %" if language == "fr" else "12.5%")


@pytest.mark.parametrize("value", [2**53 + 1, -(2**53 + 1)])
def test_chart_integer_points_do_not_pass_through_float(language: str, value: int) -> None:
    expected = "9\u202f007\u202f199\u202f254\u202f740\u202f993" if language == "fr" else "9,007,199,254,740,993"
    assert charts_qt._points_text(value) == ("-" if value < 0 else "") + expected
    assert abs(value) == 9007199254740993


@pytest.mark.parametrize(
    "value,step,fr,en",
    [
        (-0.25, 0.25, "-0,25", "-0.25"),
        (0.25, 0.25, "0,25", "0.25"),
        (1234.5, 2.5, "1\u202f234,5", "1,234.5"),
        (999.999, 0.25, "1\u202f000,00", "1,000.00"),
        (-999.999, 0.25, "-1\u202f000,00", "-1,000.00"),
        (1234567.0, 1000.0, "1\u202f234\u202f567", "1,234,567"),
        (0.0025, 0.0025, "0,0025", "0.0025"),
    ],
)
def test_axis_groups_after_rounding_and_keeps_ascii_sign_below_one(
    language: str, value: float, step: float, fr: str, en: str
) -> None:
    assert charts_qt.axis_label(value, step) == (fr if language == "fr" else en)


@pytest.mark.parametrize("value,expected", [(float("nan"), "nan"), (float("inf"), "inf"), (-float("inf"), "-inf")])
def test_axis_keeps_preexisting_nonfinite_representations(language: str, value: float, expected: str) -> None:
    assert charts_qt.axis_label(value, 0.25) == expected


@pytest.mark.parametrize(
    "low,high,expected,step",
    [
        (0.0, 1.0, [0.0, 0.25, 0.5, 0.75, 1.0], 0.25),
        (-1.0, 1.0, [-1.0, -0.5, 0.0, 0.5, 1.0], 0.5),
        (0.0, 10.0, [0.0, 2.5, 5.0, 7.5, 10.0], 2.5),
    ],
)
def test_axis_values_step_order_and_unique_labels_do_not_depend_on_language(
    language: str, low: float, high: float, expected: list[float], step: float
) -> None:
    found, actual_step = charts_qt.axis_ticks(low, high)
    assert found == expected and actual_step == step
    labels = [charts_qt.axis_label(value, actual_step) for value in found]
    assert len(labels) == len(set(labels))
    assert all(not label.startswith("-") for value, label in zip(found, labels, strict=True) if value == 0.0)


def local_moment(stamp: str, offset_hours: int) -> datetime:
    """Inject the native local conversion at this helper boundary without a global timezone change."""
    offset = timezone(timedelta(hours=offset_hours))

    class LocalMoment(datetime):
        def astimezone(self, tz: Any = None) -> datetime:
            return super().astimezone(offset if tz is None else tz)

    return LocalMoment.fromisoformat(stamp)


@pytest.mark.parametrize(
    "stamp,now,offset,clock_fr,clock_en,reading_fr,reading_en",
    [
        (
            "2026-10-07T22:15:00+00:00",
            "2026-10-08T08:00:00+00:00",
            2,
            "00:15",
            "00:15",
            "relevé de 00:15",
            "reading of 00:15",
        ),
        (
            "2026-10-07T21:15:00+00:00",
            "2026-10-08T08:00:00+00:00",
            2,
            "07/10 à 23:15",
            "7 Oct at 23:15",
            "relevé du 07/10 à 23:15",
            "reading of 7 Oct at 23:15",
        ),
        (
            "2026-12-31T21:15:00+00:00",
            "2027-01-01T08:00:00+00:00",
            2,
            "31/12 à 23:15",
            "31 Dec at 23:15",
            "relevé du 31/12 à 23:15",
            "reading of 31 Dec at 23:15",
        ),
    ],
)
def test_track_compares_local_days_before_choosing_hour_only(
    language: str, stamp: str, now: str, offset: int, clock_fr: str, clock_en: str, reading_fr: str, reading_en: str
) -> None:
    instant, current = local_moment(stamp, offset), local_moment(now, offset)
    raw = (instant.timestamp(), current.timestamp())
    assert track_view._clock(instant, current) == (clock_fr if language == "fr" else clock_en)
    assert track_view._reading_clock(instant, current) == (reading_fr if language == "fr" else reading_en)
    assert (instant.timestamp(), current.timestamp()) == raw


@pytest.mark.parametrize(
    "first,first_offset,second,second_offset,first_clock,second_clock",
    [
        ("2026-03-29T01:30:00+01:00", 1, "2026-03-29T03:30:00+02:00", 2, "01:30", "03:30"),
        ("2026-10-25T02:30:00+02:00", 2, "2026-10-25T02:30:00+01:00", 1, "02:30", "02:30"),
    ],
)
def test_explicit_dst_offsets_keep_order_and_elapsed_time(
    language: str, first: str, first_offset: int, second: str, second_offset: int, first_clock: str, second_clock: str
) -> None:
    a, b = local_moment(first, first_offset), local_moment(second, second_offset)
    assert b.timestamp() - a.timestamp() == 3600
    assert track_view._clock(a, b) == first_clock and track_view._clock(b, b) == second_clock
    assert a.astimezone(UTC) < b.astimezone(UTC)


def test_frame_keeps_utc_tick_and_explicit_local_day_separate(language: str) -> None:
    now = datetime(2026, 12, 30, 22, tzinfo=UTC)
    context = {"cycle": cycle_id(now), "merits": 12345, "system": None, "journal": None}
    before = copy.deepcopy(context)
    view = frame_view.context_view(context, now, power=None, local=timezone(timedelta(hours=-10)))
    tip = view["tick"]["tip"]
    if language == "fr":
        assert "31/12 à 07:00 UTC" in tip and "30/12 à 21:00" in tip
        assert view["merits"]["text"] == "12\u202f345 mérites ce cycle"
    else:
        assert "31 Dec at 07:00 UTC" in tip and "30 Dec at 21:00" in tip
        assert view["merits"]["text"] == "12,345 merits this cycle"
    assert context == before


def test_track_tick_and_marker_use_utc_with_distinct_minute_precision(language: str) -> None:
    data = {
        "generated_at": NOW.isoformat(),
        "observed_at": NOW.isoformat(),
        "cycle": {"cycle": 321, "tick_at": "2026-10-08T15:17:00Z"},
        "reading": {},
        "track": {
            "faction": "Synthetic <A & B>",
            "faction_actions": [
                {"at": "2026-10-08T14:17:00Z", "field": "missions", "amount": 1},
                {"at": "2026-10-08T14:49:00Z", "field": "influence_up", "amount": 2},
                {"at": "invalid", "field": "missions", "amount": 999},
            ],
        },
    }
    before = copy.deepcopy(data)
    marker = track_view.influence_markers(data)["markers"]
    stamp = "08/10 14h" if language == "fr" else "8 Oct 14:00"
    assert marker == [("2026-10-08T14:00:00Z", stamp + " UTC · 1 mission (+2)")]
    lines = "\n".join(track_view.track_box(data)["lines"])
    assert ("08/10 15:17 UTC" if language == "fr" else "8 Oct 15:17 UTC") in lines
    assert "321" in lines and data == before
    empty = track_view.influence_markers({"track": {"faction_actions": [{"at": "invalid"}]}})
    assert empty == {"markers": [], "label": ""}


def test_axis_hour_precision_and_four_day_boundary_do_not_round_timestamps(language: str) -> None:
    instant = datetime(2026, 10, 8, 14, 37, tzinfo=UTC)
    epoch = instant.timestamp()
    short = "08/10 14h" if language == "fr" else "8 Oct 14h"
    day = "08/10" if language == "fr" else "8 Oct"
    assert charts_qt._axis_time(instant, 4 * 86400) == short
    assert charts_qt._axis_time(instant, 4 * 86400 + 1) == day
    assert instant.timestamp() == epoch and instant.minute == 37


@pytest.fixture(params=["light", "dark"])
def chart(language: str, request: pytest.FixtureRequest):
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    original = app.palette()
    palette = QPalette(original)
    colors = theme.LIGHT if request.param == "light" else theme.DARK
    palette.setColor(QPalette.ColorRole.Window, QColor(colors.card))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(colors.text))
    app.setPalette(palette)
    found = charts_qt.LineChart("Synthetic curve")
    found.setFont(QFont("Segoe UI", 12))
    found.resize(904, 190)
    try:
        yield found
    finally:
        found.close()
        found.deleteLater()
        app.processEvents()
        app.setPalette(original)


def test_actual_chart_fonts_and_full_axis_dates_fit_the_received_budget(chart: Any, language: str) -> None:
    normal, title = QFontInfo(chart._font()), QFontInfo(chart._font(9))
    assert normal.family() == title.family() == "Segoe UI" and (normal.pointSize(), title.pointSize()) == (8, 9)
    metrics = QFontMetrics(chart._font())
    for month in range(1, 13):
        for day in (1, 28):
            for hour in (0, 23):
                text = charts_qt._axis_time(datetime(2026, month, day, hour, 17, tzinfo=UTC), 86400)
                assert metrics.horizontalAdvance(text) <= 80 and metrics.boundingRect(text).height() <= 16


def test_chart_hover_remaps_same_instant_and_keeps_values_segments_and_axis_units(chart: Any, language: str) -> None:
    x0, x1 = NOW.timestamp(), (NOW + timedelta(hours=2)).timestamp()
    segments = [[(x0, 1234.0), (x1, 2234.0)]]
    series = charts_qt.Series("Synthetic", QColor("#102030"), copy.deepcopy(segments))
    chart.set_data([series], percent=False, x_range=(x0, x1), now=x1)
    layout = chart._layout()
    moment = x0 + 3600
    point = chart._to_point(layout, moment, layout.y0)
    text = chart.hover_text(point.x())
    assert text.splitlines()[:2] == (
        ["08/10 15:17 UTC", "Synthetic : 1\u202f734"] if language == "fr" else ["8 Oct 15:17 UTC", "Synthetic: 1,734"]
    )
    assert series.segments == segments and chart.x_range == (x0, x1)
    assert series.value_at(moment) == 1734.0
    chart.percent = True
    ticks, step, labels = chart._axis(-0.0025, 0.0025)
    assert ticks == [-0.2, 0.0, 0.2] and step == 0.2
    assert len(ticks) == len(labels) == len(set(labels))
    assert labels[0].startswith("−") and all(label.endswith(" %" if language == "fr" else "%") for label in labels)
    assert series.segments == segments


def test_interface_language_does_not_change_public_or_backend_formats(language: str) -> None:
    assert score.fmt_merits(12345.5) == "12\u202f346" and score.fmt_merits(None) == "-"
    assert candidates.fmt_population(1_250_000) == "1,2 M"
    assert trials.fmt_stamp("2026-10-08T14:37:00Z") == "08/10 14:37"
    assert trials.fmt_stamp("invalid") == trials.fmt_stamp(None) == "?"
    assert trials.fmt_duration(3720) == "1 h 02"
    assert strategy._num(12345) == "12\u202f345"
    assert share.credits_text(12500000) == "12,5 M cr"
    assert share.credits_text(12500000, i18n.lang("en")) == "12.5 M cr"
