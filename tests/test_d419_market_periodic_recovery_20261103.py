"""A strict market reservation removes dependent advice without losing ground drafts."""

from __future__ import annotations

from collections.abc import MutableMapping
from copy import deepcopy
from threading import Event

from emerit import market_selection
from emerit.sheet import Section
from emerit.storage import db, repo
from tests.test_contribution import CIBLE, MAISON
from tests.test_d419_first_guide_origin_qt import _wait, owner_window  # noqa: F401
from tests.test_d419_ground_context_sync_qt import _open_existing, lane, native_lane  # noqa: F401


def _paint_synthetic_private_marker(sheet, address, marker):
    independent = sheet._powerplay_details[address]
    document = deepcopy(independent["document"])
    card_key = "pp:synthetic-reservation"
    section = Section("Synthetic private", key=f"metrics:{card_key}")
    section.p(marker)
    document.sections.append(section)
    photo = {
        "detail": {**independent, "document": document},
        "card_key": card_key,
        "calculated_at": "2026-09-25T12:00:00+00:00",
        "ranking_captured_at": "2026-09-25T11:00:00+00:00",
        "ranking_epoch": sheet.engine.ranking_epoch(),
        "bindings": [],
    }
    sheet._powerplay_personal = {"address": address, "context": sheet._personal_powerplay_context(), "photo": photo}
    sheet._render_powerplay(address, independent)
    assert marker in sheet.powerplay_panel.detail_text.toPlainText()
    return photo


class ObservedAppliers(MutableMapping):
    """Delegate all state to the original map and observe completed callbacks."""

    def __init__(self, store, watches):
        self.store, self.watches = store, watches

    def __getitem__(self, key):
        return self.store[key]

    def __setitem__(self, key, value):
        self.store[key] = value

    def __delitem__(self, key):
        del self.store[key]

    def __iter__(self):
        return iter(self.store)

    def __len__(self):
        return len(self.store)

    def get(self, key, default=None):
        callback = self.store.get(key, default)
        if key not in self.watches or not callable(callback):
            return callback

        def observed(payload):
            result = callback(payload)
            self.watches[key](payload)
            return result

        return observed


def test_stale_guide_converges_on_native_timer_without_second_click(owner_window, monkeypatch, request):  # noqa: F811
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtGui import QColor, QImage, QPainter, QTextCursor

    def synthetic_document_pixels(view):
        # Render the document independently at the first Paint; this is not an OS-composited screenshot.
        image = QImage(1000, 400, QImage.Format.Format_ARGB32)
        image.fill(QColor("#ffffff"))
        painter = QPainter(image)
        view.document().drawContents(painter)
        painter.end()
        return bytes(image.bits()).count(bytes((27, 254, 1, 255)))

    class SyntheticFirstPaint(QObject):
        def __init__(self, view):
            super().__init__()
            self.view = view
            self.first = None

        def eventFilter(self, watched, event):  # noqa: N802
            if watched is self.view.viewport() and event.type() == QEvent.Type.Paint and self.first is None:
                self.first = (self.view.toPlainText(), synthetic_document_pixels(self.view))
            return False

    def select_current_for_photo(app, main, sheet, address):
        main.tabs.setCurrentWidget(sheet)
        sheet.show_facet("powerplay")
        sheet._show_powerplay()

        def received():
            bgs = sheet.powerplay_panel.bgs_goal_panel
            if bgs.address == address:
                bgs_context = main.bgs_goal_ui.context_for(address)
                admitted = (
                    bgs_context is not None and bgs._context is bgs_context and bgs._capture == bgs_context.context
                )
                if not admitted and not main.bgs_goal_ui.presentation_current(bgs):
                    return False
            revision = sheet._powerplay_value_revisions.get(address)
            if address not in sheet._powerplay_details or revision != main.sheet_cache.source_revision(
                address, "powerplay"
            ):
                sheet._show_powerplay()
                return False
            return (
                sheet.main.tabs.currentWidget() is sheet
                and sheet.facet() == "powerplay"
                and address in sheet._powerplay_details
                and revision is not None
                and revision == main.sheet_cache.source_revision(address, "powerplay")
                and sheet._powerplay_pending is None
                and sheet._powerplay_shown == address
                and not sheet._powerplay_previous
            )

        assert _wait(app, received), (
            f"bgs_address={sheet.powerplay_panel.bgs_goal_panel.address!r}, "
            f"bgs_current={main.bgs_goal_ui.presentation_current(sheet.powerplay_panel.bgs_goal_panel)}, "
            f"powerplay_pending={sheet._powerplay_pending!r}, "
            f"detail_present={address in sheet._powerplay_details}"
        )

    def check_first_paint_without_private(app, main, sheet, marker):
        view = sheet.powerplay_panel.detail_text
        previous = main.tabs.currentWidget()
        probe = SyntheticFirstPaint(view)
        view.viewport().installEventFilter(probe)
        try:
            main.tabs.setCurrentWidget(sheet)
            assert sheet.isVisibleTo(main) and view.isVisibleTo(sheet)
            view.viewport().update()
            assert _wait(app, lambda: probe.first is not None)
            text, pixels = probe.first
            assert marker not in text and "PIXEL_SENTINEL" not in text and pixels == 0
        finally:
            view.viewport().removeEventFilter(probe)
            main.tabs.setCurrentWidget(previous)

    owner, app, build = owner_window
    main = build()
    here, consulted = main.here, main.consulted
    here.refresh_guide()
    assert _wait(app, lambda: here.pin_target() == (CIBLE, "Cible LYR") and here.here_pin.isEnabled())
    here.show_facet("powerplay")
    assert _wait(app, lambda: CIBLE in here._powerplay_details)
    main.open_system(MAISON, "Maison")
    assert _wait(app, lambda: consulted.pin_target() == (MAISON, "Maison") and consulted.here_pin.isEnabled())
    consulted.show_facet("powerplay")
    assert _wait(app, lambda: MAISON in consulted._powerplay_details)

    independent = {CIBLE: here._powerplay_details[CIBLE], MAISON: consulted._powerplay_details[MAISON]}
    photos = {}
    previous_views = {}
    for sheet, address in ((here, CIBLE), (consulted, MAISON)):
        select_current_for_photo(app, main, sheet, address)
        independent[address] = sheet._powerplay_details[address]
    # Keep an ordinary form value independently of both guide projections.
    here.ground_panel.note.setText("synthetic unsaved ground draft")
    setter_calls = []
    monkeypatch.setattr(owner, "set_markets_excluded", lambda *args: setter_calls.append(args))
    late_started, late_release, late_delivered = Event(), Event(), Event()
    request.addfinalizer(late_release.set)
    original_deliver = main.views._deliver

    old_payloads, watches = [], {}
    old_applier_returned = Event()

    def deliver(name, result):
        if (
            name == consulted._view("here_powerplay")
            and isinstance(result, dict)
            and isinstance(result.get("local"), dict)
            and photos.get(MAISON) is not None
            and result["local"].get("personal") is photos[MAISON]
        ):
            old_payloads.append(result)
            late_delivered.set()  # This is before emission, as in the original test.
        original_deliver(name, result)

    def watch_old(payload):
        if old_payloads and payload is old_payloads[0]:
            old_applier_returned.set()

    watches[consulted._view("here_powerplay")] = watch_old
    monkeypatch.setattr(main, "_appliers", ObservedAppliers(main._appliers, watches))

    def held_photo(*args, **kwargs):
        late_started.set()
        assert late_release.wait(8)
        return {
            "independent": independent[MAISON],
            "independent_state": "ready",
            "personal": photos[MAISON],
            "personal_state": "ready",
        }

    assert _wait(app, lambda: consulted._powerplay_pending is None)
    monkeypatch.setattr(main.views, "_deliver", deliver)
    monkeypatch.setattr(owner, "powerplay_local_snapshot", held_photo)
    consulted._powerplay_personal_reacquire = True
    consulted._show_powerplay(poll=True)
    assert _wait(app, late_started.is_set)
    # The actual worker is now held. Stage the private photos after earlier
    # requests have finished, so they cannot overwrite this setup.
    for sheet, address, marker in ((here, CIBLE, "PRIVATE-HERE"), (consulted, MAISON, "PRIVATE-CONSULTED")):
        independent[address] = sheet._powerplay_details[address]
        photos[address] = _paint_synthetic_private_marker(sheet, address, marker)
        view = sheet.powerplay_panel.detail_text
        cursor = view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.insertHtml('<span style="background-color:#01fe1b">PIXEL_SENTINEL</span>')
        assert synthetic_document_pixels(view) > 0
        for chart in sheet.powerplay_panel.detail_charts():
            chart.set_data([("Synthetic independent series", "#44aaff", [(0.0, 1.0), (1.0, 2.0)], False)])
            assert chart.series and chart.series[0].points()
        previous_views[address] = {
            "identity": sheet._powerplay_shown_identity,
            "html": sheet._powerplay_shown_html,
            "charts": deepcopy([chart.series for chart in sheet.powerplay_panel.detail_charts()]),
            "gauge": deepcopy(sheet.powerplay_panel.track_box.gauge.view),
        }
        sheet._show_facet("todo", "<p>SYNTHETIC-MARKET-ADVICE</p>")
        sheet._show_facet("mining", "<p>SYNTHETIC-MINING-ADVICE</p>")
        assert "SYNTHETIC-MARKET-ADVICE" in sheet.facet_texts["todo"].toPlainText()
    # Both independently displayed synthetic photos are still present immediately before reservation.
    for prepared, prepared_address, prepared_marker in (
        (here, CIBLE, "PRIVATE-HERE"),
        (consulted, MAISON, "PRIVATE-CONSULTED"),
    ):
        assert prepared._powerplay_personal is not None
        assert prepared._powerplay_personal["photo"] is photos[prepared_address]
        assert prepared_marker in prepared.powerplay_panel.detail_text.toPlainText()
        assert synthetic_document_pixels(prepared.powerplay_panel.detail_text) > 0
    conn = db.connect(owner.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, market_selection.META_KEY, "{damaged synthetic choice")
        conn.commit()
    finally:
        conn.close()
    # Model loss of the window's earlier receipt, then use the actual strict reader.
    main._market_selection_stamp = None
    consulted.refresh_guide()
    assert main._market_strict_verification_required
    for sheet, address, marker in ((here, CIBLE, "PRIVATE-HERE"), (consulted, MAISON, "PRIVATE-CONSULTED")):
        assert sheet._powerplay_personal is None
        if main.tabs.currentWidget() is not sheet:
            check_first_paint_without_private(app, main, sheet, marker)
        else:
            visible_text = sheet.powerplay_panel.detail_text.toPlainText()
            assert "PIXEL_SENTINEL" not in visible_text
            assert synthetic_document_pixels(sheet.powerplay_panel.detail_text) == 0
        assert marker not in sheet.powerplay_panel.detail_text.toPlainText()
        if sheet._powerplay_previous:
            previous = previous_views[address]
            assert sheet._powerplay_shown_identity == previous["identity"]
            assert sheet._powerplay_shown_html == previous["html"]
            assert [chart.series for chart in sheet.powerplay_panel.detail_charts()] == previous["charts"]
            assert sheet.powerplay_panel.track_box.gauge.view == previous["gauge"]
            assert sheet.powerplay_panel.focus_box._decisions_suspended
            assert sheet._powerplay_global_notice.isVisibleTo(sheet)
            assert address not in sheet._powerplay_details
        else:
            assert sheet._powerplay_details[address] is independent[address]
        assert "Powerplay" in sheet.powerplay_panel.detail_text.toPlainText()
        assert "SYNTHETIC-MARKET-ADVICE" not in sheet.facet_texts["todo"].toPlainText()
        assert "SYNTHETIC-MINING-ADVICE" not in sheet.facet_texts["mining"].toPlainText()
        assert not sheet.markets_panel._commands_current()
        sheet.markets_panel.restore_all()
    assert not setter_calls and here.ground_panel.note.text() == "synthetic unsaved ground draft"
    late_release.set()
    assert _wait(app, late_delivered.is_set)
    assert _wait(app, old_applier_returned.is_set)  # Actual GUI callback has returned.
    assert len(old_payloads) == 1 and main._market_strict_verification_required
    app.processEvents()
    assert consulted._powerplay_personal is None
    assert "PRIVATE-CONSULTED" not in consulted.powerplay_panel.detail_text.toPlainText()
    assert _wait(app, lambda: "Choix de marché indisponible." in consulted.facet_texts["todo"].toPlainText())
    assert main._market_strict_verification_required
    photo_read = Event()
    fresh_document = deepcopy(independent[MAISON]["document"])
    fresh_section = Section("Fresh synthetic private", key="metrics:pp:synthetic-reservation")
    fresh_section.p("FRESH-PRIVATE-CONSULTED")
    fresh_document.sections.append(fresh_section)
    fresh_photo = {**photos[MAISON], "detail": {**independent[MAISON], "document": fresh_document}}

    fresh_release = Event()
    request.addfinalizer(fresh_release.set)

    def local_snapshot(*args, **kwargs):
        photo_read.set()
        assert fresh_release.wait(8)
        return {
            "independent": independent[MAISON],
            "independent_state": "ready",
            "personal": fresh_photo,
            "personal_state": "ready",
        }

    monkeypatch.setattr(owner, "powerplay_local_snapshot", local_snapshot)
    consulted._powerplay_personal_reacquire = True
    consulted._show_powerplay(poll=True)
    app.processEvents()
    assert not photo_read.is_set()
    assert consulted._powerplay_personal is None
    assert "PRIVATE-CONSULTED" not in consulted.powerplay_panel.detail_text.toPlainText()

    conn = db.connect(owner.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, market_selection.META_KEY, "{}")
        repo.set_meta(conn, market_selection.REVISION_KEY, "0")
        conn.commit()
    finally:
        conn.close()
    consulted.show_facet("todo")  # Leave Powerplay before recovery; the next selection is the only one.
    guide_name = consulted._view("guide")
    guide_before = consulted._guide_seq
    held_guides, guide_held, guide_applier_returned, guide_rendered = [], Event(), Event(), Event()
    release_guide = Event()
    request.addfinalizer(release_guide.set)
    retry_admitted = Event()
    delivery_before_guide = main.guide_views._deliver
    original_render_guide = consulted._render_received_guide

    def hold_guide(name, payload):
        if (
            name == guide_name
            and isinstance(payload, dict)
            and payload.get("seq", -1) > guide_before
            and not held_guides
        ):
            held_guides.append(payload)
            guide_held.set()
            assert release_guide.wait(8)
        delivery_before_guide(name, payload)

    def watch_guide(payload):
        if held_guides and payload is held_guides[0]:
            guide_applier_returned.set()

    def observe_guide_render(model, admission, *, cached=False):
        result = original_render_guide(model, admission, cached=cached)
        if (
            held_guides
            and not cached
            and model.get("seq") == held_guides[0].get("seq")
            and admission[1] == model.get("seq")
        ):
            guide_rendered.set()
        if (
            held_guides
            and not cached
            and type(model.get("seq")) is int
            and model["seq"] > held_guides[0]["seq"]
            and admission[1] == model["seq"]
            and model.get("reference_navigation") == consulted._document_navigation
            and model.get("market_selection_stamp") == main._market_selection_stamp
            and model.get("cache_source_revision") == main.sheet_cache.source_revision(MAISON, "guide")
            and model.get("cache_projection_key") == consulted._cache_projection_key()
            and owner.ranking_epoch_matches(model.get("ranking_epoch"))
        ):
            retry_admitted.set()
        return result

    watches[guide_name] = watch_guide
    monkeypatch.setattr(main.guide_views, "_deliver", hold_guide)
    monkeypatch.setattr(consulted, "_render_received_guide", observe_guide_render)
    consulted._guide_requested_at = 0
    main.refresh_periodic()
    assert _wait(app, lambda: not main._market_strict_verification_required and consulted.here_pin.isEnabled())
    assert here.ground_panel.note.text() == "synthetic unsaved ground draft"
    assert _wait(app, guide_held.is_set)
    assert len(held_guides) == 1
    guide = held_guides[0]
    assert not guide.get("error") and guide.get("seq", -1) > guide_before
    assert guide.get("reference_navigation") == consulted._document_navigation
    assert guide.get("market_selection_stamp") == main._market_selection_stamp
    assert guide.get("cache_projection_key") == consulted._cache_projection_key()
    assert owner.ranking_epoch_matches(guide.get("ranking_epoch"))
    # A guide may already be stale when its delivery is held. Otherwise send a
    # source notification: selecting a different facet does not invalidate it.
    guide_revision = guide.get("cache_source_revision")
    revision_before_notification = main.sheet_cache.source_revision(MAISON, "guide")
    assert all(
        isinstance(revision, tuple) and len(revision) == 6 and all(type(value) is int for value in revision)
        for revision in (guide_revision, revision_before_notification)
    )
    sequence_before_notification = consulted._guide_seq
    stale_path = "already-stale"
    if guide_revision == revision_before_notification:
        stale_path = "synthetic-ground-notification"
        owner._emit("ground", {"system_address": MAISON, "market_context_only": True})
        assert _wait(app, lambda: main.sheet_cache.source_revision(MAISON, "guide") != revision_before_notification)
    assert guide_revision != main.sheet_cache.source_revision(MAISON, "guide")
    assert consulted._guide_seq == sequence_before_notification
    print("SYNTHETIC_STALE_PATH", stale_path, flush=True)
    consulted.show_facet("powerplay")  # The sole selection; no later click or manual sync.
    assert guide.get("cache_source_revision") != main.sheet_cache.source_revision(MAISON, "guide"), (
        "INCONCLUSIVE: the held guide did not become stale before relay"
    )
    # Release the actual ViewWorker callback, retaining the ordinary Qt bridge.
    release_guide.set()
    assert _wait(app, guide_applier_returned.is_set)
    assert not guide_rendered.is_set()
    assert consulted._guide_admitted_seq != guide["seq"]
    assert "PRIVATE-CONSULTED" not in consulted.powerplay_panel.detail_text.toPlainText()
    assert consulted._guide_stale and not main._market_strict_verification_required
    app.processEvents()
    before = consulted._powerplay_personal
    photo_already_admitted = bool(
        isinstance(before, dict)
        and before.get("context") == consulted._personal_powerplay_context()
        and isinstance(before.get("photo"), dict)
        and owner.ranking_epoch_matches(before["photo"].get("ranking_epoch"))
        and "FRESH-PRIVATE-CONSULTED" in consulted.powerplay_panel.detail_text.toPlainText()
    )
    assert not photo_already_admitted
    from emerit.app.qt import REFRESH_MS

    assert main.timer.interval() == REFRESH_MS
    # The native periodic callback was connected when MainWindow was built.
    # A later observer counts the signal and observes that this callback queued
    # a new guide; no direct refresh, click, or sync is invoked here.
    timer_fired = Event()
    guide_seq_before_timer = consulted._guide_seq
    timer_seq = []

    def observe_timer():
        timer_seq.append(consulted._guide_seq)
        timer_fired.set()
        main.timer.stop()

    assert not retry_admitted.is_set()
    main.timer.timeout.connect(observe_timer)
    # Retain the native Qt timer and signal, but do not wait five real seconds.
    main.timer.setInterval(0)
    main.timer.start()
    request.addfinalizer(main.timer.stop)
    app.processEvents()
    assert timer_fired.is_set()
    assert timer_seq[0] > guide_seq_before_timer
    fresh_release.set()  # The single view worker must be free for the timer's retry.
    assert _wait(app, retry_admitted.is_set)
    assert consulted.guide_address == MAISON and not main._market_strict_verification_required
    # The personal photo and independent Powerplay proof can arrive separately.
    # Do not trigger another refresh: wait for the already requested proof.
    assert _wait(
        app,
        lambda: (
            "FRESH-PRIVATE-CONSULTED" in consulted.powerplay_panel.detail_text.toPlainText()
            and consulted._powerplay_evidence_current()
            and consulted._powerplay_pending is None
            and not consulted.powerplay_panel.focus_box._decisions_suspended
            and not consulted._powerplay_global_notice.isVisibleTo(consulted)
        ),
    )
    assert not consulted._powerplay_previous
    assert not consulted.powerplay_panel.focus_box._decisions_suspended
    assert not consulted._powerplay_global_notice.isVisibleTo(consulted)
    print(
        "SYNTHETIC_GUIDE_RETRY",
        {
            "stale_rejected": not guide_rendered.is_set(),
            "retry_admitted": retry_admitted.is_set(),
            "photo_already_admitted": photo_already_admitted,
            "final_photo_visible": "FRESH-PRIVATE-CONSULTED" in consulted.powerplay_panel.detail_text.toPlainText(),
        },
        flush=True,
    )
    consulted.show_facet("markets")
    assert _wait(app, lambda: consulted.markets_panel.data is not None and consulted.markets_panel._commands_current())
    consulted.show_facet("powerplay")
    assert "PRIVATE-CONSULTED" not in consulted.powerplay_panel.detail_text.toPlainText().replace(
        "FRESH-PRIVATE-CONSULTED", ""
    )
