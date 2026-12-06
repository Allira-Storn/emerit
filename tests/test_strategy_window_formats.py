# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Strategy window formats preserve raw decisions, public payloads and historical helper contracts."""

from __future__ import annotations

import copy
import html
import re
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from types import MethodType, SimpleNamespace
from typing import Any

import pytest

from emerit import i18n, share, strategy, terms
from emerit.app import card_view, strategy_qt, theme, units
from tests.test_market_selection_privacy import private_views  # noqa: F401
from tests.test_strategy import NOW

BIG = 2**53 + 1
TICK = "2026-10-08T14:05:00Z"


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    i18n.install(request.param)
    yield request.param
    i18n.install("fr")


class TextReceipt:
    def __init__(self) -> None:
        self.text = ""
        self.tip = ""
        self.visible = False

    def setText(self, text: str) -> None:
        self.text = text

    def setToolTip(self, text: str) -> None:
        self.tip = text

    def setVisible(self, visible: bool) -> None:
        self.visible = visible


class TileReceipt(TextReceipt):
    def __init__(self) -> None:
        super().__init__()
        self.kind = ""
        self.hint = ""
        self.actionable = False

    def set_actionable(self, enabled: bool) -> None:
        self.actionable = enabled

    def show_parts(self, title: str, parts: list[Any], lines: list[str]) -> None:
        self.title, self.parts, self.lines = title, parts, lines

    def show_values(self, title: str, value: str, lines: list[str]) -> None:
        self.title, self.value, self.lines = title, value, lines

    def show_head(self, lines: list[str]) -> None:
        self.lines = lines


class SignalReceipt:
    def __init__(self) -> None:
        self.slots: list[Any] = []

    def connect(self, slot: Any) -> None:
        self.slots.append(slot)

    def emit(self, value: Any) -> None:
        for slot in self.slots:
            slot(value)


class TargetReceipt:
    def __init__(self, target: dict[str, Any], your_part: Any, **kwargs: Any) -> None:
        self.target, self.address = target, target["address"]
        self.your_part, self.options = your_part, kwargs
        self.you_label = SimpleNamespace(
            text=lambda: self.your_part, setText=lambda text: setattr(self, "your_part", text)
        )
        self.open_menu = None
        self.source_revision = 0
        self.clicked, self.copy_requested = SignalReceipt(), SignalReceipt()
        self.retired: list[Any] = []

    def hide(self) -> None:
        self.retired.append("hide")

    def deleteLater(self) -> None:
        self.retired.append("deleteLater")


class GridReceipt:
    def __init__(self) -> None:
        self.items: dict[TargetReceipt, int] = {}
        self.stretches: dict[int, int] = {}

    def removeWidget(self, card: TargetReceipt) -> None:
        del self.items[card]

    def addWidget(self, card: TargetReceipt, row: int, column: int) -> None:
        assert row == 0 and column >= 0
        self.items[card] = column

    def columnCount(self) -> int:
        return 3

    def setColumnStretch(self, column: int, stretch: int) -> None:
        self.stretches[column] = stretch


def _page(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run the actual page composers without constructing a window or replacing their backend messages."""
    monkeypatch.setattr(strategy_qt, "TargetCard", TargetReceipt)
    tabs: dict[int, str] = {}
    owner = SimpleNamespace(
        view=None,
        faction_value="",
        _tick_rows=None,
        _signature=None,
        stale_calls=[],
        opened=[],
        copied=[],
        badges=[],
        fits=[],
        boards={},
        stack=SimpleNamespace(currentWidget=lambda: None),
        current_table=lambda: None,
        engine=SimpleNamespace(
            clock=lambda: NOW,
            ranking_epoch=lambda: "synthetic-epoch",
            role_context_stamp=lambda: ("received", 1),
            ranking_prose=lambda: SimpleNamespace(key=(i18n.current(), terms.current(), 1)),
            reference_system="Synthetic reference",
            power="Synthetic power",
            activities=frozenset({"bounty_hunting"}),
            mining_methods=frozenset({"laser"}),
            settings=SimpleNamespace(required_pad="M"),
            mining_capacity=None,
        ),
        rules=SimpleNamespace(strategy=SimpleNamespace(stale_hours=48)),
        perimeter_button=TextReceipt(),
        info=TextReceipt(),
        status_line=TextReceipt(),
        summary_power=TileReceipt(),
        summary_faction=TileReceipt(),
        tables={"power": TileReceipt(), "faction": TileReceipt()},
        subtabs=SimpleNamespace(setTabText=lambda index, text: tabs.__setitem__(index, text)),
        tab_text=tabs,
        targets_grid=GridReceipt(),
        targets_host=SimpleNamespace(columns_used=1),
        targets_cards=[],
        targets_all=TextReceipt(),
        targets_empty=TextReceipt(),
        _your_part=lambda address: f"personal:{address}",
        _card_by_key=lambda key: {"key": key},
        cards_of=lambda address: [{"address": address, "public": True}],
        refresh_activity=lambda: None,
        refresh_instruction=lambda: None,
        _names_loaded=True,
    )
    owner.main = SimpleNamespace(
        engine=owner.engine,
        _market_selection_stamp=None,
        sheets=[],
        show_strategy_badge=owner.badges.append,
        open_system=lambda *args, **kwargs: owner.opened.append((args, kwargs)),
        _copy_name=owner.copied.append,
        _request_view=lambda name, compute, apply: apply(compute()),
    )
    owner.now_board = SimpleNamespace(columns=2, _fit_grids=lambda: owner.fits.append("fit"))
    owner.mark_stale = lambda: owner.stale_calls.append("stale")
    owner._retry_strategy = lambda: owner.stale_calls.append("stale")
    for name in (
        "_retire_board_reads",
        "_show_status",
        "_show_perimeter",
        "_show_age",
        "_show_summaries",
        "_show_power_summary",
        "_show_counts",
        "_show_targets_row",
        "_target_menu",
        "refresh",
        "_paint_view",
        "_render_dashboard",
        "apply_view",
        "market_selection_changed",
    ):
        setattr(owner, name, MethodType(getattr(strategy_qt.StrategyPage, name), owner))
    return owner


def _view(urgent: int = 0) -> dict[str, Any]:
    return {
        "cycle": {"cycle": 1234, "tick_at": TICK, "hours_to_tick": 43},
        "power": "Power <A & B>",
        "reference": "Reference <A & B>",
        "window_hours": 24,
        "power_summary": {
            "systems": 1234,
            "by_state": {"Stronghold": 1},
            "observed": 1234,
            "recent": 0,
            "blind": 2345,
            "acquisitions": 3456,
            "acquired": 4567,
            "measured": 0,
            "fresh_hours": 48,
            "reinforcement": 1200,
            "undermining": 2300,
            "erosion": 3400,
        },
        "faction_summary": {
            "faction": "Faction <A & B>",
            "present": 1234,
            "controlled": 2345,
            "conflicts": 3456,
            "days_won": 4567,
            "days_lost": 5678,
            "pending_conflicts": 6789,
            "retreat_risk": 7890,
            "expansion_sources": 8901,
            "mean_influence": None,
            "history_days": 0,
        },
        "sections": [
            {"key": "defend_now", "cards": [{}] * 1234},
            {"key": "verify_now", "cards": [{}]},
            {"key": "faction_now", "cards": [{}] * urgent},
        ],
        "targets": [],
    }


def _plain(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", text)).replace("\u00a0", "\u202f")


@pytest.mark.parametrize(
    ("value", "fr", "en"),
    [
        (None, "?", "?"),
        ("", "?", "?"),
        ("invalid", "?", "?"),
        (float("nan"), "?", "?"),
        (-0.49, "0", "0"),
        (-0.51, "-1", "-1"),
        (2.5, "2", "2"),
        (3.5, "4", "4"),
        (999.6, "1\u202f000", "1,000"),
        (-1234.6, "-1\u202f235", "-1,235"),
        (BIG, "9\u202f007\u202f199\u202f254\u202f740\u202f992", "9,007,199,254,740,992"),
    ],
)
def test_quantities_keep_the_historical_float_round_int_boundary(language: str, value: Any, fr: str, en: str) -> None:
    assert strategy_qt._num(value) == (fr if language == "fr" else en)


def test_count_integers_are_exact_and_quantity_overflow_is_still_refused(language: str) -> None:
    large = "9\u202f007\u202f199\u202f254\u202f740\u202f993" if language == "fr" else "9,007,199,254,740,993"
    thousand = "1\u202f234" if language == "fr" else "1,234"
    for value, expected in ((0, "0"), (1, "1"), (1234, thousand), (BIG, large), (-BIG, "-" + large)):
        assert strategy_qt._count(value) == expected
    for value in (float("inf"), float("-inf")):
        with pytest.raises(OverflowError):
            strategy_qt._num(value)


def test_clock_sentinels_and_arbitrary_legacy_patterns_remain_unchanged(language: str) -> None:
    for stamp in (None, 0, "", "not a timestamp"):
        assert strategy_qt._clock(stamp) == "?"
        assert strategy_qt._clock(stamp, with_date=True) == "?"
    stamp = "2026-10-08T16:05:00+02:00"
    assert strategy_qt._clock(stamp) == "14:05"
    assert strategy_qt._clock(stamp, "literal %Y/%m/%d %H:%M") == "literal 2026/10/08 14:05"
    assert strategy_qt._clock(stamp, with_date=True) == ("08/10 14:05" if language == "fr" else "8 Oct 14:05")


@pytest.mark.parametrize(
    ("stamp", "offset", "utc", "local"),
    [
        ("2026-12-31T23:35:00Z", 1, ("31/12 23:35", "31 Dec 23:35"), ("01/01 00:35", "1 Jan 00:35")),
        ("2026-10-25T00:35:00Z", 2, ("25/10 00:35", "25 Oct 00:35"), ("25/10 02:35", "25 Oct 02:35")),
        ("2026-10-25T01:35:00Z", 1, ("25/10 01:35", "25 Oct 01:35"), ("25/10 02:35", "25 Oct 02:35")),
    ],
)
def test_dates_use_the_actual_utc_or_explicit_local_instant(
    language: str,
    monkeypatch: pytest.MonkeyPatch,
    stamp: str,
    offset: int,
    utc: tuple[str, str],
    local: tuple[str, str],
) -> None:
    instant = datetime.fromisoformat(stamp.replace("Z", "+00:00"))

    class NativeMoment(datetime):
        def astimezone(self, tz: Any = None) -> datetime:
            return instant.astimezone(timezone(timedelta(hours=offset)) if tz is None else tz)

    parsed = NativeMoment.fromisoformat(stamp.replace("Z", "+00:00"))
    monkeypatch.setattr(strategy_qt, "parse_timestamp", lambda value: parsed if value == stamp else None)
    index = 0 if language == "fr" else 1
    assert strategy_qt._clock(stamp, with_date=True) == utc[index]
    assert strategy_qt._clock(stamp, with_date=True, local=True) == local[index]
    assert strategy_qt._clock(stamp, local=True) == local[index].rsplit(" ", 1)[1]


@pytest.mark.parametrize("receipt", (None, (999, 1234), (1234, 0), (1234, BIG)))
def test_tick_count_requires_a_receipt_for_the_current_raw_cycle(
    language: str, monkeypatch: pytest.MonkeyPatch, receipt: tuple[int, int] | None
) -> None:
    owner = _page(monkeypatch)
    owner.view = _view()
    owner.view["targets"] = [{}] * 1234
    before = copy.deepcopy(owner.view)
    owner._tick_rows = receipt
    owner._show_counts()
    assert owner.tab_text[strategy_qt.SUBTABS.index("targets")] == (
        "Cibles 1\u202f234" if language == "fr" else "Targets 1,234"
    )
    tick = owner.tab_text[strategy_qt.SUBTABS.index("tick")]
    if receipt is None or receipt[0] != 1234:
        assert tick == ("Au tick" if language == "fr" else "At the tick")
    elif receipt[1] == 0:
        assert tick == ("Au tick 0" if language == "fr" else "At the tick 0")
    else:
        assert tick == (
            "Au tick 9\u202f007\u202f199\u202f254\u202f740\u202f993"
            if language == "fr"
            else "At the tick 9,007,199,254,740,993"
        )
    assert owner._tick_rows == receipt and owner.view == before


def test_perimeter_keeps_names_for_two_rivals_and_groups_only_the_many_branch(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _page(monkeypatch)
    view = _view()
    view["faction"] = "Faction <A & B>"
    for rivals in ([], ["Rival 1234"], ["Rival B", "Rival A"], [f"Rival {n}" for n in range(1234)]):
        view["target_powers"] = rivals
        before = copy.deepcopy(view)
        owner._show_perimeter(view)
        assert "Faction <A & B>" in owner.perimeter_button.text
        if not rivals:
            assert ("tous les adversaires" if language == "fr" else "all rivals") in owner.perimeter_button.text
        elif len(rivals) <= 2:
            assert ", ".join(sorted(rivals)) in owner.perimeter_button.text
        else:
            assert ("1\u202f234 adversaires" if language == "fr" else "1,234 rivals") in owner.perimeter_button.text
        assert view == before


def test_reason_plural_uses_raw_length_and_keeps_the_toggle_state(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[tuple[str, str], int]] = []
    original = i18n.Lang.ntr

    def plural(lang: i18n.Lang, singular: str, plural: str, count: int) -> str:
        calls.append(((singular, plural), count))
        return original(lang, singular, plural, count)

    monkeypatch.setattr(i18n.Lang, "ntr", plural)
    for count in (1, 2, 1234):
        owner = SimpleNamespace(
            more_button=TextReceipt(), reasons_label=TextReceipt(), lines=SimpleNamespace(reasons=["r"] * count)
        )
        for unfolded in (False, True, False):
            strategy_qt.CardWidget.set_unfolded(owner, unfolded)
            assert owner.unfolded is unfolded and owner.reasons_label.visible is unfolded
            assert calls[-1] == (
                card_view.FEWER_REASONS_WORDS if unfolded else card_view.MORE_REASONS_WORDS,
                count,
            )
            assert type(calls[-1][1]) is int
            number = ("1\u202f234" if language == "fr" else "1,234") if count == 1234 else str(count)
            assert number in owner.more_button.text
            if count == 1:
                assert "raisons" not in owner.more_button.text and "reasons" not in owner.more_button.text
            else:
                assert ("raisons" if language == "fr" else "reasons") in owner.more_button.text


@pytest.mark.parametrize("urgent", (0, 1, 2, 1234))
def test_real_summaries_group_exact_counts_without_changing_raw_decisions_or_core_lines(
    language: str, monkeypatch: pytest.MonkeyPatch, urgent: int
) -> None:
    owner = _page(monkeypatch)
    view = _view(urgent)
    power, faction = view["power_summary"], view["faction_summary"]
    for key in ("observed", "blind", "acquisitions", "acquired"):
        power[key] = BIG
    for key in (
        "present",
        "controlled",
        "conflicts",
        "days_won",
        "days_lost",
        "pending_conflicts",
        "retreat_risk",
        "expansion_sources",
    ):
        faction[key] = BIG
    power["recent"] = 0 if urgent == 0 else 1
    faction["mean_influence"] = 0 if urgent else None
    faction["history_days"] = 1.5 if urgent else 0
    before = copy.deepcopy(view)
    calls: list[int] = []
    original = i18n.Lang.ntr

    def plural(lang: i18n.Lang, singular: str, plural: str, count: int) -> str:
        if (singular, plural) == strategy_qt.URGENCIES_WORDS:
            calls.append(count)
        return original(lang, singular, plural, count)

    monkeypatch.setattr(i18n.Lang, "ntr", plural)
    owner.view = view
    owner._show_summaries(view)
    large = "9\u202f007\u202f199\u202f254\u202f740\u202f993" if language == "fr" else "9,007,199,254,740,993"
    assert owner.summary_power.title == "Power <A & B>" and owner.summary_faction.title == "Faction <A & B>"
    assert [key for _, key in owner.summary_power.parts] == ["defend_now", "verify_now"]
    assert ("1\u202f234" if language == "fr" else "1,234") in owner.summary_power.parts[0][0]
    assert owner.tables["power"].lines[1].count(large) == 2
    assert owner.tables["power"].lines[4].count(large) == 2
    assert [line.count(large) for line in owner.tables["faction"].lines[:3]] == [2, 4, 2]
    assert f"{large}–{large}" in owner.tables["faction"].lines[1]
    assert owner.tables["power"].lines[0] == strategy.systems_text(
        power["systems"], power["by_state"], i18n.interface(), terms.language()
    )
    assert owner.tables["power"].lines[2] == html.escape(strategy.undermined_text(power, 24, i18n.interface()))
    assert strategy.totals_text(power, units.control_units(i18n.interface())) in owner.tables["power"].lines[3]
    status = _plain(owner.status_line.text)
    assert "Cycle 1234" in status and ("08/10 14:05 UTC" if language == "fr" else "8 Oct 14:05 UTC") in status
    assert "Reference <A & B>" in status and "&lt;A &amp; B&gt;" in owner.status_line.text
    assert (f"color:{theme.color('warn')}" in owner.status_line.text) is (urgent == 0)
    if urgent == 0:
        assert owner.summary_faction.value == ("rien d'urgent" if language == "fr" else "nothing urgent")
        assert calls == [] and len(owner.tables["faction"].lines) == 4
    else:
        expected = {
            "fr": {1: "1 urgence", 2: "2 urgences", 1234: "1\u202f234 urgences"},
            "en": {1: "1 emergency", 2: "2 emergencies", 1234: "1,234 emergencies"},
        }
        assert owner.summary_faction.value == expected[language][urgent]
        assert calls == [urgent] and type(calls[0]) is int
        assert ("0,0 %" if language == "fr" else "0.0%") in owner.tables["faction"].lines[3]
        assert ("1,5 j" if language == "fr" else "1.5 d") in owner.tables["faction"].lines[4]
    assert view == before
    view["faction_summary"] = None
    owner._show_summaries(view)
    assert owner.summary_faction.title == "Faction" and owner.summary_faction.value == (
        "aucune" if language == "fr" else "none"
    )
    assert len(owner.tables["faction"].lines) == 1


def test_targets_row_filters_before_counting_and_preserves_order_callbacks_and_copy_payload(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _page(monkeypatch)
    owner.view = _view()
    address = 2**40 + 1234
    owner.view["targets"] = [
        {"address": address + 1, "name": "Personal first in input", "kind": "personal", "severity": "critique"},
        {"address": address + 2, "name": "Squad lower severity", "kind": "squad", "severity": "info"},
        {"address": address, "name": "<A & B> " + "Long " * 20, "kind": "squad", "severity": "critique"},
        *[{"address": None, "name": "Unresolved", "kind": "squad", "severity": "critique"}] * 1231,
    ]
    before = copy.deepcopy(owner.view)
    menus: list[Any] = []
    monkeypatch.setattr(strategy_qt.system_menu, "system_menu", lambda *args, **kwargs: menus.append((args, kwargs)))
    owner._show_targets_row()
    owner._show_counts()
    assert owner.targets_all.text == ("Toutes (3) ›" if language == "fr" else "All (3) ›")
    assert ("1\u202f234" if language == "fr" else "1,234") in owner.tab_text[strategy_qt.SUBTABS.index("targets")]
    assert [card.address for card in owner.targets_cards] == [address, address + 2]
    assert owner.targets_host.columns_used == 2 and owner.targets_grid.stretches == {0: 1, 1: 1, 2: 0}
    first = owner.targets_cards[0]
    first.clicked.emit(first.address)
    first.copy_requested.emit(first.target["name"])
    first.menu_builder()
    assert owner.opened == [((address, first.target["name"]), {"facet": "powerplay"})]
    assert owner.copied == [first.target["name"]]
    assert menus[0][0][1:] == (address, first.target["name"])
    options = menus[0][1]
    assert options["facet"] == "powerplay" and options["cards"] == [{"address": address, "public": True}]
    assert options["parent"] is first and options["guard"]() and callable(options["share_card"])
    assert [owner.targets_grid.items[card] for card in owner.targets_cards] == [0, 1]
    assert owner.view == before
    old_cards = owner.targets_cards[:]
    owner.view["targets"] = []
    owner._show_targets_row()
    assert all(card.retired == ["hide", "deleteLater"] for card in old_cards)
    assert not owner.targets_grid.items and not options["guard"]()
    assert owner.targets_cards == [] and owner.targets_host.columns_used == 1
    assert not owner.targets_all.visible and owner.targets_empty.visible
    assert owner.targets_grid.stretches == {0: 0, 1: 0, 2: 0}


def test_actual_applier_keeps_the_selection_barrier_and_public_payloads(
    language: str,
    monkeypatch: pytest.MonkeyPatch,
    conn: Any,
    private_views: tuple[dict[str, Any], dict[str, Any]],  # noqa: F811
) -> None:
    from emerit.msg import Msg
    from tests.test_market_selection_privacy import POWER, RACE, RULES

    owner = _page(monkeypatch)
    old, current = private_views
    for view in private_views:
        view["ranking_state"] = "current"
        view["ranking_snapshot_at"] = NOW.isoformat()
        view["ranking_epoch"] = owner.engine.ranking_epoch()
    prefs = strategy.Prefs(power=POWER, target_systems=frozenset({RACE}), squad_systems=frozenset({RACE}))
    independent = strategy.build(conn, RULES, prefs, NOW)
    independent.update(ranking_state="unavailable", ranking_epoch=owner.engine.ranking_epoch())
    assert independent["market_selection_stamp"] == current["market_selection_stamp"]
    assert independent["generated_at"] == current["generated_at"]
    bgs_card = strategy.Card(
        key="synthetic-bgs",
        section="synthetic-bgs-section",
        address=9001,
        name="Synthetic BGS",
        kind="bgs",
        severity="medium",
        priority=1,
        headline=Msg("Constat BGS"),
        actions=[Msg("Action BGS publique")],
        private_actions=[Msg("Action BGS personnelle")],
    ).as_dict()
    current["sections"].append({"key": "synthetic-bgs-section", "cards": [copy.deepcopy(bgs_card)]})
    independent["sections"].append({"key": "synthetic-bgs-section", "cards": [copy.deepcopy(bgs_card)]})
    current["independent"] = independent
    saved = copy.deepcopy(private_views)
    public = [share.digest(view, "powerplay", NOW, lang=i18n.lang("en")) for view in private_views]
    owner.main._market_selection_stamp = current["market_selection_stamp"]
    owner.engine.strategy = lambda: current
    owner.refresh()
    assert owner.view is current
    labels = owner.tab_text.copy()
    current_targets = owner.targets_cards[:]
    owner.engine.strategy = lambda: old
    owner.refresh()
    assert owner.view is current and owner.stale_calls == ["stale"]
    assert owner.tab_text == labels and owner.targets_cards == current_targets
    owner.main._market_selection_stamp = "pending-next-selection"
    owner.market_selection_changed({"stamp": "pending-next-selection"})
    assert owner.view["market_selection_stamp"] == "pending-next-selection" and owner.view["market_selection_pending"]
    assert [target["address"] for target in owner.view["targets"]] == [
        target["address"] for target in current["targets"]
    ]
    assert share.digest(owner.view, "powerplay", NOW, lang=i18n.lang("en")) == public[1]
    kept_bgs = next(
        card for section in owner.view["sections"] for card in section["cards"] if card["key"] == "synthetic-bgs"
    )
    assert strategy.local_actions(kept_bgs) == [Msg("Action BGS personnelle"), Msg("Action BGS publique")]
    assert "candidate_run_id" not in current
    assert owner.info.text == ("aucun classement calculé" if language == "fr" else "no ranking computed")
    owner.view["candidate_run_id"] = 1234
    owner._show_age()
    assert owner.info.text == ("Calcul local non actualisé" if language == "fr" else "Local calculation not updated")
    assert share.digest(old, "powerplay", NOW, lang=i18n.lang("en")) == public[0]
    assert private_views == saved
