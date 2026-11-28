# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Captured Sessions requests admit neither stale values nor stale errors."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from emerit import i18n, rank_prose, terms
from emerit.app import sessions_qt, sessions_view


@pytest.fixture(autouse=True)
def restore_language():
    previous = i18n.current()
    yield
    i18n.install(previous)


def request_page(result=None, error=None):
    calls = []
    labels = []
    requests = []

    def trials(address, **kwargs):
        calls.append((address, kwargs))
        if error is not None:
            raise error
        return result

    page = SimpleNamespace(
        stale=True,
        computed_at=0.0,
        _ticket=0,
        _selection=None,
        period="all",
        address=9101,
        limit=30,
        commodity="platinum",
        data=None,
        info=SimpleNamespace(setText=labels.append),
        engine=SimpleNamespace(clock=lambda: datetime(2026, 10, 19, 12, tzinfo=UTC), trials=trials),
        main=SimpleNamespace(_request_view=lambda *args: requests.append(args)),
    )
    page.apply = lambda value: sessions_qt.SessionsPage.apply(page, value)
    return page, calls, labels, requests


@pytest.mark.parametrize("ui,client", (("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")))
def test_request_captures_language_client_filters_and_clock_before_worker(ui, client):
    i18n.install(ui)
    value = {"summary": {}, "sessions": []}
    page, calls, labels, requests = request_page(value)
    with terms.using(client):
        sessions_qt.SessionsPage.refresh(page, force=True)
        ticket, context = page._requested_prose
        assert context.key[:2] == (ui, client)
        page.address, page.limit, page.commodity, page.period = 9999, 0, "tritium", "7d"
        i18n.install("en" if ui == "fr" else "fr")
        with terms.using("en" if client == "fr" else "fr"):
            result = requests[0][1]()
    assert result == (ticket, value)
    assert requests[0][0] == "sessions"
    assert calls == [(9101, {"since": None, "limit": 30, "commodity": "platinum", "prose": context})]
    assert labels == [context.lang.tr("calcul…")]


@pytest.mark.parametrize("ui,client", (("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")))
@pytest.mark.parametrize("stale_kind", ("ticket", "ui", "client"))
@pytest.mark.parametrize("payload", ({"new": "B"}, ValueError("synthetic old error")))
def test_old_values_and_errors_preserve_every_admitted_surface(ui, client, stale_kind, payload):
    i18n.install(ui)
    page, _calls, labels, _requests = request_page()
    page._ticket = 7
    context = rank_prose.RankProseContext(i18n.lang(ui), client)
    page._requested_prose = (7, context)
    page.stale = False
    page.data = {"admitted": "A"}
    original = page.data
    ticket = 6 if stale_kind == "ticket" else 7
    if stale_kind == "ui":
        i18n.install("en" if ui == "fr" else "fr")
    current_client = ("en" if client == "fr" else "fr") if stale_kind == "client" else client
    with terms.using(current_client):
        sessions_qt.SessionsPage.apply(page, (ticket, payload))
    assert page.data is original and page.data == {"admitted": "A"}
    assert labels == []
    assert page.stale is (stale_kind != "ticket")
    assert not hasattr(page, "_admitted_prose")


@pytest.mark.parametrize("ui,client", (("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")))
def test_current_error_keeps_data_and_records_one_original_traceback(ui, client, caplog):
    i18n.install(ui)
    failure = ValueError("synthetic current error")
    page, calls, labels, requests = request_page(error=failure)
    page.data = {"admitted": "A"}
    original = page.data
    with terms.using(client):
        sessions_qt.SessionsPage.refresh(page, force=True)
        result = requests[0][1]()
        assert result == (page._ticket, failure)
        sessions_qt.SessionsPage.apply(page, result)
    assert page.data is original
    assert labels[-1] == (
        i18n.lang(ui).tr("sessions de minage impossibles à afficher : {0}").format(failure)
        + " "
        + i18n.lang(ui).tr(sessions_qt.LAST_RESULT)
    )
    logs = [record for record in caplog.records if record.name == "emerit.app.qt"]
    assert len(logs) == 1 and logs[0].getMessage() == "vue sessions impossible"
    assert logs[0].exc_info[1] is failure
    assert len(calls) == 1


@pytest.mark.parametrize("error", (KeyboardInterrupt(), SystemExit(2)))
def test_request_does_not_turn_base_exceptions_into_success_values(error, caplog):
    page, _calls, _labels, requests = request_page(error=error)
    with terms.using("fr"):
        sessions_qt.SessionsPage.refresh(page, force=True)
        with pytest.raises(type(error)):
            requests[0][1]()
    assert not caplog.records


@pytest.mark.parametrize("ui,client", (("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")))
def test_current_value_routes_the_same_admitted_context_to_all_presenters(ui, client, monkeypatch):
    i18n.install(ui)
    context = rank_prose.RankProseContext(i18n.lang(ui), client)
    value = {"systems": [(9101, "Synthetic")], "commodities": ["platinum"], "summary": {}}
    page, _calls, labels, _requests = request_page(value)
    page._ticket = 7
    page._requested_prose = (7, context)
    page.address = None
    trace = []
    page.system_model = SimpleNamespace(setStringList=lambda names: trace.append(("systems", names)))
    page._fill_commodities = lambda values, **kwargs: trace.append(("commodities", values, kwargs))
    page.cards = []
    page.main.rules = None
    page._show_invitation = lambda values, **kwargs: trace.append(("invitation", values, kwargs))
    page._show_count = lambda: trace.append("counter")
    page._pending_select = None

    def tiles(received, **kwargs):
        trace.append(("tiles", received, kwargs))
        return []

    def tables(received, rules, **kwargs):
        trace.append(("tables", received, rules, kwargs))
        return {}

    monkeypatch.setattr(sessions_view, "tiles", tiles)
    monkeypatch.setattr(sessions_view, "tables", tables)
    with terms.using(client):
        sessions_qt.SessionsPage.apply(page, (7, value))
    expected = {"lang": context.lang, "terms_code": client}
    assert page.data is value and page._admitted_prose is context
    assert labels == [""]
    assert trace == [
        ("systems", ["Synthetic"]),
        ("commodities", ["platinum"], {"prose": context}),
        ("tiles", value, expected),
        ("tables", value, None, expected),
        ("invitation", value, {"prose": context}),
        "counter",
    ]
