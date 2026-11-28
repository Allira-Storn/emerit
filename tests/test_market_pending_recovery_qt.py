"""Synthetic tests of coalesced market-verification refreshes."""

from threading import Event

import pytest

from emerit import market_selection
from emerit.storage import db, repo
from tests.test_contribution import CIBLE, MAISON
from tests.test_d419_first_guide_origin_qt import _wait

pytest_plugins = ("tests.test_d419_first_guide_origin_qt",)


def _receive_initial_strategy(main, app, sheet):
    """Receive the initial Strategy callback and its queued work before the race scenario."""
    strategy = main.strategy_page
    strategy.refresh(force=True)
    issued = strategy._strategy_request_seq
    assert _wait(
        app,
        lambda: (
            strategy._strategy_admitted_seq >= issued
            and strategy._strategy_admitted_seq == strategy._strategy_request_seq
            and not strategy._strategy_retry_pending
            and not strategy._strategy_retry_used
            and isinstance(getattr(strategy, "view", None), dict)
            and main._market_selection_stamp is not None
            and strategy.view.get("market_selection_stamp") == main._market_selection_stamp
        ),
    )
    stable = False
    for _ in range(8):
        fence = Event()
        main._request_view("synthetic_startup_fence", lambda: None, lambda _result, fence=fence: fence.set())
        assert _wait(app, fence.is_set)
        assert _wait(app, lambda: not main.coalesce.isActive())
        app.processEvents()
        with main.views._lock:
            pending_work = bool(main.views._pending)
        stable = (
            not pending_work
            and sheet._guide_origin_pending is None
            and strategy._strategy_admitted_seq == strategy._strategy_request_seq
            and not strategy._strategy_retry_pending
            and not strategy._strategy_retry_used
            and main._market_selection_stamp is not None
            and strategy.view.get("market_selection_stamp") == main._market_selection_stamp
        )
        if stable:
            break
    assert stable


@pytest.mark.parametrize("old_valid", [False, True])
def test_new_request_during_real_market_read_rechecks_choice(owner_window, monkeypatch, request, old_valid):
    owner, app, build = owner_window
    main = build()
    here, sheet = main.here, main.consulted
    here.refresh_guide()
    assert _wait(app, lambda: here.pin_target() == (CIBLE, "Cible LYR") and here.here_pin.isEnabled())
    main.open_system(MAISON, "Maison")
    assert _wait(app, lambda: sheet.pin_target() == (MAISON, "Maison") and sheet.here_pin.isEnabled())
    assert _wait(app, lambda: sheet._guide_origin_pending is None)

    def write_choice(value, revision):
        conn = db.connect(owner.settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, market_selection.META_KEY, value)
            repo.set_meta(conn, market_selection.REVISION_KEY, str(revision))
            conn.commit()
        finally:
            conn.close()

    write_choice("{}" if old_valid else "{damaged synthetic choice", 0)
    entered, release = Event(), Event()
    followup_entered, followup_release = Event(), Event()
    request.addfinalizer(release.set)
    request.addfinalizer(followup_release.set)
    read = owner.initial_market_selection_stamp
    seen = []

    def held_read():
        result = read()
        seen.append(result)
        if len(seen) == 1:
            entered.set()
            assert release.wait(8)
        elif len(seen) == 2:
            followup_entered.set()
            assert followup_release.wait(8)
        return result

    monkeypatch.setattr(owner, "initial_market_selection_stamp", held_read)
    main._market_selection_stamp = None
    sheet.refresh_guide()
    assert _wait(app, entered.is_set)
    assert len(seen) == 1 and (seen[0][0] != "invalid") is old_valid
    ticket = sheet._guide_origin_seq
    write_choice('{"200":[42]}', 1)
    for _ in range(3):
        sheet.refresh_guide()
    assert sheet._guide_origin_seq == ticket
    assert main._market_strict_verification_required and not sheet._cache_commands_current
    release.set()
    assert _wait(app, followup_entered.is_set)
    assert main._market_selection_stamp is None
    assert main._market_strict_verification_required and not sheet._cache_commands_current
    followup_release.set()
    assert _wait(app, lambda: len(seen) >= 2 and sheet._guide_origin_pending is None)
    assert _wait(app, lambda: sheet.here_pin.isEnabled())
    assert len(seen) == 2 and sheet._guide_origin_seq == ticket + 1
    assert not main._market_strict_verification_required
    assert seen[1][1] == market_selection.Snapshot({200: frozenset({42})}, 1).stamp
    assert main._market_selection_stamp == seen[1][1]
    assert not old_valid or seen[0][1] != seen[1][1]


def test_requests_during_followup_do_not_loop_or_admit_old_value(owner_window, monkeypatch, request):
    from emerit.app.system_sheet import SystemSheet

    owner, app, build = owner_window
    apply_guide = SystemSheet._apply_guide
    hold_history = True
    history = []

    def deliver(sheet, payload):
        if (
            hold_history
            and sheet.follow_current
            and isinstance(payload, dict)
            and payload.get("candidate")
            and not payload.get("error")
            and not payload.get("activity_history_deferred")
        ):
            history.append((sheet, payload))
            return
        apply_guide(sheet, payload)

    monkeypatch.setattr(SystemSheet, "_apply_guide", deliver)
    main = build()
    sheet = main.here
    sheet.refresh_guide()
    assert _wait(app, lambda: sheet.here_pin.isEnabled())
    _receive_initial_strategy(main, app, sheet)
    assert _wait(app, lambda: bool(history)) and sheet._guide_without_history
    entered = [Event(), Event()]
    release = [Event(), Event()]
    for event in release:
        request.addfinalizer(event.set)
    read = owner.initial_market_selection_stamp
    seen = []

    def held_read():
        result = read()
        index = len(seen)
        seen.append(result)
        if index < 2:
            entered[index].set()
            assert release[index].wait(8)
        return result

    monkeypatch.setattr(owner, "initial_market_selection_stamp", held_read)
    main._market_selection_stamp = None
    sheet.refresh_guide()
    assert _wait(app, entered[0].is_set)
    sheet.refresh_guide()
    release[0].set()
    assert _wait(app, entered[1].is_set)
    assert main._market_strict_verification_required and not sheet._cache_commands_current
    hold_history = False
    for target, payload in history:
        apply_guide(target, payload)
    for _ in range(5):
        sheet.refresh_guide()
    release[1].set()
    # The follow-up first shows the error, then delivers the sheet that invalidates
    # its cached guide. Start the next request after both have been received.
    assert _wait(
        app,
        lambda: sheet._guide_origin_pending is None and sheet._guide_admitted_seq == sheet._guide_seq,
    )
    assert len(seen) == 2 and main._market_strict_verification_required
    assert not sheet._cache_commands_current
    for facet in ("todo", "mining", "rules"):
        assert "Choix de marché indisponible." in sheet.facet_texts[facet].toPlainText()
    sheet.refresh_guide()
    assert _wait(app, lambda: len(seen) == 3 and not main._market_strict_verification_required)
    assert len(seen) == 3 and not main._market_strict_verification_required


@pytest.mark.parametrize("stop", [False, True])
def test_superseded_read_after_hiding_or_stopping_does_not_retry(owner_window, monkeypatch, request, stop):
    owner, app, build = owner_window
    main = build()
    main.here.refresh_guide()
    assert _wait(app, lambda: main.here.here_pin.isEnabled())
    main.open_system(MAISON, "Maison")
    sheet = main.consulted
    assert _wait(app, lambda: sheet.here_pin.isEnabled() and sheet._guide_origin_pending is None)
    entered, release = Event(), Event()
    request.addfinalizer(release.set)
    read = owner.initial_market_selection_stamp
    reads = []

    def held_read():
        result = read()
        reads.append(result)
        entered.set()
        assert release.wait(8)
        return result

    monkeypatch.setattr(owner, "initial_market_selection_stamp", held_read)
    main._market_selection_stamp = None
    sheet.refresh_guide()
    assert _wait(app, entered.is_set)
    sheet.refresh_guide()
    ticket = sheet._guide_origin_seq
    if stop:
        sheet.stop_guide_origin()
    else:
        main.tabs.setCurrentWidget(main.here)
    release.set()
    assert _wait(app, lambda: sheet._guide_origin_pending is None)
    app.processEvents()
    assert sheet._guide_origin_seq == ticket
    if stop:
        assert main._market_strict_verification_required
    if not stop:
        main.tabs.setCurrentWidget(sheet)
        sheet.refresh_guide()
        assert _wait(app, lambda: not main._market_strict_verification_required)
        assert len(reads) >= 2


def test_refresh_before_queued_market_read_does_not_trigger_unnecessary_followup(owner_window, monkeypatch, request):
    owner, app, build = owner_window
    main = build()
    sheet = main.here
    sheet.refresh_guide()
    assert _wait(app, lambda: sheet.here_pin.isEnabled() and sheet._guide_origin_pending is None)
    entered, release = Event(), Event()
    request.addfinalizer(release.set)
    ready = owner.ranking_origin_ready
    reads = []
    read = owner.initial_market_selection_stamp

    def preparing():
        entered.set()
        assert release.wait(8)
        return True

    def observed_read():
        result = read()
        reads.append(result)
        return result

    monkeypatch.setattr(owner, "ranking_origin_ready", lambda: False)
    monkeypatch.setattr(owner, "prepare_ranking_origin", preparing)
    monkeypatch.setattr(owner, "initial_market_selection_stamp", observed_read)
    main._market_selection_stamp = None
    sheet.refresh_guide()
    assert _wait(app, entered.is_set)
    ticket = sheet._guide_origin_seq
    sheet.refresh_guide()
    assert sheet._guide_origin_seq == ticket and reads == []
    monkeypatch.setattr(owner, "ranking_origin_ready", ready)
    release.set()
    assert _wait(app, lambda: len(reads) == 1 and sheet._guide_origin_pending is None)
    assert not main._market_strict_verification_required
    assert sheet._guide_origin_seq == ticket


def test_other_sheet_old_receipt_cannot_unlock_shared_market_choice(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    main.here.refresh_guide()
    assert _wait(app, lambda: main.here.here_pin.isEnabled() and main.here._guide_origin_pending is None)
    receipts = []
    origin_worker = main._view_worker("guide_origin")
    deliver = origin_worker._deliver

    def capture(name, result):
        if name.endswith("guide_origin"):
            receipts.append((name, result))
        else:
            deliver(name, result)

    monkeypatch.setattr(origin_worker, "_deliver", capture)
    main._market_selection_stamp = None
    main.here.refresh_guide()
    main.open_system(MAISON, "Maison")
    assert _wait(app, lambda: len(receipts) >= 2)
    here_receipt = next(item for item in receipts if item[0] == main.here._view("guide_origin"))
    other_receipt = next(item for item in receipts if item[0] == main.consulted._view("guide_origin"))
    main.consulted.refresh_guide()
    monkeypatch.setattr(origin_worker, "_deliver", deliver)
    main._deliver_view(*here_receipt)
    app.processEvents()
    assert main._market_strict_verification_required and main._market_selection_stamp is None
    assert not main.consulted._cache_commands_current
    main._deliver_view(*other_receipt)
    assert _wait(app, lambda: not main._market_strict_verification_required)
    assert main._market_selection_stamp is not None


def test_hidden_superseded_followup_does_not_consume_next_chain(owner_window, monkeypatch, request):
    owner, app, build = owner_window
    main = build()
    main.here.refresh_guide()
    assert _wait(app, lambda: main.here.here_pin.isEnabled())
    main.open_system(MAISON, "Maison")
    sheet = main.consulted
    assert _wait(app, lambda: sheet.here_pin.isEnabled() and sheet._guide_origin_pending is None)
    entered, release = [Event(), Event()], [Event(), Event()]
    for event in release:
        request.addfinalizer(event.set)
    read = owner.initial_market_selection_stamp
    reads = []

    def held_read():
        result = read()
        index = len(reads)
        reads.append(result)
        if index < 2:
            entered[index].set()
            assert release[index].wait(8)
        return result

    monkeypatch.setattr(owner, "initial_market_selection_stamp", held_read)
    main._market_selection_stamp = None
    sheet.refresh_guide()
    assert _wait(app, entered[0].is_set)
    sheet.refresh_guide()
    release[0].set()
    assert _wait(app, entered[1].is_set)
    sheet.refresh_guide()
    main.tabs.setCurrentWidget(main.here)
    release[1].set()
    assert _wait(app, lambda: sheet._guide_origin_pending is None)
    assert sheet._guide_origin_retry_intent is None
    main.tabs.setCurrentWidget(sheet)
    sheet.refresh_guide()
    assert _wait(app, lambda: not main._market_strict_verification_required)
    assert sheet._guide_origin_retry_intent is None


def test_strategy_reply_during_market_read_never_admits_old_context(owner_window, monkeypatch, request):
    owner, app, build = owner_window
    main = build()
    sheet = main.here
    sheet.refresh_guide()
    assert _wait(app, lambda: sheet.here_pin.isEnabled())
    _receive_initial_strategy(main, app, sheet)
    original_stamp = main._market_selection_stamp
    strategy_worker = main._view_worker("strategy")
    original_deliver = strategy_worker._deliver
    strategy_ready = Event()
    captured = []

    def hold_strategy(name, result):
        if name == "strategy":
            captured.append(result)
            strategy_ready.set()
        else:
            original_deliver(name, result)

    monkeypatch.setattr(strategy_worker, "_deliver", hold_strategy)
    main._market_selection_stamp = None
    main.strategy_page.refresh(force=True)
    strategy_ticket = main.strategy_page._strategy_request_seq
    assert _wait(app, strategy_ready.is_set)
    reply = next(result for result in reversed(captured) if result.receipt == strategy_ticket)
    assert reply.value["market_selection_stamp"] == original_stamp

    entered, release = Event(), Event()
    request.addfinalizer(release.set)
    original_read = owner.initial_market_selection_stamp
    reads = []
    original_receive = sheet._receive_guide_origin
    receives = []

    def held_read():
        value = original_read()
        reads.append(value)
        if len(reads) == 1:
            entered.set()
            assert release.wait(8)
        return value

    def observed_receive(result):
        original_receive(result)
        receives.append(
            (
                result[0],
                main._market_strict_verification_required,
                main._market_strict_last_receipt,
                sheet._guide_origin_pending,
            )
        )

    monkeypatch.setattr(owner, "initial_market_selection_stamp", held_read)
    monkeypatch.setattr(sheet, "_receive_guide_origin", observed_receive)
    sheet.refresh_guide()
    assert _wait(app, entered.is_set)
    pending = sheet._guide_origin_pending
    assert pending is not None and main._market_strict_verification_required
    before_receipt = main._market_strict_last_receipt
    monkeypatch.setattr(strategy_worker, "_deliver", original_deliver)
    original_deliver("strategy", reply)
    assert _wait(
        app,
        lambda: (
            main.strategy_page._strategy_admitted_seq >= strategy_ticket
            and main._market_selection_stamp == original_stamp
        ),
    )
    assert main._market_strict_verification_required and not sheet._cache_commands_current
    current_pending = sheet._guide_origin_pending
    if current_pending == pending:
        assert pending[1] != sheet._guide_origin_intent()
    else:
        assert current_pending is not None and current_pending[0] > pending[0]

    release.set()
    assert _wait(app, lambda: any(item[0] == pending[0] for item in receives))
    old = next(item for item in receives if item[0] == pending[0])
    assert old[1] and old[2] == before_receipt
    assert _wait(
        app,
        lambda: (
            len(reads) >= 2 and not main._market_strict_verification_required and sheet._guide_origin_pending is None
        ),
    )
    assert main._market_selection_stamp == original_stamp
    assert main._market_strict_last_receipt > before_receipt
