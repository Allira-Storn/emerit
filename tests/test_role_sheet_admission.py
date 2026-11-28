# SPDX-License-Identifier: GPL-3.0-or-later
"""Role receipts invalidate advice without invalidating physical observations."""

import sqlite3
import threading
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import pytest

from emerit import i18n, rank_prose, ship_role_reader
from emerit.app import present, sheet_cache, views
from emerit.app.engine import AppEngine
from emerit.app.jobs import RoleRetryPending
from emerit.app.system_sheet import SystemSheet
from emerit.i18n import interface
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests import test_observed_activity_qt as observed
from tests.test_mining_loops import SUPPORT
from tests.test_observed_activity_qt import Held
from tests.test_ship_role_candidates import NOW, custom, site, stored

native = observed.native


def owner():
    sheet_cache.register_types(present.CandidateFilter)
    state = {"stamp": ("received", 1, "valid", (("ring_mining", "one"),), None), "epoch": "synthetic-current"}
    main = SimpleNamespace(
        _current_filter=lambda: present.CandidateFilter(),
        sort_spec=present.DEFAULT_SORT,
        _market_strict_verification_required=False,
    )
    engine = SimpleNamespace(
        estimate_ship_stamp=(None, 0), role_context_stamp=lambda: state["stamp"], ranking_epoch=lambda: state["epoch"]
    )
    engine.ranking_epoch_matches = MethodType(AppEngine.ranking_epoch_matches, engine)
    sheet = SimpleNamespace(
        main=main,
        engine=engine,
        follow_current=True,
        followed=None,
        _guide_target=lambda: (42, "Synthetic"),
        _local_guide_address=None,
        _market_refresh_local=False,
        _guide_stale=False,
        _retire_mining_quotes=Mock(),
    )
    sheet._guide_key = lambda: SystemSheet._guide_key(sheet)
    sheet._physical_panel_key = SystemSheet._physical_panel_key
    return sheet, state


def test_received_and_pending_role_contexts_are_part_of_the_advice_key():
    sheet, state = owner()
    previous = sheet._guide_key()
    state["stamp"] = ("pending", 1, 2)
    assert sheet._guide_key() != previous
    state["stamp"] = ("received", 1, "valid", (("ring_mining", "two"),), None)
    assert sheet._guide_key() != previous


def test_a_late_role_receipt_is_refused_even_when_the_request_key_is_current():
    sheet, state = owner()
    role = sheet.engine.role_context_stamp
    observed = []
    sheet.engine.role_context_stamp = lambda: observed.append(True) or role()
    key = sheet._guide_key()
    observed.clear()
    payload = {"key": key, "ship_role_context_stamp": ("received", 1, "valid", (), None)}
    SystemSheet._apply_guide(sheet, {**payload, "ranking_epoch": "synthetic-stale"})
    assert sheet._guide_stale and observed == []
    sheet._retire_mining_quotes.assert_called_once_with(expired=True)
    sheet._guide_stale = False
    SystemSheet._apply_guide(
        sheet,
        {**payload, "ranking_epoch": state["epoch"]},
    )
    assert sheet._guide_stale and len(observed) >= 2
    assert sheet._retire_mining_quotes.call_count == 2


def test_role_only_changes_keep_market_and_ground_projection_keys():
    sheet, state = owner()
    sheet._cache_active_key = object()
    sheet._cache_projection_key = lambda: sheet_cache.ProjectionKey(
        42, "here", context=(sheet._guide_key(), ("physical",)), source=("same",)
    )
    previous = SystemSheet._panel_cache_projection_key(sheet)
    state["stamp"] = ("received", 1, "valid", (("ring_mining", "two"),), None)
    assert SystemSheet._panel_cache_projection_key(sheet) == previous
    sheet.engine.estimate_ship_stamp = ("other", 1)
    assert SystemSheet._panel_cache_projection_key(sheet) == previous


def test_an_unchanged_role_receipt_only_wakes_a_visible_waiting_owner():
    sheet, state = owner()
    sheet.main.tabs = SimpleNamespace(currentWidget=lambda: sheet)
    sheet._cache_failed_presentation = None
    sheet._cache_guide_pending = None
    assert SystemSheet.role_receipt_needed(sheet)
    sheet._guide_admitted_key = (sheet._guide_key(), 1)
    assert not SystemSheet.role_receipt_needed(sheet)
    state["stamp"] = ("pending", 1, 2)
    projection = sheet_cache.ProjectionKey(42, "here", context=(sheet._guide_key(), ()))
    sheet._cache_guide_pending = (projection, 1, 2, ())
    assert SystemSheet.role_receipt_needed(sheet)
    sheet.main.tabs = SimpleNamespace(currentWidget=lambda: object())
    assert not SystemSheet.role_receipt_needed(sheet)


@pytest.mark.parametrize("structured", [False, True])
def test_native_guide_consumes_the_received_roles_without_a_second_role_read(conn, settings, monkeypatch, structured):
    site(conn)
    stored(conn, laser_mining=custom("laser_mining", 40, "M", methods=("laser",)))
    rules = load_rules()
    snapshot = ship_role_reader.load(conn, settings, rules, NOW)

    def unexpected_read(*_args, **_kwargs):
        raise AssertionError("The guide must consume the already received role snapshot")

    monkeypatch.setattr(ship_role_reader, "load", unexpected_read)
    context = rank_prose.RankProseContext(interface(), "fr") if structured else None
    data = views.guide_view(conn, settings, rules, 100, "Synthetic Target", NOW, prose=context, role_snapshot=snapshot)
    role = data["candidate"]["evidence"]["role_contexts"]["ring_mining"]
    assert role["role"] == "laser_mining" and role["fields"]["useful_capacity"]["value"] == 40


def test_a_local_sheet_reads_optional_comparisons_only_with_a_native_publication(native, monkeypatch):
    _app, engine, main = native
    panel = main.consulted
    top = Mock(wraps=panel._top_candidate)
    row = Mock(wraps=engine.table_row)
    monkeypatch.setattr(panel, "_top_candidate", top)
    monkeypatch.setattr(engine, "table_row", row)
    key = panel._guide_key()
    assert not engine.ranking_comparison_possible()
    local = panel._compute_guide(key, defer_activity_history=True)
    assert not local.get("error") and local["candidate"]
    top.assert_not_called()
    row.assert_not_called()
    engine._job_candidates()
    assert engine.ranking_comparison_possible()
    current = panel._compute_guide(panel._guide_key(), defer_activity_history=True)
    assert not current.get("error")
    top.assert_called_once()
    row.assert_called_once()


def test_sheet_schedules_transient_role_failure_only_after_its_own_reply(native, monkeypatch):
    app, engine, main = native
    panel = main.consulted
    held = Held(main, lambda name: name == panel._view("guide"))
    monkeypatch.setattr(main, "_request_view", held)
    monkeypatch.setattr(engine, "guide", Mock(side_effect=ship_role_reader.RoleReadFailure("role_source_unstable")))
    arm = Mock()
    monkeypatch.setattr(engine, "_arm_role_retry", arm)
    monkeypatch.setattr(engine, "_role_retry_remaining", lambda: 0)
    panel.refresh_guide()
    payload, apply = held.take(panel._view("guide"), latest=True)
    assert payload["role_retry_pending"] and "profil" not in payload["error"]
    arm.assert_not_called()
    apply(payload)
    assert arm.call_count == 1
    assert panel._role_retry_waiting
    assert "tentative automatique" in panel.here_line.text()
    assert "actualité inconnue" in panel.here_line.text()
    assert panel.role_receipt_needed()
    app.processEvents()


def test_old_sheet_error_cannot_schedule_retry_after_navigation(native, monkeypatch):
    app, engine, main = native
    panel = main.consulted
    held = Held(main, lambda name: name == panel._view("guide"))
    monkeypatch.setattr(main, "_request_view", held)
    monkeypatch.setattr(engine, "guide", Mock(side_effect=ship_role_reader.RoleReadFailure("role_source_unstable")))
    arm = Mock()
    monkeypatch.setattr(engine, "_arm_role_retry", arm)
    monkeypatch.setattr(engine, "_role_retry_remaining", lambda: 0)
    panel.refresh_guide()
    payload, apply = held.take(panel._view("guide"), latest=True)
    main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
    apply(payload)
    arm.assert_not_called()
    app.processEvents()


@pytest.mark.parametrize("ship_changed", [False, True])
@pytest.mark.parametrize("write_on_read", [1, 2])
def test_busy_system_sheet_preserves_ranking_only_for_unchanged_ship_inputs(
    native, monkeypatch, ship_changed, write_on_read
):
    from emerit.app import engine as engine_module

    _app, engine, main = native
    panel = main.consulted
    setup = db.connect(engine.settings.db_path)
    try:
        site(setup, pad="L")
    finally:
        setup.close()
    engine._job_candidates()
    previous = engine._ranking_publication
    held = Held(main, lambda name: name == panel._view("guide"))
    monkeypatch.setattr(main, "_request_view", held)
    read_document = ship_role_reader.read_document
    generate = engine_module.candidate_engine.generate_messages

    def contend_after_calculation(*args, **kwargs):
        result = generate(*args, **kwargs)
        writer = db.connect(engine.settings.db_path)
        reads = 0
        owner = threading.get_ident()

        def read_during_writes(conn):
            nonlocal reads
            value = read_document(conn)
            if threading.get_ident() == owner:
                reads += 1
                if reads == write_on_read:
                    writer.execute("BEGIN IMMEDIATE")
                    repo.set_meta(writer, "synthetic:other-work", str(reads))
                    if ship_changed:
                        repo.set_meta(writer, repo.MINING_CAPACITY_META_KEY, "73")
                    writer.commit()
                    writer.execute("BEGIN IMMEDIATE")
            return value

        try:
            with monkeypatch.context() as patch:
                patch.setattr(ship_role_reader, "read_document", read_during_writes)
                panel.refresh_guide()
                payload, apply = held.take(panel._view("guide"), latest=True)
                assert reads >= 2 and writer.in_transaction
                assert bool(payload.get("role_retry_pending")) == ship_changed
                previous_admission = panel._guide_admitted_seq
                apply(payload)
                if ship_changed:
                    assert panel._guide_admitted_seq == previous_admission
                else:
                    assert not payload.get("error") and not panel._role_retry_waiting
                    assert panel.guide_address == payload["key"][4][0]
        finally:
            writer.rollback()
            writer.close()
        assert (engine.role_snapshot() is None) == ship_changed
        if ship_changed:
            engine._job_role_context()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(engine_module.candidate_engine, "generate_messages", contend_after_calculation)
        if ship_changed:
            with pytest.raises(RoleRetryPending):
                engine._job_candidates()
            assert engine._ranking_publication is previous
            return
        engine._job_candidates()
    assert engine._ranking_publication is not previous
    assert engine._ranking_publication.proof.count > 0
    assert engine._ranking_publication.proof.freshness == "dated"


def test_a_genuine_busy_role_read_backs_off_and_recovers(native, monkeypatch):
    from emerit.app import system_sheet
    from emerit.app.engine import RoleReadBusy

    _app, engine, main = native
    panel = main.consulted
    retries = []

    def remember(ms, receiver, callback):
        if receiver is panel and ms > 0:
            retries.append((ms, callback))

    with monkeypatch.context() as patch:
        patch.setattr(system_sheet, "QTimer", SimpleNamespace(singleShot=remember))
        patch.setattr(engine, "guide", Mock(side_effect=RoleReadBusy()))
        panel.refresh_guide()
        assert panel._role_retry_waiting and retries[0][0] == 5000
        retries[0][1]()
        assert len(retries) == 2 and retries[1][0] == 15000
    retries[1][1]()
    assert not panel._role_retry_waiting and panel.guide_address == observed.TARGET


def test_late_superseded_fleet_read_preserves_the_new_visible_sheet(native, monkeypatch):
    _app, engine, main = native
    sheet = main.consulted
    name = sheet._view("guide")
    held = Held(main, lambda worker: worker == name)
    monkeypatch.setattr(main, "_request_view", held)
    with monkeypatch.context() as first_request:
        first_request.setattr(engine, "guide_roles_match", lambda _stamp: False)
        sheet.refresh_guide()
    pending, apply_pending = held.take(name, latest=True)
    assert pending["roles_superseded_before_guide"]
    main.open_system(SUPPORT, "Synthetic support", facet="rules", allow_enrichment=False)
    current, apply_current = held.take(name, latest=True)
    apply_current(current)
    assert sheet.guide_address == SUPPORT
    requests = len(held.waiting)
    apply_pending(pending)
    assert sheet.guide_address == SUPPORT and sheet.facet() == "rules"
    assert sheet._guide_admitted_seq == current["seq"]
    assert len(held.waiting) == requests


def test_delayed_fleet_notice_keeps_the_current_guide_and_still_reacts_to_new_data(native, monkeypatch, caplog):
    from tests.test_sheet_loading import Held as Deferred

    _app, _engine, main = native
    panel = main.consulted
    name = panel._view("guide")
    held = Deferred(main, lambda view: view == name)
    monkeypatch.setattr(main, "_request_view", held)
    caplog.set_level("INFO", logger="emerit.navigation")
    main.pending.clear()
    main.on_engine_event("ship_roles", {"assignments": ["ring_mining"], "received": True})
    assert "role_guide" in main.pending
    panel.refresh_guide()
    assert held.names() == [name]
    main.flush_pending()
    assert held.names() == [name]
    assert any("state=fleet_already_requested" in record.getMessage() for record in caplog.records)

    main.sheet_cache.invalidate(panel.guide_address, sections=("guide",))
    main.pending.add("role_guide")
    main.flush_pending()
    assert held.names() == [name, name]
    main.pending.update({"guide", "role_guide"})
    main.flush_pending()
    assert held.names() == [name, name, name]


def test_role_receipt_before_error_wakes_visible_sheet_without_a_click(native, monkeypatch):
    app, engine, main = native
    panel = main.consulted
    real_guide = engine.guide
    generation = [1, 2, 1]
    monkeypatch.setattr(engine, "role_editor_generation", lambda: tuple(generation))
    held = Held(main, lambda name: name == panel._view("guide"))
    monkeypatch.setattr(main, "_request_view", held)
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RoleRetryPending("roles_pending")))
    panel.refresh_guide()
    old, old_apply = held.take(panel._view("guide"), latest=True)
    assert old["role_retry_pending"]
    monkeypatch.setattr(engine, "guide", real_guide)
    generation[2] = generation[1]
    main.on_engine_event("ship_roles", {"assignments": [], "received": True})
    assert "role_guide" in main.pending
    main.flush_pending()
    fresh, fresh_apply = held.take(panel._view("guide"), latest=True)
    assert not fresh.get("error")
    fresh_apply(fresh)
    old_apply(old)
    assert not panel._role_retry_waiting
    assert panel.guide_address == fresh["key"][4][0]
    app.processEvents()


@pytest.mark.parametrize("cold", [False, True])
def test_pinned_mining_sheet_is_readable_before_ranking_writer_releases_its_lock(native, monkeypatch, cold):
    from contextlib import closing

    _app, engine, main = native
    panel = main.consulted
    engine._job_candidates()
    if cold:
        monkeypatch.setattr(engine, "ranking_origin_ready", lambda: False)
    address, name = SUPPORT, "Synthetic support"
    main.pins.pin(address, name, "mining")
    ready, release, timed_out = threading.Event(), threading.Event(), threading.Event()

    def store():
        with engine._job_lock, closing(db.connect(engine.settings.db_path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            try:
                ready.set()
                if not release.wait(8):
                    timed_out.set()
            finally:
                writer.rollback()

    publisher = threading.Thread(target=store)
    publisher.start()
    try:
        assert ready.wait(5)
        main.pins.open(address)
        assert panel.guide_address == address and panel.facet() == "mining"
        assert len(panel.facet_text("mining").strip()) > 90 and not panel._role_retry_waiting
        assert not timed_out.is_set()
    finally:
        release.set()
        publisher.join(10)
    assert not publisher.is_alive()
    main.open_system(observed.TARGET, "Cible", facet="mining", allow_enrichment=False)
    panel.refresh_guide()
    assert panel.guide_address == observed.TARGET and panel.facet() == "mining"


def test_role_retry_diagnostic_is_bounded_and_never_logs_exception_details(monkeypatch, caplog):
    from emerit.app import system_sheet
    from emerit.app.engine import RoleContextChanged

    clock = [100.0]

    class MisleadingReason:
        def __eq__(self, _other):
            return True

        def __str__(self):
            return "private synthetic data"

    monkeypatch.setattr(system_sheet, "_role_retry_log_clock", lambda: clock[0])
    monkeypatch.setattr(system_sheet, "_role_retry_log_last", {})
    with caplog.at_level("WARNING", logger=system_sheet.__name__):
        system_sheet._log_role_retry(RoleRetryPending("private synthetic data"))
        system_sheet._log_role_retry(RoleRetryPending("private synthetic data"))
        system_sheet._log_role_retry(RoleContextChanged("private synthetic data"))
        system_sheet._log_role_retry(ship_role_reader.RoleReadFailure("role_source_unstable"))
        system_sheet._log_role_retry(ship_role_reader.RoleReadFailure(MisleadingReason()))
        clock[0] += 60
        system_sheet._log_role_retry(RoleRetryPending("private synthetic data"))
    assert [record.getMessage() for record in caplog.records] == [
        "System sheet waiting for role context: pending",
        "System sheet waiting for role context: context_changed",
        "System sheet waiting for role context: role_source_unstable",
        "System sheet waiting for role context: other",
        "System sheet waiting for role context: pending",
    ]
    assert "private synthetic data" not in caplog.text

    def failed_logger(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(system_sheet.log, "warning", failed_logger)
    clock[0] += 60
    system_sheet._log_role_retry(RoleRetryPending("ignored"))


@pytest.mark.parametrize(
    "native", [{"first_error": True, "language": "fr"}, {"first_error": True, "language": "en"}], indirect=True
)
def test_role_wait_is_explained_in_the_mining_facet(native, monkeypatch):
    app, engine, main = native
    panel = main.consulted
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RoleRetryPending("roles_pending")))
    panel.refresh_guide()
    panel.show_facet("mining")
    app.processEvents()
    assert i18n.interface().tr(
        "Vérification des vaisseaux en cours. Nouvelle tentative automatique."
    ) in panel.facet_text("mining")


def test_role_wait_keeps_the_previous_mining_facet(native, monkeypatch):
    app, engine, main = native
    panel = main.consulted
    panel.show_facet("mining")
    previous = panel.facet_text("mining")
    assert previous
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RoleRetryPending("roles_pending")))
    panel.refresh_guide()
    app.processEvents()
    assert panel.facet_text("mining") == previous
    assert "Données conservées" in panel.here_line.text()


@pytest.mark.parametrize("native", [{"first_error": True}], indirect=True)
def test_a_later_permanent_failure_replaces_the_mining_wait(native, monkeypatch):
    _app, engine, main = native
    panel = main.consulted
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RoleRetryPending("roles_pending")))
    panel.refresh_guide()
    assert "Vérification des vaisseaux" in panel.facet_text("mining")
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RuntimeError("Synthetic permanent failure")))
    panel.refresh_guide()
    assert "Synthetic permanent failure" in panel.facet_text("mining")
    assert "Nouvelle tentative automatique" not in panel.facet_text("mining")


@pytest.mark.parametrize("native", [{"first_error": True}], indirect=True)
def test_observed_action_still_updates_during_repeated_role_wait(native, monkeypatch):
    _app, engine, main = native
    panel = main.consulted
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RoleRetryPending("roles_pending")))
    panel.refresh_guide()
    observed._feed(engine, "MarketSell", 5, Type="platinum", Count=1, TotalSale=57000)
    panel.refresh_guide()
    assert panel.verdict_word.text() == "Vente"


@pytest.mark.parametrize("native", [{"first_error": True}], indirect=True)
def test_role_wait_does_not_keep_another_systems_observed_action(native, monkeypatch):
    _app, engine, main = native
    panel = main.consulted
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RoleRetryPending("roles_pending")))
    panel.refresh_guide()
    assert panel.verdict_word.text() == "Achat"
    observed._feed(engine, "FSDJump", 6, StarSystem="Appui", SystemAddress=SUPPORT, StarPos=[117.0, 0.0, 0.0])
    observed._feed(engine, "MarketSell", 5, Type="platinum", Count=1, TotalSale=57000)
    main.open_system(SUPPORT, "Appui", facet="mining", allow_enrichment=False)
    assert panel.verdict_word.text() == "Vente"
    assert "Vérification des vaisseaux" in panel.facet_text("mining")


@pytest.mark.parametrize("native", [{"first_error": True}], indirect=True)
def test_repeated_role_wait_does_not_move_the_sheet_panels(native, monkeypatch):
    from PySide6.QtCore import QEvent, QObject

    app, engine, main = native
    panel = main.consulted
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RoleRetryPending("roles_pending")))
    panel.refresh_guide()
    for _ in range(10):
        app.processEvents()

    class Moves(QObject):
        def __init__(self):
            super().__init__()
            self.positions = []

        def eventFilter(self, watched, event):  # noqa: N802 - Qt API
            if event.type() == QEvent.Type.Move:
                self.positions.append(watched.y())
            return False

    moves = Moves()
    panel.here_splitter.installEventFilter(moves)
    initial = panel.here_splitter.y()
    try:
        for _ in range(4):
            panel.refresh_guide()
            app.processEvents()
        assert all(position == initial for position in moves.positions)
    finally:
        panel.here_splitter.removeEventFilter(moves)


def test_navigation_recovers_from_role_wait_while_an_unrelated_view_is_slow(native, monkeypatch):
    from PySide6.QtCore import QEventLoop, QTimer

    from emerit.app.qt import ViewWorker

    _app, engine, main = native
    panel = main.consulted
    real_guide = engine.guide
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RoleRetryPending("roles_pending")))
    panel.refresh_guide()
    assert panel._role_retry_waiting
    monkeypatch.setattr(engine, "guide", real_guide)

    gate, running = threading.Event(), threading.Event()
    main.views = ViewWorker(main._deliver_view)
    main.guide_views = ViewWorker(main._deliver_view, thread_name="test-guide")

    def slow_view():
        running.set()
        gate.wait()

    try:
        main._request_view("unrelated", slow_view, lambda _value: None)
        assert running.wait(3)
        main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
        loop, poll, timeout = QEventLoop(), QTimer(), QTimer()
        poll.setInterval(10)
        poll.timeout.connect(
            lambda: loop.quit() if panel.guide_address == SUPPORT and not panel._role_retry_waiting else None
        )
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        poll.start()
        timeout.start(12000)
        loop.exec()
        poll.stop()
        timeout.stop()
        assert panel.guide_address == SUPPORT and not panel._role_retry_waiting
        assert not gate.is_set()
    finally:
        gate.set()


def test_local_mining_rate_does_not_need_a_personal_activity_writer_receipt(native, monkeypatch):
    _app, engine, _main = native
    options = {"allow_enrichment": False, "include_rare_plan": False}
    full = engine.guide(SUPPORT, "Appui", **options)
    writer = SimpleNamespace(barrier=Mock(side_effect=AssertionError("Personal history must stay deferred")))
    with monkeypatch.context() as focus:
        focus.setattr(engine, "writer", writer)
        mining = engine.guide(SUPPORT, "Appui", include_activity_history=False, **options)
    writer.barrier.assert_not_called()
    assert mining["candidate"] == full["candidate"]
    assert mining["document"] == full["document"]
    assert mining["ship_role_context_stamp"] == full["ship_role_context_stamp"]
    assert mining["local_context_stamp"] == full["local_context_stamp"]
    assert full["local_activity_evaluations"] and not mining["local_activity_evaluations"]


def test_a_cold_todo_paints_local_advice_then_completes_the_same_visible_sheet(native, monkeypatch, caplog):
    import logging

    from emerit.app import local_activities
    from emerit.app.qt import ViewWorker
    from tests.test_destinations_first_paint_20261112 import wait_for

    app, _engine, main = native
    main.resize(944, 850)
    main.show()
    panel = main.consulted
    main.views = ViewWorker(main._deliver_view)
    main.guide_views = ViewWorker(main._deliver_view, thread_name="test-guide")
    entered, release = threading.Event(), threading.Event()
    read = local_activities.combat.load

    def hold(*args, system_address, **kwargs):
        if system_address == SUPPORT:
            entered.set()
            assert release.wait(30)
        return read(*args, system_address=system_address, **kwargs)

    monkeypatch.setattr(local_activities.combat, "load", hold)
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    pending = i18n.tr("Chargement des observations de combat et de marchandises rares…")
    try:
        main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
        wait_for(entered.is_set)
        text = panel.facet_text("todo")
        assert panel.guide_address == SUPPORT and pending in text and len(text) > len(pending) + 60
        assert panel._guide_without_history and not panel._local_activity_evaluations
        visit = main._navigation_visit
        assert visit.yield_to_priority_read(0)
        app.processEvents()
        panel.verdict_word.repaint()
        partial = visit.surfaces["todo_verdict"]
        assert partial[1] == "partial" and partial[2] > 0
        assert visit.surface_paints["todo_verdict"] == partial[0]
    finally:
        release.set()
    wait_for(lambda: bool(panel._local_activity_evaluations))
    assert panel.guide_address == SUPPORT and panel.facet() == "todo"
    assert not panel._guide_without_history and pending not in panel.facet_text("todo")
    assert not visit.yield_to_priority_read(0)
    complete = visit.surfaces["todo_verdict"]
    assert complete[1] == "received" and complete[2] > partial[2]
    records = [r.getMessage() for r in caplog.records if f"visit={visit.number} " in r.getMessage()]
    assert any("event=ready " in line and "state=partial " in line for line in records)
    assert any("event=ready " in line and "state=received " in line for line in records)


def test_rules_after_powerplay_keeps_reader_priority_until_its_detail_arrives(native, monkeypatch):
    from emerit.app import local_activities
    from emerit.app.qt import ViewWorker
    from tests.test_destinations_first_paint_20261112 import wait_for

    app, engine, main = native
    main.resize(944, 850)
    main.show()
    panel = main.consulted
    main.views = ViewWorker(main._deliver_view)
    main.guide_views = ViewWorker(main._deliver_view, thread_name="test-rules-guide")
    entered, release = threading.Event(), threading.Event()
    read = local_activities.combat.load

    def hold(*args, system_address, **kwargs):
        if system_address == SUPPORT:
            entered.set()
            assert release.wait(30)
        return read(*args, system_address=system_address, **kwargs)

    monkeypatch.setattr(local_activities.combat, "load", hold)
    try:
        main.open_system(SUPPORT, "Appui", facet="powerplay", allow_enrichment=False)
        wait_for(lambda: panel.guide_address == SUPPORT and panel._guide_without_history)
        panel.show_facet("rules")
        wait_for(entered.is_set)
        app.processEvents()
        visit = main._navigation_visit
        assert visit.facet == "rules" and visit.available[0] == "partial"
        assert engine._priority_visit is visit and visit.yield_to_priority_read(0)
        visit.window_visible(False)
        assert not visit.yield_to_priority_read(0)
        visit.window_visible(True)
        assert visit.yield_to_priority_read(0)
    finally:
        release.set()
    wait_for(lambda: not panel._guide_without_history)
    assert panel.activity_selector.pages and panel.activity_selector.box.currentIndex() < 0
    assert not visit.waiting_for_content and not visit.yield_to_priority_read(0)
    panel.activity_selector.box.setCurrentIndex(0)
    wait_for(lambda: visit.available[0] == "received")
    assert panel._local_activity_evaluations and not visit.waiting_for_content
    assert not visit.yield_to_priority_read(0)
    assert panel.activity_selector.pages and panel.facet_text("rules").strip()


def test_mining_opens_while_another_systems_activity_history_is_still_reading(native, monkeypatch):
    from emerit.app import local_activities
    from emerit.app.qt import ViewWorker
    from tests.test_destinations_first_paint_20261112 import wait_for

    _app, _engine, main = native
    panel = main.consulted
    main.views = ViewWorker(main._deliver_view)
    main.guide_views = ViewWorker(main._deliver_view, thread_name="test-guide")
    entered, release = threading.Event(), threading.Event()
    history_reads = []
    read = local_activities.combat.load

    def hold(*args, system_address, **kwargs):
        history_reads.append(system_address)
        if system_address == SUPPORT and not entered.is_set():
            entered.set()
            assert release.wait(30)
        return read(*args, system_address=system_address, **kwargs)

    monkeypatch.setattr(local_activities.combat, "load", hold)
    try:
        main.open_system(SUPPORT, "Appui", facet="mining", allow_enrichment=False)
        wait_for(lambda: panel.guide_address == SUPPORT)
        mining = panel.facet_text("mining")
        assert len(mining.strip()) > 90 and SUPPORT not in history_reads
        panel.show_facet("todo")
        wait_for(entered.is_set)
        waiting = panel.facet_text("todo")
        pending = i18n.tr("Chargement des observations de combat et de marchandises rares…")
        assert pending in waiting and len(waiting) > len(pending) + 60
        assert not panel._local_activity_evaluations
        panel.dashboard_changed()
        delivered = threading.Event()
        main._request_view("after_bgs", lambda: None, lambda _reply: delivered.set())
        wait_for(delivered.is_set)
        assert pending in panel.facet_text("todo")
        cached = main.sheet_cache.get(panel._cache_active_key, "guide")
        assert pending in cached.value["facets_html"]["todo"]
        main.show_destinations()
        main.open_system(999900, "Origin", facet="todo", allow_enrichment=False)
        panel.show_facet("mining")
        wait_for(lambda: panel.guide_address == 999900)
        assert len(panel.facet_text("mining").strip()) > 90 and 999900 not in history_reads
        main.open_system(SUPPORT, "Appui", facet="mining", allow_enrichment=False)
        assert panel.guide_address == SUPPORT and panel.facet_text("mining") == mining
        panel.show_facet("rules")
    finally:
        release.set()
    wait_for(lambda: bool(panel._local_activity_evaluations))
    assert panel.guide_address == SUPPORT and panel.facet() == "rules"
    assert panel.facet_text("mining") == mining
    assert panel.activity_selector.pages


def test_warm_mining_return_requests_its_own_activity_history(native, monkeypatch):
    from tests.test_sheet_loading import Held as Deferred

    _app, _engine, main = native
    panel = main.consulted
    main.open_system(SUPPORT, "Appui", facet="mining", allow_enrichment=False)
    mining = panel.facet_text("mining")
    name = panel._view("guide")
    held = Deferred(main, lambda view: view == name)
    monkeypatch.setattr(main, "_request_view", held)
    main.open_system(999900, "Origin", facet="todo", allow_enrichment=False)
    main.open_system(SUPPORT, "Appui", facet="mining", allow_enrichment=False)
    assert panel.facet_text("mining") == mining
    panel.show_facet("rules")
    assert len(held.waiting) == 2
    held.run(name, index=-1)
    held.run(name)
    assert panel.guide_address == SUPPORT and panel._local_activity_evaluations
    assert panel.facet_text("mining") == mining


@pytest.mark.parametrize("current_system", (True, False))
def test_first_mining_estimate_defers_strategy_until_advice_is_opened(native, monkeypatch, current_system):
    from tests.test_sheet_loading import Held as Deferred

    _app, engine, main = native
    panel = main.here if current_system else main.consulted
    guide = panel._view("guide")
    held = Deferred(main, lambda name: name == guide)
    monkeypatch.setattr(main, "_request_view", held)
    dashboards = []
    refresh = main.strategy_page.refresh

    def refresh_dashboard(*, force=False, dashboard_only=False):
        dashboards.append((panel.facet(), panel.guide_address))
        return refresh(force=force, dashboard_only=dashboard_only)

    monkeypatch.setattr(main.strategy_page, "refresh", refresh_dashboard)
    if current_system:
        panel.show_facet("powerplay", quiet=True)
        main.tabs.setCurrentWidget(panel)
    else:
        main.open_system(SUPPORT, "Appui", facet="powerplay", allow_enrichment=False)
    address = panel._physical_target()[0]
    assert address is not None and panel._needs_first_guide(address) and guide in held.names()
    panel.dashboard_stale()
    panel.show_facet("mining")
    assert not dashboards
    held.run(guide, index=-1)
    assert panel.guide_address == address and panel._guide_without_history
    mining = panel.facet_text("mining")
    assert len(mining.strip()) > 90 and not dashboards
    panel.show_facet("powerplay")
    assert panel.powerplay_panel.detail_text.toPlainText().strip() and not dashboards
    panel.show_facet("todo")
    assert dashboards == [("todo", address)]
    assert engine.independent_strategy_view(main._market_selection_stamp) is not None
    held.run(guide, index=-1)
    assert panel.guide_address == address and not panel._guide_without_history
    assert panel.facet_text("mining") == mining
    assert len(panel.facet_text("todo").strip()) > 90 and len(dashboards) == 1
    panel.show_facet("mining")
    panel.show_facet("todo")
    assert len(dashboards) == 1


def test_first_here_mining_request_overtakes_its_pending_activity_history(native, monkeypatch):
    from tests.test_sheet_loading import Held as Deferred

    _app, _engine, main = native
    panel = main.here
    held = Deferred(main, lambda name: name == "guide")
    monkeypatch.setattr(main, "_request_view", held)
    main.tabs.setCurrentWidget(panel)
    assert panel.guide_address is None and len(held.waiting) == 1
    panel.show_facet("mining")
    assert len(held.waiting) == 2
    held.run("guide", index=-1)
    assert panel.guide_address is not None and panel._guide_without_history
    assert len(panel.facet_text("mining").strip()) > 90


@pytest.mark.parametrize("change", ["this_source", "other_source", "reopen_system"])
def test_first_mining_visit_shares_a_current_read_and_replaces_obsolete_sql(native, monkeypatch, change):
    from emerit.app.qt import ViewWorker
    from tests.test_destinations_first_paint_20261112 import wait_for

    _app, _engine, main = native
    reopen = change == "reopen_system"
    panel = main.consulted if reopen else main.here
    address = SUPPORT if reopen else panel._physical_target()[0]
    reading, release = threading.Event(), threading.Event()
    original = views.guide_view
    interrupted, completed = [], []

    def hold_first(conn, *args, **kwargs):
        if not reading.is_set():

            def enter():
                reading.set()
                assert release.wait(15)
                return 0

            conn.create_function("start_read", 0, enter)
            try:
                conn.execute(
                    "WITH RECURSIVE rows(n) AS (SELECT start_read() UNION ALL "
                    "SELECT n+1 FROM rows WHERE n < 50000) SELECT sum(n) FROM rows"
                ).fetchone()
            except sqlite3.OperationalError as exc:
                interrupted.append(exc.sqlite_errorcode)
                raise
        result = original(conn, *args, **kwargs)
        completed.append(result["system_address"])
        return result

    monkeypatch.setattr(views, "guide_view", hold_first)
    panel.show_facet("powerplay", quiet=True)
    main.views = ViewWorker(main._deliver_view)
    main.guide_views = ViewWorker(main._deliver_view, thread_name="test-guide")
    try:
        if reopen:
            main.open_system(address, "Appui", facet="powerplay", allow_enrichment=False)
        else:
            main.tabs.setCurrentWidget(panel)
        wait_for(reading.is_set)
        assert panel.guide_address != address and panel.facet() == "powerplay"
        assert panel.here_name.text() == panel._guide_target()[1] and panel.here_copy.isEnabled()
        assert panel.here_name.text() in panel.facet_text("mining")
        assert not panel.here_target.isEnabled() and not panel.here_share.isEnabled()
        if change == "this_source":
            main.on_engine_event("job", {"name": "powerplay", "running": False, "status": "ok"})
        elif change == "other_source":
            main.sheet_cache.invalidate(SUPPORT, sections=("guide",))
        if reopen:
            main.open_system(address, "Appui", facet="mining", allow_enrichment=False)
        else:
            panel.show_facet("mining")
    finally:
        release.set()
    wait_for(lambda: panel.guide_address == address and panel._cache_commands_current)
    assert interrupted == ([] if change == "other_source" else [sqlite3.SQLITE_INTERRUPT])
    assert completed == [address] and len(panel.facet_text("mining").strip()) > 90
    assert panel._cache_guide_source_revision == main.sheet_cache.source_revision(address, "guide")


@pytest.mark.parametrize("invalidate", [False, True])
def test_mining_tab_can_prioritize_the_guide_started_for_powerplay(native, monkeypatch, caplog, invalidate):
    import logging

    from emerit.app import navigation_trace
    from emerit.app.qt import ViewWorker
    from tests.test_destinations_first_paint_20261112 import wait_for

    app, engine, main = native
    main.resize(944, 850)
    main.show()
    app.processEvents()
    panel = main.consulted
    main.views = ViewWorker(main._deliver_view)
    main.guide_views = ViewWorker(main._deliver_view, thread_name="test-consulted-guide")
    started, release = threading.Event(), threading.Event()
    requests = []
    compute = panel._compute_guide

    def held(*args, **kwargs):
        requests.append(navigation_trace.for_bridge(None).read)
        started.set()
        assert release.wait(15)
        return compute(*args, **kwargs)

    monkeypatch.setattr(panel, "_compute_guide", held)
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    try:
        main.open_system(SUPPORT, "Appui", facet="powerplay", allow_enrichment=False)
        origin = main._navigation_visit
        wait_for(lambda: started.is_set() and not origin.waiting_for_content)
        panel.show_facet("mining")
        current = main._navigation_visit
        assert current.facet == "mining" and engine._priority_visit is current
        assert current.yield_to_priority_read(0) and not origin.yield_to_priority_read(0)
        assert len(requests) == 1 and requests[0].visit is origin
        assert any(
            f"visit={current.number} " in rec.getMessage()
            and f"request={requests[0].number} component=guide state=running_for_tab" in rec.getMessage()
            for rec in caplog.records
        )
        panel.invalidate_cache(SUPPORT + 1, sections=("guide",))
        assert current.yield_to_priority_read(0)
        if invalidate:
            panel.invalidate_cache(SUPPORT, sections=("guide",))
            assert not current.yield_to_priority_read(0)
    finally:
        release.set()
    if invalidate:
        panel.refresh_guide()
    wait_for(lambda: panel.guide_address == SUPPORT and panel._cache_commands_current)
    assert len(requests) == (2 if invalidate else 1)
    assert not current.yield_to_priority_read(0) and len(panel.facet_text("mining").strip()) > 90


def test_mining_reply_delivered_after_a_source_change_cannot_retire_the_new_estimate(native, monkeypatch):
    _app, _engine, main = native
    panel = main.here
    held = Held(main, lambda name: name == "guide")
    monkeypatch.setattr(main, "_request_view", held)
    panel.show_facet("powerplay", quiet=True)
    main.tabs.setCurrentWidget(panel)
    previous, receive_previous = held.take("guide")
    main.on_engine_event("job", {"name": "powerplay", "running": False, "status": "ok"})
    panel.show_facet("mining")
    current, receive_current = held.take("guide")
    assert previous["cache_source_revision"] != current["cache_source_revision"]
    receive_current(current)
    text = panel.facet_text("mining")
    assert panel._cache_commands_current and len(text.strip()) > 90
    receive_previous(previous)
    assert panel.facet_text("mining") == text and panel._cache_commands_current
    assert not panel._guide_stale and held.waiting == []


def test_visible_first_mining_reply_rechecks_inputs_changed_while_it_was_awaiting_delivery(native, monkeypatch):
    _app, _engine, main = native
    panel = main.here
    panel.show_facet("mining", quiet=True)
    held = Held(main, lambda name: name == "guide")
    monkeypatch.setattr(main, "_request_view", held)
    main.tabs.setCurrentWidget(panel)
    previous, receive = held.take("guide")
    address = panel._physical_target()[0]
    panel.invalidate_cache(address, sections=("guide",))
    receive(previous)
    assert panel.guide_address is None and not panel._cache_commands_current
    current, receive = held.take("guide")
    receive(current)
    assert panel.guide_address == address and panel._cache_commands_current and not held.waiting


@pytest.mark.parametrize("native", [{"first_error": True}], indirect=True)
def test_first_transient_failure_explains_wait_and_a_real_profile_error_stays_distinct(native, monkeypatch):
    app, engine, main = native
    panel = main.consulted
    monkeypatch.setattr(engine, "_arm_role_retry", Mock())
    monkeypatch.setattr(engine, "_role_retry_remaining", lambda: 0)
    for error in (ship_role_reader.RoleReadFailure("role_source_unstable"), RoleRetryPending("roles_pending")):
        monkeypatch.setattr(engine, "guide", Mock(side_effect=error))
        panel.refresh_guide()
        app.processEvents()
        assert "Nouvelle tentative automatique" in panel.here_line.text()
        assert "profil" not in panel.here_line.text()
    monkeypatch.setattr(
        engine, "guide", Mock(side_effect=ship_role_reader.RoleReadFailure("role_document_unavailable"))
    )
    panel.refresh_guide()
    app.processEvents()
    assert "profil de vaisseaux" in panel.here_line.text()
    assert not panel._role_retry_waiting


def test_early_role_receipt_retries_only_the_same_navigation_and_request(native, monkeypatch):
    _app, engine, main = native
    panel = main.consulted
    scheduled = []
    monkeypatch.setattr(
        "emerit.app.system_sheet.QTimer.singleShot", lambda delay, _owner, callback: scheduled.append((delay, callback))
    )
    monkeypatch.setattr(engine, "guide", Mock(side_effect=RoleRetryPending("roles_pending")))
    panel.refresh_guide()
    (callback,) = [callback for delay, callback in scheduled if delay == 5000]
    wake = Mock()
    monkeypatch.setattr(panel, "_guide_event", wake)
    callback()
    wake.assert_called_once()
    panel._document_navigation += 1
    callback()
    wake.assert_called_once()
    panel._document_navigation -= 1
    panel._guide_origin_stopping = True
    callback()
    panel._guide_origin_stopping = False
    main.quitting = True
    callback()
    main.quitting = False
    engine.stop_event.set()
    callback()
    engine.stop_event.clear()
    wake.assert_called_once()
