# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""The displayed system name is available while its calculation is pending."""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit.app.system_sheet import _received_header_identity
from tests.test_here_recap_reflow import _fixed_clocks, window  # noqa: F401
from tests.test_sheet_loading import Held, _consulted_views


@pytest.fixture(scope="session", autouse=True)
def application() -> QApplication:
    return QApplication.instance() or QApplication([])


def _run_consulted_guide(held: Held) -> None:
    """Deliver the real origin receipt before the guide when it is pending."""
    if "consulted:guide_origin" in held.names():
        assert "consulted:guide" not in held.names()
        held.run("consulted:guide_origin")
    assert "consulted:guide" in held.names()
    held.run("consulted:guide")


@pytest.mark.parametrize(
    ("target", "header", "guide", "snapshot", "expected"),
    [
        ((2, "B"), {"name": "B"}, {"system_address": 2, "system_name": "B"}, {}, (2, "B")),
        ((2, None), {"name": "123"}, {"system_address": 2, "system_name": "123"}, {}, (2, "123")),
        ((2, None), {"name": "A"}, {"system_address": 2}, {"system_address": 1, "star_system": "A"}, None),
        ((2, None), {"name": "?"}, {"system_address": 2, "candidate": {}}, {}, None),
        ((2, None), {"name": "B"}, {"system_address": 2, "candidate": {"system_name": "B"}}, {}, (2, "B")),
        (
            (2, None),
            {"name": "B"},
            {"system_address": 2, "candidate": {"system_address": 1, "system_name": "B"}},
            {},
            None,
        ),
        ((2, None), {"name": "B"}, None, {"system_address": 2, "star_system": "B"}, (2, "B")),
        ((2, None), {"name": "2"}, {"system_address": 2, "system_name": "2"}, {}, None),
        ((2, "2"), {"name": "2"}, {"system_address": 2, "system_name": "2"}, {}, (2, "2")),
        ((2, "Twin"), {"name": "2"}, {"system_address": 2, "system_name": "2"}, {}, None),
        (
            (2, None),
            {"name": "2"},
            {"system_address": 2, "system_name": "2"},
            {"system_address": 2, "star_system": "2"},
            (2, "2"),
        ),
    ],
)
def test_header_identity_requires_real_source_for_target(
    target: Any, header: Any, guide: Any, snapshot: Any, expected: Any
) -> None:
    assert _received_header_identity(target, header, guide, snapshot) == expected


def test_native_copy_before_worker_and_after_correlated_error(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app = QApplication.instance()
    assert app is not None
    window.resize(1200, 800)
    window.show()
    app.processEvents()
    held = Held(window, _consulted_views)
    monkeypatch.setattr(window, "_request_view", held)
    window.open_system(60, "Maison", facet="todo")
    sheet = window.consulted
    assert sheet.here_name.text() == "Maison" and sheet.here_copy.isEnabled()
    assert not sheet.here_target.isEnabled() and not sheet.here_share.isEnabled() and not sheet.here_pin.isEnabled()
    pending = list(held.waiting)
    assert any(name == "consulted:guide_origin" for name, _, _ in pending)
    app.clipboard().setText("sentinel")
    QTest.mouseClick(sheet.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "Maison" and held.waiting == pending

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("synthetic guide failure")

    monkeypatch.setattr(window.engine, "guide", fail)
    _run_consulted_guide(held)
    assert sheet.here_name.text() == "Maison" and sheet.here_copy.isEnabled()
    assert not sheet.here_target.isEnabled() and not sheet.here_share.isEnabled()
    app.clipboard().setText("after error")
    QTest.mouseClick(sheet.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "Maison"


def test_unknown_and_obsolete_live_target_never_copy(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app = QApplication.instance()
    assert app is not None
    window.show()
    app.processEvents()
    held = Held(window, _consulted_views)
    monkeypatch.setattr(window, "_request_view", held)
    window.open_system(60, None, facet="todo")
    sheet = window.consulted
    assert not sheet.here_copy.isEnabled()
    app.clipboard().setText("unknown")
    sheet.copy_guide_name()
    assert app.clipboard().text() == "unknown"
    window.open_system(1700, "Twin", facet="todo")
    assert sheet.here_copy.isEnabled() and sheet.here_name.text() == "Twin"
    sheet.followed = (60, "Maison")  # live navigation has advanced before the next header paint
    app.clipboard().setText("stale")
    QTest.mouseClick(sheet.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "stale"


def test_canonical_title_after_real_receipt_can_replace_opening_name(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance()
    assert app is not None
    window.show()
    app.processEvents()
    held = Held(window, _consulted_views)
    monkeypatch.setattr(window, "_request_view", held)
    window.open_system(101, "maison", facet="todo")
    sheet = window.consulted
    assert sheet.here_name.text() == "maison"
    _run_consulted_guide(held)
    assert sheet.here_name.text() == "Maison" and sheet.here_copy.isEnabled()
    app.clipboard().setText("canonical")
    QTest.mouseClick(sheet.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "Maison"


def test_pin_address_fallback_is_not_a_copyable_name(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app = QApplication.instance()
    assert app is not None
    window.show()
    app.processEvents()
    assert window.pins.pin(1700, None, "todo")
    held = Held(window, _consulted_views)
    monkeypatch.setattr(window, "_request_view", held)
    window.pins.open(1700)
    sheet = window.consulted
    assert sheet.followed == (1700, None) and not sheet.here_copy.isEnabled()
    app.clipboard().setText("pin sentinel")
    sheet.copy_guide_name()
    assert app.clipboard().text() == "pin sentinel"
    _run_consulted_guide(held)
    assert not sheet.here_copy.isEnabled()
    sheet.copy_guide_name()
    assert app.clipboard().text() == "pin sentinel"


def test_history_never_assigns_old_guide_name_to_new_address(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app = QApplication.instance()
    assert app is not None
    window.show()
    app.processEvents()
    held = Held(window, _consulted_views)
    monkeypatch.setattr(window, "_request_view", held)
    window.open_system(101, "Maison", facet="todo")
    _run_consulted_guide(held)
    sheet = window.consulted
    assert sheet.guide_address == 101 and sheet.guide_system_name == "Maison"
    window.open_system(1700, None, facet="todo")
    assert window._location().address == 1700 and window._location().name is None
    window.open_system(60, "C", facet="todo")
    window.go_back()
    assert sheet.followed == (1700, None) and not sheet.here_copy.isEnabled()
    app.clipboard().setText("history sentinel")
    sheet.copy_guide_name()
    assert app.clipboard().text() == "history sentinel"
    window.open_system(1700, "Twin", facet="todo")
    assert sheet.here_copy.isEnabled() and sheet.here_name.text() == "Twin"
    QTest.mouseClick(sheet.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "Twin"


def test_old_response_in_aba_does_not_replace_current_title_or_copy(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance()
    assert app is not None
    window.show()
    app.processEvents()
    held = Held(window, _consulted_views)
    monkeypatch.setattr(window, "_request_view", held)
    monkeypatch.setattr(window.consulted, "_try_cached_guide", lambda: False)
    window.open_system(101, "Maison", facet="todo")
    _run_consulted_guide(held)
    window.open_system(1700, "Twin", facet="todo")
    assert "consulted:guide_origin" in held.names()
    held.run("consulted:guide_origin")
    assert "consulted:guide" in held.names()
    old = next(compute() for name, compute, _apply in reversed(held.waiting) if name == "consulted:guide")
    window.open_system(101, "Maison", facet="todo")
    window.open_system(1700, "Twin", facet="todo")
    sheet = window.consulted
    assert sheet.here_name.text() == "Twin" and sheet.here_copy.isEnabled()
    sheet._apply_guide(old)
    assert sheet.here_name.text() == "Twin" and sheet._loading is not None
    app.clipboard().setText("ABA sentinel")
    QTest.mouseClick(sheet.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "Twin"


def test_here_live_change_before_paint_refuses_old_name_without_io(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance()
    assert app is not None
    window.show()
    window.tabs.setCurrentWidget(window.here)
    app.processEvents()
    held = Held(window, lambda name: name == "guide")
    monkeypatch.setattr(window, "_request_view", held)
    here = window.here
    here.refresh_guide()
    held.run("guide")
    assert here.guide_address is not None
    window.engine.live.feed_events(
        [
            {
                "timestamp": "2026-09-29T12:00:01Z",
                "event": "FSDJump",
                "StarSystem": "Twin",
                "SystemAddress": 1700,
                "StarPos": [0, 0, 0],
            }
        ]
    )
    here.refresh_guide()
    assert here.here_name.text() == "Twin" and here.here_copy.isEnabled()
    pending = list(held.waiting)

    def no_read(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("copy must not read the database")

    monkeypatch.setattr(window.engine, "_read", no_read)
    app.clipboard().setText("live sentinel")
    QTest.mouseClick(here.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "Twin" and held.waiting == pending
    window.engine.live.feed_events(
        [
            {
                "timestamp": "2026-09-29T12:00:02Z",
                "event": "FSDJump",
                "StarSystem": "C",
                "SystemAddress": 60,
                "StarPos": [0, 0, 0],
            }
        ]
    )
    app.clipboard().setText("advanced sentinel")
    QTest.mouseClick(here.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "advanced sentinel" and here.here_name.text() == "Twin"


def test_same_address_live_rename_refused_until_new_guide_is_rendered(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance()
    assert app is not None
    window.show()
    window.tabs.setCurrentWidget(window.here)
    app.processEvents()
    held = Held(window, lambda name: name == "guide")
    monkeypatch.setattr(window, "_request_view", held)
    here = window.here
    here.refresh_guide()
    held.run("guide")
    for stamp, name in [("2026-09-29T12:00:01Z", "Twin"), ("2026-09-29T12:00:02Z", "Twin Prime")]:
        window.engine.live.feed_events(
            [{"timestamp": stamp, "event": "FSDJump", "StarSystem": name, "SystemAddress": 1700, "StarPos": [0, 0, 0]}]
        )
        if name == "Twin":
            here.refresh_guide()
            held.run("guide")
            assert here.here_name.text() == "Twin"
    app.clipboard().setText("same-address sentinel")
    QTest.mouseClick(here.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "same-address sentinel"
    here.refresh_guide()
    held.run("guide")
    assert here.here_name.text() == "Twin Prime"
    QTest.mouseClick(here.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "Twin Prime"


@pytest.mark.parametrize("cached", [False, True])
def test_target_change_between_admission_and_paint_does_not_rebind_title(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    cached: bool,
) -> None:
    app = QApplication.instance()
    assert app is not None
    window.show()
    app.processEvents()
    held = Held(window, _consulted_views)
    monkeypatch.setattr(window, "_request_view", held)
    window.open_system(101, "Maison", facet="todo")
    _run_consulted_guide(held)
    sheet = window.consulted
    assert sheet.here_name.text() == "Maison"
    render = sheet._render_received_guide
    seen = []

    def interleaved(model: Any, admission: Any, *, cached: bool = False) -> None:
        seen.append(cached)
        sheet.followed = (101, "Changed after admission")
        render(model, admission, cached=cached)

    monkeypatch.setattr(sheet, "_render_received_guide", interleaved)
    if cached:
        assert sheet._try_cached_guide()
    else:
        sheet.refresh_guide()
        _run_consulted_guide(held)
    assert seen == [cached] and sheet.here_name.text() == "Maison"
    app.clipboard().setText("admission sentinel")
    QTest.mouseClick(sheet.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "admission sentinel"


def test_error_title_and_navigation_use_same_capture(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app = QApplication.instance()
    assert app is not None
    window.show()
    app.processEvents()
    held = Held(window, _consulted_views)
    monkeypatch.setattr(window, "_request_view", held)
    window.open_system(1700, "Twin", facet="todo")
    sheet = window.consulted
    target = sheet._physical_target
    monkeypatch.setattr(sheet, "_render_failed_rigs", lambda: None)

    def interleaved() -> Any:
        captured = target()
        sheet.followed = (1700, "Changed after capture")
        return captured

    monkeypatch.setattr(sheet, "_physical_target", interleaved)
    sheet._receive_failed_physical({})
    assert sheet.here_name.text() == "Twin" and sheet.here_copy.isEnabled()
    app.clipboard().setText("error sentinel")
    QTest.mouseClick(sheet.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "error sentinel"


def test_real_cached_guide_restores_copy_without_an_engine_read(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance()
    assert app is not None
    window.show()
    app.processEvents()
    held = Held(window, _consulted_views)
    monkeypatch.setattr(window, "_request_view", held)
    window.open_system(101, "Maison", facet="todo")
    _run_consulted_guide(held)
    sheet = window.consulted
    pending = list(held.waiting)

    def no_read(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("cached return or copy must not read the engine database")

    monkeypatch.setattr(window.engine, "_read", no_read)
    assert sheet._try_cached_guide()
    assert sheet.here_name.text() == "Maison" and sheet.here_copy.isEnabled()
    app.clipboard().setText("cache sentinel")
    QTest.mouseClick(sheet.here_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "Maison" and held.waiting == pending
