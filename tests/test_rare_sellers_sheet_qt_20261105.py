# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic UI admission for independently owned local seller readings."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from emerit import i18n
from emerit.app import qt
from emerit.app.rare_sellers_sheet_qt import RareSellersSheet
from emerit.rare_nearby import NearbyDeadlineExceeded, Offer, Request, Result


class Worker:
    def __init__(self, _deliver, *, thread_name):
        self.jobs = []
        self.stopped = False

    def request(self, name, compute):
        self.jobs.append((name, compute))

    def stop(self):
        self.stopped = True


class Engine:
    def __init__(self):
        self.source = ("synthetic", 1)
        self.answer = None
        self.calls = []
        self.rare_eddn_state = "ready"

    def rare_nearby_ram_key(self):
        return self.source

    def search_rare_nearby(self, request, *, cancel, time_budget_seconds):
        self.calls.append((request, cancel, time_budget_seconds))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Sheet:
    def __init__(self):
        self.engine = Engine()
        self.main = SimpleNamespace(engine=self.engine, copied=[], opened=[])
        self.main.jobs = []
        self.main._request_rare_sellers = lambda owner, compute, apply: self.main.jobs.append((owner, compute, apply))
        self.main._copy_name = self.main.copied.append
        self.main.open_system = lambda *args, **kwargs: self.main.opened.append((args, kwargs))
        self.address, self.name = 1, "Center"
        self.key = "here"
        self._document_navigation = 1
        self.rare_circuit = SimpleNamespace(
            _visible=lambda: True,
            _navigation=lambda: (False, None, None),
            _shown=None,
            _shown_address=1,
            panel=SimpleNamespace(_history_mode=False),
        )

    def _physical_target(self):
        return self.address, self.name


def result():
    offer = Offer(
        "Origin",
        2,
        "Station A",
        "Coriolis",
        11,
        "syntheticrare",
        (3, 4, 0),
        5,
        None,
        "offer",
        "2026-10-01T00:00:00Z",
        "at_or_before",
        (1,),
        ("synthetic",),
        100,
        30,
        "2026-10-02T00:00:00Z",
        "local",
        False,
        None,
        None,
        None,
    )
    return Result(
        Request("Center", 50),
        1,
        "Center",
        (0, 0, 0),
        "2026-10-03T00:00:00Z",
        (offer,),
        (),
        (),
        1,
        1,
        1,
        (),
        (),
        ("synthetic", 1, 2),
        1,
    )


@pytest.fixture
def panel(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(qt, "ViewWorker", Worker)
    sheet = Sheet()
    panel = RareSellersSheet(sheet)
    yield panel, sheet, app
    panel.stop()
    panel.close()


def complete(panel):
    _name, compute, apply = next(job for job in reversed(panel.main.jobs) if job[0] == panel.sheet.key)
    apply(compute())


def test_one_search_per_context_and_bounded_worker(panel):
    view, sheet, _ = panel
    sheet.engine.answer = result()
    view.sync()
    for _ in range(10):
        view.sync()
    assert len(view.main.jobs) == 1
    complete(view)
    assert view._result == result()
    assert sheet.engine.calls[0][2] == 5
    for _ in range(10):
        view.sync()
    assert len(view.main.jobs) == 1


def test_cancelled_old_context_cannot_publish_or_act(panel):
    view, sheet, _ = panel
    sheet.engine.answer = result()
    view.sync()
    old = view.main.jobs[0][1]
    sheet.address, sheet.name = 3, "Elsewhere"
    sheet._document_navigation += 1
    view.sync()
    view._receive(old())
    assert view._result is None
    view._act(result().offers[0], "copy")
    assert sheet.main.copied == []
    assert len(view.main.jobs) == 2
    assert not sheet.engine.calls


def test_failure_keeps_old_data_and_never_retries_on_tick(panel):
    view, sheet, _ = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    sheet.engine.answer = NearbyDeadlineExceeded()
    view._retry()
    complete(view)
    assert view._result == result()
    assert view._error == "deadline" and view._stale
    view._act(result().offers[0], "copy")
    assert sheet.main.copied == ["Origin"]
    for _ in range(10):
        view.sync()
    assert len(view.main.jobs) == 2


def test_changed_source_retires_result_actions_without_loop(panel):
    view, sheet, _ = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    sheet.engine.source = ("synthetic", 2)
    view.sync()
    view._act(result().offers[0], "open")
    assert sheet.main.opened == []
    assert view._stale and view._error == "source_changed"
    assert all(not button.isEnabled() for button in view.lines.findChildren(QPushButton))
    for _ in range(10):
        view.sync()
    assert len(view.main.jobs) == 1


def test_wrong_address_or_source_not_admitted(panel):
    view, sheet, _ = panel
    sheet.engine.answer = replace(result(), center_address=99)
    view.sync()
    complete(view)
    assert view._result is None and view._error == "source_changed"


def test_two_sheets_do_not_share_work_or_actions(panel):
    first, sheet, _ = panel
    second_sheet = Sheet()
    second_sheet.address, second_sheet.name = 3, "Elsewhere"
    second_sheet.main = sheet.main
    second_sheet.key = "consulted"
    second = RareSellersSheet(second_sheet)
    try:
        sheet.engine.answer = result()
        first.sync()
        second.sync()
        complete(first)
        first._act(result().offers[0], "open")
        second._act(result().offers[0], "copy")
        assert sheet.main.opened == [((2, "Origin"), {"allow_enrichment": False})]
        assert second_sheet.main.copied == []
        assert {item[0] for item in sheet.main.jobs} == {"here", "consulted"}
    finally:
        second.stop()
        second.close()


def test_radius_is_explicit_and_old_radius_is_preserved(panel):
    view, sheet, _ = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    view.radius.setValue(100)
    assert len(view.main.jobs) == 1
    view._apply_radius()
    assert view._result.request.radius == 50
    assert view._running and view._stale
    assert "50" in view.title.text()


def test_stopped_owner_rejects_late_delivery(panel):
    view, sheet, _ = panel
    sheet.engine.answer = result()
    view.sync()
    job = view.main.jobs[0][1]
    view.stop()
    view._receive(job())
    assert view._result is None


def test_five_lines_offers_first_with_distinct_omissions(panel):
    view, sheet, _ = panel
    base = result()
    offers = tuple(replace(base.offers[0], station=f"Offer {index}", market_id=index) for index in range(4))
    leads = tuple(replace(base.offers[0], station=f"Lead {index}", market_id=100 + index) for index in range(2))
    sheet.engine.answer = replace(base, offers=offers, leads=leads)
    view.sync()
    complete(view)
    labels = []
    for index in range(view.line_box.count()):
        widget = view.line_box.itemAt(index).widget()
        if isinstance(widget, QLabel):
            labels.append(widget.text())
        else:
            labels.extend(item.text() for item in widget.findChildren(QLabel))
    assert sum("Offer " in value for value in labels) == 4
    assert sum("Lead " in value for value in labels) == 1
    assert any("1" in value and "pistes" in value and "affichées" in value for value in labels)


def test_omissions_identify_offers_and_leads(panel):
    view, sheet, _ = panel
    base = result()
    offers = tuple(replace(base.offers[0], market_id=index) for index in range(6))
    leads = tuple(replace(base.offers[0], market_id=100 + index) for index in range(2))
    sheet.engine.answer = replace(base, offers=offers, leads=leads)
    view.sync()
    complete(view)
    labels = [view.line_box.itemAt(index).widget() for index in range(view.line_box.count())]
    texts = [widget.text() for widget in labels if isinstance(widget, QLabel)]
    assert any("offres" in value and "1" in value for value in texts)
    assert any("pistes" in value and "2" in value for value in texts)


def test_late_circuit_packet_refreshes_scope_without_extra_search(panel):
    view, sheet, _ = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    assert not view.scope.text()
    sheet.rare_circuit._shown = object()
    view.sync()
    assert view.scope.text().count("Center") == 2
    assert len(view.main.jobs) == 1


def test_incomplete_identity_is_visible_but_does_not_start_a_search(panel):
    view, sheet, _ = panel
    sheet.address, sheet.name = None, None
    view.sync()
    assert "identité" in view.status.text()
    assert not view.apply.isEnabled()
    assert not sheet.main.jobs


def test_facet_round_trip_does_not_restart_the_same_reading(panel):
    view, sheet, _ = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    sheet.rare_circuit._visible = lambda: False
    view.sync()
    sheet.rare_circuit._visible = lambda: True
    view.sync()
    assert view._result == result()
    assert len(sheet.main.jobs) == 1


@pytest.mark.parametrize("language", ["fr", "en"])
def test_scope_and_pending_are_translated_and_name_both_occurrences(panel, language):
    view, sheet, _ = panel
    state = i18n.capture_interface()
    try:
        assert i18n.preview(language)
        sheet.rare_circuit._shown = object()
        sheet.engine.answer = result()
        view.sync()
        complete(view)
        assert view.scope.text().count("Center") == 2
        assert view.transition.text() == (
            "Recherche locale disponible dans l'écran Destinations."
            if language == "fr"
            else "Local search is available on the Destinations screen."
        )
        view._retry()
        assert ("peuvent avoir changé" if language == "fr" else "may have changed") in view.status.text()
        assert ("système de vente" if language == "fr" else "sale system") in view.scope.text()
    finally:
        i18n.restore_interface(state)
