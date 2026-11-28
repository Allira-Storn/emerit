"""The startup parenting fix keeps the ground header's native keyboard order."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n, terms
from emerit.storage import db, repo
from tests.test_ground_facet import SYSTEM, SYSTEM_NAME
from tests.test_ground_facet import window as window  # noqa: F401
from tests.test_ground_provenance import survey as survey  # noqa: F401
from tests.test_here_screen import _arrive


@pytest.fixture(autouse=True)
def _language_before_window(language):
    i18n.install(language)
    terms.install("fr")
    yield
    i18n.install("fr")
    terms.install("fr")


@pytest.mark.parametrize("language", ("fr", "en"))
@pytest.mark.parametrize("owner", ("here", "consulted"))
@pytest.mark.parametrize("other_visible", (False, True))
def test_ground_header_tab_order_survives_startup_parenting(survey, language, owner, other_visible):  # noqa: F811
    window, _consulted_panel = survey
    if other_visible:
        conn = db.connect(window.engine.settings.db_path)
        try:
            repo.upsert_body(
                conn,
                SYSTEM,
                SYSTEM_NAME,
                80,
                f"{SYSTEM_NAME} 80",
                "Rocky body",
                "rocky",
                True,
                10.0,
                0.1,
                "2026-10-06T14:00:00Z",
                "journal",
            )
            conn.commit()
        finally:
            conn.close()
    sheet = getattr(window, owner)
    if owner == "here":
        _arrive(window, SYSTEM, SYSTEM_NAME)
    window.tabs.setCurrentWidget(sheet)
    sheet.show_facet("ground")
    panel = sheet.ground_panel
    panel.show_system(SYSTEM, SYSTEM_NAME)
    panel._apply(window.engine.ground_view(SYSTEM))
    window.show()
    window.activateWindow()
    for _ in range(10):
        QApplication.processEvents()
    assert panel.other_bodies.isVisible() is other_visible
    assert panel.summary.isVisible() and panel.route_toggle.isVisible()

    panel.bodies.setFocus(Qt.FocusReason.OtherFocusReason)
    assert panel.bodies.hasFocus()
    QTest.keyClick(panel.bodies, Qt.Key.Key_Tab)
    if other_visible:
        assert panel.other_bodies.hasFocus()
        QTest.keyClick(panel.other_bodies, Qt.Key.Key_Tab)
    assert panel.route_toggle.hasFocus()
    QTest.keyClick(panel.route_toggle, Qt.Key.Key_Tab)
    assert panel.summary.hasFocus()
    before = set(panel._expanded_possible)
    QTest.keyClick(panel.summary, Qt.Key.Key_Tab)
    QTest.keyClick(panel.summary, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert set(panel._expanded_possible) != before
