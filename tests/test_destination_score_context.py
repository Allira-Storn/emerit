# SPDX-License-Identifier: GPL-3.0-or-later
"""Score display contexts follow displayed rows across deferred projection and errors."""

from types import SimpleNamespace

import pytest

from emerit import i18n, rank_prose, terms
from emerit.app import present
from emerit.app.qt import MainWindow
from tests.test_destination_score_envelopes import NOW, received_row
from tests.test_rank_prose_consumers import MARKET_STAMP, pending_table_owner, table_owner, table_payload


@pytest.fixture(autouse=True)
def restore_languages():
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


@pytest.mark.parametrize("deferred", [False, True])
def test_both_table_projections_render_score_in_the_captured_context(monkeypatch, deferred):
    i18n.install("en")
    terms.install("fr")
    owner, _calls, row = pending_table_owner()
    row.clear()
    row.update(received_row())
    old_candidates_page = owner.engine.candidates_page
    owner.engine.candidates_page = lambda *args, **kwargs: {
        **old_candidates_page(*args, **kwargs),
        "ranking_snapshot_at": NOW.isoformat(),
    }
    captured = rank_prose.RankProseContext(i18n.lang("en"), "fr")
    rendered = []
    original = present.candidate_tooltips

    def observe(*args, **kwargs):
        result = original(*args, **kwargs)
        rendered.append(result[present.COLUMN_INDEX["score"]])
        return result

    monkeypatch.setattr(present, "candidate_tooltips", observe)
    payload = MainWindow._compute_table(
        owner,
        owner._current_filter(),
        owner.sort_spec,
        50,
        False,
        owner.candidate_columns,
        prose=captured if deferred else None,
        receipt=2,
    )
    if deferred:
        assert not rendered and payload["projection_pending"]
        # The matching signature stops before widget population, after the real UI projection.
        owner.table_signature = (
            (20, None),
            payload["encoded_filter"],
            present.encode_sort(owner.sort_spec),
            50,
            0,
            None,
            "Synthetic",
            MARKET_STAMP,
            owner.candidate_columns,
            captured.key,
            owner.engine.role_context_stamp(),
            "current-epoch",
            "current",
            NOW.isoformat(),
            None,
            None,
        )
        MainWindow._apply_table(owner, payload)
    assert len(rendered) == 1
    assert "merits/h, confidence C" in rendered[0]
    assert "Fixed measurement" in rendered[0]
    assert "unmeasured composition" not in rendered[0]


@pytest.mark.parametrize(("old_ui", "new_ui"), [("fr", "en"), ("en", "fr")])
def test_new_language_error_keeps_the_score_context_of_visible_rows(old_ui, new_ui):
    """Historical identity: D419 clears the old score, then admits only a successful new-language result."""
    from tests.test_destination_tooltip_context import native_destination, native_payload

    old_row = received_row()
    old_row["system_name"] = "Old score system"
    with native_destination([old_row], old_ui, old_ui) as owner:
        assert owner.detail_panel.name_label.text() == "Old score system"
        i18n.install(new_ui)
        terms.install(new_ui)
        failure = table_payload(owner, prose=rank_prose.RankProseContext(i18n.lang(new_ui), new_ui), receipt=3)
        failure["columns"] = owner.candidate_columns
        failure.pop("page")
        failure["error"] = "Synthetic new-language failure"
        MainWindow._apply_table(owner, failure)
        assert owner.visible_rows == [] and owner._ranking_display_state == "unavailable"
        assert owner.candidates_table.rowCount() == 0 and owner.detail_panel.name_label.text() == ""
        fresh = received_row()
        fresh["system_name"] = "New score system"
        success = native_payload(owner, [fresh], new_ui, new_ui, receipt=4)
        MainWindow._apply_table(owner, success)
        owner.candidates_table.selectRow(0)
        owner._show_candidate_detail()
        assert owner._ranking_display_state == "current"
        assert owner._table_displayed_destination == displayed_destination(owner, success)
        assert owner._table_score_context == (new_ui, new_ui, 1)
        assert owner.detail_panel.name_label.text() == "New score system"
        expected = "merits/h, confidence C" if new_ui == "en" else "mérites/h, confiance C"
        wrong = "mérites/h, confiance C" if new_ui == "en" else "merits/h, confidence C"
        tip = owner.candidates_table.item(0, present.COLUMN_INDEX["score"]).toolTip()
        text = owner.detail_panel.browser.toPlainText()
        assert expected in tip and expected in text and wrong not in tip and wrong not in text
        assert "Old score system" not in text


def displayed_destination(owner, payload):
    """The complete context of the rows actually displayed by the window."""
    return (
        payload["prose_context"].key,
        payload["encoded_filter"],
        present.encode_sort(payload["sort"]),
        payload["limit"],
        payload["reference"],
        payload["market_selection_stamp"],
        payload["columns"],
        payload["ship_role_context_stamp"],
        payload["ranking_epoch"],
        None,
        0,
        None,
    )


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_same_context_error_keeps_displayed_rows_as_dated(ui):
    i18n.install(ui)
    terms.install(ui)
    owner, _calls = table_owner()
    row = received_row()
    owner.visible_rows = [row]
    owner._table_score_context = (ui, ui, 1)
    owner._ranking_snapshot_at = NOW.isoformat()
    previous_rows = owner.visible_rows
    failure = table_payload(owner, prose=rank_prose.RankProseContext(i18n.lang(ui), ui))
    owner._table_displayed_destination = displayed_destination(owner, failure)
    failure.pop("page")
    failure["error"] = "Synthetic read failure in the same context"
    MainWindow._apply_table(owner, failure)
    assert owner._table_admitted_destination == owner._table_displayed_destination
    assert owner.visible_rows is previous_rows
    assert owner._ranking_display_state == "dated" and owner._ranking_snapshot_at == NOW.isoformat()
    assert owner._table_quick is None and owner._table_score_context == (ui, ui, 1)
    painted = []
    owner._selected_candidate = lambda: row
    owner.detail_panel = SimpleNamespace(folded=False, show_detail=lambda *args: painted.append(args))
    owner.engine.clock = lambda: NOW
    from emerit.rules import load_rules

    owner.rules = load_rules()
    MainWindow._show_candidate_detail(owner)
    assert len(painted) == 1
    html_text = painted[0][1]
    assert ("mérites/h, confiance C" if ui == "fr" else "merits/h, confidence C") in html_text
    assert ("merits/h, confidence C" if ui == "fr" else "mérites/h, confiance C") not in html_text


@pytest.mark.parametrize(
    "old_ui,new_ui,change",
    [("fr", "en", "language"), ("en", "fr", "language"), ("fr", "fr", "epoch"), ("en", "en", "epoch")],
)
def test_error_in_other_context_removes_rows_and_detail(old_ui, new_ui, change):
    i18n.install(old_ui)
    terms.install(old_ui)
    owner, _calls = table_owner()
    owner.visible_rows = [received_row()]
    owner._table_score_context = (old_ui, old_ui, 1)
    previous = table_payload(owner, prose=rank_prose.RankProseContext(i18n.lang(old_ui), old_ui))
    if change == "epoch":
        previous["ranking_epoch"] = "old-epoch"
    owner._table_displayed_destination = displayed_destination(owner, previous)
    owner._ranking_snapshot_at = NOW.isoformat()
    cleared = []
    owner.candidates_table = SimpleNamespace(setRowCount=lambda count: cleared.append(("rows", count)))
    owner.rows_label = SimpleNamespace(setText=lambda text: cleared.append(("footer", text)))
    owner.table_hint = SimpleNamespace(setText=lambda text: cleared.append(("hint", text)))
    owner._show_rows_menu = lambda count, *, lower_bound=False: cleared.append(("menu", count))
    owner._show_unknown_pages = lambda: cleared.append(("menu", "unknown"))
    owner._show_candidate_detail = lambda: cleared.append(("detail", list(owner.visible_rows)))
    owner._show_empty = lambda: cleared.append(("empty", owner._empty_inputs["ranking_state"]))
    i18n.install(new_ui)
    terms.install(new_ui)
    failure = table_payload(owner, prose=rank_prose.RankProseContext(i18n.lang(new_ui), new_ui))
    failure.pop("page")
    failure["error"] = "Synthetic read failure in the new context"
    MainWindow._apply_table(owner, failure)
    assert owner._table_admitted_destination != owner._table_displayed_destination
    assert owner.visible_rows == [] and owner._ranking_display_state == "unavailable"
    assert owner._ranking_snapshot_at is None and owner._last_run is None and owner._table_quick is None
    assert ("rows", 0) in cleared and ("detail", []) in cleared and ("empty", "unavailable") in cleared
