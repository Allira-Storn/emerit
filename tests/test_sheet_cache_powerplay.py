# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Powerplay repaint equality preserves native reading and received dates."""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtGui import QTextCursor

from emerit.app.powerplay_qt import PowerplayPanel
from tests.test_bgs_goals_qt import ADDRESS
from tests.test_bgs_goals_qt import native as native


def _panel(native: Any) -> Any:
    _app, engine, main, _bgs = native
    panel = PowerplayPanel(engine, lambda _decision: True, my_power=lambda: engine.power)
    main.layout.addWidget(panel)
    panel.show()
    return panel


def test_identical_powerplay_text_does_not_replace_document_or_clear_selection(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _engine, _main, _bgs = native
    panel = _panel(native)
    contents = "<p>Retained reading</p>" + "<p>Repeated synthetic facts</p>" * 100
    panel.show_text(contents)
    app.processEvents()
    cursor = panel.detail_text.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(8, QTextCursor.MoveMode.KeepAnchor)
    panel.detail_text.setTextCursor(cursor)
    panel.detail_text.setFocus()
    bar = panel.detail_text.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    before = cursor.anchor(), cursor.position(), cursor.selectedText(), bar.value()

    def forbidden(_contents: str) -> None:
        pytest.fail("Equal Powerplay HTML must not replace the document")

    monkeypatch.setattr(panel.detail_text, "setHtml", forbidden)
    panel.show_text(contents)
    app.processEvents()
    after = panel.detail_text.textCursor()
    assert (after.anchor(), after.position(), after.selectedText(), bar.value()) == before
    assert panel.detail_text.hasFocus()


def test_changed_powerplay_text_keeps_valid_selection_and_scroll_after_layout(native: Any) -> None:
    app, _engine, _main, _bgs = native
    panel = _panel(native)
    contents = "<p>Retained reading</p>" + "<p>Repeated synthetic facts</p>" * 100
    panel.show_text(contents)
    app.processEvents()
    cursor = panel.detail_text.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(8, QTextCursor.MoveMode.KeepAnchor)
    panel.detail_text.setTextCursor(cursor)
    bar = panel.detail_text.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    before = cursor.selectedText(), bar.value()
    panel.show_text(contents + "<p>New received fact</p>")
    app.processEvents()
    app.processEvents()
    assert panel.detail_text.textCursor().selectedText() == before[0]
    assert bar.value() == before[1]


def test_same_detail_does_not_rebuild_curves_but_new_received_time_does(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, _main, _bgs = native
    panel = _panel(native)
    data = engine.strategy_detail(ADDRESS)
    assert data is not None
    received = data["generated_at"]
    calls: list[Any] = []
    for chart in panel.detail_charts():
        original = chart.set_data

        def counted(*args: Any, _original: Any = original, _chart: Any = chart, **kwargs: Any) -> Any:
            calls.append(_chart)
            return _original(*args, **kwargs)

        monkeypatch.setattr(chart, "set_data", counted)
    panel.show_detail(data, "<p>Original received facts</p>", render_key=(ADDRESS, 1))
    app.processEvents()
    assert len(calls) == 3
    assert len(set(calls)) == 3
    panel.show_detail(data, "<p>Original received facts</p>", render_key=(ADDRESS, 1))
    app.processEvents()
    assert len(calls) == 3
    assert data["generated_at"] == received
    # A changed document alone does not change the admitted chart projection.
    panel.show_detail(data, "<p>Different received document</p>", render_key=(ADDRESS, 1))
    assert len(calls) == 3
    assert "Different received document" in panel.detail_text.toPlainText()
    corrected = {**data, "generated_at": "2026-10-12T10:01:00Z"}
    panel.show_detail(corrected, "<p>New received facts</p>", render_key=(ADDRESS, 2))
    assert len(calls) == 6
    assert data["generated_at"] == received
