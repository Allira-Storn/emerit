# SPDX-License-Identifier: GPL-3.0-or-later
"""UI combat summaries preserve facts without accessing historical diagnostics."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from emerit import combat_present, i18n, sheet, terms
from tests.test_combat_equipment_history_projection import typed
from tests.test_combat_present import observations

REMOVED = {
    "combat-equipment",
    "combat-groups",
    "combat-passages",
    "combat-evidence",
    "combat-payments",
    "combat-cycles",
    "combat-coverage",
}


@pytest.fixture(params=["fr", "en"])
def language(request):
    previous = i18n.current(), terms.current()
    i18n.install(request.param)
    terms.install(request.param)
    yield request.param
    i18n.install(previous[0])
    terms.install(previous[1])


@pytest.mark.parametrize("operations", [False, True])
def test_summary_is_exactly_the_two_canonical_sections_without_mutating_facts(language, operations):
    data = observations()
    data["coverage"]["truncated"] = True
    data["coverage"]["retention_complete"] = False
    before = deepcopy(data)
    full = combat_present.document(data, operations=operations)
    expected = deepcopy(full)
    expected.sections = [section for section in expected.sections if section.key not in REMOVED]
    short = combat_present.document(data, operations=operations, summary_only=True)
    assert typed(short) == typed(expected)
    assert [section.key for section in short.sections] == ["combat-summary", "combat-conditions"]
    assert len(short.sections[0].blocks[0][1].rows) == 5
    html = combat_present.render_summary_html(data, operations=operations)
    assert html == sheet.render_html_doc(expected, header=False)
    assert not any(key in html for key in REMOVED)
    assert "UTC" in html and data == before


class DeniedKeys(dict):
    def __init__(self, values, denied):
        super().__init__(values)
        self.denied = set(denied)

    def get(self, key, default=None):
        assert key not in self.denied, f"UI accessed diagnostic field {key}"
        return super().get(key, default)

    def __getitem__(self, key):
        assert key not in self.denied, f"UI indexed diagnostic field {key}"
        return super().__getitem__(key)


@pytest.mark.parametrize("operations", [False, True])
def test_summary_never_reads_diagnostic_collections_or_builds_their_sections(language, operations, monkeypatch):
    data = observations()
    data["profiles"] = DeniedKeys(data["profiles"], {"history"})
    data["coverage"] = DeniedKeys(data["coverage"], {"counter_checks"})
    packet = DeniedKeys(data, {"passages", "groups", "ledger", "cycles"})
    section = sheet.Section

    def checked_section(*args, **kwargs):
        assert kwargs.get("key") not in REMOVED
        return section(*args, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("UI composed a technical combat diagnostic")

    monkeypatch.setattr(sheet, "Section", checked_section)
    monkeypatch.setattr(combat_present, "_native", forbidden)
    monkeypatch.setattr(combat_present, "_group_equipment", forbidden)
    monkeypatch.setattr(combat_present, "render_html", forbidden)
    result = combat_present.render_summary_html(packet, operations=operations)
    assert "combat-summary" in result and "combat-conditions" in result
    assert "combat-passages" not in result


@pytest.mark.parametrize("operations", [False, True])
def test_large_evidence_population_does_not_expand_or_change_the_summary(language, operations):
    data = observations()
    expected = combat_present.render_summary_html(data, operations=operations)
    for key in ("passages", "groups", "ledger", "cycles"):
        data[key] = data[key] * 10_000
    data["profiles"]["history"] *= 10_000
    data["coverage"]["counter_checks"] = [{"native": "never-render-this-source"}] * 10_000
    assert combat_present.render_summary_html(data, operations=operations) == expected
    assert len(expected) < 20_000 and "never-render-this-source" not in expected


@pytest.mark.parametrize("state", ["current", "old-power", "old-sequence", "error"])
def test_rules_operations_use_only_the_compact_presenter_and_preserve_reply_guards(monkeypatch, state):
    from emerit.app import theme
    from emerit.app.qt import MainWindow
    from emerit.app.system_sheet import SystemSheet

    data = observations()
    page, requests, calls = object(), [], []
    context = SimpleNamespace(language=i18n.interface())
    view = SimpleNamespace(
        rules_page=page,
        tabs=SimpleNamespace(currentWidget=lambda: page),
        rules_view=object(),
        engine=SimpleNamespace(power="synthetic", combat=lambda: data),
        _rules_base_html="<p>rules-base</p>",
        _rules_interest=(1, True),
        _rules_combat_context=None,
        _rules_combat_fragment="",
        _rules_combat_notice="",
        _rules_context=lambda: context,
        _rules_context_valid=lambda value: value is context,
        _request_view=lambda key, compute, apply: requests.append((key, compute, apply)),
    )
    monkeypatch.setattr(SystemSheet, "_show_html", lambda widget, old, new: new)

    def paint():
        view._rules_combat_html = SystemSheet._show_html(
            view.rules_view,
            getattr(view, "_rules_combat_html", None),
            view._rules_combat_notice + view._rules_combat_fragment + view._rules_base_html,
        )

    # This reduced host supplies the real caller's new painter boundary explicitly.
    view._render_rules_document = paint

    def received(packet, **kwargs):
        calls.append((packet, kwargs))
        return "<p>compact-operations</p>"

    def forbidden(*args, **kwargs):
        pytest.fail("Rules invoked the technical combat presenter")

    monkeypatch.setattr(combat_present, "render_summary_html", received)
    monkeypatch.setattr(combat_present, "render_html", forbidden)
    MainWindow._show_rules_combat(view, force=True)
    assert len(requests) == 1 and requests[0][0] == "rules_combat"
    result = requests[0][1]()
    if state == "old-power":
        view.engine.power = "changed"
    elif state == "old-sequence":
        view._rules_combat_seq += 1
    elif state == "error":
        result = {**result, "error": True}
    requests[0][2](result)
    if state == "current":
        assert calls == [(data, {"operations": True, "colors": theme.html_colors()})]
        assert view._rules_combat_html == "<p>compact-operations</p><p>rules-base</p>"
        assert view._rules_combat_pending is False
    else:
        assert not calls
        assert "compact-operations" not in view._rules_combat_html
    if state != "old-sequence":
        assert view._rules_combat_pending is False
    if state == "error":
        assert "Observations de combat indisponibles" in view._rules_combat_html


@pytest.mark.parametrize("hidden,pending", [(True, False), (False, True)])
def test_hidden_or_pending_operations_do_not_request_another_read(hidden, pending):
    from emerit.app.qt import MainWindow

    page = object()
    view = SimpleNamespace(
        rules_page=page,
        tabs=SimpleNamespace(currentWidget=lambda: object() if hidden else page),
        _rules_combat_pending=pending,
    )
    MainWindow._show_rules_combat(view, force=True)
