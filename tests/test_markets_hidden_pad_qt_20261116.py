"""The pad explanation follows the visible table without another market read."""

from datetime import timedelta
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from emerit import i18n, markets, terms
from tests.test_markets_errors import delayed  # noqa: F401
from tests.test_markets_location import NOW
from tests.test_markets_location import panel as panel  # noqa: F401


def test_hidden_pad_is_readable_filtered_and_reuses_projection(delayed: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    panel = delayed.panel
    clock = [NOW]
    monkeypatch.setattr(panel, "_now", lambda: clock[0])
    panel.data["markets"] = [
        markets.Market(1, "Small Port", pad="M"),
        markets.Market(2, "Large Port", pad="L"),
    ]
    panel.data["listings"] = [
        markets.Listing(1, "platinum", sell_price=100, demand=10, seen_at=NOW.isoformat()),
        markets.Listing(2, "gold", sell_price=100, demand=10, seen_at=NOW.isoformat()),
    ]
    panel.data["hold"] = {}
    calls = []
    board = markets.board

    def count(*args, **kwargs):
        calls.append(kwargs.get("required_pad"))
        return board(*args, **kwargs)

    monkeypatch.setattr(markets, "board", count)
    panel._compose()
    panel._render()
    assert calls == ["L", None]
    assert not panel.hidden_pad_button.isHidden()
    assert panel.hidden_pad_button.isCheckable() and not panel.hidden_pad_button.isChecked()
    assert panel.hidden_pad_text.toPlainText() == ""
    panel.hidden_pad_button.setFocus()
    QTest.keyClick(panel.hidden_pad_button, Qt.Key.Key_Space)
    assert panel.hidden_pad_button.isChecked() and not panel.hidden_pad_text.isHidden()
    assert "Small Port" in panel.hidden_pad_text.toPlainText()
    assert "Large Port" not in panel.hidden_pad_text.toPlainText()
    assert "M" in panel.hidden_pad_text.toPlainText()
    assert panel.hidden_pad_text.accessibleName() == panel.hidden_pad_button.text()
    delayed.main.resize(500, 620)
    assert panel.hidden_pad_text.maximumHeight() == 150
    assert panel.hidden_pad_button.width() <= panel.width()
    first_age = panel.hidden_pad_text.toPlainText()
    original_projection = panel._hidden_pad_all_lines
    clock[0] += timedelta(seconds=40)
    panel._render_hidden_pad()
    assert panel.hidden_pad_text.toPlainText() == first_age
    QTest.keyClick(panel.hidden_pad_button, Qt.Key.Key_Space)
    QTest.keyClick(panel.hidden_pad_button, Qt.Key.Key_Space)
    assert panel.hidden_pad_text.toPlainText() != first_age
    first_age = panel.hidden_pad_text.toPlainText()
    clock[0] += timedelta(hours=2)
    panel._render_hidden_pad()
    assert panel.hidden_pad_text.toPlainText() != first_age
    assert panel._hidden_pad_all_lines is original_projection and calls == ["L", None]
    panel.tools.filter_edit.setText(terms.term("commodity", "gold"))
    assert panel.hidden_pad_button.isHidden()
    panel.tools.filter_edit.clear()
    assert not panel.hidden_pad_button.isHidden() and calls == ["L", None]
    i18n.install("en")
    panel._render_hidden_pad()
    assert "pad requirement" in panel.hidden_pad_button.text()
    assert panel._hidden_pad_all_lines is original_projection and calls == ["L", None]
    assert delayed.calls == []
    panel.pad_box.setCurrentIndex(panel.pad_box.findData("all"))
    assert panel.hidden_pad_button.isHidden()
    assert panel._hidden_pad_all_lines is None
