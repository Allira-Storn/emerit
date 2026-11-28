# SPDX-License-Identifier: GPL-3.0-or-later
"""One invalidated native read may restart without relaxing fleet admission."""

import sqlite3
from copy import deepcopy
from types import SimpleNamespace

import pytest

from emerit import fleet, i18n
from emerit.app import engine as engine_module
from emerit.app import qt
from emerit.powerplay import iso_utc
from emerit.storage import db, repo
from tests.test_advice_fleet_native_qt import _application, _close
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import owner as owner


class PendingFleetMain(qt.MainWindow):
    def __init__(self, *args, **kwargs):
        self.fleet_requests = []
        super().__init__(*args, **kwargs)

    def _request_view(self, name, compute, apply):
        if name in {"fleet", "consulted:fleet"}:
            self.fleet_requests.append((name, compute, apply))
        else:
            super()._request_view(name, compute, apply)


@pytest.fixture
def pending(owner, monkeypatch, request):
    engine, settings, _requests = _prepare(owner)
    app = _application(monkeypatch)
    i18n.install(getattr(request, "param", "fr"))
    main = PendingFleetMain(engine, settings)
    main.timer.stop()
    main.guide.timer.stop()
    try:
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        assert i18n.interface().source is (getattr(request, "param", "fr") == "fr")
        name, compute, receive = main.fleet_requests.pop()
        assert name == "consulted:fleet"
        assert main.fleet_requests == []
        yield engine, settings, main, app, compute, receive
    finally:
        _close(main, app)
        i18n.install("fr")


WORDS = {
    "fr": {
        "automatic": "Vaisseau en cours — automatique",
        "label": "Vaisseau pour les estimations",
        "scope": "Ce choix modifie les estimations rares et combat de toutes les fiches.",
        "context": (
            "Anaconda\nSoute totale : 20 t · équipement reçu le 14/09/2026 20:00:03 UTC.\n"
            "Inventaire reçu le date inconnue."
        ),
        "partial": "Liste partielle : les vaisseaux absents ne sont pas présumés vendus.",
        "failed": "Lecture de la flotte indisponible. Les faits conservés ne sont pas actualisés.",
    },
    "en": {
        "automatic": "Current ship — automatic",
        "label": "Ship used for estimates",
        "scope": "This choice changes the rare goods and combat estimates on all sheets.",
        "context": (
            "Anaconda\nTotal cargo capacity: 20 t · loadout received on 14 Sep 2026 20:00:03 UTC.\n"
            "Inventory received on unknown date."
        ),
        "partial": "Partial list: missing ships are not assumed to have been sold.",
        "failed": "Fleet data could not be read. Retained observations have not been updated.",
    },
}


def _commit_after_release(engine, settings, monkeypatch, *, every=False, unavailable=False):
    """Impose a real independent commit, without changing a read result or version."""
    original = engine._read
    opened, closed = [], []

    class Reader:
        def __init__(self):
            self.connection = original()
            self.ordinal = len(opened) + 1
            opened.append(self.ordinal)

        def execute(self, sql, *args):
            result = self.connection.execute(sql, *args)
            if sql == "RELEASE advice_fleet_inputs" and (every or self.ordinal == 1):
                writer = db.connect(settings.db_path)
                try:
                    writer.execute("BEGIN IMMEDIATE")
                    repo.set_meta(writer, "synthetic:fleet_commit", str(self.ordinal))
                    writer.execute("COMMIT")
                finally:
                    writer.close()
                if unavailable:
                    raise sqlite3.OperationalError("Synthetic temporary database unavailability")
            return result

        def close(self):
            closed.append(self.ordinal)
            self.connection.close()

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(engine, "_read", Reader)
    return opened, closed


def test_temporary_database_error_raises_only_the_precise_subclass_and_closes_reader(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    opened, closed = _commit_after_release(engine, settings, monkeypatch, unavailable=True)
    with pytest.raises(engine_module.AdviceFleetReadInvalidated) as caught:
        engine.advice_fleet(request=(1,), context_stamp=engine.advice_fleet_context_stamp)
    assert type(caught.value) is engine_module.AdviceFleetReadInvalidated
    assert isinstance(caught.value, engine_module.candidate_engine.CandidateSelectionChanged)
    assert opened == closed == [1]


@pytest.mark.parametrize("fence", ["before", "journal", "after"])
def test_other_reader_fences_keep_their_original_refusal_type(owner, monkeypatch, fence):
    engine, _settings, _requests = _prepare(owner)
    stamp = engine.advice_fleet_context_stamp
    with monkeypatch.context() as guard:
        if fence == "before":
            engine._fleet_revision += 1
        elif fence == "journal":
            guard.setattr(engine, "writer", SimpleNamespace(barrier=lambda _timeout: False))
        else:
            original = fleet.load

            def changed(*args, **kwargs):
                result = original(*args, **kwargs)
                engine._role_database_revision += 1
                return result

            guard.setattr(fleet, "load", changed)
        with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged) as caught:
            engine.advice_fleet(request=(1,), context_stamp=stamp)
        assert type(caught.value) is (
            engine_module.AdviceFleetReadInvalidated
            if fence == "journal"
            else engine_module.candidate_engine.CandidateSelectionChanged
        )


@pytest.mark.parametrize("pending", ["fr", "en"], indirect=True)
def test_invalidated_fleet_read_retries_once_with_the_original_request(pending, monkeypatch):
    engine, settings, main, _app, compute, receive = pending
    sheet = main.consulted
    stamp = engine.advice_fleet_context_stamp
    connection = db.connect_readonly(settings.db_path)
    try:
        expected_fleet = fleet.load(connection, engine.rules, now=engine.clock(), selection=stamp[0][0])
    finally:
        connection.close()
    source = settings.db_path.stat()
    canonical = {
        "context_stamp": stamp,
        "computed_at": iso_utc(engine.clock()),
        "fleet": expected_fleet,
        "database_identity": (source.st_dev, source.st_ino),
        "database_generation": stamp[1],
    }
    original = engine.advice_fleet
    calls = []

    def observed(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(engine, "advice_fleet", observed)
    opened, closed = _commit_after_release(engine, settings, monkeypatch, unavailable=True)
    result = compute()
    assert len(calls) == 2 and opened == closed == [1, 2]
    assert calls[0]["request"] is calls[1]["request"]
    assert calls[0]["context_stamp"] is calls[1]["context_stamp"]
    canonical["request"] = calls[0]["request"]
    assert result == canonical
    receive(result)
    selector = sheet.fleet_selector
    words = WORDS["fr" if i18n.interface().source else "en"]
    assert sheet._fleet_received == stamp and sheet._fleet_pending is None and sheet._fleet_failed is None
    assert sheet._fleet_snapshot == canonical["fleet"] and selector._snapshot is sheet._fleet_snapshot
    assert selector._rows == canonical["fleet"]["ships"]
    assert selector._keys == [None, tuple(canonical["fleet"]["ships"][0]["key"])]
    assert [selector.combo.itemText(i) for i in range(selector.combo.count())] == [
        words["automatic"],
        "Anaconda",
    ]
    assert selector.combo.currentIndex() == 0 and selector.combo.isEnabled()
    assert selector.label.text() == words["label"]
    assert selector.scope.text() == words["scope"]
    assert selector.context.text() == words["context"]
    assert selector.notice.text() == words["partial"]
    before = deepcopy(sheet._fleet_snapshot), selector.context.text(), selector.notice.text()
    with monkeypatch.context() as guard:
        guard.setattr(engine, "_read", lambda: pytest.fail("A retained fleet reopened SQLite"))
        sheet.sync_advice_fleet()
    assert len(calls) == 2 and main.fleet_requests == []
    assert (sheet._fleet_snapshot, selector.context.text(), selector.notice.text()) == before


@pytest.mark.parametrize("pending", ["fr", "en"], indirect=True)
@pytest.mark.parametrize("failure", ["typed", "generic", "base_same_words", "second_generic"])
def test_failed_attempts_keep_the_last_whole_snapshot_without_immediate_polling(pending, monkeypatch, failure):
    engine, settings, main, _app, compute, receive = pending
    sheet = main.consulted
    receive(compute())
    snapshot = sheet._fleet_snapshot
    before = deepcopy(snapshot), sheet.fleet_selector.context.text()
    key = tuple(snapshot["ships"][0]["key"])
    engine.select_estimate_ship(key)
    sheet.sync_advice_fleet()
    _name, compute_next, receive_next = main.fleet_requests.pop()
    calls = []
    if failure in {"typed", "second_generic"}:
        original = engine.advice_fleet
        opened, closed = _commit_after_release(
            engine, settings, monkeypatch, every=failure == "typed", unavailable=True
        )

        def failed(**kwargs):
            calls.append(kwargs)
            if failure == "second_generic" and len(calls) == 2:
                raise RuntimeError("Synthetic second-attempt failure")
            return original(**kwargs)

    else:

        def failed(**kwargs):
            calls.append(kwargs)
            kind = RuntimeError if failure == "generic" else engine_module.candidate_engine.CandidateSelectionChanged
            raise kind("Advice-fleet evidence changed during reading")

    monkeypatch.setattr(engine, "advice_fleet", failed)
    receive_next(compute_next())
    assert len(calls) == (2 if failure in {"typed", "second_generic"} else 1)
    if failure in {"typed", "second_generic"}:
        assert opened == closed == ([1, 2] if failure == "typed" else [1])
    assert sheet._fleet_snapshot is snapshot and sheet.fleet_selector._snapshot is snapshot
    words = WORDS["fr" if i18n.interface().source else "en"]
    assert snapshot == before[0] and sheet.fleet_selector.context.text() == before[1] == words["context"]
    assert sheet._fleet_failed == engine.advice_fleet_context_stamp and sheet._fleet_pending is None
    assert sheet.fleet_selector.notice.text() == words["partial"] + "\n" + words["failed"]
    count = len(calls)
    for _ in range(3):
        sheet.sync_advice_fleet()
    assert len(calls) == count and main.fleet_requests == []


@pytest.mark.parametrize("change", ["selection_aba", "generation", "rules"])
def test_context_changes_before_second_attempt_cannot_be_recaptured(pending, monkeypatch, change):
    """D419 refuses rule replacement; that attempted change leaves a valid retry context."""
    engine, settings, main, _app, compute, receive = pending
    sheet = main.consulted
    original = engine.advice_fleet
    original_rules = engine.rules
    original_stamp = engine.advice_fleet_context_stamp
    expected_fleet = None
    if change == "rules":
        connection = db.connect_readonly(settings.db_path)
        try:
            expected_fleet = fleet.load(connection, original_rules, now=engine.clock(), selection=original_stamp[0][0])
        finally:
            connection.close()
    calls = []

    def interrupted(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            if change == "selection_aba":
                key = tuple(original(**kwargs)["fleet"]["ships"][0]["key"])
                engine.select_estimate_ship(key)
                engine.select_estimate_ship(None)
            elif change == "generation":
                engine._role_database_revision += 1
            else:
                with pytest.raises(AttributeError):
                    engine.rules = deepcopy(original_rules)
                assert engine.rules is original_rules
                assert engine.advice_fleet_context_stamp == original_stamp
            raise engine_module.AdviceFleetReadInvalidated("Synthetic typed interruption")
        return original(**kwargs)

    monkeypatch.setattr(engine, "advice_fleet", interrupted)
    result = compute()
    assert len(calls) == 2
    assert calls[0]["request"] is calls[1]["request"]
    assert calls[0]["context_stamp"] is calls[1]["context_stamp"]
    if change == "rules":
        assert "error" not in result and result["context_stamp"] == original_stamp
        assert engine.rules is original_rules and engine.advice_fleet_context_stamp == original_stamp
        assert result["fleet"] == expected_fleet
        receive(result)
        assert sheet._fleet_snapshot == result["fleet"] and sheet._fleet_snapshot["ships"]
        assert sheet._fleet_received == original_stamp and sheet._fleet_failed is None
        assert main.fleet_requests == [] and len(calls) == 2
        return
    assert result["error"] is True and calls[1]["context_stamp"] != engine.advice_fleet_context_stamp
    receive(result)
    assert sheet._fleet_snapshot == {} and sheet._fleet_received is None and sheet._fleet_failed is None


def test_rule_root_cannot_be_replaced_during_a_fleet_read(pending):
    engine, _settings, _main, _app, _compute, _receive = pending
    original = engine.rules
    with pytest.raises(AttributeError):
        engine.rules = deepcopy(original)
    assert engine.rules is original


@pytest.mark.parametrize("revoke", ["closed", "quitting", "newer_request"])
def test_late_retry_result_cannot_replace_a_revoked_request(pending, monkeypatch, revoke):
    engine, settings, main, _app, compute, receive = pending
    sheet = main.consulted
    _commit_after_release(engine, settings, monkeypatch)
    result = compute()
    assert "fleet" in result
    before = sheet._fleet_snapshot, sheet._fleet_received
    if revoke == "closed":
        sheet.stop_advice_fleet()
    elif revoke == "quitting":
        main.quitting = True
    else:
        key = tuple(result["fleet"]["ships"][0]["key"])
        engine.select_estimate_ship(key)
        sheet.sync_advice_fleet()
    receive(result)
    assert (sheet._fleet_snapshot, sheet._fleet_received) == before
