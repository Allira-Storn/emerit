# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Sale projection transfers canonical station facts without changing quotes or evaluation."""

from __future__ import annotations

import copy
import pickle
import warnings
from dataclasses import asdict, replace
from typing import Any

import pytest
from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel, QTextBrowser, QToolTip

from emerit import i18n, sheet, terms
from emerit.app import markets_view, present
from emerit.i18n import ntr, tr
from tests.test_candidates import NOW as GUIDE_NOW
from tests.test_here_screen import window as window  # noqa: F401
from tests.test_markets_location import NOW, data
from tests.test_markets_location import panel as panel  # noqa: F401


@pytest.fixture(autouse=True)
def fixed_sheet_clock(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if "window" not in request.fixturenames:
        return
    from emerit.app.engine import AppEngine
    from emerit.app.live import LiveTracker

    initialize, snapshot = AppEngine.__init__, LiveTracker.snapshot

    def start(self: Any, settings: Any, **kwargs: Any) -> None:
        kwargs.setdefault("clock", lambda: GUIDE_NOW)
        initialize(self, settings, **kwargs)

    monkeypatch.setattr(AppEngine, "__init__", start)
    monkeypatch.setattr(LiveTracker, "snapshot", lambda self, now=None: snapshot(self, now or GUIDE_NOW))


def activate_offscreen(window: Any) -> None:
    """Supply only the activation normally delivered by the absent offscreen window manager."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        QApplication.setActiveWindow(window)


def selling_document(mode: str = "normal", *, profile_pad: str | None = "L") -> sheet.Document:
    option = {
        "commodity": "platinum",
        "station": "Retained <A & B>",
        "market_id": 1,
        "sell_price": 152800,
        "demand": 1,
        "pad": "L",
        "method": "laser",
        "observed_at": "2026-10-07T11:00:00Z",
        "source": "eddn",
        "usable": True,
        "merits_per_ton": 140,
    }
    higher = dict(option, station="Higher", sell_price=180000, merits_per_ton=160)
    evidence: dict[str, Any] = {
        "alternatives": [option, higher],
        "mining_basket_receipt": {
            "version": 1,
            "branch": "single_price",
            "state": "not_historical",
            "source_address": 1,
            "summary_scope": "commodity",
            "selected": option,
            "score_merits_per_ton": 140,
            "score_merits_per_hour": None,
        },
        "mining_methods": ["laser"],
        "stations": [
            {
                "station_name": "Retained <A & B>",
                "station_type": "CraterPort",
                "max_pad": "L",
                "dist_from_star_ls": 480,
                "body_name": "Synthetic 3 a",
                "economy": "Industrial",
                "controlling_faction": "Faction <C & D>",
                "faction_active": '["Boom", "Expansion"]',
                "faction_observed_at": "2026-10-07T10:00:00Z",
                "faction_state": "Boom",
                "faction_state_at": "2026-10-07T10:00:00Z",
                "status": "Operational",
            }
        ],
    }
    if mode == "acquisition":
        evidence["acquisition_source"] = {"system_name": "Support", "system_address": 99}
    elif mode == "no-station":
        evidence["stations"] = []
    candidate: dict[str, Any] = {
        "best_commodity": "platinum",
        "best_station": option["station"],
        "best_sell_price": option["sell_price"],
        "evidence": evidence,
        "merit_score": {"penalty": {"value": 0.5}},
        "penalties_apply": True,
    }
    if mode == "excluded":
        candidate["status"] = "exclu"
    elif mode == "blocked":
        candidate["activity_scores"] = [{"key": "sell_mined_resources", "blocked": "carrier"}]
    elif mode == "no-order":
        candidate.update(best_commodity=None, best_station=None)
        evidence["alternatives"] = []
    buyers = [
        dict(
            o,
            presence=[{"kind": "hotspot", "ring": "Synthetic 2 A Ring", "methods": ["laser"]}],
            methods=["laser"],
            tier=1,
        )
        for o in evidence["alternatives"]
    ]
    for index, commodity in enumerate(
        ("cobalt", "coltan", "uranium", "lithium", "bertrandite", "indite", "gallite", "gold", "silver")
    ):
        buyers.append(
            dict(
                option,
                commodity=commodity,
                station=f"Extra {index}",
                sell_price=10000 - index,
                presence=[{"kind": "prior", "classes": ["metallic"], "methods": ["laser"]}],
                methods=["laser"],
                tier=3,
            )
        )
    source = {
        "pad": profile_pad,
        "buyers": buyers,
        "market_selection": {"ids": [77], "names": ["Excluded"], "unknown_count": 0},
    }
    if mode == "no-order":
        source["buyers"] = []
    return sheet.Document("Synthetic", "", [], [sheet._selling_section(source, candidate, evidence, "Synthetic", NOW)])


def selling_table(document: sheet.Document) -> sheet.Table:
    return next(p for k, p in document.sections[0].blocks if k == "table")


@pytest.mark.parametrize("mode", ["normal", "acquisition", "excluded", "blocked"])
def test_gui_sale_keeps_evaluation_reason_overflow_and_four_original_columns(mode: str) -> None:
    document = selling_document(mode)
    if mode in ("normal", "acquisition"):
        selling_table(document).annotations = (
            sheet.BlockText("Synthetic received annotation", "synthetic_annotation"),
        )
    original = copy.deepcopy(document)
    canonical_text, canonical_html = sheet.render_text(document), sheet.render_html_doc(document)
    reference = sheet.FacetReference(42, 1, tr(present.SELLING_MARKETS_LINK))
    projected = present.here_facets({"sheet": document}, selling_reference=reference)["mining"]
    section = projected.sections[0]
    table = selling_table(projected)
    source = selling_table(document)
    assert source.key == table.key == "selling_commodities"
    assert table.columns == source.columns[:4] and table.rows == [row[:4] for row in source.rows]
    assert table.numeric == {1} and table.strong == set() and table.highlight == source.highlight
    assert len(table.rows) == len(source.rows) == 8
    assert section.blocks[0][1].key == "selling_retained"
    assert section.blocks[1][1].key == "selling_restriction"
    retained = sheet.plain(section.blocks[0][1])
    assert sheet._num(152800) in retained and "Retained <A & B>" in retained and "demande" not in retained
    assert any("demande 1" in str(row[4]) or "1 t" in str(row[5]) for row in source.rows)
    if mode in ("normal", "acquisition"):
        assert source.rows[0][1] == "70" and "≈ 70 mérites/t" in retained
        assert len(source.annotations) == 1 and source.annotations[0].key == "synthetic_annotation"
        assert ("note", source.annotations[0]) in section.blocks
        assert section.blocks.index(("note", source.annotations[0])) < section.blocks.index(("facet", reference))
        assert "Higher" in source.rows[0][5] and "180" in source.rows[0][5]
    else:
        assert source.rows[0][1] == "-" and "aucun mérite compté" in retained
        assert source.annotations == ()
    overflow = next(p for k, p in document.sections[0].blocks if k == "note" and str(p).startswith("Aussi présents"))
    assert ("note", overflow) in section.blocks and "cr/t" in overflow
    assert not any(isinstance(p, sheet.BlockText) and p.key == "stations" for _k, p in section.blocks)
    assert len(source.columns) == 6 and document == original
    assert sheet.render_text(document) == canonical_text and sheet.render_html_doc(document) == canonical_html
    assert present.here_facets({"sheet": document})["mining"].sections[0] == original.sections[0]
    table.rows[0][1] = "changed only in the projection"
    assert document == original


def test_station_receipt_distinguishes_explicit_gap_before_filtering_and_unknown_legacy_prose() -> None:
    present_doc = selling_document()
    details = present.station_details(present_doc)
    assert details.state == "present" and details.block.key == "stations"
    assert "CraterPort" in details.block and "pad L" in details.block and "480" in details.block
    assert "Faction <C & D>" in details.block and terms.term("bgs_state", "Boom") in sheet.plain(details.block)
    for blocks in ([("p", sheet.NO_STATION)], [("note", sheet.BlockText("renamed facts", "stations"))]):
        document = sheet.Document("Unknown", "", [], [sheet.Section("renamed", blocks, key="selling")])
        received = present.station_details(document)
        assert received.state == ("absent" if isinstance(blocks[0][1], sheet.Gap) else "present")
        assert received.block is not blocks[0][1] and type(received.block) is type(blocks[0][1])
        filtered = present.here_documents(document, None, {})["sheet"]
        if received.state == "absent":
            assert present.station_details(filtered).state == "unavailable"
    for document in (
        None,
        sheet.Document("Old", "", [], [sheet.Section("Où vendre", [("note", str(details.block))], key="selling")]),
    ):
        assert present.station_details(document).state == "unavailable"
    legacy = sheet.Section(
        "Changed title",
        [
            ("note", "Stations du système : legacy prose"),
            ("table", sheet.Table(("a", "b", "c", "d", "e", "f"), [["1"] * 6])),
        ],
        key="selling",
    )
    projected = present.here_facets(
        {"sheet": sheet.Document("Old", "", [], [legacy])}, selling_reference=sheet.FacetReference(42, 1, "Quotes")
    )["mining"]
    assert ("note", "Stations du système : legacy prose") in projected.sections[0].blocks
    assert len(selling_table(projected).columns) == 6
    table = selling_table(present_doc)
    table.annotations = (sheet.BlockText("Synthetic received annotation", "synthetic_annotation"),)
    assert copy.deepcopy(table).annotations == table.annotations
    assert asdict(table)["annotations"][0].key == "synthetic_annotation"
    stripped = copy.deepcopy(present_doc)
    selling_table(stripped).annotations = ()
    assert sheet.render_text(stripped) == sheet.render_text(present_doc)
    assert sheet.render_html_doc(stripped) == sheet.render_html_doc(present_doc)


def test_typed_reference_escapes_labels_and_preserves_section_anchors() -> None:
    reference = sheet.FacetReference(36_028_798_018_963_969, 12, "Quotes <A & B>")
    doc = sheet.Document("Synthetic", "", [], [sheet.Section("Sale", [("facet", reference)], key="selling")])
    html = sheet.render_html_doc(doc)
    assert 'name="selling"' in html and "text-decoration:underline" in html
    assert "Quotes &lt;A &amp; B&gt;" in html and "address=36028798018963969&amp;generation=12" in html
    assert "Quotes <A & B>" in sheet.render_text(doc)
    with pytest.raises(ValueError):
        sheet.FacetReference(42, 1, "Bad", facet="ground")  # type: ignore[arg-type]


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("profile_pad", ["M", "L", None])
@pytest.mark.parametrize("mode", ["normal", "excluded", "blocked", "no-order", "no-station"])
def test_evaluation_pad_and_carrier_scope_stay_with_sale_under_original_station_conditions(
    language: str, profile_pad: str | None, mode: str
) -> None:
    i18n.install(language)
    terms.install(language)
    try:
        document = selling_document(mode, profile_pad=profile_pad)
        original = copy.deepcopy(document)
        section = document.sections[0]
        station = next(
            payload
            for _kind, payload in section.blocks
            if isinstance(payload, sheet.BlockText) and payload.key == "stations"
        )
        original = copy.deepcopy(document)
        reference = sheet.FacetReference(42, 1, tr(present.SELLING_MARKETS_LINK))
        projected = present.here_facets({"sheet": document}, selling_reference=reference)["mining"]
        blocks = projected.sections[0].blocks
        annotations = {payload.key: payload for _kind, payload in blocks if isinstance(payload, sheet.BlockText)}
        if mode == "no-station":
            assert "selling_profile_pad" not in annotations and "selling_carrier_scope" not in annotations
        else:
            assert ("selling_profile_pad" in annotations) == (profile_pad is not None)
            if profile_pad is not None:
                assert annotations["selling_profile_pad"] == tr("Pad de ton vaisseau : {0} (ton profil).").format(
                    profile_pad
                )
            assert annotations["selling_carrier_scope"] == tr("Les carriers n'entrent pas dans le calcul des mérites.")
            for key in ("selling_profile_pad", "selling_carrier_scope"):
                if key in annotations:
                    assert blocks.index(("note", annotations[key])) < blocks.index(("facet", reference))
            for copied in (
                copy.deepcopy(station),
                pickle.loads(pickle.dumps(station)),
                present.station_details(document).block,
            ):
                assert copied.annotations == station.annotations
                assert all(
                    left is not right for left, right in zip(copied.annotations, station.annotations, strict=True)
                )
                source_key = station.annotations[0].key
                copied.annotations[0].key = "changed only in the copy"
                assert station.annotations[0].key == source_key
        if mode == "no-order":
            assert not any(kind == "table" for kind, _payload in blocks)
        if mode == "no-station":
            for copied in (
                copy.deepcopy(station),
                pickle.loads(pickle.dumps(station)),
                present.station_details(document).block,
            ):
                assert type(copied) is sheet.Gap and copied.annotations == () and copied.key == "stations"
        assert document == original
        assert sheet.render_text(document) == sheet.render_text(original)
        assert sheet.render_html_doc(document) == sheet.render_html_doc(original)
    finally:
        i18n.install("fr")
        terms.install("fr")


def receive(found: Any, block: sheet.BlockText | None = None, *, address: int = 42, generation: int = 1) -> Any:
    details = present.StationDetails("present", block or present.station_details(selling_document()).block)
    assert found.receive_stations(address, "Synthetic <A & B> " + "long " * 12, generation, details)
    QApplication.processEvents()
    return details


def test_station_command_is_same_flow_item_nonmodal_copiable_frozen_and_keyboard_accessible(panel: Any) -> None:
    main, found, _language, _mode = panel
    before = found.head.count()
    selection = found.excluded
    receive(found)
    summary = found._stations_summary
    assert summary is found.head.itemAt(0).widget() and found.head.count() == before
    assert not summary.isCheckable() and not summary.isChecked()
    assert summary.property("market_id") is None and summary.property("selection_role") == "stations"
    assert summary.text() == ntr(*markets_view.STATIONS_SUMMARY, 3).format(3)
    summary.setFocus()
    QTest.keyClick(summary, Qt.Key.Key_Space)
    QApplication.processEvents()
    dialog = found._stations_dialog
    browser = dialog.findChild(QTextBrowser)
    text = browser.toPlainText()
    assert dialog.isVisible() and not dialog.isModal() and "<A & B>" in dialog.windowTitle()
    assert "CraterPort" in text and "Faction <C & D>" in text and terms.term("bgs_state", "Expansion") in text
    browser.selectAll()
    QTest.keyClick(browser, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QApplication.clipboard().text() == text
    receive(found, sheet.BlockText("New station facts", "stations"), generation=2)
    assert browser.toPlainText() == text and found._stations_dialog is dialog
    QTest.keyClick(browser, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert found._stations_dialog is None and main.focusWidget() is found._stations_summary
    activate_offscreen(main)
    assert found._stations_summary.hasFocus() and found.excluded == selection
    QTest.keyClick(found._stations_summary, Qt.Key.Key_Tab)
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Backtab)
    assert found._stations_summary.hasFocus()
    QTest.keyClick(found._stations_summary, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert found._stations_dialog is not None
    close = found._stations_dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
    QTest.mouseClick(close, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert main.focusWidget() is found._stations_summary
    activate_offscreen(main)
    assert found._stations_dialog is None and found._stations_summary.hasFocus()


def test_station_states_and_market_counter_do_not_invent_missing_quotes_from_carrier_filter(panel: Any) -> None:
    _main, found, _language, _mode = panel
    found.data = {**data(), "markets": [], "listings": []}
    found._show_head()
    assert isinstance(found.head.itemAt(0).widget(), QLabel) and found._stations_summary is None
    assert not found.receive_stations(42, "Synthetic", 1, present.StationDetails("unavailable"))
    assert found.receive_stations(42, "Synthetic", 1, present.StationDetails("absent", sheet.NO_STATION))
    summary = found._stations_summary
    assert summary.text() == tr(markets_view.STATIONS_NO_QUOTES)
    assert summary.toolTip() == tr(markets_view.NO_MARKET_WORDS)
    QTest.mouseClick(summary, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    text = found._stations_dialog.findChild(QTextBrowser).toPlainText()
    assert tr(markets_view.NO_MARKET_WORDS) in text and str(sheet.NO_STATION) in text
    found._close_stations()
    carrier = replace(data()["markets"][0], carrier=True)
    found.data = {**data(), "markets": [carrier]}
    found.set_carriers(False)
    found._show_head()
    assert found._stations_summary.text() == ntr(*markets_view.STATIONS_SUMMARY, 0).format(0)
    found.set_carriers(True)
    assert found._stations_summary.text() == ntr(*markets_view.STATIONS_SUMMARY, 1).format(1)
    found.clear_station_details()
    assert found._stations_summary is None and isinstance(found.head.itemAt(0).widget(), QLabel)


def test_received_stations_wait_for_matching_first_open_and_survive_reflow_but_close_on_navigation(panel: Any) -> None:
    main, found, _language, _mode = panel
    receive(found)
    old = found._stations_summary
    old.click()
    QApplication.processEvents()
    dialog = found._stations_dialog
    receive(found, sheet.BlockText("B station facts", "stations"), address=43, generation=2)
    from shiboken6 import isValid

    assert found._stations_dialog is None and (not isValid(dialog) or not dialog.isVisible())
    old.click()
    assert found._stations_dialog is None
    main._hurry_view = lambda _name: None
    main.engine.markets_around = lambda *_args, **_kwargs: None
    original_here = main.engine.markets_here
    main.engine.markets_here = lambda address, _name: {
        **original_here(),
        "address": address,
        "market_selection": {**original_here()["market_selection"], "system_address": address},
    }
    found.show_system(43, "B")
    QApplication.processEvents()
    assert found._station_context.address == 43 and found._stations_summary is not None
    activate_offscreen(main)
    found._stations_summary.setFocus()
    found.old_open = not found.old_open
    found._show_head()
    QApplication.processEvents()
    assert found._stations_summary.hasFocus()
    found.set_side("all")
    found.radius = 100
    found._render()
    assert found._station_context.address == 43 and found._stations_summary.hasFocus()
    found._stations_summary.click()
    QApplication.processEvents()
    context = found._station_context
    assert not found.receive_stations(43, "B", 1, present.StationDetails("absent", context.details.block))
    assert found._station_context is context
    found.show_waiting("A")
    assert found._station_context is None and found._stations_dialog is None
    receive(found, sheet.BlockText("A station facts", "stations"), generation=3)
    assert found.address is None and found._stations_summary is None
    found.show_system(42, "A")
    QApplication.processEvents()
    assert found._stations_summary is not None and found._station_context.address == 42


@pytest.mark.parametrize("language", ["fr", "en"])
def test_document_link_stays_in_same_sheet_with_received_before_open_and_rejects_loading_aba(
    window: Any, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:  # noqa: F811
    i18n.install(language)
    terms.install(language)
    window.timer.stop()
    window.engine.live.feed_events(
        [
            {
                "timestamp": GUIDE_NOW.isoformat(),
                "event": "Location",
                "StarSystem": "Twin",
                "SystemAddress": 1700,
                "Docked": False,
            }
        ]
    )
    window.resize(944, 800)
    window.show()
    QTest.mouseMove(window, QPoint(1, 1))
    QToolTip.hideText()
    window.activateWindow()
    QApplication.processEvents()
    window.here._local_guide_address = 1700
    window.tabs.setCurrentWidget(window.here)
    window.here.show_facet("mining", quiet=True)
    window.here.refresh_guide()
    sheets = [window.here]
    window.open_system(1700, "Twin", facet="mining", allow_enrichment=False)
    sheets.append(window.consulted)
    assert window.pins.pin(1700, "Twin", "mining")
    for owner in sheets:
        window.tabs.setCurrentWidget(owner)
        owner.show_facet("mining")
        QToolTip.hideText()
        window.activateWindow()
        QApplication.processEvents()
        panel = owner.markets_panel
        for _ in range(200):
            reference = owner._facet_reference
            if reference is not None and panel.has_station_details(reference):
                break
            QTest.qWait(10)
        reference = owner._facet_reference
        assert reference is not None and panel.has_station_details(reference)
        assert panel.address is None
        history = list(window.history)
        calls: list[Any] = []
        with monkeypatch.context() as guarded:
            guarded.setattr(window, "open_system", lambda *_args, captured=calls, **_kwargs: captured.append("open"))
            browser = owner.facet_texts["mining"]
            browser.setFocus()
            # QTextBrowser's native Tab selects its first link; advance past the section summary.
            for _ in range(20):
                QTest.keyClick(browser, Qt.Key.Key_Tab)
                QApplication.processEvents()
                if browser.textCursor().charFormat().anchorHref() == reference.href:
                    break
            else:
                pytest.fail("The typed Markets link cannot be reached with Tab")
            QTest.keyClick(browser, Qt.Key.Key_Return)
            QApplication.processEvents()
            assert window.focusWidget() is owner.facet_bar
            # Offscreen has no window manager to return activation from a tooltip window.
            activate_offscreen(window)
            assert owner.facet() == "markets" and owner.facet_bar.hasFocus()
            assert panel.address == 1700 and panel._stations_summary is not None
            assert not calls and window.history == history and window.tabs.currentWidget() is owner
        owner.show_facet("mining")
        html, generation = owner._facet_html["mining"], reference.generation
        pending: list[Any] = []
        with monkeypatch.context() as held:
            held.setattr(
                window,
                "_request_view",
                lambda name, compute, apply, captured=pending: captured.append((name, compute, apply)),
            )
            window.sheet_cache.invalidate(1700, sections=("guide",))
            owner.refresh_guide()
            origin = next((item for item in pending if item[0] == owner._view("guide_origin")), None)
            if origin is not None:
                origin[2](origin[1]())
            owner._follow_document_link(QUrl(reference.href), owner.facet_texts["mining"])
            assert owner.facet() == "markets"
            assert any(item[0].endswith("guide") for item in pending), (
                [item[0] for item in pending],
                owner._guide_origin_pending,
                window.engine.ranking_origin_ready(),
                window._market_selection_stamp is not None,
                window._market_strict_verification_required,
            )
            name, compute, apply = next(p for p in pending if p[0].endswith("guide"))
            apply(compute())
        assert owner._facet_reference.generation == generation and owner._facet_html["mining"] == html
        owner.show_facet("mining")
        pending = []
        with monkeypatch.context() as held:
            held.setattr(
                window,
                "_request_view",
                lambda name, compute, apply, captured=pending: captured.append((name, compute, apply)),
            )
            window.sheet_cache.invalidate(1700, sections=("guide",))
            owner.refresh_guide()
            origin = next((item for item in pending if item[0] == owner._view("guide_origin")), None)
            if origin is not None:
                origin[2](origin[1]())
        _name, compute, _apply = next(item for item in pending if item[0] == owner._view("guide"))
        refused = compute()
        assert not refused.get("error") and window.engine.ranking_epoch_matches(refused["ranking_epoch"])
        with monkeypatch.context() as admission:
            admission.setattr(panel, "receive_stations", lambda *_args, **_kwargs: False)
            owner._apply_guide(refused)
        assert owner._facet_reference is None and panel._station_context is None
        fallback_text = owner.facet_text("mining")
        station_text = sheet.plain(refused["station_details"].block)
        assert station_text.replace("\u00a0", " ").replace("\u202f", " ") in fallback_text.replace(
            "\u00a0", " "
        ).replace("\u202f", " ")
        selling = sheet.section_by_key(refused["documents"]["sheet"], "selling")
        table = next(payload for kind, payload in selling.blocks if kind == "table")
        assert len(table.columns) == 6
        assert all(sheet.plain(header) in fallback_text for header in table.columns)
        owner.refresh_guide()
        for _ in range(200):
            if owner._facet_reference is not None:
                break
            QTest.qWait(10)
        current = owner._facet_reference
        assert current is not None
        revised = window.engine.guide(1700, "Twin", allow_enrichment=False)
        revised = copy.deepcopy(revised)
        section = next(s for s in revised["document"].sections if s.key == "selling")
        section.blocks = [
            (kind, sheet.BlockText("Updated canonical station facts", "stations"))
            if isinstance(payload, sheet.BlockText) and payload.key == "stations"
            else (kind, payload)
            for kind, payload in section.blocks
        ]
        with monkeypatch.context() as changed:
            changed.setattr(window.engine, "guide", lambda *_args, captured=revised, **_kwargs: captured)
            pending = []
            changed.setattr(
                window,
                "_request_view",
                lambda name, compute, apply, captured=pending: captured.append((name, compute, apply)),
            )
            window.sheet_cache.invalidate(1700, sections=("guide",))
            owner.refresh_guide()
            origin = next((item for item in pending if item[0] == owner._view("guide_origin")), None)
            if origin is not None:
                origin[2](origin[1]())
            _name, compute, _apply = next(item for item in pending if item[0] == owner._view("guide"))
            replacement = compute()
            assert not replacement.get("error") and window.engine.ranking_epoch_matches(replacement["ranking_epoch"])
        owner._apply_guide(replacement)
        assert owner._facet_reference.generation > current.generation
        assert owner._facet_reference.href.replace("&", "&amp;") in owner._facet_html["mining"]
        owner._follow_document_link(QUrl(current.href), owner.facet_texts["mining"])
        assert owner.facet() == "mining"
        owner._follow_document_link(QUrl("https://example.test/#selling"), owner.facet_texts["mining"])
        assert owner.facet() == "mining"
        owner.show_facet("mining")
        owner._show_loading(60, "B")
        owner._follow_document_link(QUrl(reference.href), owner.facet_texts["mining"])
        assert owner.facet() == "mining" and owner._facet_reference is None
        owner._show_loading(1700, "Twin")
        owner.refresh_guide()
        for _ in range(200):
            if owner._facet_reference is not None:
                break
            QTest.qWait(10)
        assert owner._facet_reference is not None
        assert owner._facet_reference.generation != generation
        owner._follow_document_link(QUrl(reference.href), owner.facet_texts["mining"])
        assert owner.facet() == "mining"
        owner._apply_guide(refused)
        assert owner._facet_reference is not None and owner._facet_reference.generation != generation
        owner._follow_document_link(QUrl("#selling"), owner.facet_texts["mining"])
        assert owner.facet() == "mining" and 'name="selling"' in owner._facet_html["mining"]
    i18n.install("fr")
    terms.install("fr")
