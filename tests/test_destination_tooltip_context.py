"""Displayed Destinations rows retain their explanation context across an error."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QColor, QTextDocument
from PySide6.QtWidgets import QApplication, QLabel, QTableWidget

from emerit import i18n, rank_prose, terms
from emerit.app import destinations_qt, destinations_view, present, theme
from emerit.app.qt import MainWindow
from emerit.storage import db
from tests.test_chip_grammar import _contrast
from tests.test_destination_score_context import displayed_destination
from tests.test_destination_score_envelopes import NOW, received_row
from tests.test_rank_prose_consumers import MARKET_STAMP, pending_table_owner, table_owner, table_payload

PROOFS = ("mesuré", "note", "liste")
PROOF_WORDS = {"fr": ("mesuré", "noté", "listé"), "en": ("measured", "noted", "listed")}


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("palette,width", [(theme.LIGHT, 750), (theme.DARK, 1400)], ids=["light-narrow", "dark-wide"])
def test_quote_age_and_source_remain_visible_for_comparable_markets(ui, palette, width, monkeypatch):
    monkeypatch.setattr(theme, "palette", lambda: palette)
    language = i18n.lang(ui)
    dates = [NOW - timedelta(hours=3), NOW - timedelta(days=4), NOW - timedelta(days=58), None]
    donor_date = NOW - timedelta(days=5)
    rows = []
    for index, when in enumerate(dates):
        row = received_row()
        seen = when.isoformat() if when is not None else None
        quote = {
            "station": "Original Port",
            "commodity": "platinum",
            "direct_price": 230000,
            "confirmed_at": seen,
            "sell_price": 275000,
            "source": "spansh",
            "sibling_price": {
                "market_id": 70,
                "station": "Sibling Market",
                "price": 275000,
                "direct_price": 294000,
                "price_decay": {"price": 275000, "seen_price": 294000},
                "seen_price": 230000,
                "seen_at": donor_date.isoformat(),
                "source": "eddn",
            },
        }
        if index != 2:
            quote.pop("sibling_price")
            quote["sell_price"] = quote["direct_price"]
        row.update(
            system_address=100 + index,
            system_name=f"System {index}",
            best_commodity="platinum",
            best_station="Original Port",
            best_price_observed_at=seen,
            best_sell_price=quote["sell_price"],
        )
        row["evidence"].update(quote_age_limits={"fresh_hours": 72, "old_hours": 720}, mining_quote=quote)
        rows.append(row)

    with native_destination(rows, ui, "en") as owner:
        owner.candidates_table.resize(width, 500)
        age = present.COLUMN_INDEX["observed"]
        for index, band in enumerate(("recent", "aging", "old", "unknown")):
            item = owner.candidates_table.item(index, age)
            assert item.foreground().color().name() == theme.quote_age(band)
            assert all(
                _contrast(item.foreground().color(), QColor(bg)) >= 4.5
                for bg in (palette.card, palette.stripe, palette.highlight)
            )
            assert language.tr(present.QUOTE_AGE_LABELS[band]) in item.text()
        item = owner.candidates_table.item(2, age)
        assert all(word in item.toolTip() for word in ("Original Port", "Sibling Market", "Spansh", "EDDN"))
        assert language.num(230000) in item.toolTip() and language.num(275000) in item.toolTip()
        assert language.num(294000) in item.toolTip()
        assert language.date(dates[2]) in item.toolTip() and language.date(donor_date) in item.toolTip()
        assert "≈" + language.num(275000) in owner.candidates_table.item(2, present.COLUMN_INDEX["price"]).text()
        owner.candidate_columns = frozenset({"system", "station"})
        MainWindow._show_candidate_columns(owner)
        station = owner.candidates_table.item(2, present.COLUMN_INDEX["station"])
        assert language.tr("ancien") in station.text()
        assert "Sibling Market" in station.toolTip()
        assert station.foreground().color().name() == theme.quote_age("old")
        owner.candidate_columns = frozenset(present.COLUMN_KEYS)
        MainWindow._show_candidate_columns(owner)
        station = owner.candidates_table.item(2, present.COLUMN_INDEX["station"])
        assert language.tr("ancien") not in station.text()
        later = NOW + timedelta(days=29)
        owner._local_request = None
        owner._local_mode = owner._local_stopping = False
        owner._ranking_display_state = "current"
        context = rank_prose.RankProseContext(language, "en")
        prepared = {
            "cells": [present.candidate_row(row, later, lang=language, terms_code="en") for row in rows],
            "tooltips": [
                present.candidate_tooltips(row, owner.rules, later, lang=language, terms_code="en") for row in rows
            ],
        }
        MainWindow._refresh_local_ages(owner, later, context, prepared=prepared)
        formerly_aging = owner.candidates_table.item(1, age)
        assert language.tr("ancien") in formerly_aging.text()
        assert formerly_aging.foreground().color().name() == theme.quote_age("old")


@pytest.fixture(autouse=True)
def restore_contexts():
    root = Path(__file__).resolve().parents[1]
    assert Path(present.__file__).resolve().is_relative_to(root / "src")
    assert Path(destinations_view.__file__).resolve().is_relative_to(root / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def proof_rows():
    rows = []
    for index, proof in enumerate(PROOFS):
        row = received_row()
        row.update(system_address=100 + index, system_name=f"Opaque System {index}", security="high", distance_ly=0)
        row["evidence"]["overlaps"] = [
            {
                "proof": proof,
                "commodity": "platinum",
                "res_class": "res_high",
                "ring": "Opaque Ring",
                "count": 1,
                "price": 57000,
                "hits": 20,
                "asteroids": 20,
                "ratio": 6.7,
                "list_source": "Opaque Source",
            }
        ]
        row["reasons"] = ["Opaque historical reason"]
        rows.append(row)
    return rows


def native_payload(owner, rows, ui, client, *, receipt=2):
    """A complete admitted table payload, with real local cell and tooltip projections."""
    language = i18n.lang(ui)
    payload = table_payload(owner, prose=rank_prose.RankProseContext(language, client), receipt=receipt)
    payload.update(
        unchanged=False,
        columns=owner.candidate_columns,
        quick=None,
        reference_info=None,
        rows=rows,
        cells=[
            present.candidate_row(row, NOW, visible_columns=owner.candidate_columns, lang=language, terms_code=client)
            for row in rows
        ],
        tooltips=[present.candidate_tooltips(row, owner.rules, NOW, lang=language, terms_code=client) for row in rows],
    )
    return payload


@contextmanager
def native_destination(rows, ui, client):
    """Populate actual widgets and the complete displayed-destination tag before an error."""
    from emerit.rules import load_rules

    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    previous = i18n.current(), terms.current()
    i18n.install(ui)
    terms.install(client)
    owner, _calls = table_owner()
    owner._persisted = {}
    owner.rules = load_rules()
    owner.engine.clock = lambda: NOW
    owner._mining = lambda: True
    owner.candidate_columns = frozenset(present.COLUMN_KEYS)
    owner.visible_rows = []
    owner.table_signature = None
    owner._columns_unsaved = False
    owner._ui_filter = owner._current_filter
    owner._persist = lambda *args: None
    owner._show_reference = lambda value: None
    owner._show_rows_menu = lambda count, *, lower_bound=False: None
    owner._show_unknown_pages = lambda: None
    owner._show_empty = lambda: None
    owner._apply_headers = lambda: None
    owner._fit_candidate_columns = lambda cells: None
    owner._schedule_column_fit = lambda: None
    table = QTableWidget(0, len(present.COLUMN_KEYS))
    panel = destinations_qt.DetailPanel(open_sheet=lambda: None, copy_name=lambda: None, open_menu=lambda widget: None)
    owner.candidates_table, owner.detail_panel = table, panel
    owner.rows_label, owner.table_hint = QLabel(), QLabel()
    owner._selected_candidate = lambda: MainWindow._selected_candidate(owner)
    owner._show_candidate_detail = lambda: MainWindow._show_candidate_detail(owner)
    owner._fill_candidate_columns = lambda columns: MainWindow._fill_candidate_columns(owner, columns)
    try:
        payload = native_payload(owner, rows, ui, client)
        MainWindow._apply_table(owner, payload)
        table.selectRow(0)
        owner._show_candidate_detail()
        assert owner._table_displayed_destination == displayed_destination(owner, payload)
        assert table.rowCount() == len(rows) and len(rows) > 0
        assert table.item(0, present.COLUMN_INDEX["system"]).text()
        assert table.item(0, present.COLUMN_INDEX["score"]).toolTip()
        assert panel.name_label.text() and panel.browser.toPlainText().strip()
        yield owner
    finally:
        for widget in (panel, table, owner.rows_label, owner.table_hint):
            widget.close()
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install(previous[0])
        terms.install(previous[1])


@pytest.mark.parametrize("old_ui,old_client,new_ui,new_client", [("fr", "en", "en", "fr"), ("en", "fr", "fr", "en")])
def test_error_then_visibility_projection_and_native_detail_keep_displayed_context(
    monkeypatch, old_ui, old_client, new_ui, new_client
):
    """Historical identity: D419 clears a crossed-language failure instead of retaining its old rows."""
    rows = proof_rows()
    with native_destination(rows, old_ui, old_client) as owner:
        table, panel = owner.candidates_table, owner.detail_panel
        assert "Opaque historical reason" in panel.browser.toPlainText()
        old_tag = owner._table_displayed_destination
        i18n.install(new_ui)
        terms.install(new_client)
        failure = table_payload(owner, prose=rank_prose.RankProseContext(i18n.lang(new_ui), new_client), receipt=3)
        failure["columns"] = owner.candidate_columns
        failure.pop("page")
        failure["error"] = "Synthetic crossed-language read failure"
        MainWindow._apply_table(owner, failure)
        assert owner._table_admitted_destination != old_tag
        assert owner._ranking_display_state == "unavailable" and owner.visible_rows == []

        def forbidden(*args, **kwargs):
            raise AssertionError("Empty local projection must not request data")

        for name in ("guide", "fresh_candidate", "_read", "_write", "_request_safely", "candidates_page"):
            setattr(owner.engine, name, forbidden)
        monkeypatch.setattr(db, "connect", forbidden)
        monkeypatch.setattr(db, "connect_readonly", forbidden)
        owner._filled_columns.clear()
        for column in range(table.columnCount()):
            table.setColumnHidden(column, True)
        MainWindow._show_candidate_columns(owner)
        owner._show_candidate_detail()
        assert table.rowCount() == 0 and panel.name_label.text() == ""
        assert all(table.item(0, column) is None for column in range(table.columnCount()))
        assert panel.browser.toPlainText().strip() == i18n.lang(new_ui).tr(destinations_view.NO_ROW_WORDS)
        assert "Opaque historical reason" not in panel.browser.toPlainText()
        assert not any(button.isEnabled() for button in (panel.copy_button, panel.open_button, panel.menu_button))


def assert_proof_cells(cells, ui, client):
    index = present.COLUMN_INDEX["overlap"]
    for number, values in enumerate(cells):
        if number == 0:
            assert values[index] == "-"  # historical event counts do not prove distinct asteroids
            continue
        assert f"({PROOF_WORDS[ui][number]})" in values[index]
        assert terms.term("commodity", "platinum", client, short=True) in values[index]
        assert terms.term("site", "res_high", client, short=True) in values[index]


@pytest.mark.parametrize("deferred", [False, True])
@pytest.mark.parametrize("ui,client", [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")])
def test_both_actual_table_projections_render_all_three_proof_words(monkeypatch, deferred, ui, client):
    owner, _calls, _row = pending_table_owner()
    owner.engine.clock = lambda: NOW
    rows = proof_rows()
    original_rows = deepcopy(rows)
    owner._mining = lambda: True
    owner.candidate_columns = frozenset(present.COLUMN_KEYS)
    owner.engine.candidates_page = lambda *args, **kwargs: {
        "market_selection_stamp": MARKET_STAMP,
        "run": {"run_id": 20},
        "rows": rows,
        "ranking_state": "current",
        "ranking_epoch": "current-epoch",
        "ranking_snapshot_at": NOW.isoformat(),
    }
    captured = rank_prose.RankProseContext(i18n.lang(ui), client)
    cells, tips = [], []
    original_row, original_tips = present.candidate_row, present.candidate_tooltips

    def record_row(*args, **kwargs):
        result = original_row(*args, **kwargs)
        cells.append(result)
        return result

    def record_tips(*args, **kwargs):
        result = original_tips(*args, **kwargs)
        tips.append(result)
        return result

    monkeypatch.setattr(present, "candidate_row", record_row)
    monkeypatch.setattr(present, "candidate_tooltips", record_tips)
    i18n.install(("en" if ui == "fr" else "fr") if deferred else ui)
    terms.install(client)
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
        assert payload["projection_pending"] and not cells and not tips
        i18n.install(ui)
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
        assert owner._table_admitted_destination[0] == captured.key
    assert len(cells) == len(tips) == 3
    assert_proof_cells(cells, ui, client)
    for number, row in enumerate(rows):
        legacy_cells = original_row(row, NOW, visible_columns=owner.candidate_columns)
        assert all(cells[number][i] == legacy_cells[i] for i, key in enumerate(present.COLUMN_KEYS) if key != "overlap")
        assert ("merits/h, confidence C" if ui == "en" else "mérites/h, confiance C") in tips[number][
            present.COLUMN_INDEX["score"]
        ]
        overlap_help = tips[number][present.COLUMN_INDEX["overlap"]]
        if number == 0:
            assert not overlap_help or ("measured by you" if ui == "en" else "mesuré par toi") not in overlap_help
    assert rows == original_rows


@pytest.mark.parametrize("old_ui,old_client", [("fr", "en"), ("en", "fr")])
def test_same_context_error_then_visibility_projection_and_native_detail_keep_displayed_context(
    monkeypatch, old_ui, old_client
):
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    i18n.install(old_ui)
    terms.install(old_client)
    rows = proof_rows()
    before = deepcopy(rows)
    owner, _calls = table_owner()
    owner._mining = lambda: True
    owner.candidate_columns = frozenset(present.COLUMN_KEYS)
    owner.visible_rows = rows
    owner._table_score_context = (old_ui, old_client, 1)
    owner.engine.clock = lambda: NOW
    from emerit.rules import load_rules

    owner.rules = load_rules()
    old_lang = i18n.lang(old_ui)
    owner._table_tips = [
        present.candidate_tooltips(row, owner.rules, NOW, lang=old_lang, terms_code=old_client) for row in rows
    ]
    old_rows = owner.visible_rows
    failure = table_payload(owner, prose=rank_prose.RankProseContext(i18n.lang(old_ui), old_client))
    failure["columns"] = owner.candidate_columns
    owner._table_displayed_destination = displayed_destination(owner, failure)
    failure.pop("page")
    failure["error"] = "Synthetic same-context failure"
    MainWindow._apply_table(owner, failure)
    assert owner._table_admitted_destination == owner._table_displayed_destination
    assert owner._ranking_display_state == "dated"
    assert owner.visible_rows is old_rows and owner._table_score_context == (old_ui, old_client, 1)
    table = QTableWidget(3, len(present.COLUMN_KEYS))
    panel = destinations_qt.DetailPanel(open_sheet=lambda: None, copy_name=lambda: None, open_menu=lambda _widget: None)
    owner.candidates_table, owner.detail_panel = table, panel
    owner._filled_columns, owner._table_tints = set(), {}
    owner._schedule_column_fit = lambda: None
    owner._fill_candidate_columns = lambda columns: MainWindow._fill_candidate_columns(owner, columns)
    owner._selected_candidate = lambda: MainWindow._selected_candidate(owner)
    for column in range(table.columnCount()):
        table.setColumnHidden(column, True)

    def forbidden(*args, **kwargs):
        raise AssertionError("Local projection/detail must not request a reader, guide, SQL or worker")

    for name in ("guide", "fresh_candidate", "_read", "_write", "_request_safely", "candidates_page"):
        setattr(owner.engine, name, forbidden)
    monkeypatch.setattr(db, "connect", forbidden)
    monkeypatch.setattr(db, "connect_readonly", forbidden)
    try:
        MainWindow._show_candidate_columns(owner)
        assert_proof_cells(owner._table_cells, old_ui, old_client)
        for number, row in enumerate(rows):
            legacy = present.candidate_row(row, NOW, visible_columns=owner.candidate_columns)
            assert all(
                owner._table_cells[number][i] == legacy[i]
                for i, key in enumerate(present.COLUMN_KEYS)
                if key != "overlap"
            )
            assert (
                table.item(number, present.COLUMN_INDEX["overlap"]).text()
                == owner._table_cells[number][present.COLUMN_INDEX["overlap"]]
            )
            table.selectRow(number)
            MainWindow._show_candidate_detail(owner)
            plain = " ".join(panel.browser.toPlainText().split())
            expected = destinations_view.candidate_detail(row, owner.rules, NOW, lang=old_lang, terms_code=old_client)
            assert expected.facts == tuple(present.system_facts(row, lang=old_lang, terms_code=old_client))
            assert old_lang.tr("Sécurité : {0}").format(terms.term("security", "high", old_client)) in plain
            assert old_lang.tr("{0} AL de la référence").format("0") in plain
            if number:
                assert f"({PROOF_WORDS[old_ui][number]})" in plain
            else:
                assert f"({PROOF_WORDS[old_ui][number]})" not in plain
            for group in expected.groups:
                assert group.title in plain
                for line in group.lines:
                    assert line.label in plain
                for paragraph in (*group.checks, *group.notes):
                    assert " ".join(paragraph.split()) in plain
            expected_document = QTextDocument()
            expected_document.setHtml(destinations_view.detail_html(expected))
            assert plain == " ".join(expected_document.toPlainText().split())
            assert ("merits/h, confidence C" if old_ui == "en" else "mérites/h, confiance C") in plain
            assert ("merits/h, confidence C" if old_ui == "fr" else "mérites/h, confiance C") not in plain
            assert "Opaque historical reason" in plain
        assert owner.visible_rows is old_rows and rows == before
        assert owner._table_score_context == (old_ui, old_client, 1)
    finally:
        panel.close()
        table.close()
        panel.deleteLater()
        table.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


@pytest.mark.parametrize(
    "old_ui,new_ui,change",
    [("fr", "en", "language"), ("en", "fr", "language"), ("fr", "fr", "epoch"), ("en", "en", "epoch")],
)
def test_new_context_error_clears_native_table_and_detail(old_ui, new_ui, change):
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    i18n.install(old_ui)
    terms.install(old_ui)
    owner, _calls = table_owner()
    owner.engine.clock = lambda: NOW
    owner._mining = lambda: True
    owner.candidate_columns = frozenset(present.COLUMN_KEYS)
    owner.visible_rows = proof_rows()
    owner._table_score_context = (old_ui, old_ui, 1)
    from emerit.rules import load_rules

    owner.rules = load_rules()
    old_payload = table_payload(owner, prose=rank_prose.RankProseContext(i18n.lang(old_ui), old_ui))
    old_payload["columns"] = owner.candidate_columns
    if change == "epoch":
        old_payload["ranking_epoch"] = "old-epoch"
    owner._table_displayed_destination = displayed_destination(owner, old_payload)
    table = QTableWidget(len(owner.visible_rows), len(present.COLUMN_KEYS))
    panel = destinations_qt.DetailPanel(open_sheet=lambda: None, copy_name=lambda: None, open_menu=lambda _widget: None)
    rows_label, hint = QLabel(), QLabel()
    owner.candidates_table, owner.detail_panel = table, panel
    owner.rows_label, owner.table_hint = rows_label, hint
    owner._show_rows_menu = lambda count, *, lower_bound=False: None
    owner._show_unknown_pages = lambda: None
    owner._show_empty = lambda: None
    owner._selected_candidate = lambda: MainWindow._selected_candidate(owner)
    owner._show_candidate_detail = lambda: MainWindow._show_candidate_detail(owner)
    table.selectRow(0)
    owner._show_candidate_detail()
    assert panel.name_label.text() == "Opaque System 0"
    assert "Opaque historical reason" in panel.browser.toPlainText()
    try:
        i18n.install(new_ui)
        terms.install(new_ui)
        failure = table_payload(owner, prose=rank_prose.RankProseContext(i18n.lang(new_ui), new_ui))
        failure["columns"] = owner.candidate_columns
        failure.pop("page")
        failure["error"] = "Synthetic failure after context changed"
        MainWindow._apply_table(owner, failure)
        assert owner._ranking_display_state == "unavailable" and owner.visible_rows == []
        assert table.rowCount() == 0 and panel.name_label.text() == ""
        assert panel.browser.toPlainText().strip() == i18n.lang(new_ui).tr(destinations_view.NO_ROW_WORDS)
        assert not any(button.isEnabled() for button in (panel.copy_button, panel.open_button, panel.menu_button))
    finally:
        for widget in (panel, table, rows_label, hint):
            widget.close()
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
