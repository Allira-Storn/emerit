"""Synthetic role-label geometry, visibility and keyboard witness."""

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtTest import QTest

from emerit import i18n
from tests.test_ship_roles_qt import _document
from tests.test_ship_roles_qt import native as native


@pytest.mark.parametrize("language", ("fr", "en"))
@pytest.mark.parametrize("mode", ("follow_latest", "pinned"))
@pytest.mark.parametrize("width", (550, 700, 900))
def test_reference_label_fits_and_stays_associated(native, language, mode, width):
    app, build = native
    i18n.install(language)
    form = build()
    form.load(_document())
    form.open_role("bulk_cargo")
    role = form.roles["bulk_cargo"]
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    role.mode.setCurrentIndex(role.mode.findData(mode))
    form.resize(width, 1400)
    for _ in range(4):
        app.processEvents()
    label, choice = role.choice_caption, role.choice
    assert label.isVisible() and choice.isVisible() and label.buddy() is choice
    area = label.contentsRect()
    needed = QFontMetrics(label.font()).boundingRect(
        QRect(0, 0, area.width(), 10000), int(Qt.TextFlag.TextWordWrap), label.text()
    )
    assert area.width() > 0 and needed.height() <= area.height()
    label_rect = QRect(label.mapTo(role, QPoint()), label.size())
    choice_rect = QRect(choice.mapTo(role, QPoint()), choice.size())
    assert not label_rect.intersects(choice_rect) and label_rect.bottom() < choice_rect.top()
    choice.setFocus()
    QTest.keyClick(choice, Qt.Key.Key_Tab)
    app.processEvents()
    assert role.advanced.hasFocus()
    role.source_mode.setCurrentIndex(role.source_mode.findData("automatic"))
    app.processEvents()
    assert label.isVisible() and choice.isVisible() and choice.currentIndex() == 0
