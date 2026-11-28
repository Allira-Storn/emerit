"""Synthetic native admission and local quote-dialog checks."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer, QUrl
from PySide6.QtGui import QTextCursor, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n, sheet, terms
from emerit.app import views
from emerit.storage import db
from tests.test_candidates import RULES
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_prospect_quote_detail_draft_20261103 import ALL, TARGET, collect, quote_blocks
from tests.test_routine_task_language import TWIN, freeze_owners
from tests.test_selling_context_qt import prepare_ship
from tests.test_tracking import LHS, NOW


@pytest.fixture(autouse=True)
def captured_clocks_and_imports(monkeypatch):
    assert Path(views.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    freeze_owners(monkeypatch, NOW)
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


@pytest.mark.parametrize("ui,client", [("fr", "en"), ("en", "fr")])
@pytest.mark.parametrize(
    "transition",
    ["source", "market", "language", "terms", "navigation", "focus_choice", "focus_facet", "focus_none", "failure"],
)
def test_admitted_quote_detail_is_local_and_revoked_on_source_change(request, monkeypatch, ui, client, transition):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install(ui)
    terms.install(client)
    owner = main.consulted
    original = engine.guide

    def guide(*args, **kwargs):
        result = original(*args, **kwargs)
        section = sheet.section_by_key(result["document"], "mining")
        section.blocks.append(
            (
                "mining_quote_detail",
                sheet.MiningQuoteDetail(
                    ("Fixture A: 120 cr/t", "Fixture B: price unavailable"),
                    "Fixture detail",
                    NOW.isoformat(),
                    ui,
                    client,
                ),
            )
        )
        return result

    monkeypatch.setattr(engine, "guide", guide)
    main.show()
    main.activateWindow()
    app.processEvents()
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    owner.refresh_guide()
    app.processEvents()
    browser = owner.facet_texts["mining"]
    context = owner._mining_quote_context
    assert context is not None and context[2] == TWIN
    assert context[0] in browser.toHtml()
    browser.setFocus(Qt.FocusReason.OtherFocusReason)
    for _ in range(80):
        QTest.keyClick(browser, Qt.Key.Key_Tab)
        app.processEvents()
        if browser.textCursor().charFormat().anchorHref() == context[0]:
            break
    assert browser.textCursor().charFormat().anchorHref() == context[0]
    cursor_position = browser.textCursor().position()
    scroll_position = browser.verticalScrollBar().value()
    QTest.keyClick(browser, Qt.Key.Key_Return)
    app.processEvents()
    dialog = owner._mining_quote_dialog
    assert dialog is not None and dialog.isVisible()
    detail = dialog.findChild(type(browser))
    assert detail is not None
    assert "Fixture A" in detail.toPlainText() and "Fixture B" in detail.toPlainText()
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    app.processEvents()
    assert owner._mining_quote_dialog is None
    assert main.focusWidget() is browser  # logical focus; offscreen has no OS foreground guarantee
    assert browser.textCursor().position() == cursor_position
    assert browser.textCursor().charFormat().anchorHref() == context[0]
    assert browser.verticalScrollBar().value() == scroll_position
    assert owner._try_cached_guide()
    app.processEvents()
    restored = owner._mining_quote_context
    assert restored is not None and restored[0] != context[0]
    assert restored[1] == context[1]
    owner._follow_document_link(QUrl(context[0]), browser)
    assert owner._mining_quote_dialog is None
    owner._follow_document_link(QUrl(restored[0]), browser)
    app.processEvents()
    assert owner._mining_quote_dialog is not None
    pending = owner._facet_html["mining"].replace(restored[0], sheet.MINING_QUOTE_PENDING_HREF)
    focus_calls = []
    delayed = []
    if transition in ("navigation", "focus_choice", "focus_facet", "focus_none"):
        with monkeypatch.context() as timer:
            timer.setattr(QTimer, "singleShot", lambda _delay, _parent, callback: delayed.append(callback))
            owner._mining_quote_dialog.close()
        assert len(delayed) == 1
    if transition == "source":
        owner.invalidate_cache(TWIN, sections=("guide",), invalidate_shared=False)
    elif transition == "market":
        owner._market_verification_pending()
    elif transition == "language":
        i18n.install("en" if ui == "fr" else "fr")
        owner.projection_context_changed()
    elif transition == "terms":
        terms.install("en" if client == "fr" else "fr")
        owner.projection_context_changed()
    elif transition == "navigation":
        owner._show_loading(TWIN + 1, "Other synthetic system")
        assert owner._document_navigation != restored[4]
    elif transition in ("focus_choice", "focus_facet", "focus_none"):
        assert owner._document_navigation == restored[4]
    else:
        owner._apply_guide(RuntimeError("synthetic failure"))
    if transition in ("navigation", "focus_choice", "focus_facet", "focus_none"):
        app.processEvents()
        chosen = owner.here_copy
        assert chosen.isVisible() and chosen.isEnabled()
        chosen.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        main.activateWindow()
        app.processEvents()
        chosen.setFocus(Qt.FocusReason.OtherFocusReason)
        app.processEvents()
        assert main.focusWidget() is chosen
        monkeypatch.setattr(browser, "setFocus", lambda *_args: focus_calls.append("browser"))
        monkeypatch.setattr(owner.facet_bar, "setFocus", lambda *_args: focus_calls.append("facet"))
        if transition == "focus_facet":
            monkeypatch.setattr(QApplication, "focusWidget", lambda: owner.facet_bar)
        elif transition == "focus_none":
            monkeypatch.setattr(QApplication, "focusWidget", lambda: None)
        delayed[0]()
    app.processEvents()
    if transition not in ("focus_choice", "focus_facet", "focus_none"):
        assert owner._mining_quote_context is None
    assert owner._mining_quote_dialog is None
    if transition in ("source", "language"):
        assert i18n.lang(ui).tr("Détail des cotes indisponible : actualisation nécessaire.") in browser.toPlainText()
    if transition == "language":
        section = sheet.Section("mining", key="mining")
        section.blocks.append(("mining_quote_detail", restored[1]))
        document = sheet.Document("Twin", "", [], [section])
        refused = owner._bind_mining_quotes({"mining": pending}, {"documents": {"sheet": document}}, restored[3])
        assert i18n.lang(ui).tr("Détail des cotes indisponible : actualisation nécessaire.") in refused["mining"]
        assert sheet.MINING_QUOTE_PENDING_HREF not in refused["mining"]
    if transition in ("navigation", "focus_choice", "focus_facet", "focus_none"):
        assert focus_calls == (["browser"] if transition == "focus_none" else [])
        assert main.focusWidget() is chosen
    owner._follow_document_link(QUrl(context[0]), browser)
    assert owner._mining_quote_dialog is None


@pytest.mark.parametrize("ui,client", [("fr", "fr"), ("en", "en")])
@pytest.mark.parametrize("width", [944, 1520, 1920])
@pytest.mark.parametrize("origin", ["direct", "cache"])
def test_real_synthetic_prospect_document_reaches_dialog_without_reader(
    request, monkeypatch, tmp_path, ui, client, width, origin
):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install(ui)
    terms.install(client)
    conn, settings, data, _sample = collect(tmp_path / "quote-source", False)
    try:
        rules = replace(
            RULES, asteroid={name: {"metallic": ("laser",) if name == TARGET else ("core",)} for name in ALL}
        )
        document = sheet.document(data, settings, rules, NOW, lang=i18n.lang(ui), terms_code=client)
        initial, details = quote_blocks(document)
        assert len(initial) == 6 and len(details) == 1 and len(details[0].rows) == 3
        mining = sheet.section_by_key(document, "mining")
        original = engine.guide
        guide_calls = []

        def guide(*args, **kwargs):
            guide_calls.append(1)
            result = original(*args, **kwargs)
            original_doc = result["document"]
            original_doc.sections = [
                mining if section.key == "mining" else section for section in original_doc.sections
            ]
            return result

        monkeypatch.setattr(engine, "guide", guide)
        main.resize(width, 1000)
        main.show()
        main.activateWindow()
        app.processEvents()
        main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
        seconds[0] += 61
        main.consulted.refresh_guide()
        app.processEvents()
        owner = main.consulted
        context = owner._mining_quote_context
        assert context is not None and context[1].rows == details[0].rows
        if origin == "cache":
            main.open_system(LHS, "Aster 42", facet="mining", allow_enrichment=False)
            app.processEvents()
            assert owner.guide_address == LHS
            before_return = len(guide_calls)
            main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
            app.processEvents()
            assert owner.guide_address == TWIN and len(guide_calls) == before_return
            restored = owner._mining_quote_context
            assert restored is not None and restored[0] != context[0] and restored[1] == context[1]
            context = restored
        browser = owner.facet_texts["mining"]
        reads = []

        def observe_reader(function, name):
            def read(*args, **kwargs):
                reads.append(name)
                return function(*args, **kwargs)

            return read

        monkeypatch.setattr(engine, "_read", observe_reader(engine._read, "engine"))
        monkeypatch.setattr(db, "connect", observe_reader(db.connect, "connect"))
        monkeypatch.setattr(db, "connect_readonly", observe_reader(db.connect_readonly, "readonly"))

        def anchor_rectangles():
            document = browser.document()
            positions = []
            block = document.begin()
            while block.isValid():
                it = block.begin()
                while not it.atEnd():
                    fragment = it.fragment()
                    if fragment.isValid() and fragment.charFormat().anchorHref() == context[0]:
                        positions.extend(range(fragment.position(), fragment.position() + fragment.length() + 1))
                    it += 1
                block = block.next()
            assert positions
            lines = {}
            for position in positions:
                cursor = QTextCursor(document)
                cursor.setPosition(position)
                rect = browser.cursorRect(cursor)
                key = (rect.y(), rect.height())
                lines[key] = QRect(rect) if key not in lines else lines[key].united(rect)
            outer = owner._guide_scroll.viewport()
            return list(lines.values()), [
                QRect(browser.viewport().mapTo(outer, rect.topLeft()), rect.size()) for rect in lines.values()
            ]

        browser.setFocus(Qt.FocusReason.OtherFocusReason)
        for _ in range(80):
            QTest.keyClick(browser, Qt.Key.Key_Tab)
            if browser.textCursor().charFormat().anchorHref() == context[0]:
                break
            app.processEvents()
        assert browser.textCursor().charFormat().anchorHref() == context[0]
        selection = browser.textCursor().position()
        inner_scroll = browser.verticalScrollBar().value()
        outer_scroll = owner._guide_scroll.verticalScrollBar().value()
        _, outer_before = anchor_rectangles()
        already_visible = all(owner._guide_scroll.viewport().rect().contains(rect) for rect in outer_before)
        app.processEvents()
        inner, outer = anchor_rectangles()
        assert all(browser.viewport().rect().contains(rect) for rect in inner)
        assert all(owner._guide_scroll.viewport().rect().contains(rect) for rect in outer)
        assert browser.verticalScrollBar().value() == inner_scroll
        assert browser.textCursor().position() == selection
        assert main.focusWidget() is browser
        if already_visible:
            assert owner._guide_scroll.verticalScrollBar().value() == outer_scroll

        def no_reader(*_args, **_kwargs):
            raise AssertionError("Opening quote details must not perform a database read")

        with monkeypatch.context() as guard:
            guard.setattr(engine, "_read", no_reader)
            guard.setattr(db, "connect", no_reader)
            guard.setattr(db, "connect_readonly", no_reader)
            QTest.keyClick(browser, Qt.Key.Key_Return)
            app.processEvents()
            dialog = owner._mining_quote_dialog
            assert dialog is not None and dialog.isVisible()
            text = dialog.findChild(type(browser)).toPlainText()

            def normal(value):
                return " ".join(value.split())

            assert all(normal(sheet.plain(line)) in normal(text) for line in details[0].rows)
            expected_stamp = "29/09/2026 à 12:00:00 UTC" if ui == "fr" else "29 Sep 2026 at 12:00:00 UTC"
            assert expected_stamp in text
            dialog.close()
            app.processEvents()
            assert main.focusWidget() is browser
            assert browser.textCursor().position() == selection
            assert browser.textCursor().charFormat().anchorHref() == context[0]

        main.activateWindow()
        app.processEvents()
        browser.setFocus(Qt.FocusReason.OtherFocusReason)
        app.processEvents()
        assert QApplication.focusWidget() is browser
        QTest.keyClick(browser, Qt.Key.Key_Tab)
        app.processEvents()
        assert QApplication.focusWidget() is browser
        assert browser.textCursor().charFormat().anchorHref().startswith("emerit-facet:markets?")
        owner._guide_scroll.verticalScrollBar().setValue(0)
        QTest.keyClick(browser, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        assert browser.textCursor().charFormat().anchorHref() == context[0]
        assert QApplication.focusWidget() is browser
        selection = browser.textCursor().position()
        inner_scroll = browser.verticalScrollBar().value()
        assert owner._mining_quote_reveal is not None
        app.processEvents()
        inner, outer = anchor_rectangles()
        assert all(browser.viewport().rect().contains(rect) for rect in inner)
        assert all(owner._guide_scroll.viewport().rect().contains(rect) for rect in outer)
        assert browser.verticalScrollBar().value() == inner_scroll
        assert browser.textCursor().position() == selection
        assert main.focusWidget() is browser
        assert reads == []
    finally:
        conn.close()


def install_quote_fixture(engine, monkeypatch):
    original = engine.guide

    def guide(*args, **kwargs):
        result = original(*args, **kwargs)
        sheet.section_by_key(result["document"], "mining").blocks.append(
            (
                "mining_quote_detail",
                sheet.MiningQuoteDetail(("Fixture A: 120 cr/t",), "Fixture detail", NOW.isoformat(), "fr", "fr"),
            )
        )
        return result

    monkeypatch.setattr(engine, "guide", guide)


@pytest.mark.parametrize("origin", ["worker", "cache"])
@pytest.mark.parametrize("change", ["epoch", "source", "missing_epoch", "missing_source"])
def test_quote_binding_refuses_revision_change_after_admission(request, monkeypatch, origin, change):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install("fr")
    terms.install("fr")
    install_quote_fixture(engine, monkeypatch)
    main.show()
    main.activateWindow()
    app.processEvents()
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    main.consulted.refresh_guide()
    app.processEvents()
    owner = main.consulted
    assert owner._mining_quote_context is not None
    original = owner._bind_mining_quotes
    seen = []

    def race(facets, model, admission):
        assert engine.ranking_epoch_matches(model.get("ranking_epoch"))
        assert model["cache_source_revision"] == main.sheet_cache.source_revision(TWIN, "guide")
        assert owner._cache_commands_current and not owner._guide_stale
        seen.append(origin)
        model = dict(model)
        if change == "epoch":
            monkeypatch.setattr(engine, "_ranking_epoch", model["ranking_epoch"] + "-changed")
        elif change == "source":
            main.sheet_cache.invalidate(TWIN, sections=("guide",))
        elif change == "missing_epoch":
            model.pop("ranking_epoch")
        else:
            model.pop("cache_source_revision")
        return original(facets, model, admission)

    monkeypatch.setattr(owner, "_bind_mining_quotes", race)
    if origin == "cache":
        assert owner._try_cached_guide()
    else:
        seconds[0] += 61
        owner.refresh_guide()
    app.processEvents()
    assert seen == [origin]
    assert owner._mining_quote_context is None
    browser = owner.facet_texts["mining"]
    assert "Détail des cotes indisponible : actualisation nécessaire." in browser.toPlainText()
    assert "emerit-mining-quotes:" not in browser.toHtml()
    assert owner._mining_quote_dialog is None


@pytest.mark.parametrize("change", ["epoch", "source"])
def test_quote_click_rechecks_the_admitted_original_tokens(request, monkeypatch, change):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install("fr")
    terms.install("fr")
    install_quote_fixture(engine, monkeypatch)
    main.show()
    main.activateWindow()
    app.processEvents()
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    main.consulted.refresh_guide()
    app.processEvents()
    owner = main.consulted
    context = owner._mining_quote_context
    assert context is not None
    assert context[6] == main.sheet_cache.source_revision(TWIN, "guide")
    assert engine.ranking_epoch_matches(context[7])
    if change == "epoch":
        monkeypatch.setattr(engine, "_ranking_epoch", context[7] + "-changed")
    else:
        main.sheet_cache.invalidate(TWIN, sections=("guide",))
    browser = owner.facet_texts["mining"]
    owner._follow_document_link(QUrl(context[0]), browser)
    app.processEvents()
    assert owner._mining_quote_context is None
    assert owner._mining_quote_dialog is None
    assert "Détail des cotes indisponible : actualisation nécessaire." in browser.toPlainText()


@pytest.mark.parametrize("interruption", ["wheel", "focus", "navigation", "source", "scroll", "other_anchor"])
def test_deferred_quote_reveal_does_not_override_intervening_change(request, monkeypatch, interruption):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install("fr")
    terms.install("fr")
    install_quote_fixture(engine, monkeypatch)
    main.resize(944, 1000)
    main.show()
    main.activateWindow()
    app.processEvents()
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    main.consulted.refresh_guide()
    app.processEvents()
    owner = main.consulted
    browser = owner.facet_texts["mining"]
    context = owner._mining_quote_context
    assert context is not None
    browser.setFocus(Qt.FocusReason.OtherFocusReason)
    for _ in range(80):
        callbacks = []
        with monkeypatch.context() as timer:
            timer.setattr(QTimer, "singleShot", lambda _delay, _parent, callback, out=callbacks: out.append(callback))
            QTest.keyClick(browser, Qt.Key.Key_Tab)
        assert len(callbacks) == 1
        if browser.textCursor().charFormat().anchorHref() == context[0]:
            break
        callbacks[0]()
        app.processEvents()
    assert browser.textCursor().charFormat().anchorHref() == context[0]
    assert owner._mining_quote_reveal is not None
    outer = owner._guide_scroll
    bar = outer.verticalScrollBar()
    if interruption == "wheel":
        local = QPointF(5, 5)
        global_pos = QPointF(outer.viewport().mapToGlobal(QPoint(5, 5)))
        wheel = QWheelEvent(
            local,
            global_pos,
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        QApplication.sendEvent(outer.viewport(), wheel)
        assert owner._mining_quote_reveal is None
    elif interruption == "focus":
        owner.here_copy.setFocus(Qt.FocusReason.OtherFocusReason)
        assert main.focusWidget() is owner.here_copy
    elif interruption == "navigation":
        owner._show_loading(TWIN + 1, "Other synthetic system")
        assert owner._mining_quote_reveal is None
    elif interruption == "source":
        main.sheet_cache.invalidate(TWIN, sections=("guide",))
    elif interruption == "scroll":
        assert bar.maximum() > bar.value()
        bar.setValue(bar.value() + 1)
    else:
        cursor = QTextCursor(browser.document())
        cursor.setPosition(0)
        browser.setTextCursor(cursor)
        assert browser.textCursor().charFormat().anchorHref() != context[0]
    before = bar.value()
    callbacks[0]()
    assert bar.value() == before
    assert owner._mining_quote_reveal is None
