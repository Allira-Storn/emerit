# SPDX-License-Identifier: GPL-3.0-or-later
"""Fleet facts retain their own scope and dated selection across native facet changes."""

import pytest

from emerit.app import engine as engine_module
from emerit.app import present, qt
from tests.test_advice_fleet_native_qt import _application, _close
from tests.test_advice_fleet_readmission_qt import _commit_after_release
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_role_reader import document
from tests.test_ship_roles_engine import _store
from tests.test_ship_roles_engine import owner as owner


@pytest.mark.parametrize("source", ["session", "role"])
def test_fleet_is_explicitly_hidden_outside_todo_and_keeps_its_dated_selection_while_sheet_is_hidden(
    owner, monkeypatch, source
):
    _exercise_fleet_facet_visibility(owner, monkeypatch, source, impose_commit=False)


@pytest.mark.parametrize("source", ["session", "role"])
def test_fleet_visibility_keeps_two_requests_when_an_unrelated_commit_preserves_the_inventory(
    owner, monkeypatch, source
):
    _exercise_fleet_facet_visibility(owner, monkeypatch, source, impose_commit=True)


def _exercise_fleet_facet_visibility(owner, monkeypatch, source, *, impose_commit):
    """Observe real requests and native attempts without replacing compute results."""
    engine, settings, _requests = _prepare(owner)
    if source == "role":
        _store(engine, document())
        engine.select_rare_plan_source("role")
    app = _application(monkeypatch)
    calls, dispatches, running = [], [], []
    opened = closed = None
    original = engine.advice_fleet

    def read_fleet(**kwargs):
        nonlocal opened, closed
        assert len(running) == 1
        if impose_commit and opened is None and kwargs["context_stamp"][0][0] is not None:
            # Install only at the first chosen fleet API, before its original reader opens.
            assert len(dispatches) == 2
            opened, closed = _commit_after_release(engine, settings, monkeypatch)
        attempt = {"kwargs": kwargs}
        calls.append(attempt)
        running[0]["calls"].append(attempt)
        try:
            result = original(**kwargs)
        except Exception as exc:
            attempt["exception"] = type(exc)
            raise
        attempt["result"] = result
        return result

    class ObservedMain(qt.MainWindow):
        def _request_view(self, name, compute, apply):
            if name not in {"fleet", "consulted:fleet"}:
                return super()._request_view(name, compute, apply)
            dispatch = {"name": name, "compute": compute, "calls": []}
            dispatches.append(dispatch)

            def observed_compute():
                assert running == []
                running.append(dispatch)
                try:
                    return compute()
                finally:
                    assert running.pop() is dispatch

            return super()._request_view(name, observed_compute, apply)

    def assert_groups(expected):
        assert len(dispatches) == expected
        assert [id(call) for group in dispatches for call in group["calls"]] == [id(call) for call in calls]
        assert len({id(group["compute"]) for group in dispatches}) == expected
        requests = []
        for group in dispatches:
            assert group["name"] == "consulted:fleet"
            attempts = group["calls"]
            assert len(attempts) in (1, 2)
            kwargs = attempts[0]["kwargs"]
            assert set(kwargs) == {"request", "context_stamp"}
            assert type(kwargs["request"]) is tuple and type(kwargs["context_stamp"]) is tuple
            assert kwargs["request"] not in requests
            requests.append(kwargs["request"])
            if len(attempts) == 2:
                assert set(attempts[0]) == {"kwargs", "exception"}
                assert attempts[0]["exception"] is engine_module.AdviceFleetReadInvalidated
                second = attempts[1]["kwargs"]
                assert second == kwargs
                assert second["request"] is kwargs["request"]
                assert second["context_stamp"] is kwargs["context_stamp"]
            assert set(attempts[-1]) == {"kwargs", "result"}
            result = attempts[-1]["result"]
            assert type(result) is dict and set(result) == {
                "request",
                "context_stamp",
                "computed_at",
                "fleet",
                "database_identity",
                "database_generation",
            }
            assert result["request"] is kwargs["request"]
            assert result["context_stamp"] is kwargs["context_stamp"]
            assert result["database_generation"] == kwargs["context_stamp"][1]
            assert type(result["fleet"]) is dict

    monkeypatch.setattr(engine, "advice_fleet", read_fleet)
    main = ObservedMain(engine, settings)
    main.timer.stop()
    try:
        main.open_system(1, "Target", facet="mining", allow_enrichment=False)
        sheet = main.consulted
        selector = sheet.fleet_selector

        def assert_received():
            result = dispatches[-1]["calls"][-1]["result"]
            assert sheet._fleet_received == result["context_stamp"] == engine.advice_fleet_context_stamp
            assert sheet._fleet_pending is None and sheet._fleet_failed is None
            assert sheet._fleet_snapshot == result["fleet"]
            assert selector._snapshot is sheet._fleet_snapshot

        assert selector.isHidden() and calls == [] and dispatches == []
        main.show()
        app.processEvents()
        assert selector.isHidden() and not selector.isVisible() and calls == [] and dispatches == []
        sheet.show_facet("todo")
        app.processEvents()
        assert selector.isVisible()
        assert_groups(1)
        assert_received()
        index = next(i for i, key in enumerate(selector._keys) if key is not None)
        if impose_commit:
            # Settle setup writes before the unrelated commit installed by the fleet spy.
            assert engine.flush_writes(5)
        selector.combo.setCurrentIndex(index)
        app.processEvents()
        assert_groups(2)
        assert_received()
        assert selector.combo.isEnabled()
        assert dispatches[0]["calls"][0]["kwargs"]["context_stamp"][0][0] is None
        assert dispatches[1]["calls"][0]["kwargs"]["context_stamp"][0][0] == selector._keys[index]
        if impose_commit:
            attempts = dispatches[1]["calls"]
            assert len(attempts) == 1
            assert "exception" not in attempts[0]
            assert opened is not None and closed is not None
            # Other initial Main work may also use the wrapped reader; every
            # opened connection closes, while the fleet attempt is counted above.
            assert opened == closed and opened[0] == 1
        baseline = len(calls)
        snapshot = sheet._fleet_snapshot
        choice = selector._keys[index]
        dates = snapshot["inventory_at"], snapshot["selected"]["at"]
        assert dates == (None, "2026-09-14T20:00:03+00:00")
        text = selector.context.text()
        received = sheet._fleet_received
        for facet in present.SHEET_FACETS:
            if facet == "todo":
                continue
            sheet.show_facet(facet)
            app.processEvents()
            assert selector.isHidden() and not selector.isVisible(), facet
            with monkeypatch.context() as guard:
                guard.setattr(engine, "_read", lambda: pytest.fail("A non-todo fleet sync opened SQLite"))
                sheet.sync_advice_fleet()
            assert sheet._fleet_snapshot is snapshot and selector._snapshot is snapshot
            assert (snapshot["inventory_at"], snapshot["selected"]["at"]) == dates
            assert selector.combo.currentIndex() == index and selector.context.text() == text
            assert engine.estimate_ship_stamp[0] == choice and len(calls) == baseline
            assert len(dispatches) == 2
        main.hide()
        app.processEvents()
        sheet.show_facet("todo")
        app.processEvents()
        assert not selector.isHidden() and not selector.isVisible()
        with monkeypatch.context() as guard:
            guard.setattr(engine, "_read", lambda: pytest.fail("A hidden fleet sync opened SQLite"))
            sheet.sync_advice_fleet()
        assert sheet._fleet_received == received and sheet._fleet_snapshot is snapshot and len(calls) == baseline
        assert len(dispatches) == 2
        main.show()
        app.processEvents()
        assert selector.isVisible() and selector.combo.isEnabled()
        assert selector._snapshot is snapshot and selector.combo.currentIndex() == index
        assert selector.context.text() == text and len(calls) == baseline
        assert len(dispatches) == 2
        assert engine.rare_plan_source == source
        assert not any(settings.journal_dir.iterdir())
    finally:
        _close(main, app)


@pytest.mark.parametrize("guard_name", ["closed", "quitting"])
def test_closed_or_quitting_sheet_does_not_touch_fleet_visibility_or_sources(owner, monkeypatch, guard_name):
    engine, settings, _requests = _prepare(owner)
    app = _application(monkeypatch)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    try:
        sheet = main.consulted
        if guard_name == "closed":
            sheet.stop_advice_fleet()
        else:
            main.quitting = True
        before = sheet._fleet_seq, sheet._fleet_snapshot, sheet._fleet_pending
        with monkeypatch.context() as guard:
            guard.setattr(
                sheet.fleet_selector, "setVisible", lambda *_a: pytest.fail("A shutdown sheet changed facet visibility")
            )
            guard.setattr(engine, "_read", lambda: pytest.fail("A shutdown fleet sync opened SQLite"))
            guard.setattr(engine, "advice_fleet", lambda **_k: pytest.fail("A shutdown fleet worker started"))
            sheet.sync_advice_fleet()
        assert (sheet._fleet_seq, sheet._fleet_snapshot, sheet._fleet_pending) == before
    finally:
        _close(main, app)
