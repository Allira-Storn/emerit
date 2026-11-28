"""A strict market reservation removes dependent advice without losing ground drafts."""

from __future__ import annotations

from collections.abc import MutableMapping
from copy import deepcopy
from threading import Event, Thread

from emerit import market_selection
from emerit.sheet import Section
from emerit.storage import db, repo
from tests.test_contribution import CIBLE, MAISON
from tests.test_d419_first_guide_origin_qt import _wait, owner_window  # noqa: F401
from tests.test_d419_ground_context_sync_qt import _open_existing, lane, native_lane  # noqa: F401
from tests.test_ground_read_lane_qt import wait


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


def test_two_populated_sheets_hide_advice_and_private_photos_until_verified(owner_window, monkeypatch, request):  # noqa: F811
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

        assert _wait(app, received)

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

    def local_snapshot(*args, **kwargs):
        photo_read.set()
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
    consulted._guide_requested_at = 0
    main.refresh_periodic()
    assert _wait(app, lambda: not main._market_strict_verification_required and consulted.here_pin.isEnabled())
    # owner_window stops the actual window timer; restore its native cadence
    # before waiting for recovery, without injecting another refresh or click.
    from emerit.app.qt import REFRESH_MS

    assert main.timer.interval() == REFRESH_MS
    timer_seen = Event()
    main.timer.timeout.connect(timer_seen.set)
    main.timer.start()
    request.addfinalizer(main.timer.stop)
    assert _wait(app, timer_seen.is_set)
    assert here.ground_panel.note.text() == "synthetic unsaved ground draft"
    consulted.show_facet("markets")
    assert _wait(app, lambda: consulted.markets_panel.data is not None and consulted.markets_panel._commands_current())
    consulted.show_facet("powerplay")
    consulted._show_powerplay(poll=True)
    assert _wait(app, lambda: "FRESH-PRIVATE-CONSULTED" in consulted.powerplay_panel.detail_text.toPlainText())
    assert not consulted._powerplay_previous
    assert not consulted.powerplay_panel.focus_box._decisions_suspended
    assert not consulted._powerplay_global_notice.isVisibleTo(consulted)
    assert "PRIVATE-CONSULTED" not in consulted.powerplay_panel.detail_text.toPlainText().replace(
        "FRESH-PRIVATE-CONSULTED", ""
    )


def test_market_verification_does_not_revoke_or_erase_a_ground_editor(lane):  # noqa: F811
    panel, main, sheet = lane.panel, lane.main, lane.main.consulted
    _open_existing(panel)
    panel.note.setText("synthetic unsaved ground draft")
    original_editing = panel.editing
    main._market_strict_verification_required = True
    sheet._market_verification_pending()
    assert panel.editing is original_editing
    assert panel.note.text() == "synthetic unsaved ground draft"
    assert wait(lambda: panel._command_current(panel._command_capture()))


def test_already_started_valid_write_is_not_retroactively_cancelled_by_ui_reservation(owner_window, monkeypatch):  # noqa: F811
    owner, app, build = owner_window
    main = build()
    conn = db.connect(owner.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, market_selection.META_KEY, '{"9":[22]}')
        conn.commit()
    finally:
        conn.close()
    entered, release = Event(), Event()
    strict = market_selection.initial_stamp_strict
    handles, errors = [], []

    def held(reader):
        result = strict(reader)
        entered.set()
        assert release.wait(8)
        return result

    def submit():
        try:
            handles.append(owner.set_markets_excluded(1, {3}))
        except Exception as exc:  # pragma: no cover - assertion reports the worker failure
            errors.append(exc)

    monkeypatch.setattr(market_selection, "initial_stamp_strict", held)
    thread = Thread(target=submit)
    thread.start()
    try:
        assert _wait(app, entered.is_set)
        main._market_strict_verification_required = True
        for sheet in main.sheets:
            sheet._market_verification_pending()
        release.set()
        thread.join(8)
        assert not thread.is_alive() and not errors
        assert len(handles) == 1 and handles[0].committed is True
        conn = db.connect(owner.settings.db_path)
        try:
            selection = market_selection.load(conn)
            assert selection.excluded(1) == frozenset({3}) and selection.excluded(9) == frozenset({22})
        finally:
            conn.close()
    finally:
        release.set()
        thread.join(8)
