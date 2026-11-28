# SPDX-License-Identifier: GPL-3.0-or-later
"""Strategy presents ranked effort as a dated photo and keeps independent BGS facts."""

from copy import deepcopy
from datetime import UTC, datetime
from types import MethodType, SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QLabel

from emerit import i18n, strategy
from emerit.app import strategy_qt
from emerit.msg import Msg

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
SNAPSHOT = "2026-10-29T08:15:00Z"
DASHBOARD = "2026-10-30T11:30:00Z"


@pytest.fixture(autouse=True)
def restore_language():
    previous = i18n.current()
    yield
    i18n.install(previous)


def photo():
    bgs_action = Msg("Independent BGS instruction")
    bgs = {"key": "bgs", "kind": "bgs", "metrics": [], "raw": {}, "private_actions": [bgs_action]}
    public = Msg("Public action")
    independent_card = {
        "key": "power",
        "kind": "powerplay",
        "metrics": [],
        "raw": {},
        "private_actions": [],
        "actions": [public],
    }
    independent = {
        "generated_at": DASHBOARD,
        "market_selection_stamp": "market-A",
        "ranking_state": "unavailable",
        "ranking_epoch": "epoch-A",
        "sections": [{"cards": [bgs, independent_card]}],
        "targets": [{"card": "power", "action": public}],
    }
    plan = Msg(strategy.MINING_PLAN_WORDS)
    ranked_card = {
        **independent_card,
        "metrics": [strategy.Metric("effort", "Effort", "1 h")],
        "raw": {"effort": 1},
        "private_actions": [plan],
    }
    view = {
        **independent,
        "ranking_state": "current",
        "ranking_snapshot_at": SNAPSHOT,
        "sections": [{"cards": [bgs, ranked_card]}],
        "targets": [{"card": "power", "action": plan}],
        "independent": independent,
    }
    return view, independent


@pytest.mark.parametrize("language", ["fr", "en"])
def test_photo_keeps_dashboard_date_distinct_from_ranked_effort_date(monkeypatch, language):
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    i18n.install(language)
    original_tr = strategy_qt.tr
    text_key = "Efforts : classement du {0} à {1} UTC · actualité non garantie"
    translations = {text_key: "Effort: ranking from {0} at {1} UTC · freshness not guaranteed"}
    if language == "en":
        monkeypatch.setattr(strategy_qt, "tr", lambda value: translations.get(value, original_tr(value)))
    view, independent = photo()
    before = deepcopy((view, independent))
    assert strategy_qt._strategy_photo_view(view) is view
    info, photo_label = QLabel(), QLabel()
    owner = SimpleNamespace(
        view=view, engine=SimpleNamespace(clock=lambda: NOW), info=info, ranking_photo_label=photo_label
    )
    strategy_qt.StrategyPage._show_age(owner)
    expected = (
        ("29/10/2026" if language == "fr" else "29 Oct 2026") + " à 08:15"
        if language == "fr"
        else "29 Oct 2026 at 08:15"
    )
    assert expected in photo_label.text()
    assert ("actualité non garantie" if language == "fr" else "freshness not guaranteed") in photo_label.text()
    assert ("calculé" if language == "fr" else "computed") in info.text().lower()
    assert view == before[0] and independent == before[1]
    for label in (info, photo_label):
        label.close()
        label.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("change", ["missing_date", "invalid_date", "naive_date", "missing_source", "dated_source"])
def test_unreceived_ranking_source_uses_independent_bgs_view(language, change):
    i18n.install(language)
    view, independent = photo()
    if change == "missing_date":
        view.pop("ranking_snapshot_at")
    elif change == "invalid_date":
        view["ranking_snapshot_at"] = "not a date"
    elif change == "naive_date":
        view["ranking_snapshot_at"] = "2026-10-29T08:15:00"
    elif change == "missing_source":
        view.pop("ranking_state")
    else:
        view["ranking_state"] = "dated"
    before = deepcopy(view)
    result = strategy_qt._strategy_photo_view(view)
    assert result is not independent and result["ranking_effort_unavailable"] is True
    assert not strategy_qt._ranking_efforts_present(result)
    assert result["generated_at"] == DASHBOARD
    assert result["sections"][0]["cards"][0]["private_actions"][0].template == "Independent BGS instruction"
    assert result["targets"][0]["action"].template == "Public action"
    assert view == before


def test_untrusted_fallback_is_never_reused_for_advice():
    view, _independent = photo()
    view.pop("ranking_snapshot_at")
    view["independent"] = {**view, "market_selection_stamp": "market-B"}
    result = strategy_qt._strategy_photo_view(view)
    assert [card["key"] for card in result["sections"][0]["cards"]] == ["bgs"]
    assert result["sections"][0]["cards"][0]["private_actions"][0].template == "Independent BGS instruction"
    assert result["targets"] == [] and result["ranking_state"] == "unavailable"
    assert not strategy_qt._ranking_efforts_present(result)


def test_view_without_ranking_efforts_needs_no_ranking_date():
    _view, independent = photo()
    assert strategy_qt._strategy_photo_view(independent) is independent


def test_apply_view_gives_badge_and_sheet_only_the_independent_fallback():
    view, independent = photo()
    view.pop("ranking_snapshot_at")
    received = []
    owner = SimpleNamespace(
        main=SimpleNamespace(_market_selection_stamp="market-A", sheets=[], show_strategy_badge=received.append),
        _signature=None,
        boards={},
        stack=SimpleNamespace(currentWidget=lambda: None),
        current_table=lambda: None,
        _show_perimeter=lambda _view: None,
        _show_age=lambda: None,
        _show_summaries=lambda _view: None,
        _show_counts=lambda: None,
    )
    owner.main.sheets = [SimpleNamespace(dashboard_changed=lambda: received.append(owner.view))]
    owner._render_dashboard = MethodType(strategy_qt.StrategyPage._render_dashboard, owner)
    strategy_qt.StrategyPage._paint_view(owner, view)
    assert owner.view is not independent and owner.view["ranking_effort_unavailable"] is True
    assert received == [owner.view, owner.view]
    assert not strategy_qt._ranking_efforts_present(owner.view)
    assert owner.view["sections"][0]["cards"][0]["private_actions"][0].template == "Independent BGS instruction"


def test_effort_date_remains_visible_without_dashboard_date():
    app = QApplication.instance() or QApplication([])
    i18n.install("fr")
    view, _independent = photo()
    view["generated_at"] = None
    info, photo_label = QLabel(), QLabel()
    owner = SimpleNamespace(
        view=view, engine=SimpleNamespace(clock=lambda: NOW), info=info, ranking_photo_label=photo_label
    )
    strategy_qt.StrategyPage._show_age(owner)
    assert "29/10/2026" in photo_label.text() and "actualité non garantie" in photo_label.text()
    assert not info.toolTip()
    for label in (info, photo_label):
        label.close()
        label.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("missing", ["ranking_epoch", "market_selection_stamp", "generated_at"])
def test_two_missing_receipts_do_not_admit_independent_fallback(missing):
    view, independent = photo()
    view.pop("ranking_snapshot_at")
    view.pop(missing, None)
    independent.pop(missing, None)
    result = strategy_qt._strategy_photo_view(view)
    assert result is not independent and result["ranking_state"] == "unavailable"
    assert [card["key"] for card in result["sections"][0]["cards"]] == ["bgs"]


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("independent_received", [True, False])
def test_refused_effort_explains_unavailability_without_hiding_bgs(monkeypatch, language, independent_received):
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    i18n.install(language)
    key = "Efforts du classement indisponibles : date ou source non confirmée."
    english = "Ranking effort unavailable: date or source not confirmed."
    original_tr = strategy_qt.tr
    if language == "en":
        monkeypatch.setattr(strategy_qt, "tr", lambda value: english if value == key else original_tr(value))
    view, independent = photo()
    view.pop("ranking_snapshot_at")
    if not independent_received:
        view.pop("independent")
    saved = deepcopy(view)
    result = strategy_qt._strategy_photo_view(view)
    assert view == saved and result["ranking_effort_unavailable"] is True
    bgs = result["sections"][0]["cards"][0]
    assert bgs["key"] == "bgs" and bgs["private_actions"][0].template == "Independent BGS instruction"
    assert not strategy_qt._ranking_efforts_present(result)
    info, photo_label = QLabel(), QLabel()
    owner = SimpleNamespace(
        view=result, engine=SimpleNamespace(clock=lambda: NOW), info=info, ranking_photo_label=photo_label
    )
    strategy_qt.StrategyPage._show_age(owner)
    assert photo_label.text() == (key if language == "fr" else english)
    assert "29/10" not in photo_label.text() and "29 Oct" not in photo_label.text()
    assert not independent.get("ranking_effort_unavailable")
    for label in (info, photo_label):
        label.close()
        label.deleteLater()
    app.processEvents()


def test_unavailable_label_changes_with_the_admitted_photo_and_disappears_when_not_needed():
    app = QApplication.instance() or QApplication([])
    i18n.install("fr")
    ranked, independent = photo()
    rejected = {**ranked, "ranking_snapshot_at": None}
    info, photo_label = QLabel(), QLabel()
    owner = SimpleNamespace(
        view=strategy_qt._strategy_photo_view(rejected),
        engine=SimpleNamespace(clock=lambda: NOW),
        info=info,
        ranking_photo_label=photo_label,
    )
    strategy_qt.StrategyPage._show_age(owner)
    assert "indisponibles" in photo_label.text() and not photo_label.isHidden()
    owner.view = ranked
    strategy_qt.StrategyPage._show_age(owner)
    assert "actualité non garantie" in photo_label.text() and "indisponibles" not in photo_label.text()
    owner.view = independent
    strategy_qt.StrategyPage._show_age(owner)
    assert photo_label.text() == "" and photo_label.isHidden()
    for label in (info, photo_label):
        label.close()
        label.deleteLater()
    app.processEvents()
