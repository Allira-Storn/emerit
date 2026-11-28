# SPDX-License-Identifier: GPL-3.0-or-later
"""Received sale facts keep their display context through failure and cache restore."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QTextBrowser

from emerit import i18n, sheet, terms
from emerit.app import markets_qt, markets_view, present, views
from emerit.collector import run_backfill
from emerit.storage import db
from tests.conftest import write_journal
from tests.test_markets_location import panel as panel
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_routine_task_language import TWIN, freeze_owners, ring_world
from tests.test_sheet_loading import Held
from tests.test_tracking import NOW


@pytest.fixture(autouse=True)
def isolated_context(monkeypatch):
    assert Path(views.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    freeze_owners(monkeypatch, NOW)
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def prepare_ship(engine, monkeypatch):
    conn = db.connect(engine.settings.db_path)
    try:
        ring_world(conn, monkeypatch, NOW)
    finally:
        conn.close()
    events = [
        {
            "timestamp": (NOW - timedelta(seconds=3)).isoformat(),
            "event": "Loadout",
            "Ship": "type8",
            "ShipID": 909,
            "CargoCapacity": 2000,
            "Modules": [],
        },
        {
            "timestamp": (NOW - timedelta(seconds=2)).isoformat(),
            "event": "Location",
            "StarSystem": "Twin",
            "SystemAddress": TWIN,
            "Docked": False,
        },
        {
            "timestamp": (NOW - timedelta(seconds=1)).isoformat(),
            "event": "Cargo",
            "Vessel": "Ship",
            "Count": 0,
            "Inventory": [],
        },
    ]
    write_journal(engine.settings.journal_dir, f"Journal.{NOW:%Y-%m-%dT%H%M%S}.selling.log", events)
    assert run_backfill(engine.settings) == 0
    engine.live.feed_events(events)
    engine._job_role_context()
    assert engine.role_snapshot() is not None


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_received_selling_and_reopened_stations_keep_a_when_b_fails(request, monkeypatch, ui, client):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install(ui)
    terms.install(client)
    panel = main.consulted
    applied = []
    original = panel._apply_guide

    def receive(payload):
        applied.append(deepcopy(payload))
        original(payload)

    monkeypatch.setattr(panel, "_apply_guide", receive)
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    panel.refresh_guide()
    assert applied and panel.guide_address == TWIN
    model = applied[-1]
    assert model["station_language"] == ui
    canonical = sheet.section_by_key(model["documents"]["sheet"], "selling")
    assert canonical.title == ("Where to sell what's here" if ui == "en" else "Où vendre ce qui est ici")
    canonical_table = next(payload for kind, payload in canonical.blocks if kind == "table")
    assert canonical_table.columns == (
        ("Commodity", "Merits/t", "Presence here", "Method", "Best buyer", "Other buyers")
        if ui == "en"
        else ("Marchandise", "Mérites/t", "Présence ici", "Méthode", "Meilleur acheteur", "Autres acheteurs")
    )
    compact_document = present.here_facets(
        model["documents"],
        only="mining",
        selling_reference=model["facet_reference"],
        mining_candidate=model["candidate"],
        lang=i18n.lang(ui),
    )["mining"]
    compact = sheet.section_by_key(compact_document, "selling")
    compact_table = next(payload for kind, payload in compact.blocks if kind == "table")
    assert compact_table.columns == canonical_table.columns[:4]
    assert compact_table.rows == [row[:4] for row in canonical_table.rows]
    assert compact_table.numeric == {1} and not compact_table.strong
    assert canonical_table.numeric == {1} and canonical_table.strong == {4}
    assert canonical_table.rows and all(f"\x1f{client}\x1e" in row[0] for row in canonical_table.rows)
    reference = panel._facet_reference
    assert reference is not None and reference.label == (
        "View quotes in Markets" if ui == "en" else "Consulter les cotes dans Marchés"
    )
    assert i18n.lang(ui).tr(present.SELLING_PRICE_NOTE) in [str(payload) for _, payload in compact.blocks]
    browser_a = panel.facet_texts["mining"].toHtml()
    candidate_a = deepcopy(panel._guide_candidate)
    station_block = deepcopy(model["station_details"].block)
    panel._follow_document_link(QUrl(reference.href), panel.facet_texts["mining"])
    app.processEvents()
    markets = panel.markets_panel
    assert panel.facet() == "markets" and markets.address == TWIN
    assert markets._station_context.language == ui
    count = len(markets.data["markets"])
    assert markets._stations_summary.text() == i18n.lang(ui).ntr(*markets_view.STATIONS_SUMMARY, count).format(count)

    rendered = []
    render = sheet.render_html_doc

    def observe_html(document, **kwargs):
        result = render(document, **kwargs)
        rendered.append((deepcopy(document), kwargs.get("lang"), result))
        return result

    monkeypatch.setattr(markets_qt.sheet, "render_html_doc", observe_html)

    def open_detail():
        markets._stations_summary.click()
        app.processEvents()
        dialog = markets._stations_dialog
        assert dialog is not None and dialog.isVisible()
        assert dialog.windowTitle() == i18n.lang(ui).tr(markets_view.STATIONS_TITLE).format("Twin")
        close = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
        assert close.text() == ("Close" if ui == "en" else "Fermer")
        browser = dialog.findChild(QTextBrowser)
        expected = sheet.plain(station_block)
        assert expected.replace("\u00a0", " ").replace("\u202f", " ") in browser.toPlainText().replace(
            "\u00a0", " "
        ).replace("\u202f", " ")
        assert rendered[-1][1].code == ui
        html = rendered[-1][2]
        # Receive the HTML supplied to this actual browser, separately from its Qt DOM.
        assert html == render(rendered[-1][0], header=False, colors=markets_qt.theme.html_colors(), lang=i18n.lang(ui))
        content = browser.toPlainText(), browser.toHtml(), html
        close.click()
        app.processEvents()
        assert markets._stations_dialog is None
        return content

    detail_a = open_detail()
    panel.show_facet("mining")
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    seconds[0] += 61
    panel.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic context B refusal")

    monkeypatch.setattr(engine, "guide", fail)
    held.run("consulted:guide")
    assert panel.facet_texts["mining"].toHtml() == browser_a and panel._guide_candidate == candidate_a
    assert panel._guide_stale and not panel._cache_commands_current
    assert markets._station_context.language == ui and markets._station_context.details.block == station_block
    panel.show_facet("markets")
    assert open_detail() == detail_a
    i18n.install(ui)
    terms.install(client)
    panel.show_facet("mining")
    assert panel._try_cached_guide()
    app.processEvents()
    assert panel._guide_candidate == candidate_a and markets._station_context.language == ui
    assert markets._station_context.details.block == station_block
    assert panel._facet_reference.label == reference.label
    panel.show_facet("markets")
    assert open_detail() == detail_a


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_received_station_absence_uses_captured_language_in_actual_dialog(panel, ui):
    markets = panel[1]
    language = i18n.lang(ui)
    markets.data = {**markets.data, "markets": [], "listings": []}
    absence = sheet.Gap(language.tr(str(sheet.NO_STATION)), "stations")
    assert markets.receive_stations(42, "Synthetic", 1, present.StationDetails("absent", absence), lang=language)
    i18n.install("fr" if ui == "en" else "en")
    markets._show_head()
    assert markets._stations_summary.text() == language.tr(markets_view.STATIONS_NO_QUOTES)
    assert markets._stations_summary.toolTip() == language.tr(markets_view.NO_MARKET_WORDS)
    markets._stations_summary.click()
    QApplication.processEvents()
    dialog = markets._stations_dialog
    assert language.tr(markets_view.NO_MARKET_WORDS) in dialog.findChild(QTextBrowser).toPlainText()
    assert dialog.windowTitle() == language.tr(markets_view.STATIONS_TITLE).format("Synthetic")
    markets._close_stations()


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_station_term_tooltip_in_the_received_browser_uses_ui_a_and_client_a(panel, ui, client):
    markets = panel[1]
    language = i18n.lang(ui)
    word = sheet.marked_term("bgs_state", "Boom", client)
    block = sheet.BlockText("Station A: " + word, "stations")
    assert markets.receive_stations(42, "Synthetic", 1, present.StationDetails("present", block), lang=language)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    markets._stations_summary.click()
    QApplication.processEvents()
    browser = markets._stations_dialog.findChild(QTextBrowser)
    cursor = browser.document().find(terms.term("bgs_state", "Boom", client))
    assert not cursor.isNull()
    assert cursor.charFormat().toolTip() == terms.tip("bgs_state", "Boom", client, translate=language.tr)
    assert cursor.charFormat().toolTip()
    markets._close_stations()


def test_legacy_payload_without_a_language_keeps_the_four_argument_receiver(request, monkeypatch):
    _app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    owner = main.consulted
    seconds[0] += 61
    for _ in range(200):
        if owner._guide_origin_pending is None:
            break
        QTest.qWait(10)
    assert owner._guide_origin_pending is None
    pending = []
    with monkeypatch.context() as held:
        held.setattr(main, "_request_view", lambda name, compute, apply: pending.append((name, compute, apply)))
        owner.refresh_guide()
        origin = next((item for item in pending if item[0] == owner._view("guide_origin")), None)
        if origin is not None:
            origin[2](origin[1]())
    assert any(item[0] == owner._view("guide") for item in pending), (
        [item[0] for item in pending],
        owner._guide_origin_pending,
        engine.ranking_origin_ready(),
        main._market_selection_stamp is not None,
        main._market_strict_verification_required,
    )
    _name, compute, _apply = next(item for item in pending if item[0] == owner._view("guide"))
    model = compute()
    assert not model.get("error") and engine.ranking_epoch_matches(model["ranking_epoch"])
    assert "station_language" in model
    del model["station_language"]
    calls = []
    original = owner.markets_panel.receive_stations

    def old_receiver(address, name, generation, details):
        calls.append((address, name, generation, details))
        return original(address, name, generation, details)

    monkeypatch.setattr(owner.markets_panel, "receive_stations", old_receiver)
    owner._apply_guide(model)
    assert len(calls) == 1 and calls[0][0] == TWIN
    assert owner.markets_panel._station_context.language is None
