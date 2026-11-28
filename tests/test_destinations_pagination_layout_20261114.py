"""Destination page controls keep their place while results change state."""

import pytest
from PySide6.QtCore import QPoint, QRect, Qt

from emerit.candidates import Candidate
from tests.test_destinations import _publish_synthetic_ranking
from tests.test_sheet_powerplay_preload import cold_sheet as cold_sheet
from tests.test_sheet_powerplay_preload import tracking_seed as tracking_seed
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks


@pytest.mark.parametrize("width", (944, 1520))
def test_page_controls_and_badge_do_not_move_during_pending_or_failure(cold_sheet, monkeypatch, width):
    app, engine, main, _owner, _held, _events = cold_sheet
    rows = [
        Candidate(
            system_address=80000 + index,
            system_name=f"Synthetic {index:03d}",
            status="recommandable",
            distance_ly=10.0,
            merits_per_hour_est=float(index),
        )
        for index in range(60)
    ]
    assert engine.flush_writes(10)
    _publish_synthetic_ranking(engine, monkeypatch, rows)
    main.resize(width, 900)
    main.show()
    main.tabs.setCurrentWidget(main.candidates_page)
    main.refresh_candidates()
    main.refresh_candidates_table(force=True)
    app.processEvents()
    assert main.width() == width
    assert len(main.visible_rows) == 25 and main.page_index == 0

    def geometry():
        app.processEvents()
        result = []
        for widget in (
            main.previous_page_button,
            main.next_page_button,
            main.page_size_combo,
            main.candidates_table,
            main.freshness,
        ):
            origin = widget.mapTo(main, QPoint(0, 0))
            result.append((origin.x(), origin.y(), widget.width(), widget.height()))
        label = main.freshness
        text_bounds = label.fontMetrics().boundingRect(
            QRect(0, 0, max(1, label.width() - 16), 1000), int(Qt.TextFlag.TextWordWrap), label.text()
        )
        assert text_bounds.height() <= label.height() - 8
        status = main.rows_label
        status_origin = status.mapTo(main, QPoint(0, 0))
        hint_origin = main.table_hint.mapTo(main, QPoint(0, 0))
        assert status_origin.x() + status.width() + 12 <= hint_origin.x()
        status_bounds = status.fontMetrics().boundingRect(
            QRect(0, 0, max(1, status.width()), 1000), int(Qt.TextFlag.TextWordWrap), status.text()
        )
        assert status_bounds.height() <= status.height()
        return result

    original = geometry()
    pending = []
    old_request = main._request_view
    monkeypatch.setattr(main, "_request_view", lambda _name, compute, apply: pending.append((compute, apply)))
    main.set_candidate_page(1)
    assert main._page_pending_previous == 0 and len(pending) == 1 and not main.candidates_table.isEnabled()
    assert geometry() == original
    compute, apply = pending.pop()
    from emerit.app import qt as qt_module

    old_compute, old_reason = main._compute_table, qt_module._table_read_reason

    def fail(*_args, **_kwargs):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(main, "_compute_table", fail)
    monkeypatch.setattr(qt_module, "_table_read_reason", fail)
    failure = compute()
    monkeypatch.setattr(main, "_compute_table", old_compute)
    monkeypatch.setattr(qt_module, "_table_read_reason", old_reason)
    apply(failure)
    assert main.page_index == 0 and main.candidates_table.isEnabled()
    assert geometry() == original
    monkeypatch.setattr(main, "_request_view", old_request)
    main.search_filter.setText("no synthetic system matches this")
    app.processEvents()
    assert main.rows_footer.isHidden() and not main._destinations_empty_holder.isHidden()
