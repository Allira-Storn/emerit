# SPDX-License-Identifier: GPL-3.0-or-later
"""The synthetic integrated witness owns its worker and GUI-thread teardown."""

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from emerit.app.rare_nearby_qt import SearchPanel
from tests.test_rare_market_integrated_native_20261108 import Host, OwnedPanel
from tests.test_ship_roles_engine import owner as owner


def test_interrupted_witness_preserves_exception_and_destroys_owned_qobjects(owner):
    engine, _settings, _requests = owner
    app = QApplication.instance() or QApplication([])
    panel = SearchPanel(Host(engine), lambda: None)
    expected = RuntimeError("Synthetic interruption")
    with pytest.raises(RuntimeError) as received:
        with OwnedPanel(app, panel) as ownership:
            ownership.watch_panel()
            ownership.trace_render(panel._render)
            ownership.watch_receiver(QObject())
            panel._ensure_worker()
            raise expected
    assert received.value is expected
    assert not getattr(expected, "__notes__", ())
    assert ownership.worker is not None and not ownership.worker.is_alive()
    assert sorted(name for name, _thread in ownership.destroyed) == ["panel", "receiver"]
