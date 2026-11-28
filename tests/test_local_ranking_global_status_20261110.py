"""Synthetic tests for separately retained global ranking status."""

import pytest
from PySide6.QtCore import QPoint

from emerit import i18n
from emerit.app import qt
from emerit.app.local_ranking_store import LocalResourceLimit
from tests.test_fit import qapp  # noqa: F401
from tests.test_local_ranking_engine_20261110 import _ready

pytest_plugins = ("tests.test_ship_roles_engine",)


def _window(owner):
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    window.timer.stop()
    window.distance_filter.setValue(10)
    window._show_reference(engine.reference_info())
    return engine, coordinator, window


def test_no_global_admission_is_distinct_from_local_result(owner, qapp):  # noqa: F811
    engine, coordinator, window = _window(owner)
    try:
        assert window._global_admission is None
        window.calculate_local_ranking()
        assert window._local_mode
        assert window.local_global_status.text() == "Classement global — état non encore reçu"
    finally:
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()


def test_unavailable_global_then_local_result_and_job_facts(owner, qapp, monkeypatch):  # noqa: F811
    engine, coordinator, window = _window(owner)
    try:
        window.refresh_candidates()
        assert window._global_admission["state"] == "unavailable"
        assert not window.global_ranking_button.isEnabled()
        assert window.global_ranking_button.toolTip() == "Affiché : classement global"
        admitted = dict(window._global_admission)
        window.calculate_local_ranking()
        assert window._local_mode and window._global_admission == admitted
        assert window.global_ranking_button.isEnabled()
        assert window.global_ranking_button.toolTip() == "Afficher le classement global"
        monkeypatch.setattr(engine, "ranking_job_state", lambda: {"running": True, "last_status": "erreur"})
        window._show_freshness()
        text = window.local_global_status.text()
        assert "dernier état reçu : indisponible" in text
        assert "calcul global en cours" in text
        assert "dernier calcul global en échec" in text
        assert window._global_admission == admitted
        window.show_global_ranking()
        assert not window._local_mode
        assert not window.global_ranking_button.isEnabled()
        assert window.global_ranking_button.toolTip() == "Affiché : classement global"
        assert window.local_ranking_status.text() == "Affiché : classement global"
        assert "dernier état reçu : indisponible" in window.local_global_status.text()
    finally:
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()


def test_error_local_does_not_change_global_admission(owner, qapp, monkeypatch):  # noqa: F811
    engine, coordinator, window = _window(owner)
    try:
        window.refresh_candidates()
        admitted = dict(window._global_admission)
        window.calculate_local_ranking()
        assert window._local_mode
        monkeypatch.setattr(engine, "ranking_job_state", lambda: {})
        window._table_error = "synthetic local read error"
        window._show_freshness()
        assert window._global_admission == admitted
        assert "dernière lecture en échec" not in window.local_global_status.text()
    finally:
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()


def test_retained_global_date_requires_a_real_valid_timestamp(owner, qapp):  # noqa: F811
    _engine, coordinator, window = _window(owner)
    try:
        window._local_scope = object()
        window._global_admission = {
            "state": "dated",
            "snapshot_at": None,
            "read_failed": False,
            "previous_snapshot_at": None,
        }
        window._show_local_global_status({"running": True})
        assert "date de calcul inconnue" in window.local_global_status.text()
        assert "calculé le ?" not in window.local_global_status.text()
        assert "calcul global en cours" in window.local_global_status.text()
        window._global_admission["snapshot_at"] = "2026-09-14T20:00:00+00:00"
        window._show_local_global_status({"running": True})
        assert "dernier résultat reçu : calculé le" in window.local_global_status.text()
        assert "calcul global en cours" in window.local_global_status.text()
    finally:
        window._local_scope = None
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()


def test_local_resource_refusal_preserves_last_global_status(owner, qapp, monkeypatch):  # noqa: F811
    _engine, coordinator, window = _window(owner)
    try:
        window.refresh_candidates()
        admitted = dict(window._global_admission)

        def reject(*_args):
            raise LocalResourceLimit("synthetic")

        monkeypatch.setattr(coordinator, "request", reject)
        window.calculate_local_ranking()
        assert not window._local_mode
        assert window._global_admission == admitted
        assert "dernier état reçu : indisponible" in window.local_global_status.text()
        assert "limite de ressources" in window.local_ranking_status.text()
    finally:
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()


def test_delayed_global_result_cannot_replace_status_during_local(owner, qapp, monkeypatch):  # noqa: F811
    _engine, coordinator, window = _window(owner)
    try:
        window.refresh_candidates()
        old = dict(window._global_admission)
        delayed = []
        original = window._request_view

        def capture(name, compute, apply):
            if name == "table":
                delayed.append(compute())
            else:
                original(name, compute, apply)

        monkeypatch.setattr(window, "_request_view", capture)
        window.refresh_candidates_table(force=True)
        assert len(delayed) == 1 and delayed[0]["local_request"] is None
        monkeypatch.setattr(window, "_request_view", original)
        window.calculate_local_ranking()
        assert window._local_mode
        status = window.local_global_status.text()
        window._apply_table(delayed[0])
        assert window._local_mode
        assert window._global_admission == old
        assert window.local_global_status.text() == status
    finally:
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()


def test_local_payload_without_valid_snapshot_is_refused(owner, qapp):  # noqa: F811
    _engine, coordinator, window = _window(owner)
    try:
        window.calculate_local_ranking()
        assert window._local_mode
        previous_status = window.local_ranking_status.text()
        previous_rows = list(window.visible_rows)
        request = window._local_request
        for page in (
            {},
            {"ranking_state": "local_current", "ranking_snapshot_at": None},
            {"ranking_state": "local_current", "ranking_snapshot_at": "invalid"},
        ):
            window._apply_table({"local_request": request, "page": page})
            assert window.local_ranking_status.text() == previous_status
            assert window.visible_rows == previous_rows
    finally:
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()


def test_local_read_failure_with_empty_page_remains_visible(owner, qapp, monkeypatch):  # noqa: F811
    _engine, coordinator, window = _window(owner)
    try:
        window.refresh_candidates()
        admitted = dict(window._global_admission)
        window.calculate_local_ranking()
        assert window._local_mode

        def reject(*_args, **_kwargs):
            raise ValueError("synthetic private read failure")

        monkeypatch.setattr(coordinator, "page", reject)
        window.refresh_candidates_table(force=True)
        assert "La lecture du classement local a échoué" in window.local_ranking_status.text()
        assert "synthetic private read failure" not in window.local_ranking_status.text()
        assert window._global_admission == admitted
    finally:
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()


@pytest.mark.parametrize("language", ("fr", "en"))
def test_sort_controls_do_not_cover_local_table(owner, qapp, language):  # noqa: F811
    i18n.install(language)
    _engine, coordinator, window = _window(owner)
    try:
        window.resize(1440, 900)
        window.tabs.setCurrentWidget(window.candidates_page)
        window.show()
        qapp.processEvents()
        window.calculate_local_ranking()
        assert window._local_mode and window.visible_rows
        window.on_header_clicked(qt.present.COLUMN_INDEX["system"])
        qapp.processEvents()
        assert window.sort_box.isVisible() and window.candidates_table.isVisible()
        sort_bottom = window.sort_box.mapTo(window, QPoint(0, 0)).y() + window.sort_box.height()
        table_top = window.candidates_table.mapTo(window, QPoint(0, 0)).y()
        assert sort_bottom <= table_top
    finally:
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()
        i18n.install("fr")


@pytest.mark.parametrize("language", ("fr", "en"))
def test_local_snapshot_and_exclusion_are_visibly_separated(owner, qapp, language):  # noqa: F811
    i18n.install(language)
    _engine, coordinator, window = _window(owner)
    try:
        window.distance_filter.setValue(1100)
        window.calculate_local_ranking()
        assert window._local_mode
        text = window.local_ranking_status.text()
        assert ("1 100 AL · Calcul terminé" if language == "fr" else "1,100 LY · Calculation complete") in text
        assert " UTC · " in text
        assert (
            i18n.tr(
                "Capture des données : {0} UTC · évalués : {1} · après filtres : {2} · sur cette page : {3} · "
                "exclus (coordonnées absentes ou invalides) : {4}"
            ).format("14/09/2026 22:00:00" if language == "fr" else "14 Sep 2026 22:00:00", 1, 1, 1, 0)
            in text
        )
    finally:
        window.stop_views()
        window.deleteLater()
        coordinator.shutdown()
        i18n.install("fr")
