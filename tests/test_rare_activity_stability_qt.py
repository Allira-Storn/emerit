# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Keep the admitted rare reading stable through native updates without readmitting it."""

from datetime import datetime, timedelta
from threading import Event

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QFont, QTextDocument, QTextTable
from PySide6.QtWidgets import QApplication

from emerit import i18n, terms, trials
from emerit.app import present, qt, theme
from emerit.app.fit import rich
from emerit.journal.tailer import JournalTailer
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests.test_fleet import outfit
from tests.test_fleet_tailer import journal, writer_for
from tests.test_rare_forecast_native import BASE, POWER, _startup, _write_at
from tests.test_ship_roles_engine import NOW, Frozen
from tests.test_ship_roles_engine import owner as owner

_APP = None
ORIGIN = {"StarSystem": "Synthetic Origin", "SystemAddress": 101, "StarPos": [120, 0, 0]}
TARGET = {"StarSystem": "Synthetic Destination", "SystemAddress": 202, "StarPos": [0, 0, 0]}
OUTFIT = outfit(17, capacity=40)
EMPTY_CARGO = {"Vessel": "Ship", "Count": 0, "Inventory": []}
JOURNAL_NAME = "Journal.synthetic.01.log"


@pytest.fixture
def native_sheet(owner, monkeypatch):
    global _APP
    engine, settings, _requests = owner
    scheduler = engine.scheduler
    requests = []
    request = type(scheduler).request

    def record_request(receiving, name, *args, **kwargs):
        if receiving is not scheduler:
            return request(receiving, name, *args, **kwargs)
        requests.append(name)
        return None

    monkeypatch.setattr(type(scheduler), "request", record_request)
    monkeypatch.setattr(qt, "datetime", Frozen)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    old_language, old_terms = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    writer = writer_for(settings)
    monkeypatch.setattr(engine, "writer", writer)
    main = None
    old_font = None
    try:
        goods = {"Type": "soontillrelics", "Count": 20}
        _write_at(
            settings,
            JOURNAL_NAME,
            _startup("F_SYNTHETIC_STABILITY", 17)
            + [
                ("FSDJump", {**ORIGIN, "PowerplayState": "Fortified", "ControllingPower": "Li Yong-Rui"}),
                ("Docked", {**ORIGIN, "MarketID": 11, "StationName": "Synthetic Seller", "StationType": "Coriolis"}),
                ("MarketBuy", {**goods, "MarketID": 11, "BuyPrice": 100, "TotalCost": 2000, "StolenGoods": False}),
                ("Undocked", {"MarketID": 11}),
                ("FSDJump", {**TARGET, "PowerplayState": "Unoccupied", "Powers": [POWER]}),
                ("Docked", {**TARGET, "MarketID": 22, "StationName": "Synthetic Buyer", "StationType": "Coriolis"}),
                ("MarketSell", {**goods, "MarketID": 22, "SellPrice": 1000, "TotalSale": 20000, "AvgPricePaid": 100}),
                ("PowerplayMerits", {"Power": POWER, "MeritsGained": 100, "TotalMerits": 100}),
                ("Cargo", EMPTY_CARGO),
            ],
            0,
        )
        tailer = JournalTailer(
            settings, writer, on_rows=engine._on_rows, on_committed=engine._on_fleet_committed, clock=lambda: NOW
        )
        assert tailer.run_once() > 0 and writer.barrier(10)
        assert "derive" in requests
        with db.connect(settings.db_path) as connection:
            trials.rebuild(connection, settings, engine.rules)
            connection.execute("BEGIN IMMEDIATE")
            repo.record_market_observations(
                connection,
                11,
                (BASE + timedelta(seconds=6)).isoformat(),
                None,
                "synthetic",
                [MarketItem("soontillrelics", 0, 100, 0, 20)],
                None,
            )
            connection.execute("COMMIT")
        engine._job_role_context()
        _APP = QApplication.instance() or QApplication([])
        old_font = _APP.font()
        _APP.setFont(QFont("Segoe UI", 12))
        main = qt.MainWindow(engine, settings)
        main.timer.stop()
        main.resize(944, 900)
        main.open_system(202, TARGET["StarSystem"], facet="todo", allow_enrichment=False)
        main.show()
        _APP.processEvents()
        main.coalesce.stop()
        sheet = main.consulted
        assert _forecast(sheet)["merits_per_hour"] > 0
        assert sheet._current_rare_activity_display().table_context is not None
        yield main, sheet, tailer, writer
    finally:
        if main is not None:
            main.quitting = True
            main.stop_views()
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        engine.writer = None
        writer.stop()
        if old_font is not None:
            _APP.setFont(old_font)
        i18n.install(old_language)
        terms.install(old_terms)


def _forecast(sheet):
    rare = next(item for item in sheet._local_activity_evaluations if item["activity_key"] == "sell_rare_goods")
    return rare["automatic"]["forecast"] or {}


def _find_rare_table(document):
    matches = []
    for table in document.rootFrame().childFrames():
        if not isinstance(table, QTextTable):
            continue
        for row in range(table.rows()):
            cursor = table.cellAt(row, 0).firstCursorPosition()
            if cursor.block().text() == "Vente de marchandises rares":
                matches.append((table, row))
    assert len(matches) == 1
    return matches[0]


def _rare_table(sheet):
    view = sheet.facet_texts["todo"]
    return view, *_find_rare_table(view.document())


def _table_values(table):
    return tuple(
        tuple(table.cellAt(row, col).firstCursorPosition().block().text() for col in range(table.columns()))
        for row in range(table.rows())
    )


def _table_reading(sheet):
    view, table, row = _rare_table(sheet)
    layout = view.document().documentLayout()
    rect = layout.frameBoundingRect(table)
    next_row = table.cellAt(row + 1, 0).firstCursorPosition().block()
    return _table_values(table), (rect.y(), rect.height(), layout.blockBoundingRect(next_row).y())


def _rare_cells(sheet):
    view, table, row = _rare_table(sheet)
    cursor = table.cellAt(row, 0).firstCursorPosition()
    values = tuple(table.cellAt(row, col).firstCursorPosition().block().text() for col in range(table.columns()))
    return row, view.cursorRect(cursor).top(), values


def _assert_same_table(sheet, before):
    after = _table_reading(sheet)
    assert after[0] == before[0]
    assert all(abs(old - new) <= 2 for old, new in zip(before[1], after[1], strict=True)), (before[1], after[1])


def _append_loadout(sheet, tailer, payload, offset):
    events = [("Loadout", payload), ("Cargo", EMPTY_CARGO)]
    journal(
        sheet.engine.settings,
        JOURNAL_NAME,
        [
            (kind, {**values, "timestamp": (BASE + timedelta(seconds=offset + i)).isoformat()})
            for i, (kind, values) in enumerate(events)
        ],
        append=True,
    )
    assert tailer.run_once() >= 2


def test_real_writer_wait_keeps_the_same_rare_row_and_rejects_new_equipment(native_sheet, monkeypatch):
    main, sheet, tailer, writer = native_sheet
    row, y, original = _rare_cells(sheet)
    before = _table_reading(sheet)
    assert "mérites/h" in original[1] and "Synthetic Origin" in " ".join(original)
    previous = sheet._current_rare_activity_display()
    entered, release = Event(), Event()

    def block(_connection):
        entered.set()
        assert release.wait(20)

    assert writer.submit(block)
    try:
        assert entered.wait(10)
        _append_loadout(sheet, tailer, OUTFIT, 60)
        sheet._invalidate_changed_scenarios()
        assert sheet._current_rare_activity_display() is previous
        pending_row, pending_y, pending = _rare_cells(sheet)
        assert pending_row == row and abs(pending_y - y) <= 2
        assert pending == original
        text = sheet.facet_texts["todo"].toPlainText()
        assert text.index("Évaluations du") < text.index("Actualisation en cours") < text.index(original[0])
        _assert_same_table(sheet, before)
        assert not any(button.isEnabled() for button in sheet.scenario_bar.buttons.values())

        calls = []
        barrier = writer.barrier

        def short_barrier(timeout=None):
            settled = barrier(0) if timeout == 5.0 else barrier(timeout)
            if timeout == 5.0:
                calls.append(settled)
            return settled

        with monkeypatch.context() as pending_writer:
            pending_writer.setattr(writer, "barrier", short_barrier)
            sheet.refresh_guide()
        assert calls and not any(calls)
        assert _forecast(sheet).get("merits_per_hour") is None
        _assert_same_table(sheet, before)
        assert sheet._current_rare_activity_display() is previous
    finally:
        release.set()
    assert writer.barrier(10)
    sheet.engine._job_role_context()
    _APP.processEvents()
    main.coalesce.stop()
    fresh_at = NOW + timedelta(minutes=1)
    monkeypatch.setattr(sheet.engine, "clock", lambda: fresh_at)
    sheet.invalidate_cache(202, sections=("guide",))
    sheet.refresh_guide()
    assert _forecast(sheet)["merits_per_hour"] > 0
    assert "Calcul reçu" in sheet.facet_texts["todo"].toPlainText()
    received = sheet._current_rare_activity_display()
    assert datetime.fromisoformat(received.at) == fresh_at > datetime.fromisoformat(previous.at)
    language = i18n.lang("fr")
    canonical = present.here_facets(sheet._documents, only="todo", lang=language)["todo"]
    document = QTextDocument()
    document.setHtml(rich(present.facet_html(canonical, "todo", theme.html_colors(), lang=language)))
    table, _row = _find_rare_table(document)
    assert _table_reading(sheet)[0] == _table_values(table) != before[0]

    _append_loadout(sheet, tailer, {**OUTFIT, "MaxJumpRange": 30.5}, 120)
    sheet._invalidate_changed_scenarios()
    assert sheet._current_rare_activity_display() is None
    assert "Dernière proposition" not in sheet.facet_texts["todo"].toPlainText()
    assert writer.barrier(10)


def test_weapon_and_cargo_changes_revoke_only_the_complete_old_table(native_sheet):
    main, sheet, tailer, writer = native_sheet
    original = sheet._current_rare_activity_display()
    _append_loadout(sheet, tailer, outfit(17, capacity=40, damage=28), 60)
    sheet._invalidate_changed_scenarios()
    retained = sheet._current_rare_activity_display()
    assert retained.travel_signature == original.travel_signature
    assert retained.cells == original.cells and retained.table_context is None
    assert "Proposition rare du" in sheet.facet_texts["todo"].toPlainText()
    assert writer.barrier(10)
    sheet.engine._job_role_context()
    _APP.processEvents()
    main.coalesce.stop()
    sheet.refresh_guide()
    received = sheet._current_rare_activity_display()
    assert received.table_context is not None and received.table_context != original.table_context

    journal(
        sheet.engine.settings,
        JOURNAL_NAME,
        [
            (
                "Cargo",
                {
                    "Vessel": "Ship",
                    "Count": 2,
                    "Inventory": [{"Name": "gold", "Count": 2, "Stolen": 0}],
                    "timestamp": (BASE + timedelta(seconds=120)).isoformat(),
                },
            )
        ],
        append=True,
    )
    assert tailer.run_once() >= 1
    sheet._invalidate_changed_scenarios()
    retained = sheet._current_rare_activity_display()
    assert retained.cells == received.cells and retained.table_context is None
    assert writer.barrier(10)


def test_guide_and_bgs_errors_keep_the_rare_reading_under_its_own_owner(native_sheet, monkeypatch):
    main, sheet, _tailer, _writer = native_sheet
    original = _rare_cells(sheet)[2]
    cards = sheet._documents["cards"]
    key = sheet._cache_active_key
    received = main.sheet_cache.get(key, "guide")
    assert received is not None

    def fail(*_args, **_kwargs):
        raise RuntimeError("Synthetic read failure")

    with monkeypatch.context() as failed_bgs:
        failed_bgs.setattr(present, "local_consignes_document", fail)
        sheet.dashboard_changed()
    text = sheet.facet_texts["todo"].toPlainText()
    assert "Les conseils BGS n’ont pas pu être recalculés." in text
    assert _rare_cells(sheet)[2] == original
    projection = sheet._local_consignes_projection
    assert projection.failed and projection.document is None
    assert sheet._documents["cards"] == cards and sheet._rare_activity_display_state is None
    failure = main.sheet_cache.get(key, "guide")
    assert failure is not None and failure.value["local_consignes_failed"]
    assert failure.value["documents"]["cards"] == received.value["documents"]["cards"]
    assert (failure.admission, failure.received_at) == (received.admission, received.received_at)
    failed_html = sheet._facet_html["todo"]
    sheet._render_scenarios()
    assert sheet._facet_html["todo"] == failed_html
    sheet.dashboard_changed()
    assert "Les conseils BGS n’ont pas pu être recalculés." not in sheet.facet_texts["todo"].toPlainText()
    before = _table_reading(sheet)

    with monkeypatch.context() as failed_guide:
        failed_guide.setattr(sheet.engine, "guide", fail)
        sheet.refresh_guide()
    failed = _rare_cells(sheet)[2]
    assert "Échec de l’actualisation" in sheet.facet_texts["todo"].toPlainText()
    assert failed == original
    _assert_same_table(sheet, before)
    assert not sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled()

    main.open_system(101, ORIGIN["StarSystem"], facet="todo", allow_enrichment=False)
    assert "Dernière proposition" not in sheet.facet_texts["todo"].toPlainText()
    assert sheet._current_rare_activity_display() is None
    main.open_system(202, TARGET["StarSystem"], facet="todo", allow_enrichment=False)
    assert _forecast(sheet)["merits_per_hour"] > 0
    assert _rare_cells(sheet)[2] == original


def test_fresh_native_stock_loss_removes_the_entire_previous_offer(native_sheet):
    _main, sheet, _tailer, writer = native_sheet
    assert _forecast(sheet)["quantity"] == 20
    ticket = writer.submit_receipt(
        repo.record_market_observations,
        11,
        (BASE + timedelta(seconds=180)).isoformat(),
        None,
        "synthetic",
        [MarketItem("soontillrelics", 1000, 100, 100, 0)],
        None,
    )
    assert writer.barrier(10) and ticket.wait(0)
    sheet.invalidate_cache(202, sections=("guide",))
    sheet.refresh_guide()
    assert _forecast(sheet).get("quantity") is None
    assert sheet._current_rare_activity_display() is None
    assert "Synthetic Origin" not in " ".join(_rare_cells(sheet)[2])
