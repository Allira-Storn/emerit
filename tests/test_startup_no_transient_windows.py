"""Constructing Emerit's window must not show unrelated top-level controls."""

from datetime import UTC, datetime

import pytest


@pytest.mark.parametrize("language", ("fr", "en"))
def test_no_controls_are_shown_as_top_level_windows_during_construction(settings, monkeypatch, language):
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QApplication, QLineEdit, QWidget

    from emerit import i18n
    from emerit.app.destinations_qt import FilterGroup
    from emerit.app.engine import AppEngine
    from emerit.app.ground_qt import GroundPanel
    from emerit.app.guide_qt import RouteEditor
    from emerit.app.qt import MainWindow
    from emerit.storage import db, schema

    class TopLevelShows(QObject):
        def __init__(self):
            super().__init__()
            self.events = []

        def eventFilter(self, obj, event):  # noqa: N802 - Qt API
            if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
                self.events.append((type(obj).__name__, obj.objectName(), obj.windowTitle()))
            return False

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    old_language = i18n.capture_interface()
    i18n.install(language)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    connection = db.connect(settings.db_path)
    schema.initialize(connection)
    connection.close()
    engine = AppEngine(
        settings, enable_journal=False, enable_eddn=False, clock=lambda: datetime(2026, 9, 14, 20, tzinfo=UTC)
    )
    recorder = TopLevelShows()
    app.installEventFilter(recorder)
    main = None
    try:
        main = MainWindow(engine, settings, background_views=False)
        assert not main.isVisible()
        assert recorder.events == []

        # Empty labels remain explicitly hidden; named labels retain their visibility.
        group = FilterGroup("synthetic", "Synthetic", 1, parent=main)
        field = QLineEdit()
        label = group.add("Visible label", field)
        blank = group.add("", QLineEdit())
        assert label.parentWidget() is group and not label.isHidden()
        assert blank.parentWidget() is group and blank.isHidden()
        group.set_field_visible(field, False)
        assert label.isHidden() and field.isHidden()
        group.set_field_visible(field, True)
        assert not label.isHidden() and not field.isHidden()

        # Test both optional route controls, including the coordinates=True case
        # which is not exercised by the default startup layout.
        editors = []
        for spots in (None, lambda: ([], None)):
            for coordinates in (False, True):
                editor = RouteEditor(main.guide, spots=spots, coordinates=coordinates, parent=main)
                editors.append((editor, spots is not None, coordinates))
                assert editor.all_button.parentWidget() is not None
                assert editor.coordinates_button.parentWidget() is not None
                assert editor.all_button.isHidden() is (spots is None)
                assert editor.coordinates_button.isHidden() is (not coordinates)

        assert not main.here.ground_panel.route_toggle.isHidden()
        with monkeypatch.context() as patch:
            patch.setattr(main, "guide", None)
            no_guide = GroundPanel(main, lambda name: "synthetic:" + name)
            assert no_guide.route_toggle.parentWidget() is no_guide
            assert no_guide.route_toggle.isHidden()
            no_guide.setParent(main)

        for label in main.starter_data_labels.values():
            assert label.parentWidget() is main.starter_data_box
            assert label.isHidden() is (not bool(label.text()))

        # No optional constructor has shown a standalone widget either.
        assert recorder.events == []
        app.removeEventFilter(recorder)
        main.show()
        app.processEvents()
        assert main.isVisible()
        for editor, spots_visible, coordinates_visible in editors:
            editor.show()
            app.processEvents()
            assert editor.all_button.isVisibleTo(editor) is spots_visible
            assert editor.coordinates_button.isVisibleTo(editor) is coordinates_visible
        group.show()
        app.processEvents()
        assert group._fields[0][0].isVisibleTo(group)
        assert not blank.isVisibleTo(group)
    finally:
        app.removeEventFilter(recorder)
        if main is not None:
            main.timer.stop()
            main.stop_views()
            engine.unsubscribe(main.listener)
            main.quitting = True
            main.close()
            main.deleteLater()
        engine.stop()
        i18n.restore_interface(old_language)
