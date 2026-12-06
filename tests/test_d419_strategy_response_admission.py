# SPDX-License-Identifier: GPL-3.0-or-later
"""The strategy view accepts only its ordered, RAM-context-bound worker result."""

from datetime import UTC, datetime
from types import MethodType, SimpleNamespace

from emerit import market_selection
from emerit.app import strategy_qt
from emerit.app.qt import MainWindow
from tests.test_d419_strategy_photo import photo

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
STAMP_A = market_selection.Snapshot({}).stamp
STAMP_B = market_selection.Snapshot({101: frozenset({202})}, revision=1).stamp
STAMP_A_NEW = market_selection.Snapshot({}, revision=2).stamp


class Text:
    def __init__(self):
        self.value = ""

    def setText(self, value):
        self.value = value


def page(monkeypatch, *, stamp=STAMP_A):
    calls, queued, retries = [], [], []
    engine = SimpleNamespace(
        token="epoch-A",
        role=("received", 7),
        prose=("fr", "fr", 1),
        reference_system="Synthetic",
        power="Synthetic Power",
        activities={"mining"},
        mining_methods={"laser"},
        settings=SimpleNamespace(required_pad="L"),
        mining_capacity=128,
        clock=lambda: NOW,
    )
    engine.ranking_epoch = lambda: engine.token
    engine.role_context_stamp = lambda: engine.role
    engine.ranking_prose = lambda: SimpleNamespace(key=engine.prose)
    engine.strategy = lambda: engine.result
    main = SimpleNamespace(engine=engine, _market_selection_stamp=stamp, sheets=[])
    main._receive_market_selection_stamp = MethodType(MainWindow._receive_market_selection_stamp, main)
    main.show_strategy_badge = lambda view: calls.append(("badge", view))
    main._request_view = lambda name, compute, apply: queued.append((name, compute, apply))
    owner = SimpleNamespace(
        engine=engine,
        main=main,
        view=None,
        last_request=0.0,
        _signature=None,
        _names_loaded=True,
        boards={},
        stack=SimpleNamespace(currentWidget=lambda: None),
        info=Text(),
        current_table=lambda: None,
        refresh_activity=lambda: None,
        refresh_instruction=lambda: None,
        _show_perimeter=lambda _view: None,
        _show_age=lambda: None,
        _show_summaries=lambda _view: None,
        _show_counts=lambda: None,
    )
    for name in (
        "refresh",
        "mark_stale",
        "_retire_board_reads",
        "_retry_strategy",
        "apply_view",
        "_paint_view",
        "_render_dashboard",
        "market_selection_changed",
    ):
        setattr(owner, name, MethodType(getattr(strategy_qt.StrategyPage, name), owner))
    main.sheets = [
        SimpleNamespace(
            dashboard_changed=lambda: calls.append(("sheet", owner.view)),
            ground_panel=SimpleNamespace(projection_context_changed=lambda: None),
            projection_context_changed=lambda: None,
        )
    ]
    monkeypatch.setattr(strategy_qt.QTimer, "singleShot", lambda _delay, callback: retries.append(callback))
    return owner, calls, queued, retries


def packet(epoch="epoch-A", stamp=STAMP_A):
    view, independent = photo()
    view["ranking_epoch"] = independent["ranking_epoch"] = epoch
    view["market_selection_stamp"] = independent["market_selection_stamp"] = stamp
    return view


def request(owner, queued, value):
    owner.refresh()
    _name, compute, apply = queued[-1]
    owner.engine.result = value
    return apply, compute()


def test_newer_response_then_older_same_context_cannot_repaint(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    a, b = packet(), packet()
    a["name"], b["name"] = "A", "B"
    apply_a, reply_a = request(owner, queued, a)
    apply_b, reply_b = request(owner, queued, b)
    apply_b(reply_b)
    apply_a(reply_a)
    assert owner.view is b and calls == [("badge", b), ("sheet", b)] and not retries


def test_identical_pending_refresh_does_not_starve_running_result(monkeypatch):
    owner, calls, queued, _retries = page(monkeypatch)
    a, b = packet(), packet()
    apply_a, reply_a = request(owner, queued, a)
    apply_b, reply_b = request(owner, queued, b)
    apply_a(reply_a)
    assert owner.view is a and calls == [("badge", a), ("sheet", a)]
    apply_b(reply_b)
    assert owner.view is b and calls[-2:] == [("badge", b), ("sheet", b)]


def test_aba_epoch_blocks_first_a_even_before_final_a_returns(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    apply_a, reply_a = request(owner, queued, packet())
    owner.engine.token = "epoch-B"
    request(owner, queued, packet(epoch="epoch-B"))
    owner.engine.token = "epoch-A"
    final = packet()
    apply_final, reply_final = request(owner, queued, final)
    apply_a(reply_a)
    assert owner.view is None and not calls and not retries
    apply_final(reply_final)
    assert owner.view is final and calls == [("badge", final), ("sheet", final)]


def test_error_a_after_b_does_not_replace_view_or_error_label(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    apply_a, reply_a = request(owner, queued, ValueError("old"))
    b = packet()
    apply_b, reply_b = request(owner, queued, b)
    apply_b(reply_b)
    apply_a(reply_a)
    assert owner.view is b and owner.info.value == "" and calls == [("badge", b), ("sheet", b)] and not retries


def test_context_change_before_delivery_coalesces_retry(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    apply_a, reply_a = request(owner, queued, packet())
    owner.engine.role = ("received", 8)
    apply_a(reply_a)
    apply_a(reply_a)
    assert owner.view is None and not calls and len(retries) == 1
    retries.pop()()
    assert len(queued) == 2


def test_first_visible_board_retries_two_distinct_input_revisions(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    owner.main.tabs = SimpleNamespace(currentWidget=lambda: owner)
    reasons = []
    monkeypatch.setattr(strategy_qt.navigation_trace, "refused", reasons.append)
    apply, first = request(owner, queued, packet())
    owner.engine.role = ("received", 8)
    apply(first)
    retries.pop()()
    _, compute, apply = queued[-1]
    second = compute()
    owner.engine.token = "epoch-B"
    apply(second)
    apply(second)
    assert owner.view is None and not calls and len(retries) == 1
    assert reasons == ["strategy_context_ships", "strategy_context_ranking", "strategy_context_ranking"]
    retries.pop()()
    _, compute, apply = queued[-1]
    owner.engine.result = packet(epoch="epoch-B")
    apply(compute())
    assert owner.view is owner.engine.result and not retries


def test_leaving_empty_board_does_not_extend_its_retry_after_another_revision(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    owner.main.tabs = SimpleNamespace(currentWidget=lambda: owner)
    apply, first = request(owner, queued, packet())
    owner.engine.role = ("received", 8)
    apply(first)
    retries.pop()()
    _, compute, apply = queued[-1]
    second = compute()
    owner.main.tabs = SimpleNamespace(currentWidget=lambda: object())
    owner.engine.token = "epoch-B"
    apply(second)
    assert owner.view is None and not calls and not retries


def test_absent_epoch_and_uncorrelated_direct_calls_never_paint(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    owner.engine.token = None
    owner.refresh()
    assert not queued
    owner.apply_view(packet())
    assert owner.view is None and not calls and not retries


def test_initial_stamp_is_adopted_only_from_correlated_packet(monkeypatch):
    owner, calls, queued, _retries = page(monkeypatch, stamp=None)
    assert owner.main._receive_market_selection_stamp("invalid") is False
    assert owner.main._market_selection_stamp is None and calls == []
    initial = packet()
    apply, reply = request(owner, queued, initial)
    assert owner.main._market_selection_stamp is None
    apply(reply)
    assert owner.main._market_selection_stamp == STAMP_A and owner.view is initial
    assert calls == [("badge", initial), ("sheet", initial)]


def test_first_packet_missing_stamp_is_not_adopted(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch, stamp=None)
    initial = packet(stamp=None)
    apply, reply = request(owner, queued, initial)
    apply(reply)
    assert owner.main._market_selection_stamp is None and owner.view is None and not calls and len(retries) == 1


def test_mismatched_result_epoch_rejected_and_no_sql_in_apply(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    apply, reply = request(owner, queued, packet(epoch="different"))
    # No reader methods exist on this synthetic owner: the receiver may use RAM only.
    apply(reply)
    assert owner.view is None and not calls and len(retries) == 1


def test_mark_stale_fences_running_worker_and_market_change_preserves_independent_bgs(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    first = packet()
    apply, reply = request(owner, queued, first)
    apply(reply)
    apply_old, old_reply = request(owner, queued, packet())
    owner.main._market_selection_stamp = STAMP_B
    owner.market_selection_changed({"stamp": STAMP_B})
    assert owner.view["market_selection_pending"] is True
    bgs = owner.view["sections"][0]["cards"][0]
    assert bgs["private_actions"][0].template == "Independent BGS instruction"
    assert not strategy_qt._ranking_efforts_present(owner.view)
    last = list(calls)
    apply_old(old_reply)
    assert calls == last and len(retries) == 1


def test_current_failure_keeps_photo_and_retries_once_without_loop(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    first = packet()
    apply, reply = request(owner, queued, first)
    apply(reply)
    initial_calls = list(calls)
    apply_error, error = request(owner, queued, ValueError("current error"))
    apply_error(error)
    assert owner.view is first and calls == initial_calls and "current error" in owner.info.value
    assert len(retries) == 1
    retries.pop()()
    _name, compute, apply_retry = queued[-1]
    owner.engine.result = ValueError("still failing")
    apply_retry(compute())
    assert owner.view is first and calls == initial_calls and not retries
    assert owner.last_request > 0


def test_other_engine_cannot_paint_or_overwrite_badge(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    apply, reply = request(owner, queued, packet())
    owner.main.engine = object()
    apply(reply)
    assert owner.view is None and calls == [] and retries == []


def test_old_b_reply_cannot_repaint_after_market_aba(monkeypatch):
    owner, calls, queued, retries = page(monkeypatch)
    apply_a, reply_a = request(owner, queued, packet())
    owner.main._market_selection_stamp = STAMP_B
    apply_b, reply_b = request(owner, queued, packet(stamp=STAMP_B))
    owner.main._market_selection_stamp = STAMP_A_NEW
    latest = packet(stamp=STAMP_A_NEW)
    apply_new, reply_new = request(owner, queued, latest)
    apply_new(reply_new)
    apply_a(reply_a)
    apply_b(reply_b)
    assert owner.view is latest and calls == [("badge", latest), ("sheet", latest)] and not retries
