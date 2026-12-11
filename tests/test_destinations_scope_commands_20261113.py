"""Synthetic native-window coverage for Destinations scope explanations."""

from dataclasses import replace
from datetime import datetime

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest

from emerit import collector, i18n, market_selection, rank_prose
from emerit.app import destinations_view, live, present, qt
from emerit.app import engine as engine_module
from emerit.app.engine import AppEngine
from emerit.collector import prepare_database
from emerit.storage import repo
from tests.test_candidates import NOW
from tests.test_fit import qapp  # noqa: F401
from tests.test_local_ranking_engine_20261110 import _ready

pytest_plugins = ("tests.test_ship_roles_engine",)


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


def test_filter_panel_before_first_ranking_keeps_the_new_database_columns_on_restart(settings, qapp):  # noqa: F811
    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    prepare_database(settings)
    for first_launch in (True, False):
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
        window = qt.MainWindow(engine, settings)
        try:
            window.timer.stop()
            window.tabs.setCurrentWidget(window.candidates_page)
            window.show()
            qapp.processEvents()
            assert window.candidate_columns == destinations_view.DEFAULT_COLUMNS
            if first_launch:
                assert engine.ui_state(destinations_view.COLUMNS_KEY) is None
                window.filters_button.click()
                assert engine.flush_writes()
            assert window.filters_button.isChecked()
            assert engine.ui_state("candidates_filter") is None
            assert destinations_view.read_columns(engine.ui_state(destinations_view.COLUMNS_KEY)) == (
                destinations_view.DEFAULT_COLUMNS
            )
        finally:
            window.stop_views()
            window.deleteLater()
            engine.stop()


@pytest.mark.parametrize("language", ["fr", "en"])
def test_global_freshness_explains_old_labels_and_unavailable_recomputation(language):
    previous = i18n.capture_interface()
    i18n.install(language)
    try:
        run = {
            "parameters": {market_selection.PARAMETER: "synthetic-old-selection"},
            "generated_at": NOW.isoformat(),
            "candidate_count": 1,
        }
        result = present.ranking_freshness(
            run,
            NOW,
            power=None,
            activities=(),
            methods=(),
            pad=None,
            prose=rank_prose.RankProseContext(i18n.lang(language), "fr", 1),
            selection_stamp=market_selection.Snapshot({}).stamp,
            job_state={"available": False},
        )
        if language == "fr":
            assert "Le prochain recalcul du classement global appliquera ce choix." in result["tip"]
            assert "Ils restent lisibles jusqu'au recalcul du classement global." in result["tip"]
            assert "Le recalcul global est indisponible" in result["tip"]
        else:
            assert "The next global ranking recomputation will apply this selection." in result["tip"]
            assert "It remains readable until the global ranking is recomputed." in result["tip"]
            assert "Global recomputation is unavailable" in result["tip"]
    finally:
        i18n.restore_interface(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("width", [1520, 944], ids=["desktop", "compact"])
def test_scope_controls_remain_visible_and_readable(settings, qapp, monkeypatch, tmp_path, language, width):  # noqa: F811
    previous = i18n.capture_interface()
    i18n.install(language)
    for module in (collector, engine_module, live, qt):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    settings = replace(settings, jobs_enabled=True, offline_mode=True, update_check=False)
    prepare_database(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    _ready((engine, settings, None))
    engine._register_jobs()
    requests = []
    native_request = engine.request

    def record_request(name, **kwargs):
        requests.append(name)
        return native_request(name, **kwargs)

    monkeypatch.setattr(engine, "request", record_request)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.resize(width, 850)
        window.tabs.setCurrentWidget(window.candidates_page)
        window.show()
        qapp.processEvents()
        page = window.candidates_rank_page
        assert window.destinations_empty.view["kind"] == "scheduled"
        assert window.freshness.text() == qt.tr("Recalcul prévu")
        assert window.local_global_status.isHidden() and window.recompute_button.isHidden()
        assert window.grab().save(str(tmp_path / f"scheduled-{language}-{width}.png"))
        # An idle scheduler has a manual command. The first run above was already scheduled.
        engine.scheduler.get("candidates").due_at = None
        window._show_freshness()
        window._show_empty()
        qapp.processEvents()
        help_label = window.ranking_scope_help
        controls = (window.recompute_button, window.local_ranking_button, window.global_ranking_button)
        assert all(control.isVisibleTo(page) for control in controls)
        assert help_label.isVisibleTo(page) and help_label.wordWrap()
        assert help_label.height() >= help_label.heightForWidth(help_label.width())
        rectangles = []
        for control in controls:
            assert control.width() >= control.sizeHint().width()
            rect = QRect(control.mapTo(page, QPoint(0, 0)), control.size())
            assert 0 <= rect.left() and rect.right() < page.width()
            assert not any(rect.intersects(other) for other in rectangles)
            rectangles.append(rect)
        assert help_label.text().endswith(
            "Le nom recherché ne change pas le départ."
            if language == "fr"
            else "The name you search for does not change the starting system."
        )
        assert window.grab().save(str(tmp_path / f"scope-{language}-{width}.png"))
        assert engine.flush_writes()
        assert engine.ui_state("candidates_filter") is None
        assert engine.ui_state("candidates_columns") is None
        assert engine.ranking_job_state()["requested"] is None
        window.recompute_button.setFocus(Qt.FocusReason.OtherFocusReason)
        QTest.keyClick(window.recompute_button, Qt.Key.Key_Space)
        assert requests == ["candidates"]
        assert engine.ranking_job_state()["requested"] == "manuel"
        assert not engine.ranking_job_state()["running"]
        window.distance_filter.setValue(10)
        window.search_filter.setText("Synthetic")
        qapp.processEvents()
        assert engine.reference_info()["name"] == "Kamadhenu"
        window._show_reference(engine.reference_info())
        assert not window.recompute_button.isEnabled()
        QTest.keyClick(window.recompute_button, Qt.Key.Key_Space)
        assert requests == ["candidates"]
        QTest.mouseClick(window.local_ranking_button, Qt.MouseButton.LeftButton)
        assert window._local_mode and window._local_request.radius_ly == 10
        assert window.global_ranking_button.isEnabled()
        qapp.processEvents()
        assert window.grab().save(str(tmp_path / f"scope-{language}-{width}-local.png"))
        job = engine.scheduler.get("candidates")
        before_return = (job.requested, job.due_at, job.inputs_revision)
        QTest.mouseClick(window.global_ranking_button, Qt.MouseButton.LeftButton)
        assert not window._local_mode and requests == ["candidates"]
        assert (job.requested, job.due_at, job.inputs_revision) == before_return
        assert window.distance_filter.value() == 10 and window.search_filter.text() == "Synthetic"
    finally:
        window.stop_views()
        window.deleteLater()
        engine._local_ranking.shutdown()
        engine.stop()
        i18n.restore_interface(previous)
