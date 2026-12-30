# SPDX-License-Identifier: GPL-3.0-or-later
"""Follow a received payment rule in the native reader and return to its activity."""

from dataclasses import replace

import pytest
from PySide6.QtCore import Qt

from emerit import activities, applied_rules, i18n, loops, terms
from emerit.app.rules_qt import AT_SYSTEM, TARGET_FAILED, TARGET_PASSED, RulesResult
from tests.test_rules_outline_qt import NOW, app, window  # noqa: F401


def source_link(window, monkeypatch, *, here=False, key="flood_markets", eligible=True, leaf="targets"):  # noqa: F811
    address, name = 715, "Test <Port> & Co"
    if here:
        window.engine.live.feed_events(
            [{"event": "Location", "timestamp": NOW.isoformat(), "SystemAddress": address, "StarSystem": name}]
        )
        window.tabs.setCurrentWidget(window.here)
        source = window.here
    else:
        window.open_system(address, name, allow_enrichment=False)
        source = window.consulted
    context = applied_rules.for_target(
        window.rules, key, loops.Target(loops.Place(address, name), "undermining", "Opaque & Power")
    )
    assert context is not None and context.eligible == eligible and context.rule_id.endswith("." + leaf)
    valid = [context]
    monkeypatch.setattr(
        source, "activity_rule_current", lambda receipt: bool(valid and receipt is valid[0]), raising=False
    )
    monkeypatch.setattr(source, "activity_rule_origin", lambda _: "activity-target-row-test", raising=False)
    return source, context, valid


@pytest.mark.parametrize(
    ("app", "key", "eligible", "leaf"),
    [
        ("en", "flood_markets", True, "targets"),
        ("fr", "bounty_hunting", False, "undermining_against"),
    ],
    indirect=["app"],
)
def test_warm_reader_shows_the_received_row_source_and_local_result(window, app, monkeypatch, key, eligible, leaf):  # noqa: F811
    source, context, valid = source_link(window, monkeypatch, key=key, eligible=eligible, leaf=leaf)
    assert not window.open_rule("powerplay.activities.other.targets", context=context)
    assert window.tabs.currentWidget() is source
    assert window.open_rule(context.rule_id, context=context)
    app.processEvents()
    doc = window.rules_view.document()
    caption = i18n.tr(AT_SYSTEM).format(context.system_name)
    cursor = doc.find(caption)
    assert not cursor.isNull() and 0 <= window.rules_view.cursorRect(cursor).top() <= 70
    table = cursor.currentTable()
    assert table is not None and table.cellAt(cursor).column() == 1
    row = table.cellAt(cursor).row()
    assert table.cellAt(row, 0).firstCursorPosition().block().text() == i18n.tr("Où elle paie")
    assert "Powerplay 2.0 Activities" in table.cellAt(row, 2).firstCursorPosition().block().text()
    text = doc.toPlainText()
    assert terms.term("activity", key) in text and "Opaque & Power" in text
    assert i18n.tr(TARGET_PASSED if eligible else TARGET_FAILED) in text
    assert window.rules_outline.currentItem().data(0, Qt.ItemDataRole.UserRole + 1) == activities.activity_section_key(
        key
    )
    valid.clear()
    window.refresh_activity_rule_context()
    assert caption not in window.rules_view.toPlainText()
    window.back_shortcut.activated.emit()
    assert window.tabs.currentWidget() is source and source.facet() == "todo"


@pytest.mark.parametrize(
    "interruption",
    ["unchanged", "new_data", "newer_link", "language", "leave", "missing_row", "wrong_article", "dirty"],
)
def test_cold_rule_waits_for_compatible_current_document(window, app, monkeypatch, interruption):  # noqa: F811
    doc = window._rules_received.document
    source, context, valid = source_link(window, monkeypatch)
    if interruption == "dirty":
        window._invalidate_rules_document()
        assert window._rules_received.document is doc
    else:
        window.engine.settings = replace(window.settings)
    pending = []
    original = window._request_view

    def hold(key, compute, complete, *args, **kwargs):
        if key == "rules_document":
            pending.append((window._rules_inflight, complete))
        else:
            original(key, compute, complete, *args, **kwargs)

    monkeypatch.setattr(window, "_request_view", hold)
    assert window.open_rule(context.rule_id, context=context) and pending
    caption = i18n.tr(AT_SYSTEM).format(context.system_name)
    assert caption not in window.rules_view.toPlainText()
    if interruption == "new_data":
        valid.clear()
    elif interruption == "newer_link":
        window.open_glossary()
    elif interruption == "language":
        i18n.install("en")
    elif interruption == "leave":
        window.tabs.setCurrentWidget(source)
    elif interruption == "missing_row":
        doc = replace(doc, html=doc.html.replace(activities.payment_anchor(context.activity), "unrelated"))
    elif interruption == "wrong_article":
        marker = f'<a name="{activities.payment_anchor(context.activity)}"></a>'
        doc = replace(doc, html=marker + doc.html.replace(marker, ""))
    request, complete = pending[0]
    complete(RulesResult(request, "ok", doc, NOW))
    if len(pending) > 1:
        request, complete = pending[1]
        complete(RulesResult(request, "ok", doc, NOW))
    app.processEvents()
    assert (caption in window.rules_view.toPlainText()) == (interruption in {"unchanged", "dirty"})
    if interruption == "newer_link":
        assert window.rules_outline.currentItem().data(0, Qt.ItemDataRole.UserRole + 1) == "rules-glossary"


def test_return_after_jump_reopens_original_sheet_locally(window, app, monkeypatch):  # noqa: F811
    _, context, _valid = source_link(window, monkeypatch, here=True)
    assert window.open_rule(context.rule_id, context=context)
    window.engine.live.feed_events(
        [{"event": "FSDJump", "timestamp": NOW.isoformat(), "SystemAddress": 719, "StarSystem": "New destination"}]
    )
    window.back_shortcut.activated.emit()
    assert window.tabs.currentWidget() is window.consulted
    assert window.consulted._guide_target() == (context.address, context.system_name)
    assert window.consulted.facet() == "todo" and not window.consulted.guide_allows_enrichment()
    app.processEvents()
    # Let the initial fleet refresh finish before substituting the test document.
    # Otherwise its timer can replace the synthetic row with the real activity list.
    window.coalesce.stop()
    window.flush_pending()
    app.processEvents()
    # A partial repaint can precede the final copy of the original row.
    source = window.consulted
    view = source.facet_texts["todo"]
    row = '<p>Overview</p><p><a name="activity-target-row-test"></a>Original activity</p>'
    rendered = row
    monkeypatch.setattr(source, "_show_todo_document", lambda **_: source._show_facet("todo", rendered))
    source._show_facet("todo", row)
    rendered = "<p>Loading activities</p>"
    source._show_facet("todo", rendered)
    app.processEvents()
    rendered = row
    source._show_facet("todo", row)
    app.processEvents()
    assert view.textCursor().block().text() == "Original activity"
    assert window.focusWidget() is view
