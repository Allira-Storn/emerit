# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Sessions UI formats preserve facts, scalar protocols and their evaluation order."""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from emerit import i18n, trials
from emerit.app import sessions_qt, sessions_view
from emerit.powerplay import parse_timestamp
from emerit.score import fmt_merits

STAMP = "2026-10-08T14:05:00Z"
BIG = 2**53 + 1
ADDRESS = 2**63 - 1


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    previous = i18n.current()
    i18n.install(request.param)
    yield request.param
    i18n.install(previous)


def _pick(language: str, french: str, english: str) -> str:
    return french if language == "fr" else english


def _row(**changes: Any) -> dict[str, Any]:
    row = {
        "session_id": 7,
        "sale_id": 8,
        "system_address": ADDRESS,
        "star_system": "<A & B>",
        "started_at": STAMP,
        "sold_at": STAMP,
        "duration_s": 3661,
        "loop_s": 3661,
        "tons": 1234,
        "tons_per_hour": 1234.5,
        "prospected": 1234,
        "refined": {"iridium": 1234},
        "ejected": {"iridium": 1000},
        "sell_price": 1234.5,
        "merits": 1234,
        "merits_per_ton": 5.06,
        "predicted_per_hour": 1234.5,
        "predicted_confidence": "C",
        "predicted_at": "2026-10-08T13:00:00Z",
        "measured_per_hour": 1234.5,
        "mining_per_hour": None,
        "ratio": 1.5,
        "source": ADDRESS - 1,
        "target": ADDRESS,
        "source_name": "Source",
        "target_name": "<A & B>",
        "points": 1234.5,
        "drones_per_ton": 1.2345,
        "ejected_tons": 1000,
        "projection_text": "projection brute : 180,5 t",
        "drones_text": "drones : 1234",
        "phases_text": "phases : 180,5 t",
        "excluded_text": "exclusions : 1234",
        "reconnect_text": "reconnexion : 1234",
    }
    row.update(changes)
    return row


def _view() -> dict[str, Any]:
    return {
        "sessions": [_row()],
        "sales": [_row()],
        "loops": [_row()],
        "ledger": [_row()],
        "summary": {
            "sessions": 1234,
            "sales": 1234,
            "tons": 1234,
            "mining_seconds": 3661,
            "tons_per_hour": 1234.5,
            "paired_sales": 1234,
            "merits_per_ton": 5.06,
            "merits_per_hour": 1234.5,
            "loops": 1234,
            "best_sale": {
                "merits_per_ton": 5.06,
                "commodity": "iridium",
                "station_name": "<Station & name>",
                "sold_at": STAMP,
                "tons": 1234,
                "merits": 1234,
            },
        },
        "loops_summary": {"loops": 1234, "reconnects": 1234, "reconnect_s": 60, "drones_per_ton": 1.2345},
        "text": "canonical core document : 180,5 t",
    }


def test_all_tables_and_tiles_keep_the_same_raw_facts(language: str) -> None:
    view = _view()
    raw = json.dumps(view, sort_keys=True)
    tables = sessions_view.tables(view)
    grouped = _pick(language, "1\u202f234", "1,234")
    assert [len(tables[key]["columns"]) for key in ("sessions", "sales", "loops", "ledger")] == [12, 11, 9, 7]
    rows = {key: value["rows"][0] for key, value in tables.items()}
    assert {row["key"] for row in rows.values()} == {"session:7", "sale:8", f"loop:{STAMP}", "ledger:7"}
    assert all(row["address"] == ADDRESS and row["name"] == "<A & B>" for row in rows.values())
    assert rows["sessions"]["cells"][7] == [grouped, 1234.0, None]
    assert rows["sessions"]["cells"][8] == [grouped, 1234.5, None]
    assert rows["sessions"]["cells"][9] == [grouped, 1234.0, None]
    assert rows["sales"]["cells"][4] == [grouped, 1234.0, None]
    assert rows["sales"]["cells"][5] == [grouped, 1234.5, None]
    assert rows["sales"]["cells"][7] == [_pick(language, "5,1", "5.1"), 5.06, None]
    assert rows["loops"]["cells"][4] == [_pick(language, "1,23", "1.23"), 1.2345, None]
    assert rows["loops"]["cells"][2][0].startswith(grouped + " (")
    assert rows["loops"]["cells"][8] == [view["loops"][0]["projection_text"], None, None]
    assert rows["ledger"]["cells"][6] == ["-", None, None]
    assert rows["ledger"]["cells"][3] == [_pick(language, "Indisponible", "Unavailable"), None, None]
    for key, row in rows.items():
        assert row["cells"][0][1] == STAMP
        assert row["cells"][0][2] == _pick(language, "08/10 14:05 UTC", "8 Oct 14:05 UTC")
        assert tables[key]["numeric"] == sessions_view.NUMERIC[key]
        assert len(tables[key]["help"]) == len(tables[key]["columns"])
    tiles = sessions_view.tiles(view)
    assert len(tiles) == 4 and tiles[0][1] == tiles[1][1] == grouped
    assert grouped in tiles[2][1] and grouped in tiles[1][2][-1]
    assert _pick(language, "1,23", "1.23") in tiles[2][2][1]
    assert json.dumps(view, sort_keys=True) == raw


@pytest.mark.parametrize("value", (BIG, -BIG))
def test_direct_integer_text_is_exact_but_the_old_float_key_is_not(language: str, value: int) -> None:
    session = sessions_view._sessions({"sessions": [_row(tons=value, prospected=value)]}, None)[0]
    expected = f"{value:,}".replace(",", "\u202f") if language == "fr" else f"{value:,}"
    assert session["cells"][7] == [expected, float(value), None]
    assert session["cells"][9] == [expected, float(value), None]
    assert int(session["cells"][7][1]) != value


class _Scalar:
    def __init__(self, trace: list[str], *, name: str = "value", error: str | None = None) -> None:
        self.trace, self.name, self.error = trace, name, error

    def __str__(self) -> str:
        self.trace.append("str:" + self.name)
        if self.error == "str":
            raise ValueError("str refusal")
        return "001.50"

    def __format__(self, spec: str) -> str:
        self.trace.append("format:" + self.name + ":" + spec)
        if self.error == "format":
            raise ValueError("format refusal")
        return "formatted" if not spec else "metric"

    def __float__(self) -> float:
        self.trace.append("float:" + self.name)
        if self.error == "float":
            raise TypeError("float refusal")
        return 1.5


@pytest.mark.parametrize("error", (None, "str", "float"))
def test_session_tons_keeps_str_before_float_and_their_refusals(language: str, error: str | None) -> None:
    trace: list[str] = []
    row = _row(tons=_Scalar(trace, error=error))
    if error:
        with pytest.raises(ValueError if error == "str" else TypeError):
            sessions_view._sessions({"sessions": [row]}, None)
    else:
        result = sessions_view._sessions({"sessions": [row]}, None)[0]
        assert result["cells"][7] == ["001.50", 1.5, None]
    assert trace == (["str:value"] if error == "str" else ["str:value", "float:value"])


@pytest.mark.parametrize("value", (None, True, "001.50", 1.5, -0.0, float("nan"), float("inf")))
def test_noninteger_tons_keeps_its_literal_and_none_sentinel(language: str, value: Any) -> None:
    cell = sessions_view._sessions({"sessions": [_row(tons=value)]}, None)[0]["cells"][7]
    if value is None:
        assert cell == ["-", None, None]
    else:
        assert cell[0] == str(value)
        assert math.isnan(cell[1]) if math.isnan(float(value)) else cell[1] == float(value)


class _Reads(dict[str, Any]):
    def __init__(self, trace: list[str], **values: Any) -> None:
        super().__init__(values)
        self.trace = trace

    def get(self, key: str, default: Any = None) -> Any:
        if key in ("tons", "ejected_tons", "sell_price"):
            self.trace.append("get:" + key)
        return super().get(key, default)

    def __getitem__(self, key: str) -> Any:
        if key == "ejected_tons":
            self.trace.append("item:" + key)
        return super().__getitem__(key)


@pytest.mark.parametrize("format_error", (False, True))
def test_loop_suffix_reads_both_values_before_formats_even_when_none_discards_text(
    language: str, format_error: bool
) -> None:
    trace: list[str] = []
    row = _Reads(trace, **_row(tons=None, ejected_tons=_Scalar(trace, name="ejected")))
    reads = 0
    original_get = row.get

    def get(key: str, default: Any = None) -> Any:
        nonlocal reads
        result = original_get(key, default)
        if key == "tons":
            reads += 1
            if reads == 2:
                return _Scalar(trace, name="tons", error="format" if format_error else None)
        return result

    row.get = get  # type: ignore[method-assign]
    if format_error:
        with pytest.raises(ValueError, match="format refusal"):
            sessions_view._loops({"loops": [row]})
    else:
        result = sessions_view._loops({"loops": [row]})[0]
        assert result["cells"][2] == ["-", None, None]
    assert trace == [
        "get:tons",
        "get:ejected_tons",
        "get:tons",
        "item:ejected_tons",
        "format:tons:",
    ] + ([] if format_error else ["format:ejected:"])


def test_sale_price_keeps_the_two_distinct_gets(language: str, monkeypatch: pytest.MonkeyPatch) -> None:
    trace: list[str] = []
    row = _Reads(trace, **_row())
    original_get = row.get
    reads = 0

    def get(key: str, default: Any = None) -> Any:
        nonlocal reads
        result = original_get(key, default)
        if key == "sell_price":
            reads += 1
            return 1234 if reads == 1 else 2222
        return result

    row.get = get  # type: ignore[method-assign]
    monkeypatch.setattr(sessions_view.sheet, "sale_control", lambda row: "unchanged control")
    cell = sessions_view._sales({"sales": [row]})[0]["cells"][5]
    assert cell == [_pick(language, "2\u202f222", "2,222"), 1234.0, None]
    assert trace.count("get:sell_price") == 2


@pytest.mark.parametrize("site", ("reconnect", "ledger"))
def test_later_duration_refusal_precedes_an_earlier_empty_format(language: str, site: str) -> None:
    trace: list[str] = []

    class Duration:
        def __int__(self) -> int:
            trace.append("duration")
            raise TypeError("duration refusal")

    count = _Scalar(trace, error="format")
    with pytest.raises(TypeError, match="duration refusal"):
        if site == "reconnect":
            sessions_view.tiles({"loops_summary": {"loops": 1, "reconnects": count, "reconnect_s": Duration()}})
        else:
            sessions_view._ledger({"ledger": [_row(merits=count, loop_s=Duration())]})
    assert trace == ["duration"]


@pytest.mark.parametrize("value", (999.5, 1234.5, -0.4, float("nan"), float("inf"), -BIG))
def test_native_direct_metric_keeps_its_f0_rounding_and_sign(language: str, value: Any) -> None:
    view = {"summary": {"sessions": 1, "tons": 1, "mining_seconds": 60, "tons_per_hour": value}}
    expected = f"{value:,.0f}".replace(",", "\u202f") if language == "fr" else f"{value:,.0f}"
    assert expected in sessions_view.tiles(view)[0][2][1]


def test_direct_metric_uses_identity_and_preserves_foreign_format_protocol(language: str) -> None:
    trace: list[str] = []

    class Meta(type):
        def __eq__(self, other: Any) -> bool:
            raise AssertionError("type equality forbidden")

        def __hash__(self) -> int:
            raise AssertionError("type hashing forbidden")

    class Metric(metaclass=Meta):
        def __format__(self, spec: str) -> str:
            trace.append(spec)
            assert spec == ".0f"
            return "native protocol"

    view = {"summary": {"sessions": 1, "tons": 1, "mining_seconds": 60, "tons_per_hour": Metric()}}
    assert "native protocol" in sessions_view.tiles(view)[0][2][1]
    assert trace == [".0f"]


@pytest.mark.parametrize("kind", ("int-subclass", "float-subclass", "bool", "decimal", "string"))
def test_other_direct_metric_types_keep_the_old_spec_or_refusal(language: str, kind: str) -> None:
    trace: list[str] = []

    class Integer(int):
        def __format__(self, spec: str) -> str:
            trace.append(spec)
            return "integer subclass"

    class Floating(float):
        def __format__(self, spec: str) -> str:
            trace.append(spec)
            return "float subclass"

    value = {
        "int-subclass": Integer(1234),
        "float-subclass": Floating(1234),
        "bool": True,
        "decimal": Decimal("1234.5"),
        "string": "1234.5",
    }[kind]
    view = {"summary": {"sessions": 1, "tons": 1, "mining_seconds": 60, "tons_per_hour": value}}
    if kind == "string":
        with pytest.raises(ValueError):
            sessions_view.tiles(view)
    else:
        expected = {
            "int-subclass": "integer subclass",
            "float-subclass": "float subclass",
            "bool": "1",
            "decimal": "1234",
        }[kind]
        assert expected in sessions_view.tiles(view)[0][2][1]
    assert trace == ([".0f"] if kind.endswith("subclass") else [])


def test_direct_metric_guard_and_getitem_remain_distinct(language: str) -> None:
    trace: list[str] = []

    class Summary(dict[str, Any]):
        def get(self, key: str, default: Any = None) -> Any:
            if key == "tons_per_hour":
                trace.append("get")
                return True
            return super().get(key, default)

        def __getitem__(self, key: str) -> Any:
            if key == "tons_per_hour":
                trace.append("item")
                return None
            return super().__getitem__(key)

    with pytest.raises(TypeError):
        sessions_view.tiles({"summary": Summary(sessions=1, tons=1, mining_seconds=60)})
    assert trace == ["get", "item"]


def test_count_subclasses_keep_str_and_empty_format_separate(language: str) -> None:
    trace: list[str] = []

    class Count(int):
        def __str__(self) -> str:
            trace.append("str")
            return "count STR"

        def __format__(self, spec: str) -> str:
            trace.append("format:" + spec)
            return "count FORMAT"

    tiles = sessions_view.tiles({"summary": {"sales": Count(1234), "paired_sales": Count(1234)}})
    assert tiles[0][1] == "count STR" and "count FORMAT" in tiles[0][2][0]
    assert trace == ["format:", "str"]


def test_goods_groups_only_the_normalized_counts_and_keeps_their_order(language: str) -> None:
    text = sessions_view._goods({"iridium": 1234, "gold": 1000, "platinum": True}, {"gold": 1234})
    first = _pick(language, "1\u202f234", "1,234")
    second = _pick(language, "1\u202f000", "1,000")
    assert text.index(first) < text.index(second)
    assert "Platinum" not in text and "Platine" not in text
    assert text.endswith(_pick(language, first + " t larguées", first + " t jettisoned"))


def test_refined_column_keeps_the_ungrouped_key_and_the_old_1000_110_sort(language: str) -> None:
    rows = sessions_view._sessions(
        {"sessions": [_row(refined={"iridium": count}, ejected={}) for count in (1000, 110)]}, None
    )
    word = sessions_view.sheet.plain(sessions_view.sheet.marked_term("commodity", "iridium", short=True))
    cells = [row["cells"][10] for row in rows]
    assert cells[0][0] == word + " " + _pick(language, "1\u202f000", "1,000")
    assert cells[1][0] == word + " 110"
    assert [cell[1] for cell in cells] == [(word + " 1000").casefold(), (word + " 110").casefold()]
    assert sorted(rows, key=lambda row: row["cells"][10][1]) == rows


@pytest.mark.parametrize(
    ("refined", "ejected", "ordered", "thrown"),
    (
        (None, None, (), 0),
        ({}, {"iridium": 1000}, (), 1000),
        ({"iridium": 1000, "gold": 110}, {"gold": 1234}, (("iridium", 1000), ("gold", 110)), 1234),
        ({"iridium": BIG, "gold": -BIG}, {"gold": BIG}, (("iridium", BIG), ("gold", -BIG)), BIG),
        ({"platinum": True, "gold": 1.5, "iridium": 1000}, {"gold": True, "iridium": 110}, (("iridium", 1000),), 110),
    ),
)
def test_refined_keys_keep_the_old_quantities_suffix_and_filters(
    language: str, refined: Any, ejected: Any, ordered: tuple[tuple[str, int], ...], thrown: int
) -> None:
    row = _row(refined=refined, ejected=ejected)
    untouched = copy.deepcopy(row)
    cell = sessions_view._sessions({"sessions": [row]}, None)[0]["cells"][10]
    words = {
        name: sessions_view.sheet.plain(sessions_view.sheet.marked_term("commodity", name, short=True))
        for name, _count in ordered
    }
    old_text = ", ".join(f"{words[name]} {count}" for name, count in ordered) or _pick(language, "rien", "nothing")
    new_text = ", ".join(
        words[name] + " " + (f"{count:,}".replace(",", "\u202f") if language == "fr" else f"{count:,}")
        for name, count in ordered
    ) or _pick(language, "rien", "nothing")
    if thrown:
        old_text += _pick(language, f" · {thrown} t larguées", f" · {thrown} t jettisoned")
        grouped = f"{thrown:,}".replace(",", "\u202f") if language == "fr" else f"{thrown:,}"
        new_text += _pick(language, f" · {grouped} t larguées", f" · {grouped} t jettisoned")
    assert cell[:2] == [new_text, old_text.casefold()]
    assert row == untouched


def test_goods_reuses_each_count_prefix_and_suffix_then_marks_both_channels_once(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    refined, ejected = {"gold": 1234, "iridium": 110}, {"gold": 1000}
    trace: list[str] = []
    plain_calls: list[str] = []
    tip_calls: list[str] = []
    counts, marked, translate = sessions_view._counts, sessions_view.sheet.marked_term, sessions_view.tr
    plain, tips = sessions_view.sheet.plain, sessions_view.sheet.term_tips

    def count(value: Any) -> dict[str, int]:
        trace.append("refined" if value is refined else "ejected")
        return counts(value)

    def prefix(family: str, key: Any, **kwargs: Any) -> str:
        trace.append("term:" + key)
        return marked(family, key, **kwargs)

    def tr(message: str) -> str:
        trace.append("tr:" + message)
        return translate(message)

    def plain_spy(fragment: str) -> str:
        plain_calls.append(fragment)
        return plain(fragment)

    def tips_spy(fragment: str) -> str:
        tip_calls.append(fragment)
        return tips(fragment)

    monkeypatch.setattr(sessions_view, "_counts", count)
    monkeypatch.setattr(sessions_view.sheet, "marked_term", prefix)
    monkeypatch.setattr(sessions_view, "tr", tr)
    monkeypatch.setattr(sessions_view.sheet, "plain", plain_spy)
    monkeypatch.setattr(sessions_view.sheet, "term_tips", tips_spy)
    display, historical = sessions_view._goods(refined, ejected, with_sort=True)
    assert trace == ["refined", "term:gold", "term:iridium", "ejected", "tr:{0} t larguées"]
    cell = sessions_view._marked(display, sort_fragment=historical)
    assert plain_calls == [display, historical] and tip_calls == [display]
    assert cell == [plain(display), plain(historical).casefold(), tips(display) or None]
    trace.clear()
    assert sessions_view._goods(refined, ejected) == display
    assert trace == ["refined", "term:gold", "term:iridium", "ejected", "tr:{0} t larguées"]
    plain_calls.clear()
    tip_calls.clear()
    assert sessions_view._marked(display) == [cell[0], cell[0].casefold(), cell[2]]
    assert plain_calls == [display] and tip_calls == [display]


def test_refined_getters_stay_once_at_the_original_cell_position(language: str) -> None:
    trace: list[str] = []

    class Reads(dict[str, Any]):
        def get(self, key: str, default: Any = None) -> Any:
            if key in ("prospected", "refined", "ejected", "end_reason"):
                trace.append(key)
            return super().get(key, default)

    sessions_view._sessions({"sessions": [Reads(_row())]}, None)
    assert trace == ["prospected", "refined", "ejected", "end_reason", "end_reason"]


@pytest.mark.parametrize("stage", ("refined", "term", "ejected"))
def test_refined_refusals_do_not_repeat_or_advance_the_other_channel(
    language: str, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    refined, ejected = {"gold": 1000}, {"gold": 110}
    trace: list[str] = []
    counts, marked = sessions_view._counts, sessions_view.sheet.marked_term

    def count(value: Any) -> dict[str, int]:
        point = "refined" if value is refined else "ejected"
        trace.append(point)
        if point == stage:
            raise TypeError("count refusal")
        return counts(value)

    def prefix(family: str, key: Any, **kwargs: Any) -> str:
        trace.append("term")
        if stage == "term":
            raise ValueError("term refusal")
        return marked(family, key, **kwargs)

    monkeypatch.setattr(sessions_view, "_counts", count)
    monkeypatch.setattr(sessions_view.sheet, "marked_term", prefix)
    with pytest.raises(ValueError if stage == "term" else TypeError, match="refusal"):
        sessions_view._sessions({"sessions": [_row(refined=refined, ejected=ejected)]}, None)
    assert (
        trace == {"refined": ["refined"], "term": ["refined", "term"], "ejected": ["refined", "term", "ejected"]}[stage]
    )


@pytest.mark.parametrize("value", (0, None))
def test_zero_and_missing_keep_their_separate_keys_and_guards(language: str, value: Any) -> None:
    view = {
        "sessions": [_row(tons=value, tons_per_hour=value, prospected=value)],
        "loops": [_row(merits=value, points=value, ejected_tons=0)],
        "ledger": [_row(predicted_per_hour=value, ratio=None)],
        "summary": {},
        "loops_summary": {},
    }
    tables = sessions_view.tables(view)
    assert tables["sessions"]["rows"][0]["cells"][8] == ["-", None if value is None else 0.0, None]
    assert tables["sessions"]["rows"][0]["cells"][9] == ["0", 0.0, None]
    assert tables["loops"]["rows"][0]["cells"][7] == ["-", 0.0, None]
    predicted = tables["ledger"]["rows"][0]["cells"][3]
    assert predicted == [sessions_view.tr(sessions_view.NO_PREDICTION), None, None]
    assert tables["ledger"]["rows"][0]["cells"][6] == ["-", None, None]
    assert sessions_view.tiles(view) == []


def test_generic_number_and_public_core_defaults_are_unchanged(language: str) -> None:
    assert sessions_view._number(180.5, "fractional projection") == ["fractional projection", 180.5, None]
    assert sessions_view._number(1.5, "") == ["", 1.5, None]
    assert sessions_view._number(None, "discarded") == ["-", None, None]
    assert sessions_view._duration(None) == ["-", None, None]
    assert trials.fmt_duration(None) == "?"
    assert trials.fmt_duration(90_061) == "25 h 01"
    assert fmt_merits(1234.5) == "1\u202f234"
    assert trials.fmt_stamp(STAMP) == "08/10 14:05"


def test_stamp_preserves_three_reads_two_parser_owners_and_native_local_time(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace: list[str] = []
    strings = iter(("2026-12-31T23:05:00Z", "different key", "2026-10-25T01:35:00Z"))

    class Stamp:
        def __bool__(self) -> bool:
            trace.append("bool")
            return True

        def __str__(self) -> str:
            trace.append("str")
            return next(strings)

    class Moment:
        def astimezone(self) -> datetime:
            trace.append("local")
            return datetime(2027, 1, 1, 1, 5, tzinfo=timezone(timedelta(hours=2)))

    def parse1(text: str) -> Any:
        trace.append("parse1:" + text)
        return Moment()

    def parse2(text: str) -> datetime:
        trace.append("parse2:" + text)
        return parse_timestamp(text)

    original_tr = sessions_view.tr

    def translate(text: str) -> str:
        trace.append("tr")
        return original_tr(text)

    monkeypatch.setattr(sessions_view, "parse_timestamp", parse1)
    monkeypatch.setattr(trials, "parse_timestamp", parse2)
    monkeypatch.setattr(sessions_view, "tr", translate)
    assert sessions_view._stamp(Stamp()) == [
        _pick(language, "01/01 01:05", "1 Jan 01:05"),
        "different key",
        _pick(language, "25/10 01:35 UTC", "25 Oct 01:35 UTC"),
    ]
    assert trace == [
        "bool",
        "str",
        "parse1:2026-12-31T23:05:00Z",
        "local",
        "str",
        "tr",
        "str",
        "parse2:2026-10-25T01:35:00Z",
    ]


@pytest.mark.parametrize("stage", ("str1", "parse1", "local", "str2", "tr", "str3", "parse2"))
@pytest.mark.parametrize("error_type", (ValueError, TypeError))
def test_stamp_catches_only_the_two_historical_value_error_boundaries(
    language: str, monkeypatch: pytest.MonkeyPatch, stage: str, error_type: type[Exception]
) -> None:
    trace: list[str] = []

    def mark(name: str) -> None:
        trace.append(name)
        if name == stage:
            raise error_type("protocol refusal")

    class Stamp:
        calls = 0

        def __str__(self) -> str:
            self.calls += 1
            mark("str" + str(self.calls))
            return STAMP

    class Moment:
        def astimezone(self) -> datetime:
            mark("local")
            return datetime(2026, 10, 8, 16, 5, tzinfo=timezone(timedelta(hours=2)))

    def parse1(text: str) -> Any:
        mark("parse1")
        return Moment()

    def parse2(text: str) -> datetime:
        mark("parse2")
        return parse_timestamp(text)

    original_tr = sessions_view.tr

    def translate(text: str) -> str:
        mark("tr")
        return original_tr(text)

    monkeypatch.setattr(sessions_view, "parse_timestamp", parse1)
    monkeypatch.setattr(trials, "parse_timestamp", parse2)
    monkeypatch.setattr(sessions_view, "tr", translate)
    caught = error_type is ValueError and stage in ("str1", "parse1", "parse2")
    if caught:
        result = sessions_view._stamp(Stamp())
        assert result == ["?", "", None] if stage != "parse2" else result[2] == "? UTC"
    else:
        with pytest.raises(error_type, match="protocol refusal"):
            sessions_view._stamp(Stamp())
    stages = ["str1", "parse1", "local", "str2", "tr", "str3", "parse2"]
    assert trace == stages[: stages.index(stage) + 1]


@pytest.mark.parametrize("value", (None, "", "not a date"))
def test_stamp_initial_sentinels_avoid_further_reads(language: str, value: Any) -> None:
    assert sessions_view._stamp(value) == ["?", "", None]


@pytest.mark.parametrize("third", ("", "invalid"))
def test_third_stamp_read_has_its_own_empty_and_invalid_replis(language: str, third: str) -> None:
    class Stamp:
        texts = iter((STAMP, "key", third))

        def __str__(self) -> str:
            return next(self.texts)

    result = sessions_view._stamp(Stamp())
    assert result[1:] == ["key", "? UTC"]


class _Sized:
    def __init__(self, trace: list[Any], first: int, second: int | Exception) -> None:
        self.trace, self.first, self.second, self.calls = trace, first, second, 0

    def __bool__(self) -> bool:
        return True

    def __len__(self) -> int:
        self.calls += 1
        self.trace.append("len" + str(self.calls))
        value = self.first if self.calls == 1 else self.second
        if isinstance(value, Exception):
            raise value
        return value


def _page(rows: Any, key: str, limit: int, trace: list[Any]) -> SimpleNamespace:
    return SimpleNamespace(
        data={key: rows},
        current_view=lambda: key,
        limit=limit,
        shown_label=SimpleNamespace(setText=lambda text: trace.append(("text", text))),
        more_button=SimpleNamespace(
            hide=lambda: trace.append("hide"), setVisible=lambda value: trace.append(("more", value))
        ),
    )


@pytest.mark.parametrize(
    "key,limit,count",
    (
        ("sessions", 30, 0),
        ("sales", 30, 1),
        ("loops", 0, 2),
        ("ledger", 0, 1234),
        ("sessions", 100, 1234),
        ("sales", 0, 0),
    ),
)
def test_real_row_counter_uses_raw_cardinal_and_the_current_view(
    language: str, monkeypatch: pytest.MonkeyPatch, key: str, limit: int, count: int
) -> None:
    trace: list[Any] = []
    counts: list[int] = []
    original = i18n.Lang.ntr

    def ntr(lang: i18n.Lang, singular: str, plural: str, raw: int) -> str:
        counts.append(raw)
        return original(lang, singular, plural, raw)

    monkeypatch.setattr(i18n.Lang, "ntr", ntr)
    page = _page([None] * count, key, limit, trace)
    page.data["unused"] = [None] * 99
    sessions_qt.SessionsPage._show_count(page)
    grouped = f"{count:,}".replace(",", "\u202f") if language == "fr" else f"{count:,}"
    singular = count <= 1 if language == "fr" else count == 1
    noun = _pick(language, "ligne" if singular else "lignes", "row" if singular else "rows")
    ending = (
        _pick(language, "affichée" if singular else "affichées", "shown")
        if limit
        else _pick(language, "tout est affiché", "all shown")
    )
    assert trace[0] == ("text", grouped + " " + noun + (" " if limit else ", ") + ending)
    assert trace[1] == (("more", count >= limit) if limit else "hide")
    assert counts == [count]


@pytest.mark.parametrize("second", (0, 100, ValueError("second len refusal")))
def test_more_reads_len_again_after_settext(language: str, second: int | Exception) -> None:
    trace: list[Any] = []
    page = _page(_Sized(trace, 1, second), "sessions", 30, trace)
    if isinstance(second, Exception):
        with pytest.raises(ValueError, match="second len refusal"):
            sessions_qt.SessionsPage._show_count(page)
    else:
        sessions_qt.SessionsPage._show_count(page)
        assert trace[-1] == ("more", second >= 30)
    assert trace[:3] == ["len1", ("text", _pick(language, "1 ligne affichée", "1 row shown")), "len2"]


def test_unlimited_big_counter_has_one_len_and_never_reads_the_second(language: str) -> None:
    trace: list[Any] = []
    page = _page(_Sized(trace, BIG, AssertionError("no second len")), "ledger", 0, trace)
    sessions_qt.SessionsPage._show_count(page)
    number = _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993")
    assert trace == [
        "len1",
        ("text", number + _pick(language, " lignes, tout est affiché", " rows, all shown")),
        "hide",
    ]


def test_missing_data_counter_and_unmatched_ticket_do_not_mutate_admitted_data(language: str) -> None:
    trace: list[Any] = []
    page = _page([], "sessions", 30, trace)
    page.data = None
    sessions_qt.SessionsPage._show_count(page)
    assert trace == [("text", _pick(language, "0 ligne affichée", "0 rows shown")), ("more", False)]
    original = copy.deepcopy(_view())
    page.data, page._ticket = original, 3
    sessions_qt.SessionsPage.apply(page, (2, {"sessions": []}))
    assert page.data is original and page.data == _view()
