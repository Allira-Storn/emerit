# SPDX-License-Identifier: GPL-3.0-or-later
"""Captured prose survives each secondary todo composition without new admission."""

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from emerit import activity_scenario_present, bgs_goals, i18n, local_activity_present, sheet, terms
from emerit.app import present, system_sheet
from emerit.app.system_sheet import SystemSheet
from tests.test_synthesis_landmarks_language import expected_cycle_facts


@pytest.fixture(autouse=True)
def restore_languages():
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def _documents(ui, client):
    return {"synthesis": sheet.Document("Synthetic", "", expected_cycle_facts(ui, client), [], kind="synthesis")}


def _expected(ui, client, *, legacy=False):
    return sheet.Document(
        "todo",
        "",
        [],
        [
            sheet.Section(
                "Repères" if legacy or ui == "fr" else "Landmarks",
                [
                    ("p", f"{fact.label}{' : ' if legacy or ui == 'fr' else ': '}{fact.value}")
                    for fact in expected_cycle_facts(ui, client)
                ],
                key="landmarks",
            )
        ],
        kind="facet",
    )


def _observe_projection(monkeypatch, ui, client, *, legacy=False):
    """Exercise both real projectors and compare the complete affected document."""
    expected = _expected(ui, client, legacy=legacy)
    real_facets, real_html = present.here_facets, present.facet_html
    calls = {"facets": [], "html": []}

    def facets(documents, only=None, **kwargs):
        assert only == "todo"
        calls["facets"].append(kwargs)
        result = real_facets(documents, only=only, **kwargs)
        assert result == {"todo": expected}
        return result

    def html(document, facet, colors=None, **kwargs):
        assert facet == "todo" and document == expected
        calls["html"].append(kwargs)
        return real_html(document, facet, colors, **kwargs)

    monkeypatch.setattr(present, "here_facets", facets)
    monkeypatch.setattr(present, "facet_html", html)
    return calls


def _assert_context(calls, ui, *, legacy=False):
    assert len(calls["facets"]) == len(calls["html"]) == 1
    for kwargs in [*calls["facets"], *calls["html"]]:
        if legacy:
            assert kwargs == {}
        else:
            assert set(kwargs) == {"lang"} and kwargs["lang"].code == ui


def _opposite(ui, client):
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_secondary_consignes_without_controller_keep_received_language(monkeypatch, ui, client):
    documents = _documents(ui, client)
    original = deepcopy(documents["synthesis"])
    calls = _observe_projection(monkeypatch, ui, client)
    card_calls, shown, accepted, basket = [], [], [], []

    def cards(*_args, **kwargs):
        card_calls.append(kwargs)
        return sheet.Document("", "", [], [], kind="cards")

    monkeypatch.setattr(present, "consignes_document", cards)
    _opposite(ui, client)
    owner = SimpleNamespace(
        guide_address=101,
        main=SimpleNamespace(),
        engine=SimpleNamespace(clock=lambda: datetime(2026, 10, 19, 12, tzinfo=UTC)),
        _documents=documents,
        _cache_active_key=SimpleNamespace(language=ui, terms_language=client),
        _local_consignes_frame=lambda: ("received-A",),
        _powerplay_projection_prose_key=lambda _key: (ui, client, 1),
        _show_facet=lambda *args: shown.append(args),
        _accept_local_consignes=accepted.append,
        _render_local_basket=lambda: basket.append(True),
    )
    SystemSheet._refresh_local_consignes(owner, None)
    _assert_context(calls, ui)
    assert card_calls[0]["lang"].code == ui and card_calls[0]["terms_code"] == client
    assert len(shown) == len(accepted) == len(basket) == 1
    assert shown[0] == ("todo", accepted[0].html)
    assert documents["synthesis"] == original


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_secondary_consignes_worker_keeps_capture_but_apply_rejects_changed_globals(monkeypatch, ui, client):
    documents = _documents(ui, client)
    calls = _observe_projection(monkeypatch, ui, client)
    requests, card_calls, shown, accepted, basket, traces = [], [], [], [], [], []
    controller = SimpleNamespace(
        confirmed={},
        context_for=lambda _address: None,
        read_error_for=lambda _address: None,
        generation_for=lambda _address: 7,
    )

    def cards(*_args, **kwargs):
        card_calls.append(kwargs)
        return sheet.Document("", "", [], [], kind="cards")

    monkeypatch.setattr(present, "local_consignes_document", cards)
    i18n.install(ui)
    terms.install(client)
    owner = SimpleNamespace(
        guide_address=101,
        main=SimpleNamespace(bgs_goal_ui=controller, _request_view=lambda *args: requests.append(args)),
        engine=SimpleNamespace(
            clock=lambda: datetime(2026, 10, 19, 12, tzinfo=UTC),
            bgs_goal_context=lambda address: bgs_goals.GoalContext(address, bgs_goals.GoalDocument(address), None),
        ),
        rules=object(),
        _documents=documents,
        _local_consignes_frame=lambda: ("received-A",),
        _local_consignes_current=lambda _capture: True,
        _bgs_consignes_seq=0,
        _document_navigation=3,
        _loading=None,
        _view=lambda name: name,
        _show_facet=lambda *args: shown.append(args),
        _accept_local_consignes=accepted.append,
        _render_local_basket=lambda: basket.append(True),
        _trace_content=lambda: traces.append(True),
    )
    SystemSheet._refresh_local_consignes(owner, None)
    assert len(requests) == 1 and requests[0][0] == "bgs_consignes"
    _opposite(ui, client)
    reply = requests[0][1]()
    assert reply.error is None and reply.capture.lang == ui and reply.capture.terms_code == client
    _assert_context(calls, ui)
    assert card_calls[0]["lang"].code == ui and card_calls[0]["terms_code"] == client
    requests[0][2](reply)
    assert shown == accepted == basket == traces == [] and "cards" not in documents
    i18n.install(ui)
    terms.install(client)
    requests[0][2](reply)
    assert len(shown) == len(accepted) == len(basket) == len(traces) == 1
    assert shown[0] == ("todo", reply.html) and documents["cards"] == reply.document


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
@pytest.mark.parametrize("section", ["guide", "guide:mining"])
def test_secondary_canonical_basket_cache_keeps_key_language_and_receipt(monkeypatch, ui, client, section):
    documents = _documents(ui, client)
    before = deepcopy(documents)
    calls = _observe_projection(monkeypatch, ui, client)
    key = SimpleNamespace(language=ui, terms_language=client)
    admission = ("received-A", 4)
    capture = (admission, key, 9)
    received = SimpleNamespace(
        admission=admission,
        received_at=123.0,
        value={"documents": documents, "facets_html": {"todo": "old"}, "cache_source_revision": 9},
    )
    writes = []
    cache = SimpleNamespace(
        latest_guide_section=lambda got_key: section if got_key is key else None,
        get=lambda got_key, got_section: received if got_key is key and got_section == section else None,
    )
    cache.put = lambda *args, **kwargs: writes.append((args, kwargs))
    owner = SimpleNamespace(
        main=SimpleNamespace(sheet_cache=cache),
        _cache_active_key=key,
        _local_basket_epoch=1,
        _local_consignes_current=lambda got: got == capture,
        _with_local_consignes=SystemSheet._with_local_consignes,
    )
    cards = sheet.Document("", "", [], [], kind="cards")
    projection = system_sheet._LocalConsignesProjection(capture, cards, "local-reader-html")
    _opposite(ui, client)
    SystemSheet._accept_local_consignes(owner, projection)
    _assert_context(calls, ui)
    assert len(writes) == 1
    args, kwargs = writes[0]
    assert args[:2] == (key, section)
    assert args[2]["documents"] == {**before, "cards": cards}
    assert args[2]["facets_html"]["todo"] == owner._local_consignes_projection.html != projection.html
    assert args[2]["fallback_facets_html"]["todo"] == owner._local_consignes_projection.html
    assert kwargs == {"admission": admission, "received_at": 123.0} and documents == before


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
@pytest.mark.parametrize("with_key", [True, False])
def test_secondary_local_basket_keeps_key_language_or_exact_legacy_call_shape(monkeypatch, ui, client, with_key):
    documents = _documents(ui, client)
    calls = _observe_projection(monkeypatch, ui, client, legacy=not with_key)
    # A present section and an unbound selector exercise the real composition path
    # without creating widgets; selector ownership is unrelated to this regression.
    marker = sheet.Section("Opaque", [], key="unrelated-basket")
    monkeypatch.setattr(
        local_activity_present,
        "basket_projection",
        lambda *_args, **_kwargs: {"selected_id": None, "details_open": False, "section": marker},
    )
    scope, shown = ("received-A", (None, None)), []
    owner = SimpleNamespace(
        main=SimpleNamespace(_market_strict_verification_required=False),
        facet=lambda: "todo",
        isVisible=lambda: True,
        _local_basket_combo=None,
        _documents=documents,
        _loading=None,
        _local_consignes_projection=None,
        _local_basket_scope_value=lambda: scope,
        _local_basket_scope=scope,
        _local_activity_data=[],
        _local_basket_id=None,
        _local_basket_details_open=False,
        _with_basket_section=lambda document, section: document if section is marker else None,
        _show_facet=lambda *args: shown.append(args),
    )
    if with_key:
        owner._cache_active_key = SimpleNamespace(language=ui, terms_language=client)
    _opposite(ui, client)
    SystemSheet._render_local_basket(owner, reveal=True)
    _assert_context(calls, ui, legacy=not with_key)
    assert len(shown) == 1 and shown[0][0] == "todo" and owner._local_basket_reveal


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
@pytest.mark.parametrize("with_key", [True, False])
def test_secondary_scenarios_keep_key_language_or_exact_legacy_call_shape(monkeypatch, ui, client, with_key):
    documents = _documents(ui, client)
    before = deepcopy(documents)
    calls = _observe_projection(monkeypatch, ui, client, legacy=not with_key)
    activity = sheet.Section("Opaque", [], key="activities")
    monkeypatch.setattr(present, "activities_section", lambda *_args, **_kwargs: activity)
    scenario_calls = []

    def scenario_details(evaluations, **kwargs):
        scenario_calls.append((evaluations, kwargs))
        return []

    monkeypatch.setattr(activity_scenario_present, "details", scenario_details)
    shown, evaluations = [], [{"activity_key": "opaque"}]
    owner = SimpleNamespace(
        main=SimpleNamespace(_market_strict_verification_required=False),
        _scenario_synthesis=documents["synthesis"],
        _local_activity_evaluations=evaluations,
        _scenario_memory=SimpleNamespace(context=("received-A",), overlay=lambda items: items),
        _scenario_live_context=lambda: ("received-A",),
        _local_activity_data=[],
        _guide_candidate={},
        _documents=documents,
        _local_consignes_projection=None,
        _show_facet=lambda *args: shown.append(args),
    )
    if with_key:
        owner._cache_active_key = SimpleNamespace(language=ui, terms_language=client)
    _opposite(ui, client)
    SystemSheet._render_scenarios(owner)
    assert len(scenario_calls) == 1 and scenario_calls[0][0] == evaluations
    if with_key:
        assert scenario_calls[0][1]["lang"].code == ui and scenario_calls[0][1]["terms_code"] == client
    else:
        assert scenario_calls[0][1] == {}
    _assert_context(calls, ui, legacy=not with_key)
    assert len(shown) == 1 and shown[0][0] == "todo" and documents == before
