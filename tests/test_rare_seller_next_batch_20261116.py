# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic continuation keeps one admitted, ordered seller cohort."""

import sqlite3
from copy import deepcopy

import pytest

from emerit import candidates, i18n, market_selection, rare_seller_batch
from emerit.storage import db, repo
from tests.test_rare_seller_batch_20261108 import engine_listing
from tests.test_rare_seller_ranking_panel_qt_20261108 import admit, offer
from tests.test_rare_seller_ranking_panel_qt_20261108 import panel as panel
from tests.test_ship_roles_engine import owner as owner

LATER = "2026-09-14T20:01:00Z"


def items(count):
    return tuple(offer(f"Seller {index:03}", 1000 + index, 80) for index in range(count))


def begin(panel, count):
    widget, main, _app = panel
    offers = items(count)
    admit(widget, offers)
    main.engine.rates = {item.market_id: float(5000 + index) for index, item in enumerate(offers)}
    widget._estimate_all()
    packet = widget._worker.jobs[-1]()
    add_sale_ports(packet[1])
    widget._receive("rare_nearby_estimate", packet)
    return widget, main, offers


def add_sale_ports(packet):
    for row in packet["rows"]:
        if row.get("best"):
            market = row["key"][1]
            row["best"]["offer"]["port"].update(system_name=f"Sale {market}", system_address=market + 10000)


def receive_next(widget, *, later=LATER):
    request, packet = widget._worker.jobs[-1]()
    packet["at"] = later
    add_sale_ports(packet)
    widget._receive("rare_nearby_estimate", (request, packet))
    return request, packet


def test_16_16_1_keeps_order_dates_and_revokes_old_actions(panel):
    widget, _main, offers = begin(panel, 33)
    cohort = widget._estimate_cohort
    assert cohort == offers and len(widget._estimate_attempted) == 16
    old_rows = deepcopy(widget._estimate_rows)
    assert widget._sale_admissions and widget.estimate_next_button.isEnabled()
    widget._estimate_sort_changed()
    assert widget._estimate_cohort == cohort
    widget._estimate_next()
    assert widget._estimate_pending.offers == cohort[16:32]
    assert not widget._sale_admissions
    first, _ = receive_next(widget)
    assert first.mode == "continuation_batch" and len(widget._estimate_attempted) == 32
    key = widget._offer_identity(cohort[0])
    assert widget._estimate_rows[key] == old_rows[key] and key not in widget._sale_admissions
    assert widget._estimate_rows[widget._offer_identity(cohort[16])]["received_at"] == LATER
    widget._estimate_next()
    assert widget._estimate_pending.offers == cohort[32:]
    receive_next(widget, later="2026-09-14T20:02:00Z")
    assert len(widget._estimate_attempted) == 33 and not widget.estimate_next_button.isEnabled()


@pytest.mark.parametrize("corruption", ("prefix", "suffix", "count"))
def test_inconsistent_coverage_cannot_advance_or_merge(panel, corruption):
    widget, _main, _offers = begin(panel, 17)
    before, attempted = deepcopy(widget._estimate_rows), set(widget._estimate_attempted)
    widget._estimate_next()
    request, packet = widget._worker.jobs[-1]()
    rows = list(packet["rows"])
    if corruption == "prefix":
        rows[0].update(status="not_examined_budget", rate=None, rank_key=None, rate_source=None)
    elif corruption == "suffix":
        packet["coverage"]["examined"] = 0
        packet["coverage"]["not_examined_budget"] = 1
    else:
        packet["coverage"]["examined"] = 2
    packet["rows"] = tuple(rows)
    widget._receive("rare_nearby_estimate", (request, packet))
    assert widget._estimate_rows == before and widget._estimate_attempted == attempted


def test_filter_cancels_cohort_and_sort_keeps_it(panel):
    widget, _main, _offers = begin(panel, 17)
    cohort = widget._estimate_cohort
    widget._estimate_sort_changed()
    assert widget._estimate_cohort == cohort and widget.estimate_next_button.isEnabled()
    widget.hide_small.setChecked(not widget.hide_small.isChecked())
    assert not widget._estimate_cohort and not widget._estimate_rows and not widget._sale_admissions
    assert not widget.estimate_next_button.isEnabled()


def test_guidance_change_without_active_filter_keeps_cohort(panel):
    widget, _main, _offers = begin(panel, 17)
    assert not widget.hide_small.isChecked()
    before = widget._estimate_cohort
    widget.stock_guide.setValue(widget.stock_guide.value() + 1)
    assert widget._estimate_cohort == before and widget.estimate_next_button.isEnabled()


def test_selected_row_can_receive_its_own_new_sale_admission(panel):
    widget, _main, _offers = begin(panel, 17)
    key = widget._offer_identity(widget._estimate_cohort[0])
    assert key in widget._sale_admissions
    widget._estimate_next()
    receive_next(widget)
    assert key not in widget._sale_admissions
    table = widget.tables[0]
    row = next(index for index in range(table.rowCount()) if table.item(index, 0).text() == "Seller 000")
    table.selectRow(row)
    widget._estimate_selected()
    request, packet = widget._worker.jobs[-1]()
    assert request.mode == "selected_row" and widget._offer_identity(request.offers[0]) == key
    add_sale_ports(packet)
    widget._receive("rare_nearby_estimate", (request, packet))
    assert key in widget._sale_admissions


def test_english_next_action_is_translated(panel):
    widget, _main, _offers = begin(panel, 17)
    old = i18n.current()
    try:
        i18n.install("en")
        widget.retranslate()
        assert widget.estimate_next_button.text() == "Estimate next offers"
    finally:
        i18n.install(old)


def test_cancelled_late_packet_neither_advances_nor_restores_actions(panel):
    widget, _main, _offers = begin(panel, 17)
    before, attempted = deepcopy(widget._estimate_rows), set(widget._estimate_attempted)
    widget._estimate_next()
    request, packet = widget._worker.jobs[-1]()
    add_sale_ports(packet)
    widget._cancel_estimate()
    widget._receive("rare_nearby_estimate", (request, packet))
    assert widget._estimate_rows == before and widget._estimate_attempted == attempted
    assert not widget._sale_admissions


def test_market_change_revokes_cohort_and_rejects_late_packet(panel):
    widget, main, _offers = begin(panel, 17)
    widget._estimate_next()
    request, packet = widget._worker.jobs[-1]()
    main._market_selection_stamp = "changed-market"
    widget._receive("rare_nearby_estimate", (request, packet))
    assert not widget._estimate_cohort and not widget._estimate_rows and not widget._sale_admissions


def test_changed_physical_identity_refusal_invalidates_even_when_ram_key_matches(panel, monkeypatch):
    widget, main, _offers = begin(panel, 17)
    old_ram_key = main.engine.rare_nearby_ram_key()
    widget._estimate_next()

    def changed_source(*_args, **_kwargs):
        raise candidates.CandidateSelectionChanged("synthetic physical source changed")

    monkeypatch.setattr(main.engine, "estimate_rare_sellers", changed_source)
    request, result = widget._worker.jobs[-1]()
    assert main.engine.rare_nearby_ram_key() == old_ram_key and result == "context_changed"
    widget._receive("rare_nearby_estimate", (request, result))
    assert widget.result is None
    assert not widget._estimate_cohort and not widget._estimate_rows and not widget._sale_admissions
    assert not widget.estimate_next_button.isEnabled()


def test_real_owner_refuses_changed_inode_with_unchanged_ram_key(owner, monkeypatch):
    engine, _settings, request = engine_listing(owner)
    ram_key = engine.rare_nearby_ram_key()
    source = engine.rare_nearby_source()
    assert request.nearby.database_identity == source[:3]
    monkeypatch.setattr(engine, "rare_nearby_source", lambda: (source[0], source[1], source[2] + 1, source[3]))
    assert engine.rare_nearby_ram_key() == ram_key
    with pytest.raises(candidates.CandidateSelectionChanged):
        engine.estimate_rare_sellers(request)


@pytest.mark.parametrize("language", ("fr", "en"))
@pytest.mark.parametrize("mode", ("duplicate", "over_limit"))
def test_unsafe_cohort_is_refused_before_request(panel, monkeypatch, mode, language):
    old = i18n.current()
    try:
        i18n.install(language)
        widget, _main, offers = begin(panel, 1)
        item = offers[0]
        unsafe = (item, item) if mode == "duplicate" else tuple(items(rare_seller_batch.MAX_REQUESTED + 1))
        monkeypatch.setattr(widget, "_visible_offers", lambda: unsafe)
        before = len(widget._worker.jobs)
        widget._estimate_all()
        assert len(widget._worker.jobs) == before
        text = widget.estimate_message.text()
        expected = {
            ("fr", "duplicate"): "Des offres identiques empêchent la comparaison : relance la recherche locale.",
            ("en", "duplicate"): "Duplicate offers prevent this comparison: run the local search again.",
            ("fr", "over_limit"): "Trop d’offres pour cette comparaison : restreins le filtre et relance.",
            ("en", "over_limit"): "Too many offers for this comparison: narrow the filter and try again.",
        }
        assert text == expected[language, mode]
    finally:
        i18n.install(old)


def test_continuation_request_cannot_exceed_bound(panel):
    widget, _main, _offers = begin(panel, 33)
    widget._estimate_next()
    request = widget._estimate_pending
    from dataclasses import replace

    with pytest.raises(ValueError):
        replace(request, offers=widget._estimate_cohort[:17]).checked()


def pending_without_market(panel):
    widget, main, _app = panel
    main._market_selection_stamp = None
    offers = items(17)
    admit(widget, offers)
    main.engine.rates = {item.market_id: 5000.0 for item in offers}
    widget._estimate_all()
    request, packet = widget._worker.jobs[-1]()
    packet["market_selection_stamp"] = market_selection.Snapshot({}).stamp
    add_sale_ports(packet)
    return widget, main, request, packet


def test_first_result_admits_market_through_owner_and_enables_next(panel):
    widget, main, request, packet = pending_without_market(panel)

    def receive(stamp):
        main._market_selection_stamp = stamp
        widget.market_selection_changed()
        return True

    main._receive_market_selection_stamp = receive
    widget._receive("rare_nearby_estimate", (request, packet))
    assert main._market_selection_stamp == packet["market_selection_stamp"]
    assert len(widget._estimate_attempted) == 16 and widget.estimate_next_button.isEnabled()


@pytest.mark.parametrize("language", ("fr", "en"))
def test_late_identical_market_enables_next_without_new_calculation(panel, language):
    old = i18n.current()
    try:
        i18n.install(language)
        widget, main, request, packet = pending_without_market(panel)
        widget._receive("rare_nearby_estimate", (request, packet))
        expected = {
            "fr": "Comparaison en attente : choix de marché non vérifié.",
            "en": "Comparison pending: market selection not verified.",
        }
        assert not widget.estimate_next_button.isEnabled() and widget.estimate_scope.text() == expected[language]
        before = len(widget._worker.jobs)
        main._market_selection_stamp = packet["market_selection_stamp"]
        widget.market_selection_changed()
        assert widget.estimate_next_button.isEnabled() and len(widget._worker.jobs) == before
    finally:
        i18n.install(old)


def test_owner_refusal_never_merges_result(panel):
    widget, main, request, packet = pending_without_market(panel)
    main._receive_market_selection_stamp = lambda _stamp: False
    widget._receive("rare_nearby_estimate", (request, packet))
    assert not widget._estimate_rows and not widget._estimate_cohort
    assert not widget.estimate_next_button.isEnabled() and "indisponible" in widget.estimate_message.text()


@pytest.mark.parametrize("replacement", ("revision", "pending"))
def test_owner_refusal_does_not_clobber_a_reentrant_successor(panel, replacement):
    widget, main, request, packet = pending_without_market(panel)

    def receive(_stamp):
        if replacement == "revision":
            widget._estimate_revision += 1
            widget._estimate_status = "NEW_CONTEXT_STATUS"
        else:
            widget._estimate_pending = object()
            widget._estimate_status = "NEW_REQUEST_STATUS"
        return False

    main._receive_market_selection_stamp = receive
    widget._receive("rare_nearby_estimate", (request, packet))
    assert widget._estimate_status == ("NEW_CONTEXT_STATUS" if replacement == "revision" else "NEW_REQUEST_STATUS")
    assert not widget._estimate_rows and not widget._estimate_cohort


@pytest.mark.parametrize(
    "change", ("revision", "pending", "closed", "strict", "market", "ram", "language", "result", "context")
)
def test_reentrant_owner_change_cannot_merge_earlier_packet(panel, change):
    from dataclasses import replace

    widget, main, request, packet = pending_without_market(panel)
    old_language = i18n.current()

    def receive(stamp):
        main._market_selection_stamp = stamp
        if change == "revision":
            widget._estimate_revision += 1
        elif change == "pending":
            widget._estimate_pending = object()
            widget._estimate_status = "NEW_REQUEST_STATUS"
        elif change == "closed":
            widget._closed = True
        elif change == "strict":
            main._market_strict_verification_required = True
        elif change == "market":
            main._market_selection_stamp = market_selection.Snapshot({}, revision=1).stamp
        elif change == "ram":
            main.engine.generation += 1
        elif change == "language":
            i18n.install("en")
        elif change == "result":
            widget.result = replace(widget.result, searched_at=LATER)
        else:
            main.engine.ship_revision += 1
        return True

    main._receive_market_selection_stamp = receive
    try:
        widget._receive("rare_nearby_estimate", (request, packet))
        assert not widget._estimate_rows and not widget._estimate_cohort
        if change == "pending":
            assert widget._estimate_status == "NEW_REQUEST_STATUS" and widget._estimate_pending is not None
        elif change in {"ram", "language", "context", "market", "strict"}:
            assert widget.result is None and widget._estimate_status != "Estimation locale en cours…"
        elif change in {"revision", "result"}:
            assert widget._estimate_pending is None and widget._estimate_status is None
    finally:
        i18n.install(old_language)


@pytest.mark.parametrize("kind", ("older", "contradictory", "newer"))
def test_existing_market_rejects_a_different_batch_identity(panel, kind):
    widget, main, request, packet = pending_without_market(panel)
    current = market_selection.Snapshot({}, revision=2).stamp
    main._market_selection_stamp = current
    if kind == "older":
        packet["market_selection_stamp"] = market_selection.Snapshot({}, revision=1).stamp
    elif kind == "contradictory":
        packet["market_selection_stamp"] = market_selection.Snapshot({5: frozenset({10})}, revision=2).stamp
    else:
        packet["market_selection_stamp"] = market_selection.Snapshot({}, revision=3).stamp
    widget._receive("rare_nearby_estimate", (request, packet))
    assert main._market_selection_stamp == current and not widget._estimate_rows and not widget._estimate_cohort


@pytest.mark.parametrize("mode", ("continuation", "selected"))
@pytest.mark.parametrize("same_stamp", (False, True))
def test_unverified_batch_revokes_prior_cohort_and_actions(panel, mode, same_stamp):
    widget, main, _offers = begin(panel, 17)
    assert widget._estimate_market_verified and widget._sale_admissions
    if mode == "continuation":
        widget._estimate_next()
    else:
        widget.tables[0].selectRow(0)
        widget._estimate_selected()
    request, packet = widget._worker.jobs[-1]()
    packet["market_selection_verified"] = False
    if not same_stamp:
        packet["market_selection_stamp"] = "different-unverified-fallback"
    assert (packet["market_selection_stamp"] == main._market_selection_stamp) is same_stamp
    add_sale_ports(packet)
    widget._receive("rare_nearby_estimate", (request, packet))
    assert not widget._estimate_market_verified and not widget._estimate_cohort and not widget._sale_admissions
    assert not widget._estimate_rows and not widget.estimate_next_button.isEnabled()
    assert "indisponible" in widget.estimate_message.text()


def test_unverified_first_batch_remains_descriptive_even_when_main_stamp_matches(panel):
    widget, main, _app = panel
    offers = items(17)
    admit(widget, offers)
    main.engine.rates = {item.market_id: 5000.0 for item in offers}
    widget._estimate_all()
    request, packet = widget._worker.jobs[-1]()
    packet["market_selection_verified"] = False
    assert packet["market_selection_stamp"] == main._market_selection_stamp
    add_sale_ports(packet)
    widget._receive("rare_nearby_estimate", (request, packet))
    widget.tables[0].selectRow(0)
    assert widget._estimate_rows and not widget._estimate_market_verified
    assert not widget._sale_admissions and not widget.copy_sale_button.isEnabled()
    assert not widget.estimate_next_button.isEnabled() and "exclusions non garanties" in widget.estimate_scope.text()
    widget.market_selection_changed()
    assert not widget._sale_admissions and not widget.copy_sale_button.isEnabled()


@pytest.mark.parametrize(
    ("raw", "revision", "expected"),
    [
        (None, None, True),
        ('{"1":[10]}', None, True),
        ('{"1":[10]}', "2", True),
        ("{invalid", None, False),
        (sqlite3.Binary(b"{}"), None, False),
        (None, "2", False),
        ("{}", "bad", False),
        (" " * (market_selection._INITIAL_STAMP_MAX_BYTES + 1), None, False),
    ],
    ids=("initial", "legacy", "valid", "invalid_json", "blob", "revision_without_choice", "bad_revision", "oversized"),
)
def test_engine_certifies_only_strict_market_selection(owner, raw, revision, expected):
    engine, settings, request = engine_listing(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM meta WHERE key IN (?, ?)", (market_selection.META_KEY, market_selection.REVISION_KEY))
        if raw is not None:
            repo.set_meta(conn, market_selection.META_KEY, raw)
        if revision is not None:
            repo.set_meta(conn, market_selection.REVISION_KEY, revision)
        conn.execute("COMMIT")
    finally:
        conn.close()
    result = engine.estimate_rare_sellers(request)
    assert result["market_selection_verified"] is expected


def test_strict_market_mismatch_is_not_certified(owner, monkeypatch):
    engine, _settings, request = engine_listing(owner)
    monkeypatch.setattr(
        market_selection,
        "initial_stamp_strict",
        lambda _conn: ("received", market_selection.Snapshot({1: frozenset({10})}, revision=99).stamp),
    )
    assert engine.estimate_rare_sellers(request)["market_selection_verified"] is False


def test_strict_market_sql_error_does_not_become_unverified_success(owner, monkeypatch):
    engine, _settings, request = engine_listing(owner)

    def fail(_conn):
        raise sqlite3.OperationalError("synthetic strict read failure")

    monkeypatch.setattr(market_selection, "initial_stamp_strict", fail)
    with pytest.raises(sqlite3.OperationalError):
        engine.estimate_rare_sellers(request)


def test_market_commit_during_strict_snapshot_refuses_entire_batch(owner, monkeypatch):
    engine, settings, request = engine_listing(owner)
    original = market_selection.initial_stamp_strict

    def committed(conn):
        result = original(conn)
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, market_selection.META_KEY, '{"1":[10]}')
            repo.set_meta(other, market_selection.REVISION_KEY, "1")
            other.execute("COMMIT")
        finally:
            other.close()
        return result

    monkeypatch.setattr(market_selection, "initial_stamp_strict", committed)
    with pytest.raises(candidates.CandidateSelectionChanged):
        engine.estimate_rare_sellers(request)
