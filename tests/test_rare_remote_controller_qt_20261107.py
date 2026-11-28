"""A remote rare reading is deduplicated without weakening native admissions."""

from copy import deepcopy

import pytest

from emerit.app.engine import RareReadVersionChanged
from emerit.app.rare_circuit_qt import CACHE_LIMIT, remote_context_key
from tests.test_rare_circuit_native_qt import native as native
from tests.test_rare_circuit_native_qt import packet


def _stamp(*, ship="ship-a", source=1, epoch=1, mode="session", role=(1, 1)):
    if mode == "role":
        return (None, "power", None, 42, 7, None, source, ("role", 0), role, ("role", "key"), (epoch, 0, False))
    return (ship, "power", "L", 42, 7, ("cargo", 0), source, ("session", 0), (epoch, 0, False))


def test_stable_key_separates_real_context_from_eddn_revisions():
    navigation = (5, (False, (1, "System"), None))
    left = remote_context_key(1, navigation, _stamp(), "session", "selection-1")
    assert left == remote_context_key(1, navigation, _stamp(source=99, epoch=99), "session", "selection-1")
    assert left != remote_context_key(1, navigation, _stamp(ship="ship-b"), "session", "selection-1")
    assert left != remote_context_key(2, navigation, _stamp(), "session", "selection-1")
    assert left != remote_context_key(1, (6, navigation[1]), _stamp(), "session", "selection-1")
    assert left != remote_context_key(1, navigation, _stamp(), "session", "selection-2")
    role = remote_context_key(1, navigation, _stamp(mode="role"), "role", "selection-1")
    assert role == remote_context_key(1, navigation, _stamp(mode="role", source=5, epoch=8), "role", "selection-1")
    assert role != remote_context_key(1, navigation, _stamp(mode="role", role=(2, 2)), "role", "selection-1")
    assert remote_context_key(1, navigation, ("session", 1), "session", "selection-1") is None
    assert remote_context_key(1, navigation, _stamp(), "session", None) is None


def _setup(native, monkeypatch):
    sheet, controller, main, engine = native
    engine.rare_circuit_context_stamp = _stamp()
    engine.rare_plan_source = "session"
    main._market_selection_stamp = "selection-1"
    events, calls = [], []
    monkeypatch.setattr(sheet, "receive_remote_rare", lambda *args: events.append(deepcopy(args)), raising=False)

    def plan(address, *, request, context_stamp, cancelled=None, include_remote=False):
        calls.append(include_remote)
        if cancelled is not None and cancelled():
            from emerit.app.engine import RareReadCancelled

            raise RareReadCancelled()
        result = packet(request, context_stamp, address)
        result["market_selection_stamp"] = main._market_selection_stamp
        if include_remote:
            result["remote_plan"] = {"status": "conditional", "dated_snapshot": True, "at": "2026-11-07T00:00:00Z"}
            if engine.rare_plan_source == "role":
                result["remote_plan"].update(
                    source_kind="role", role_identity=engine.rare_circuit_semantic_key[1], ship_key=None
                )
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", plan)
    return sheet, controller, main, engine, events, calls


def test_remote_reading_survives_eddn_but_not_a_ship_change(native, monkeypatch):
    _sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    controller.sync()
    main.finish()
    assert calls == [True] and events[-1][0]["status"] == "conditional"
    old_remote = deepcopy(events[-1][0])
    engine.rare_circuit_context_stamp = _stamp(source=1, epoch=2)
    controller.sync()
    main.finish()
    assert calls == [True, False] and events[-1][0] == old_remote
    engine.rare_circuit_context_stamp = _stamp(ship="ship-b", source=3, epoch=3)
    controller.sync()
    assert events[-1][0] is None
    main.finish()
    assert calls == [True, False, True]


def test_local_only_worker_cannot_confirm_an_older_personal_remote_reading(native, monkeypatch):
    sheet, controller, main, engine, _events, calls = _setup(native, monkeypatch)
    confirmations = []
    monkeypatch.setattr(sheet, "confirm_personal_remote_reading", confirmations.append, raising=False)
    controller.sync()
    main.finish()
    assert calls == [True] and len(confirmations) == 1
    engine.rare_circuit_context_stamp = _stamp(source=1, epoch=2)
    controller.sync()
    main.finish()
    assert calls == [True, False]
    assert len(confirmations) == 1


def test_cancelled_remote_read_is_tried_at_most_twice(native, monkeypatch):
    sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    controller.sync()
    engine.rare_circuit_context_stamp = _stamp(source=2, epoch=2)
    controller.sync()
    main.finish(0)
    engine.rare_circuit_context_stamp = _stamp(source=3, epoch=3)
    controller.sync()
    main.finish(0)
    main.finish(0)
    # The first two dispatches are cancelled before the engine is entered.
    assert calls == [False]
    assert controller._remote_reading is None and controller._remote_attempts == 2
    assert failures[-1][0] == "remote_unavailable"
    for _ in range(3):
        controller.sync()
    assert main.pending == []
    sheet._facet = "markets"
    controller.sync()
    sheet._facet = "todo"
    controller.sync()
    assert main.pending == []
    controller.retry_remote()
    main.finish()
    assert calls == [False, True] and events[-1][0]["status"] == "conditional"


def test_second_remote_attempt_stays_pending_without_false_failure(native, monkeypatch):
    sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    controller.sync()
    engine.rare_circuit_context_stamp = _stamp(source=2, epoch=2)
    controller.sync()
    main.finish(0)
    assert controller._remote_attempts == 2
    for _ in range(4):
        controller.sync()
    assert failures == [] and len(main.pending) == 1
    main.finish()
    assert failures == [] and calls == [True] and events[-1][0]["status"] == "conditional"


def test_historical_mode_never_starts_remote_but_return_can(native, monkeypatch):
    _sheet, controller, main, _engine, _events, calls = _setup(native, monkeypatch)
    history = [True]
    monkeypatch.setattr(controller, "_history_active", lambda: history[0])
    controller._sync_automatic()
    main.finish()
    assert calls == [False]
    history[0] = False
    controller._sync_automatic()
    main.finish()
    assert calls == [False, True]


def test_exclusion_and_reinclusion_recompute_but_eddn_alone_does_not(native, monkeypatch):
    _sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    controller.sync()
    main.finish()
    engine.rare_circuit_context_stamp = _stamp(source=1, epoch=2)
    controller.sync()
    main.finish()
    assert calls == [True, False]
    for stamp in ("excluded-origin", "excluded-buyer", "reincluded"):
        main._market_selection_stamp = stamp
        controller.sync()
        assert events[-1][0] is None
        main.finish()
    assert calls == [True, False, True, True, True]


def test_remote_failure_waits_for_explicit_retry_after_tab_return(native, monkeypatch):
    sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    original = engine.rare_circuit_plan

    def failing_once(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get("include_remote") and not failures:
            result["remote_plan"] = {"status": "unavailable", "reasons": ["remote_deadline"]}
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", failing_once)
    controller.sync()
    main.finish()
    assert failures[-1][0] == "remote_deadline" and controller._remote_reading is None
    engine.rare_circuit_context_stamp = _stamp(source=1, epoch=2)
    controller.sync()
    main.finish()
    assert calls == [True, False]
    sheet._facet = "markets"
    controller.sync()
    sheet._facet = "todo"
    controller.sync()
    assert main.pending == []
    controller.retry_remote()
    main.finish()
    assert calls == [True, False, True] and events[-1][0]["status"] == "conditional"


def test_failed_retry_preserves_previously_received_remote_packet(native, monkeypatch):
    sheet, controller, main, engine, events, _calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    controller.sync()
    main.finish()
    old = deepcopy(controller._remote_reading)
    original = engine.rare_circuit_plan

    def failing(*args, **kwargs):
        result = original(*args, **kwargs)
        result["remote_plan"] = {"status": "unavailable", "reasons": ["remote_read_failed"]}
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", failing)
    controller._remote_retry_requested = True
    controller.sync()
    main.finish()
    assert controller._remote_reading == old and events[-1][0] == old
    assert failures[-1][0] == "remote_read_failed"
    prior = len(events)
    for _ in range(3):
        controller.sync()
    assert len(events) == prior and failures[-1][0] == "remote_read_failed"


def test_stale_market_selection_cannot_publish_remote_packet(native, monkeypatch):
    _sheet, controller, main, _engine, events, _calls = _setup(native, monkeypatch)
    controller.sync()
    main._market_selection_stamp = "excluded-after-dispatch"
    main.finish()
    assert controller._remote_reading is None
    assert all(item[0] is None for item in events)
    controller.sync()
    main.finish()
    assert events[-1][0]["status"] == "conditional"


def test_unavailable_sale_with_admitted_purchase_is_a_dated_reading(native, monkeypatch):
    sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    original = engine.rare_circuit_plan

    def purchase_without_buyer(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get("include_remote"):
            result["remote_plan"] = {
                "status": "unavailable",
                "source_at": "2026-11-07T00:00:00Z",
                "power": "power",
                "ship_key": ("dataset", "ship", 1, "save"),
                "departure": {"system_address": 1},
                "purchase": {"port": {"system_address": 2}},
            }
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", purchase_without_buyer)
    controller.sync()
    main.finish()
    assert controller._remote_reading["purchase"]["port"]["system_address"] == 2
    assert events[-1][0] == controller._remote_reading and failures == []
    engine.rare_circuit_context_stamp = _stamp(source=1, epoch=2)
    controller.sync()
    main.finish()
    assert calls == [True, False] and events[-1][0]["purchase"]


def test_empty_dated_reading_retries_once_only_on_explicit_request(native, monkeypatch):
    sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    original = engine.rare_circuit_plan

    def empty(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get("include_remote") and len(calls) == 1:
            result["remote_plan"] = {"status": "empty", "source_at": "2026-11-07T00:00:00Z"}
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", empty)
    controller.sync()
    main.finish()
    assert events[-1][0]["status"] == "empty"
    sheet._facet = "markets"
    controller.sync()
    sheet._facet = "todo"
    controller.sync()
    assert main.pending == [] and events[-1][0]["status"] == "empty"
    controller.retry_remote()
    assert len(main.pending) == 1 and events[-1][0]["status"] == "empty"
    for _ in range(3):
        controller.sync()
    assert len(main.pending) == 1
    main.finish()
    assert events[-1][0]["status"] == "conditional" and calls == [True, True]
    controller.sync()
    assert main.pending == []


def test_exact_quote_change_retires_cache_until_user_returns(native, monkeypatch):
    sheet, controller, main, _engine, events, calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    controller.sync()
    main.finish()
    assert controller.retire_changed_remote(controller._remote_identity) is True
    assert events[-1][0] is None and failures[-1][0] == "remote_quote_changed"
    assert controller._remote_reading is None
    for _ in range(3):
        controller.sync()
    assert main.pending == [] and events[-1][0] is None
    sheet._facet = "markets"
    controller.sync()
    sheet._facet = "todo"
    controller.sync()
    assert main.pending == []
    controller.retry_remote()
    main.finish()
    assert calls == [True, True] and events[-1][0]["status"] == "conditional"


def test_changed_quote_fences_late_remote_but_keeps_native_result(native, monkeypatch):
    sheet, controller, main, engine, events, _calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    controller.sync()
    main.finish()
    controller._remote_retry_requested = True
    controller.sync()
    assert len(main.pending) == 1
    assert controller.retire_changed_remote(controller._remote_identity) is True
    main.finish()
    assert controller._shown is not None and controller._remote_reading is None
    assert events[-1][0] is None and failures[-1][0] == "remote_quote_changed"
    assert controller._remote_failed


def test_obsolete_context_cannot_revoke_new_ship(native, monkeypatch):
    _sheet, controller, main, engine, _events, _calls = _setup(native, monkeypatch)
    controller.sync()
    main.finish()
    engine.rare_circuit_context_stamp = _stamp(ship="ship-b")
    assert controller.retire_changed_remote(controller._remote_identity) is False


def test_proven_quote_change_revokes_during_transient_source_capture(native, monkeypatch):
    sheet, controller, main, _engine, events, _calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    controller.sync()
    main.finish()
    expected_key = controller._remote_identity
    controller._remote_retry_requested = True
    controller.sync()
    assert len(main.pending) == 1
    with monkeypatch.context() as transient:
        transient.setattr(controller, "_source_context", lambda: None)
        assert controller.retire_changed_remote(expected_key) is True
    assert controller._remote_reading is None and events[-1][0] is None
    assert failures[-1][0] == "remote_quote_changed"
    main.finish()
    assert controller._remote_reading is None and events[-1][0] is None


def _source(engine, mode, revision, *, eddn=1, source=1):
    stamp = list(_stamp(mode=mode, epoch=eddn, source=source))
    stamp[7] = (mode, revision)
    engine.rare_plan_source = mode
    engine.rare_circuit_context_stamp = tuple(stamp)
    identity = ("valid", "synthetic-role-fingerprint", None, ()) if mode == "role" else "same-inputs"
    engine.rare_circuit_semantic_key = (mode, identity, source)


def test_warm_source_roundtrip_reuses_remote_without_weakening_strict_receipt(native, monkeypatch):
    _sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    _source(engine, "session", 0)
    controller.sync()
    main.finish()
    session = deepcopy(events[-1][0])
    _source(engine, "role", 1)
    controller.sync()
    main.finish()
    role = deepcopy(events[-1][0])
    for revision, mode, expected in ((2, "session", session), (3, "role", role)):
        _source(engine, mode, revision)
        controller.sync()
        assert main.pending == [] and events[-1][0] == expected
    assert calls == [True, True]


def test_changed_eddn_or_selection_never_restores_inactive_offer(native, monkeypatch):
    _sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    _source(engine, "session", 0)
    controller.sync()
    main.finish()
    _source(engine, "role", 1)
    controller.sync()
    main.finish()
    # A quote, B quote, or B Powerplay changes all pass through EDDN's guard.
    _source(engine, "session", 2, eddn=2)
    controller.sync()
    assert events[-1][0] is None and len(main.pending) == 1
    main.finish()
    main._market_selection_stamp = "excluded-a-or-b"
    _source(engine, "role", 3, eddn=2)
    controller.sync()
    assert events[-1][0] is None and len(main.pending) == 1
    main.finish()
    assert calls == [True, True, True, True]


def test_pending_old_epoch_is_cancelled_and_never_cached(native, monkeypatch):
    _sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    _source(engine, "session", 0)
    controller.sync()
    _source(engine, "role", 1)
    controller.sync()
    main.finish(0)
    assert controller._remote_reading is None and all(value[0] is None for value in events)
    main.finish()
    _source(engine, "session", 2)
    controller.sync()
    assert len(main.pending) == 1
    main.finish()
    assert calls == [True, True] and events[-1][0]["status"] == "conditional"


def test_terminal_failure_and_empty_are_cached_without_retry_loop(native, monkeypatch):
    sheet, controller, main, engine, _events, calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    original = engine.rare_circuit_plan

    def outcome(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get("include_remote"):
            result["remote_plan"] = (
                {"status": "unavailable", "reasons": ["remote_deadline"]}
                if engine.rare_plan_source == "session"
                else {
                    "status": "empty",
                    "source_at": "2026-11-07T00:00:00Z",
                    "source_kind": "role",
                    "role_identity": engine.rare_circuit_semantic_key[1],
                    "ship_key": None,
                }
            )
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", outcome)
    for revision, mode in ((0, "session"), (1, "role")):
        _source(engine, mode, revision)
        controller.sync()
        main.finish()
    for revision, mode in ((2, "session"), (3, "role")):
        _source(engine, mode, revision)
        controller.sync()
        for _ in range(3):
            controller.sync()
        assert main.pending == []
    assert failures[-1][0] == "remote_deadline" and calls == [True, True]


def test_quote_revocation_clears_other_source_cached_reading(native, monkeypatch):
    _sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    for revision, mode in ((0, "session"), (1, "role")):
        _source(engine, mode, revision)
        controller.sync()
        main.finish()
    assert controller._remote_cache
    assert controller.retire_changed_remote(controller._remote_identity)
    assert not controller._remote_cache
    _source(engine, "session", 2)
    controller.sync()
    assert events[-1][0] is None and len(main.pending) == 1
    main.finish()
    assert calls == [True, True, True]


def test_inactive_remote_readings_have_bounded_ram_cache(native, monkeypatch):
    _sheet, controller, main, engine, _events, calls = _setup(native, monkeypatch)
    for revision in range(CACHE_LIMIT + 5):
        _source(engine, "session", revision, source=revision)
        controller.sync()
        main.finish()
    assert len(controller._remote_cache) == CACHE_LIMIT
    assert len(calls) == CACHE_LIMIT + 5


def test_material_source_change_retries_empty_once_but_confirmation_does_not(native, monkeypatch):
    _sheet, controller, main, engine, _events, calls = _setup(native, monkeypatch)
    original = engine.rare_circuit_plan

    def empty(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get("include_remote"):
            result["remote_plan"] = {"status": "empty", "source_at": "2026-11-07T00:00:00Z"}
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", empty)
    controller.sync()
    main.finish()
    engine.rare_circuit_context_stamp = _stamp(source=1, epoch=2)
    controller.sync()
    main.finish()
    assert calls == [True, False]
    engine.rare_circuit_context_stamp = _stamp(source=2, epoch=3)
    controller.sync()
    for _ in range(3):
        controller.sync()
    assert len(main.pending) == 1
    main.finish()
    assert calls == [True, False, True]
    for _ in range(3):
        controller.sync()
    assert main.pending == []


def test_explicit_retry_coalesces_and_late_callback_cannot_cross_selection(native, monkeypatch):
    sheet, controller, main, engine, events, calls = _setup(native, monkeypatch)
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *_args: None, raising=False)
    original = engine.rare_circuit_plan

    def failed(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get("include_remote"):
            result["remote_plan"] = {"status": "unavailable", "reasons": ["remote_deadline"]}
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", failed)
    controller.sync()
    main.finish()
    controller.retry_remote()
    for _ in range(3):
        controller.retry_remote()
    assert len(main.pending) == 1
    main._market_selection_stamp = "new-selection"
    controller.sync()
    main.finish(0)
    assert controller._remote_reading is None and all(value[0] is None for value in events)
    main.finish()
    assert calls == [True, True]


def test_material_recheck_cancellations_leave_a_bounded_qualified_failure(native, monkeypatch):
    sheet, controller, main, engine, _events, calls = _setup(native, monkeypatch)
    states, failures = [], []
    monkeypatch.setattr(sheet, "set_remote_verification", lambda _key, state: states.append(state), raising=False)
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    controller.sync()
    main.finish()
    old = deepcopy(controller._remote_reading)
    engine.rare_circuit_context_stamp = _stamp(source=2, epoch=2)
    controller.sync()
    assert states[-1] == "pending" and len(main.pending) == 1
    engine.rare_circuit_context_stamp = _stamp(source=2, epoch=3)
    controller.sync()
    main.finish(0)
    engine.rare_circuit_context_stamp = _stamp(source=2, epoch=4)
    controller.sync()
    main.finish(0)
    main.finish(0)
    assert controller._remote_reading == old and states[-1] == "failed"
    assert failures[-1][0] == "remote_unavailable" and calls == [True, False]
    for _ in range(3):
        controller.sync()
    assert main.pending == []


def test_explicit_retry_clears_only_its_native_failure_guard(native, monkeypatch):
    sheet, controller, main, engine, _events, calls = _setup(native, monkeypatch)
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *_args: None, raising=False)
    original = engine.rare_circuit_plan
    failures = [0]

    def fail_once(*args, **kwargs):
        if kwargs.get("include_remote") and not failures[0]:
            failures[0] += 1
            raise RuntimeError("synthetic local failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", fail_once)
    controller.sync()
    main.finish()
    assert controller._remote_failed and controller._failed_key is not None
    controller.retry_remote()
    assert len(main.pending) == 1
    main.finish()
    assert calls == [True] and controller._remote_reading["status"] == "conditional"


@pytest.mark.parametrize(
    "remote,collisions,high_budget", [(True, 1, False), (True, 1, True), (True, 2, False), (False, 1, False)]
)
def test_snapshot_retry_keeps_exact_remote_option_and_defers_error(
    native, monkeypatch, remote, collisions, high_budget
):
    sheet, controller, main, engine, events, _calls = _setup(native, monkeypatch)
    failures, attempts = [], []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    if not remote:
        sheet.receive_remote_rare = None
    original = engine.rare_circuit_plan

    def changed(*args, **kwargs):
        attempts.append(dict(kwargs))
        if len(attempts) <= collisions:
            raise RareReadVersionChanged((123, 456))
        kwargs.pop("expected_database_identity", None)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", changed)
    controller.sync()
    if high_budget:
        controller._remote_attempts = 2
    main.finish()
    assert len(main.pending) == 1 and failures == []
    main.finish()
    assert len(attempts) == 2
    assert attempts[0].get("include_remote", False) is remote
    assert attempts[1].get("include_remote", False) is remote
    assert attempts[1]["expected_database_identity"] == (123, 456)
    assert attempts[1]["context_stamp"] == attempts[0]["context_stamp"]
    assert attempts[1]["request"][1:] == attempts[0]["request"][1:]
    if collisions == 1 and remote:
        assert events[-1][0]["status"] == "conditional" and failures == []
    if collisions == 2 and remote:
        assert failures[-1][0] == "remote_read_failed" and controller._remote_failed
    for _ in range(3):
        controller.sync()
    assert main.pending == []


def test_snapshot_retry_is_cancelled_on_selection_aba(native, monkeypatch):
    _sheet, controller, main, engine, events, _calls = _setup(native, monkeypatch)
    original = engine.rare_circuit_plan
    raised = [False]

    def changed_once(*args, **kwargs):
        if not raised[0]:
            raised[0] = True
            raise RareReadVersionChanged((123, 456))
        kwargs.pop("expected_database_identity", None)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", changed_once)
    controller.sync()
    main.finish()
    assert len(main.pending) == 1
    main._market_selection_stamp = "selection-2"
    controller.sync()
    main._market_selection_stamp = "selection-3-returned"
    controller.sync()
    main.finish(0)
    main.finish(0)
    assert all(value[0] is None for value in events)
    main.finish()
    assert events[-1][0]["status"] == "conditional" and controller._remote_identity[-1] == "selection-3-returned"


def test_deferred_snapshot_retry_is_cancelled_by_quote_revocation(native, monkeypatch):
    sheet, controller, main, engine, events, _calls = _setup(native, monkeypatch)
    failures = []
    monkeypatch.setattr(sheet, "remote_rare_failed", lambda *args: failures.append(args), raising=False)
    controller.sync()
    main.finish()
    original = engine.rare_circuit_plan

    def changed(*_args, **_kwargs):
        raise RareReadVersionChanged((123, 456))

    monkeypatch.setattr(engine, "rare_circuit_plan", changed)
    controller._remote_retry_requested = True
    controller.sync()
    assert len(main.pending) == 1
    sheet._facet = "markets"
    main.finish()
    assert controller._version_retry_identity == (123, 456)
    assert controller.retire_changed_remote(controller._remote_identity)
    assert controller._remote_reading is None and failures[-1][0] == "remote_quote_changed"
    monkeypatch.setattr(engine, "rare_circuit_plan", original)
    sheet._facet = "todo"
    controller.sync()
    assert main.pending == [] and events[-1][0] is None
