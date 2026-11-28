"""A local photo is never stored in the shared Powerplay projection."""

from __future__ import annotations

import threading
from copy import deepcopy

import pytest

from emerit import candidates as candidate_engine
from emerit import i18n
from emerit.app.qt import ViewWorker
from emerit.sheet import Section
from emerit.storage import db, repo
from tests.test_d419_personal_powerplay_snapshot import real_ranking as real_ranking
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_sheet_loading import Held
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks
from tests.test_tracking import LHS
from tests.test_tracking_view import _close
from tests.test_typed_powerplay_cache_qt import typed_sheet as typed_sheet


def test_local_photo_text_is_dated_and_never_enters_independent_cache(typed_sheet, monkeypatch):
    _app, engine, main, owner, seconds = typed_sheet
    independent = owner._powerplay_details[LHS]
    document = deepcopy(independent["document"])
    marker = "SyntheticPrivatePowerplayMarker"
    card_key = "pp:private-synthetic"
    section = Section("Synthetic private card", key=f"metrics:{card_key}")
    section.p(marker)
    document.sections.append(section)
    private = {**independent, "document": document}
    photo = {
        "detail": private,
        "calculated_at": "2026-09-14T22:00:00+00:00",
        "ranking_captured_at": "2026-09-14T21:00:00+00:00",
        "card_key": card_key,
        "ranking_epoch": engine.ranking_epoch(),
        "bindings": [
            {
                "activity": "sell_mined_resources",
                "role_context": {
                    "role": "laser_mining",
                    "mode": "custom",
                    "fields": {},
                    "legacy": False,
                },
            }
        ],
    }
    monkeypatch.setattr(
        engine,
        "powerplay_local_snapshot",
        lambda *args, **kwargs: {
            "independent": independent,
            "independent_state": "ready",
            "personal": photo,
            "personal_state": "ready",
        },
    )
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    text = owner.powerplay_panel.detail_text.toPlainText()
    assert marker in owner._personal_powerplay_html(photo), "personal render omitted marker"
    assert marker in text and "actualité non garantie" in text, (
        owner._powerplay_personal is not None,
        owner._powerplay_pending,
        owner._powerplay_personal_reacquire,
        owner._powerplay_errors,
        owner.facet(),
        main.tabs.currentWidget() is owner,
        marker in owner._personal_powerplay_html(photo),
    )
    assert "14/09" in text
    assert marker not in owner._powerplay_shown_html
    retained = main.sheet_cache.get(owner._powerplay_cache_key(), "powerplay")
    assert retained is not None and marker not in repr(retained.value)
    assert marker not in repr(engine.system_cards(LHS))
    main.on_engine_event("ship_roles", {"assignments": ["ring_mining"]})
    assert owner._powerplay_personal is None
    assert marker not in owner.powerplay_panel.detail_text.toPlainText()


@pytest.mark.parametrize("code,word", (("fr", "actualité non garantie"), ("en", "freshness not guaranteed")))
def test_photo_date_warning_is_translated(typed_sheet, code, word):
    _app, engine, _main, owner, _seconds = typed_sheet
    independent = owner._powerplay_details[LHS]
    detail = deepcopy(independent)
    card_key = "pp:synthetic"
    section = Section("Synthetic", key=f"metrics:{card_key}")
    section.p("SyntheticPrivatePowerplayMarker")
    detail["document"].sections.append(section)
    old_prose, old_language = owner._powerplay_prose_key, i18n.current()
    try:
        i18n.install(code)
        owner._powerplay_prose_key = (code, "fr", old_prose[2])
        result = owner._personal_powerplay_html(
            {
                "detail": detail,
                "card_key": card_key,
                "calculated_at": "2026-09-14T22:00:00+00:00",
                "ranking_captured_at": "2026-09-14T21:00:00+00:00",
                "bindings": [
                    {
                        "activity": "sell_mined_resources",
                        "role_context": {
                            "role": "laser_mining",
                            "mode": "custom",
                            "fields": {},
                            "legacy": False,
                        },
                    }
                ],
            }
        )
        assert word in result
        assert "22:00:00 UTC" in result and "21:00:00 UTC" in result
        activity = candidate_engine.activity_label({"key": "sell_mined_resources"}, "fr")
        assert (activity + (": " if code == "en" else " : ")) in result
    finally:
        owner._powerplay_prose_key = old_prose
        i18n.install(old_language)


def test_unadmitted_independent_cannot_be_painted_as_a_personal_failure(typed_sheet, monkeypatch):
    _app, engine, main, owner, seconds = typed_sheet
    old = owner.powerplay_panel.detail_text.toPlainText()
    detail = deepcopy(owner._powerplay_details[LHS])
    assert main._market_selection_stamp is not None
    detail["market_selection_stamp"] = "synthetic-wrong-stamp"
    detail["cards"][0]["need_merits"] = 7
    marker = "SyntheticUnadmittedPublicMarker"
    section = Section("Synthetic", key="metrics:synthetic")
    section.p(marker)
    detail["document"].sections.append(section)
    monkeypatch.setattr(
        engine,
        "powerplay_local_snapshot",
        lambda *args, **kwargs: {
            "independent": detail,
            "independent_state": "ready",
            "personal": None,
            "personal_state": "unavailable",
        },
    )
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    assert owner.powerplay_panel.detail_text.toPlainText() == old
    assert not owner._powerplay_personal_notice and marker not in old


def test_estimate_ship_event_retires_photo_until_new_correlated_result(typed_sheet, monkeypatch):
    _app, engine, main, owner, seconds = typed_sheet
    independent = owner._powerplay_details[LHS]
    detail = deepcopy(independent)
    card_key = "pp:synthetic"
    section = Section("Synthetic", key=f"metrics:{card_key}")
    section.p("SyntheticOldShipPhoto")
    detail["document"].sections.append(section)
    photo = {
        "detail": detail,
        "card_key": card_key,
        "calculated_at": "2026-09-14T22:00:00+00:00",
        "ranking_captured_at": "2026-09-14T21:00:00+00:00",
        "bindings": [],
        "ranking_epoch": engine.ranking_epoch(),
    }
    monkeypatch.setattr(
        engine,
        "powerplay_local_snapshot",
        lambda *args, **kwargs: {
            "independent": independent,
            "independent_state": "ready",
            "personal": photo,
            "personal_state": "ready",
        },
    )
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    assert "SyntheticOldShipPhoto" in owner.powerplay_panel.detail_text.toPlainText()
    held = Held(main, lambda name: name.endswith("here_powerplay"))
    monkeypatch.setattr(main, "_request_view", held)
    with engine._estimate_ship_lock:
        engine._estimate_ship_revision += 1
    main.on_engine_event("estimate_ship", {})
    assert (
        owner._powerplay_personal is None
        and "SyntheticOldShipPhoto" not in owner.powerplay_panel.detail_text.toPlainText()
    )
    assert owner._guide_stale
    owner.refresh_guide()
    assert held.names().count(owner._view("here_powerplay")) == 1
    held.run(owner._view("here_powerplay"))
    assert owner._powerplay_personal is not None


@pytest.mark.parametrize("change", ("terms", "interface", "sort"))
def test_same_system_context_change_retires_the_photo_immediately(typed_sheet, monkeypatch, change):
    from emerit import terms

    _app, engine, main, owner, _seconds = typed_sheet
    independent = owner._powerplay_details[LHS]
    detail = deepcopy(independent)
    card_key = "pp:synthetic"
    section = Section("Synthetic", key=f"metrics:{card_key}")
    section.p("SyntheticContextPrivate")
    detail["document"].sections.append(section)
    photo = {
        "detail": detail,
        "card_key": card_key,
        "calculated_at": "2026-09-14T22:00:00+00:00",
        "ranking_captured_at": "2026-09-14T21:00:00+00:00",
        "bindings": [],
        "ranking_epoch": engine.ranking_epoch(),
    }
    owner._powerplay_personal = {"address": LHS, "context": owner._personal_powerplay_context(), "photo": photo}
    owner._render_powerplay(LHS, independent)
    assert "SyntheticContextPrivate" in owner.powerplay_panel.detail_text.toPlainText()
    previous_language, previous_terms = i18n.current(), terms.current()
    try:
        if change == "terms":
            terms.install("en")
            main.on_terms_changed()
        elif change == "interface":
            i18n.install("en")
            owner.retire_personal_powerplay_if_changed()
        else:
            monkeypatch.setattr(main, "sort_spec", (("status", True),))
            main._show_active()
        assert owner._powerplay_personal is None
        assert "SyntheticContextPrivate" not in owner.powerplay_panel.detail_text.toPlainText()
        assert owner._powerplay_personal_reacquire
    finally:
        i18n.install(previous_language)
        terms.install(previous_terms)


def test_stop_views_drops_private_photo_and_its_callback(typed_sheet, monkeypatch):
    _app, engine, main, owner, seconds = typed_sheet
    independent = owner._powerplay_details[LHS]
    detail = deepcopy(independent)
    card_key = "pp:synthetic"
    section = Section("Synthetic", key=f"metrics:{card_key}")
    section.p("SyntheticTeardownPrivate")
    detail["document"].sections.append(section)
    photo = {
        "detail": detail,
        "card_key": card_key,
        "calculated_at": "2026-09-14T22:00:00+00:00",
        "ranking_captured_at": "2026-09-14T21:00:00+00:00",
        "bindings": [],
        "ranking_epoch": engine.ranking_epoch(),
    }
    monkeypatch.setattr(
        engine,
        "powerplay_local_snapshot",
        lambda *args, **kwargs: {
            "independent": independent,
            "independent_state": "ready",
            "personal": photo,
            "personal_state": "ready",
        },
    )
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    assert "SyntheticTeardownPrivate" in owner.powerplay_panel.detail_text.toPlainText()
    name = owner._view("here_powerplay")
    assert name in main._appliers
    main.stop_views()
    assert owner._powerplay_stopping and owner._powerplay_personal is None
    assert (
        name not in main._appliers and "SyntheticTeardownPrivate" not in owner.powerplay_panel.detail_text.toPlainText()
    )


def test_unidentified_worker_error_retires_photo_and_waits_for_bounded_poll(typed_sheet, monkeypatch, caplog):
    _app, engine, main, owner, seconds = typed_sheet
    independent = owner._powerplay_details[LHS]
    monkeypatch.setattr(
        engine,
        "powerplay_local_snapshot",
        lambda *args, **kwargs: {
            "independent": independent,
            "independent_state": "ready",
            "personal": None,
            "personal_state": "unavailable",
        },
    )
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    name = owner._view("here_powerplay")
    marker = "SyntheticUnidentifiedPrivateError"
    main._appliers[name](RuntimeError(marker))
    assert owner._powerplay_personal_reacquire and owner._powerplay_pending is None
    assert marker not in caplog.text and marker not in owner.powerplay_panel.detail_text.toPlainText()
    owner._show_powerplay(poll=True)
    assert not owner._powerplay_personal_reacquire


def test_posted_old_worker_receipt_cannot_enter_new_callback(typed_sheet, monkeypatch):
    app, engine, main, owner, seconds = typed_sheet
    independent = owner._powerplay_details[LHS]
    original = deepcopy(independent)
    card_key = "pp:synthetic"
    old_posted, next_started, release_next, next_posted = (threading.Event() for _ in range(4))
    counts, delivered = [], []
    name = owner._view("here_powerplay")

    def local(*_args, **_kwargs):
        counts.append(True)
        if len(counts) == 2:
            next_started.set()
            assert release_next.wait(10)
        detail = deepcopy(original)
        marker = "SyntheticOldPrivate" if len(counts) == 1 else "SyntheticCurrentPrivate"
        section = Section("Synthetic", key=f"metrics:{card_key}")
        section.p(marker)
        detail["document"].sections.append(section)
        photo = {
            "detail": detail,
            "card_key": card_key,
            "calculated_at": "2026-09-14T22:00:00+00:00",
            "ranking_captured_at": "2026-09-14T21:00:00+00:00",
            "bindings": [],
            "ranking_epoch": engine.ranking_epoch(),
        }
        return {"independent": independent, "independent_state": "ready", "personal": photo, "personal_state": "ready"}

    def deliver(kind, result):
        main._deliver_view(kind, result)
        if kind == name:
            delivered.append(True)
            (old_posted if len(delivered) == 1 else next_posted).set()

    worker = ViewWorker(deliver, thread_name="synthetic-private-powerplay")
    main.views = worker
    monkeypatch.setattr(engine, "powerplay_local_snapshot", local)
    try:
        seconds[0] += 61
        owner._show_powerplay(poll=True)
        assert old_posted.wait(10)
        owner.powerplay_stale()
        assert next_started.wait(10)
        app.processEvents()
        assert owner._powerplay_pending == LHS
        assert owner._powerplay_personal is None
        assert "SyntheticOldPrivate" not in owner.powerplay_panel.detail_text.toPlainText()
        release_next.set()
        assert next_posted.wait(10)
        app.processEvents()
        assert owner._powerplay_personal is not None
        assert "SyntheticCurrentPrivate" in owner.powerplay_panel.detail_text.toPlainText()
        assert "SyntheticOldPrivate" not in owner.powerplay_panel.detail_text.toPlainText()
    finally:
        release_next.set()
        main.views = None
        worker.stop()
        assert not worker._thread.is_alive()


def test_foreign_commit_after_real_worker_finish_keeps_only_dated_local_photo(real_ranking, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from emerit.app.qt import MainWindow

    engine, candidate, _context = real_ranking
    app = QApplication.instance() or QApplication([])
    main = MainWindow(engine, engine.settings)
    main.timer.stop()
    worker = None
    release = threading.Event()
    posted = threading.Event()
    actual = engine.powerplay_local_snapshot
    try:
        main.open_system(candidate.system_address, candidate.system_name, facet="powerplay", allow_enrichment=False)
        owner = main.consulted
        engine._job_candidates()

        def local(*args, **kwargs):
            receipt = actual(*args, **kwargs)
            assert receipt["personal"] is not None
            foreign = db.connect(engine.settings.db_path)
            try:
                foreign.execute("BEGIN IMMEDIATE")
                repo.set_meta(foreign, "synthetic:after-photo", "committed")
                foreign.execute("COMMIT")
            finally:
                foreign.close()
            return receipt

        def deliver(name, result):
            main._deliver_view(name, result)
            if name == owner._view("here_powerplay"):
                posted.set()

        monkeypatch.setattr(engine, "powerplay_local_snapshot", local)
        worker = ViewWorker(deliver, thread_name="synthetic-private-foreign")
        main.views = worker
        owner._powerplay_requested_at.clear()
        owner._powerplay_personal_reacquire = True
        owner._show_powerplay(poll=True)
        assert posted.wait(10)
        app.processEvents()
        assert owner._powerplay_personal is not None
        assert "actualité non garantie" in owner.powerplay_panel.detail_text.toPlainText()
        photo = owner._powerplay_personal["photo"]
        assert photo["calculated_at"] == photo["ranking_captured_at"]
        stored = main.sheet_cache.get(owner._powerplay_cache_key(), "powerplay")
        assert stored is not None and "personal" not in stored.value
    finally:
        release.set()
        if worker is not None:
            main.views = None
            worker.stop()
            assert not worker._thread.is_alive()
        _close(app, engine, main)
