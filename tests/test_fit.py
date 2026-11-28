# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Tenir à l'écran (décisions 12 et 14) : rangées qui passent à la ligne, textes coupés avec leur infobulle, largeurs
de colonnes, géométrie mémorisée et écran d'ouverture. Hors écran : les polices de secours faussent les largeurs,
alors ces tests vérifient la mécanique et la structure ; les largeurs réelles se mesurent avec les polices Windows
(outil de mesure de la tranche, fenêtre jamais montrée)."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit.config import Settings

pytest.importorskip("PySide6")

NOW = datetime(2026, 9, 27, 20, 0, tzinfo=UTC)


@pytest.fixture
def qapp(monkeypatch: pytest.MonkeyPatch) -> Any:
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _block(width: int, height: int = 20) -> Any:
    from PySide6.QtWidgets import QWidget

    widget = QWidget()
    widget.setFixedSize(width, height)
    return widget


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("size", [9, 12, 16])
def test_discord_preview_table_uses_a_readable_fixed_width_font(qapp: Any, language: str, size: int) -> None:
    from PySide6.QtGui import QFont, QFontInfo, QFontMetricsF
    from PySide6.QtWidgets import QTextBrowser

    from emerit import i18n, share

    lang = i18n.lang(language)
    factions = [
        {"faction": "W" * 22, "influence": 0.4, "delta_tick": 0.01},
        {"faction": "Unknown", "influence": 0.3, "delta_tick": None},
    ]
    table = share.influence_table(factions, lang=lang)
    payload = {"embeds": [{"title": "System", "fields": [{"name": "Factions", "value": table}]}]}
    before = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    copied = share.to_markdown(payload, limit=None, lang=lang)
    browser = QTextBrowser()
    try:
        browser.setFont(QFont(browser.font().family(), size))
        browser.resize(698, 500)
        browser.setHtml(share.preview_html(payload, now=NOW, lang=lang))
        browser.show()
        qapp.processEvents()
        cursor = browser.document().find("W" * 22)
        assert not cursor.isNull()
        font = cursor.charFormat().font()
        metrics = QFontMetricsF(font)
        assert QFontInfo(font).fixedPitch()
        assert font.pointSizeF() == pytest.approx(size)
        assert metrics.horizontalAdvance("iiii") == pytest.approx(metrics.horizontalAdvance("WWWW"))
        for character in "0123456789+-,.é›":
            assert metrics.inFontUcs4(ord(character))
            assert metrics.horizontalAdvance(character) == pytest.approx(metrics.horizontalAdvance("W"))
        assert browser.horizontalScrollBar().maximum() == 0
        other = browser.document().find("Unknown")
        assert not other.isNull()
        assert cursor.block().layout().lineCount() == 1
        assert other.block().layout().lineCount() == 1
        assert json.dumps(payload, ensure_ascii=False, sort_keys=True) == before
        assert share.to_markdown(payload, limit=None, lang=lang) == copied
    finally:
        browser.close()
        browser.deleteLater()
        qapp.processEvents()


# --- FlowLayout ------------------------------------------------------------------------------------------------


def test_flow_layout_wraps_and_reports_its_height_for_a_width(qapp: Any) -> None:
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QWidget

    from emerit.app.fit import FlowLayout

    host = QWidget()
    flow = FlowLayout(host, spacing=10, line_spacing=5)
    blocks = [_block(100) for _ in range(5)]
    for block in blocks:
        flow.addWidget(block)
    assert flow.hasHeightForWidth()
    assert flow.sizeHint().width() == 5 * 100 + 4 * 10  # tout sur une ligne quand la place le permet
    assert flow.minimumSize().width() == 100  # jamais plus large que son plus large élément
    assert flow.heightForWidth(1000) == 20
    assert flow.heightForWidth(250) == 3 * 20 + 2 * 5  # deux par ligne : trois lignes
    flow.setGeometry(QRect(0, 0, 250, 70))
    assert [(b.x(), b.y()) for b in blocks] == [(0, 0), (110, 0), (0, 25), (110, 25), (0, 50)]
    # un élément caché ne prend pas de place ; la rangée reprend une ligne de moins
    blocks[0].hide()
    flow.invalidate()
    assert flow.heightForWidth(250) == 2 * 20 + 5


def test_flow_layout_gives_the_spare_room_to_stretch_and_squeezes_a_long_text(qapp: Any) -> None:
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QLineEdit, QWidget

    from emerit.app.fit import ELIDE_KEEP, ElidedLabel, FlowLayout

    host = QWidget()
    flow = FlowLayout(host, spacing=10, line_spacing=5)
    first, edit = _block(100), QLineEdit()
    edit.setMaximumWidth(400)
    flow.addWidget(first)
    flow.addWidget(edit, 1)
    flow.setGeometry(QRect(0, 0, 800, 30))
    assert edit.width() == 400  # la place qui reste, jusqu'à son maximum
    # un texte un peu trop long se coupe au lieu de renvoyer la fin de la rangée à la ligne suivante
    host2 = QWidget()
    flow2 = FlowLayout(host2, spacing=10, line_spacing=5)
    label = ElidedLabel("distances depuis Col 999 Sector QQ-Q a0-01 (ta position)")
    head, tail = _block(100), _block(100)
    flow2.addWidget(head)
    flow2.addWidget(label)
    flow2.addWidget(tail)
    natural = label.sizeHint().width()
    room = 100 + 10 + natural + 10 + 100 - 20
    assert flow2.heightForWidth(room) == max(20, label.sizeHint().height())
    host2.resize(room, 40)
    host2.show()  # hors écran : le texte se coupe à son premier affichage
    qapp.processEvents()
    assert label.width() == natural - 20 and label.is_elided()
    assert tail.geometry().center().y() == head.geometry().center().y()  # sur la même ligne
    host2.hide()
    # trop court même serré : la rangée passe à la ligne, le texte garde au moins sa part
    assert flow2.heightForWidth(100 + 10 + int(natural * ELIDE_KEEP) - 30) > 40


def test_flow_layout_cuts_the_longest_text_first(qapp: Any) -> None:
    """Un nom court (la faction résolue) reste entier à côté d'une longue phrase qui peut rendre la place."""
    from PySide6.QtWidgets import QWidget

    from emerit.app.fit import ElidedLabel, FlowLayout

    host = QWidget()
    flow = FlowLayout(host, spacing=10, line_spacing=5)
    short = ElidedLabel("→ Survey Union.")
    long = ElidedLabel("calculé à 21:45 · distances depuis Lumen Vale · tick dans 3 j 12 h 30 min")
    flow.addWidget(_block(100))
    flow.addWidget(short)
    flow.addWidget(long, 1)
    wanted = 100 + 10 + short.sizeHint().width() + 10 + long.sizeHint().width()
    host.resize(wanted - 60, 40)
    host.show()
    qapp.processEvents()
    assert short.width() == short.sizeHint().width() and not short.is_elided()
    assert long.width() == long.sizeHint().width() - 60 and long.is_elided()
    host.hide()


# --- ElidedLabel et cellules -----------------------------------------------------------------------------------


def test_elided_label_keeps_the_full_text_and_shows_it_in_its_tooltip(qapp: Any) -> None:
    from emerit.app.fit import ElidedLabel, elided_tip

    text = "calculé à 21:05 · distances depuis Col 999 Sector QQ-Q a0-01 · tick dans 3 j 12 h"
    label = ElidedLabel(text)
    label.setToolTip("aide de la ligne")
    label.show()  # hors écran : un widget caché ne reçoit pas ses redimensionnements
    assert label.minimumSizeHint().width() < label.sizeHint().width()
    label.resize(80, 20)
    assert label.text() == text and label.is_elided()
    assert label.toolTip() == f"{text}\n\naide de la ligne"
    assert "…" in super(ElidedLabel, label).text()  # ce qui s'affiche est coupé
    label.resize(label.sizeHint().width() + 10, 20)
    assert not label.is_elided() and label.toolTip() == "aide de la ligne"
    label.setText("court")
    assert label.text() == "court" and not label.is_elided()
    label.hide()
    # cellule d'un tableau : le texte entier d'abord, puis son infobulle, sans répétition
    assert elided_tip("Arissa Lavigny-Duval", "observé le 25/09") == "Arissa Lavigny-Duval\n\nobservé le 25/09"
    assert elided_tip("Beta", "Beta ; double-clic : fiche") == "Beta ; double-clic : fiche"
    assert elided_tip("Gamma", None) == "Gamma"


def test_an_elided_label_can_take_two_lines(qapp: Any) -> None:
    """Décision 51 (lot C, M-01) : la phrase du verdict d'Ici passe sur deux lignes au plus quand elle ne tient pas,
    entre deux mots (une espace insécable tient « 10 t » ensemble), la seconde coupée par « … » au besoin ; texte
    entier en infobulle ; la hauteur suit le nombre de lignes."""
    from emerit.app.fit import ElidedLabel, clamp_lines

    text = "2 foreuses posées : relève-les sans les reposer, puis rentre vendre ; plus que 10\xa0t de place à bord"
    label = ElidedLabel(text, lines=2)
    label.show()
    metrics = label.fontMetrics()
    full = metrics.horizontalAdvance(text)
    label.resize(full + 20, 40)
    assert label.shown_text() == text and not label.is_elided()
    one_line = label.sizeHint().height()
    label.resize(int(full * 0.6), 40)  # deux lignes suffisent
    shown = label.shown_text()
    assert shown.count("\n") == 1 and "…" not in shown and shown.replace("\n", " ") == text
    assert "10\xa0t" in shown and label.sizeHint().height() > one_line
    label.resize(int(full * 0.3), 40)  # plus de deux lignes : la seconde se coupe, la consigne reste
    shown = label.shown_text()
    assert shown.count("\n") == 1 and shown.endswith("…") and label.is_elided()
    assert shown.replace("\n", " ").startswith("2 foreuses posées : relève-les") and label.toolTip() == text
    label.hide()
    # sans place, ou avec assez de place : le texte tel quel
    assert clamp_lines(text, metrics, 0, 2) == (text, False)
    assert clamp_lines("court", metrics, 500, 2) == ("court", False)


def test_a_cut_cell_tooltip_is_bound_to_its_cell(qapp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Comme l'infobulle ordinaire : bornée au rectangle de la cellule, elle se ferme quand la souris le quitte."""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QStyleOptionViewItem, QTableWidget, QTableWidgetItem

    from emerit.app import fit

    shown: list[tuple[Any, ...]] = []

    class Tip:
        @staticmethod
        def showText(*args: Any) -> None:  # noqa: N802 - API Qt
            shown.append(args)

    monkeypatch.setattr(fit, "QToolTip", Tip)
    table = QTableWidget(1, 1)
    table.setItemDelegate(fit.ElidingDelegate(table))
    table.setItem(0, 0, QTableWidgetItem("Col 999 Sector QQ-Q a0-01, un nom bien trop long pour sa colonne"))
    table.setColumnWidth(0, 60)
    table.show()
    qapp.processEvents()
    index = table.model().index(0, 0)
    option = QStyleOptionViewItem()
    table.initViewItemOption(option)
    option.rect = table.visualRect(index)
    event = QHelpEvent(QEvent.Type.ToolTip, option.rect.center(), table.viewport().mapToGlobal(option.rect.center()))
    assert table.itemDelegate().helpEvent(event, table, option, index)
    _pos, text, widget, rect = shown[-1]
    assert text.startswith("Col 999 Sector") and widget is table.viewport() and rect == table.visualRect(index)
    table.hide()


# --- largeurs de colonnes -------------------------------------------------------------------------------------


def test_fit_widths_lowers_a_common_ceiling_on_the_widest_columns_first() -> None:
    from emerit.app.fit import fit_widths, lower_ceiling

    # tout tient : les notes (colonne 3) prennent la place qui reste ; une colonne cachée reste à 0
    assert fit_widths([50, 120, 0, 300], 600, preferred=[50, 80, 0, 100], minimum=[50, 40, 0, 100], filler=3) == [
        50,
        120,
        0,
        430,
    ]
    # trop large : les notes rendent d'abord jusqu'à leur largeur retenue, puis la colonne la plus large ce qu'il
    # faut ; la plus courte (90) reste entière tant que la plus large peut rendre la place ; les chiffres (colonne 0)
    # ne bougent pas
    widths = fit_widths([50, 120, 90, 900], 400, preferred=[50, 80, 60, 150], minimum=[50, 40, 30, 150], filler=3)
    assert widths == [50, 110, 90, 150]
    # plus serré : sous leur part, jusqu'à leur en-tête, par le même plafond commun
    widths = fit_widths([50, 120, 90, 900], 300, preferred=[50, 80, 60, 150], minimum=[50, 40, 30, 150], filler=3)
    assert widths == [50, 50, 50, 150]
    # même serrées à leur en-tête, les colonnes ne tiendraient pas : chacune à son plancher, le tableau défile le
    # moins possible
    widths = fit_widths([50, 120, 90, 900], 250, preferred=[50, 80, 60, 150], minimum=[50, 40, 30, 150], filler=3)
    assert widths == [50, 40, 30, 150]
    # sans part ni minimum, rien ne se coupe
    assert fit_widths([50, 60], 80) == [50, 60]
    # plus de place ne rend jamais une colonne plus étroite (colonnes des Destinations à 1920 : chiffres, système,
    # puissance, état, effet, hotspots, station, statut, notes)
    natural = [32, 171, 117, 66, 110, 263, 225, 118, 900]
    preferred = [32, 104, 84, 66, 110, 216, 108, 118, 160]
    minimum = [32, 104, 84, 66, 110, 58, 48, 118, 160]
    previous = None
    for available in range(700, 2100, 7):
        widths = fit_widths(natural, available, preferred=preferred, minimum=minimum, filler=8)
        assert sum(widths) == max(available, sum(minimum)), available
        if previous is not None:
            assert all(now >= before for now, before in zip(widths, previous, strict=True)), available
        previous = widths
    # au plafond, les pixels qui restent vont aux premières colonnes coupées
    assert lower_ceiling([100, 40, 90], [10, 10, 10], 181) == [71, 40, 70]


# --- géométrie de la fenêtre -----------------------------------------------------------------------------------


def test_fit_rect_brings_the_window_back_whole_on_a_present_screen(qapp: Any) -> None:
    from PySide6.QtCore import QMargins, QRect, QSize

    from emerit.app.fit import fit_rect, initial_rect

    primary, second = QRect(0, 0, 1920, 1040), QRect(1920, 0, 2560, 1400)
    # sur le second écran, entière : rien ne bouge
    assert fit_rect(QRect(2000, 100, 1600, 900), [primary, second]) == QRect(2000, 100, 1600, 900)
    # second écran débranché : la fenêtre revient sur l'écran principal, à sa taille
    assert fit_rect(QRect(2000, 100, 1600, 900), [primary]) == QRect(320, 100, 1600, 900)
    # venue d'un écran plus grand : bornée à la zone utile, jamais sous le minimum que l'écran permet
    assert fit_rect(QRect(-50, -20, 2400, 1300), [primary], QSize(1520, 0)) == QRect(0, 0, 1920, 1040)
    assert fit_rect(QRect(10, 10, 900, 600), [primary], QSize(1520, 0)).width() == 1520
    # le cadre compte : la barre de titre (31 px sous Windows 11) reste sur l'écran, la fenêtre se saisit encore
    frame = QMargins(0, 31, 0, 0)
    at_125 = QRect(0, 0, 1536, 816)  # un 1080p réglé à 125 %, barre des tâches déduite
    fitted = fit_rect(QRect(96, 52, 1728, 928), [at_125], QSize(1520, 602), frame)  # mémorisée à 100 %
    assert at_125.contains(fitted.marginsAdded(frame)) and fitted.size() == QSize(1536, 785)
    ultra, side = QRect(0, 0, 3440, 1392), QRect(3440, 962, 1920, 1080)
    fitted = fit_rect(QRect(3440, 962, 1920, 1080), [ultra, side], QSize(1520, 602), frame)
    assert side.contains(fitted.marginsAdded(frame)) and fitted.top() == 962 + 31
    # sans géométrie connue : une part de l'écran, centrée, bornée, au moins le minimum, cadre compris
    assert initial_rect(primary, QSize(1520, 0)) == QRect(96, 52, 1728, 936)
    small = QRect(0, 0, 1536, 824)
    assert initial_rect(small, QSize(1520, 0)) == QRect(8, 41, 1520, 741)
    assert small.contains(initial_rect(small, QSize(1520, 602), frame=frame).marginsAdded(frame))
    wide = QRect(0, 0, 3440, 1392)  # un écran ultra-large n'y gagne que du vide : 1920 × 1080 au plus
    assert initial_rect(wide, QSize(1520, 0)) == QRect(760, 156, 1920, 1080)


def test_a_truncated_or_foreign_geometry_blob_is_refused(qapp: Any) -> None:
    from PySide6.QtWidgets import QMainWindow

    from emerit.app.fit import geometry_blob_ok

    window = QMainWindow()
    window.resize(1600, 900)
    blob = bytes(window.saveGeometry().data())
    assert geometry_blob_ok(blob)
    assert not geometry_blob_ok(blob[: len(blob) // 2])  # restoreGeometry l'accepterait : 1 px de haut
    assert not geometry_blob_ok(blob[:8])  # l'en-tête seul
    assert not geometry_blob_ok(b"rien d'une geometrie, vraiment rien du tout, sur soixante-six octets et plus")


def _window(settings: Settings, **kwargs: Any) -> tuple[Any, Any]:
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, **kwargs)
    return engine, MainWindow(engine, settings)


def _close(engine: Any, *windows: Any) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from shiboken6 import isValid

    from emerit.app.qt import ViewWorker

    active = [window for window in windows if window is not None]
    assert all(isValid(window) for window in active)
    for window in active:
        for timer in window.findChildren(QTimer):
            timer.stop()
        engine.unsubscribe(window.listener)
        window._close_opening()
        window._detach_back_filter()
        window.stop_views()
        workers = [value for value in vars(window).values() if isinstance(value, ViewWorker)]
        nearby = getattr(getattr(window, "rare_nearby_panel", None), "_worker", None)
        if isinstance(nearby, ViewWorker):
            workers.append(nearby)
        for worker in workers:
            worker.stop()
            assert not worker._thread.is_alive()
    engine.stop()
    for window in active:
        window.deleteLater()
        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        assert not isValid(window)


def test_window_geometry_and_splitters_are_restored(settings: Settings, qapp: Any) -> None:
    from PySide6.QtCore import QRect

    from emerit.app.fit import client_area
    from emerit.app.qt import GEOMETRY_KEY, SPLITTERS_KEY
    from emerit.collector import prepare_database

    prepare_database(settings)
    engine, first = _window(settings)
    second = third = restored = None
    try:
        first.restore_window_state()  # rien de mémorisé : taille initiale bornée à l'écran (hors écran : 800 px)
        area = client_area(qapp.primaryScreen().availableGeometry(), first._frame)
        # aucun minimum imposé, sauf la largeur de l'écran quand le contenu le dépasse (l'écran factice des tests)
        assert area.contains(first.geometry()) and first.minimumWidth() <= area.width()
        first.show()
        wanted = QRect(area.left(), area.top() + 40, area.width(), area.height() - 80)
        first.setGeometry(wanted)
        qapp.processEvents()
        first.here.here_splitter.setSizes([100, 300])
        # comme ta main sur le séparateur : sans elle, E au-dessus des documents suit son contenu et rien ne se mémorise
        first.here.here_splitter.splitterMoved.emit(100, 1)
        sizes = first.here.here_splitter.sizes()
        first.save_window_state()
        assert base64.b64decode(engine.ui_state(GEOMETRY_KEY) or "", validate=True)
        # la page « Ton bilan » et la fiche n'ont jamais été affichées : leurs séparateurs ne se mémorisent pas
        # l'écran Ici garde ses deux partages : en colonnes et, l'écran factice étant étroit, E au-dessus des documents
        assert set(json.loads(engine.ui_state(SPLITTERS_KEY) or "{}")) == {"here", "here_stacked"}
        _engine2, second = engine, type(first)(engine, settings)
        second.restore_window_state()
        second.show()
        qapp.processEvents()
        assert second.geometry() == wanted and second.here.here_splitter.sizes() == sizes
        second.hide()
        assert second.restored_splitters == {"here"}
        # maximisée : l'état revient avec la géométrie
        first.showMaximized()
        qapp.processEvents()
        first.save_window_state()
        third = type(first)(engine, settings)
        third.restore_window_state()
        assert third.isMaximized()
        # la fermeture mémorise aussi : ici sans icône de notification, la fenêtre se ferme vraiment
        first.showNormal()
        first.setGeometry(wanted.adjusted(0, 10, 0, 0))
        first.close()
        restored = type(first)(engine, settings)
        restored.restore_window_state()
        assert restored.geometry() == wanted.adjusted(0, 10, 0, 0)
    finally:
        _close(engine, first, second, third, restored)


def test_a_splitter_never_shown_keeps_its_stored_position(settings: Settings, qapp: Any) -> None:
    """Fermer Emerit sans avoir ouvert le Bilan ne remplace pas le partage mémorisé de son tableau et de son rapport par
    un partage à 0 px (lot B, tranche 2 : le rapport était sur la page « Ton bilan » de Stratégie)."""
    from emerit.app.qt import SPLITTERS_KEY
    from emerit.collector import prepare_database

    prepare_database(settings)
    engine, window = _window(settings)
    try:
        engine.set_ui_state(SPLITTERS_KEY, json.dumps({"recap_report": "AAAA/wAAAAEAAAACAAADcAAAAk4A"}))
        window.show()
        qapp.processEvents()
        window.save_window_state()
        states = json.loads(engine.ui_state(SPLITTERS_KEY) or "{}")
        assert states["recap_report"] == "AAAA/wAAAAEAAAACAAADcAAAAk4A" and "here" in states
        # l'onglet des sessions du Bilan ouvert, le rapport jamais montré : toujours rien à retenir
        squad = window.squad_page
        window.show_recap("sessions")
        qapp.processEvents()
        window.save_window_state()
        assert json.loads(engine.ui_state(SPLITTERS_KEY) or "{}")["recap_report"] == "AAAA/wAAAAEAAAACAAADcAAAAk4A"
        # le Bilan et son rapport vus, puis fermeture depuis un autre écran : son partage est retenu
        window.show_recap("merits")
        qapp.processEvents()
        squad.report_split.setSizes([900, 500])
        window.tabs.setCurrentWidget(window.guide_page)
        qapp.processEvents()
        window.save_window_state()
        stored = json.loads(engine.ui_state(SPLITTERS_KEY) or "{}")["recap_report"]
        assert stored != "AAAA/wAAAAEAAAACAAADcAAAAk4A"
        window.hide()
    finally:
        _close(engine, window)


def test_the_geometry_is_written_before_the_process_ends(settings: Settings, qapp: Any) -> None:
    """Fin de session Windows : Qt émet aboutToQuit puis tue le processus ; les écritures de la fenêtre partent sans
    l'attendre (application), alors la géométrie s'écrit et s'attend à ce moment-là."""
    from emerit.app.qt import GEOMETRY_KEY
    from emerit.collector import prepare_database

    prepare_database(settings)
    engine, window = _window(settings, background_writes=True)
    try:
        window.save_before_quit()
        assert base64.b64decode(engine.ui_state(GEOMETRY_KEY) or "", validate=True)
    finally:
        _close(engine, window)


def test_the_tray_brings_the_window_back_as_it_was(settings: Settings, qapp: Any) -> None:
    """Agrandie, cachée dans la zone de notification, réaffichée : toujours agrandie (showNormal la rétrécissait)."""
    engine, window = _window(settings)
    try:
        window.showMaximized()
        qapp.processEvents()
        window.hide()
        window.show_window()
        qapp.processEvents()
        assert window.isMaximized() and window.isVisible()
        window.showMinimized()
        qapp.processEvents()
        window.show_window()
        assert not window.isMinimized()
        window.hide()
    finally:
        _close(engine, window)


def test_unreadable_or_foreign_geometry_falls_back_inside_a_present_screen(
    settings: Settings, qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import QRect, QSize

    from emerit.app.fit import client_area, initial_rect
    from emerit.app.qt import GEOMETRY_KEY, SPLITTERS_KEY, MainWindow
    from emerit.collector import prepare_database

    prepare_database(settings)
    engine, window = _window(settings)
    other = None
    try:
        area = qapp.primaryScreen().availableGeometry()
        window.restore_window_state()
        frame = window._frame
        room = client_area(area, frame).width()
        hint = window.minimumSizeHint()
        # aucun minimum imposé, sauf un écran plus étroit que le contenu (l'écran factice des tests l'est)
        minimum = QSize(min(hint.width(), room), hint.height())
        expected = initial_rect(area, minimum, frame=frame)
        half = base64.b64encode(bytes(window.saveGeometry().data())[:33]).decode("ascii")  # tronquée
        for broken in ("pas du base64 !", base64.b64encode(b"rien d'une geometrie").decode("ascii"), half):
            engine.set_ui_state(GEOMETRY_KEY, broken)
            engine.set_ui_state(SPLITTERS_KEY, "{pas du json")
            window.setGeometry(QRect(1, 32, 900, 1))
            window.restore_window_state()
            assert window.geometry() == expected, broken
        # une géométrie mémorisée sur un second écran, loin à droite, revient sur un écran présent
        window.setGeometry(QRect(area.right() + 1500, area.top() + 50, 800, 500))
        window.save_window_state()
        monkeypatch.setattr(MainWindow, "_screen_areas", staticmethod(lambda: [QRect(area)]))
        other = MainWindow(engine, settings)
        other.restore_window_state()
        assert area.contains(other.geometry().marginsAdded(other._frame))
    finally:
        _close(engine, window, other)


def test_on_a_narrow_screen_the_window_fits_without_an_imposed_minimum(
    settings: Settings, qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un portable réglé à 150 % (1 280 px) : aucune largeur minimale n'est imposée, la fenêtre y tient entière."""
    from PySide6.QtCore import QRect

    from emerit.app.qt import MainWindow

    engine, window = _window(settings)
    try:
        laptop = QRect(0, 0, 1280, 672)
        monkeypatch.setattr(MainWindow, "_screen_areas", staticmethod(lambda: [laptop, QRect(1280, 0, 1920, 1040)]))
        window.restore_window_state()
        assert window.minimumWidth() == 0
        assert laptop.contains(window.frameGeometry()) or laptop.marginsRemoved(window._frame).contains(
            window.geometry()
        )
    finally:
        _close(engine, window)


def test_first_launch_without_a_database_opens_at_a_bounded_size(settings: Settings, qapp: Any) -> None:
    engine, window = _window(settings)
    try:
        assert not settings.db_path.is_file()
        window.restore_window_state()
        assert qapp.primaryScreen().availableGeometry().contains(window.geometry())
        window.save_window_state()  # sans base : rien à mémoriser, rien ne casse
    finally:
        _close(engine, window)


# --- écran d'ouverture (décision 14) ---------------------------------------------------------------------------


def test_opening_screen_follows_the_game_session() -> None:
    from emerit.app.present import opening_screen

    playing = {"in_game": True, "last_journal_at": _stamp(NOW - timedelta(minutes=14))}
    assert opening_screen(playing, NOW) == "guide"
    assert opening_screen({**playing, "last_journal_at": _stamp(NOW - timedelta(minutes=16))}, NOW) == "strategy"
    assert opening_screen({**playing, "in_game": False}, NOW) == "strategy"  # arrêt du jeu depuis la position
    # écrit juste après l'ouverture : récent ; deux heures d'avance : une horloge déréglée, pas une session
    assert opening_screen({**playing, "last_journal_at": _stamp(NOW + timedelta(minutes=1))}, NOW) == "guide"
    assert opening_screen({**playing, "last_journal_at": _stamp(NOW + timedelta(hours=2))}, NOW) == "strategy"
    assert opening_screen({"in_game": True, "last_journal_at": "hier"}, NOW) == "strategy"
    assert opening_screen({"in_game": True}, NOW) == "strategy"
    assert opening_screen(None, NOW) == "strategy"


def _arrive(minutes_ago: float) -> dict[str, Any]:
    return {
        "timestamp": _stamp(NOW - timedelta(minutes=minutes_ago)),
        "event": "Location",
        "StarSystem": "Lumen Vale",
        "SystemAddress": 42,
        "Docked": False,
    }


def test_the_live_tracker_dates_the_last_journal_event_of_any_kind(settings: Settings) -> None:
    from emerit.app.live import LiveTracker
    from emerit.rules import load_rules

    tracker = LiveTracker(settings, load_rules(settings.rules_file), lambda: NOW)
    tracker.feed_events([_arrive(30), {"timestamp": _stamp(NOW - timedelta(minutes=5)), "event": "Scan"}])
    state = tracker.snapshot(NOW)
    assert state["in_game"] and state["last_journal_at"] == _stamp(NOW - timedelta(minutes=5))
    assert state["last_event_at"] == _stamp(NOW - timedelta(minutes=30))  # le suivi, lui, ignore le scan
    # une ligne non retenue (musique, messages, équipement) date aussi la session
    assert tracker.saw(_stamp(NOW - timedelta(minutes=1)))
    assert not tracker.saw(_stamp(NOW - timedelta(minutes=3)))  # plus ancienne : rien ne bouge
    # un horodatage très en avance (horloge du PC déréglée) ne fige pas la session pour toujours
    assert not tracker.saw(_stamp(NOW + timedelta(hours=2)))
    assert tracker.snapshot(NOW)["last_journal_at"] == _stamp(NOW - timedelta(minutes=1))
    tracker.feed_events([{"timestamp": _stamp(NOW - timedelta(seconds=30)), "event": "Shutdown"}])
    assert not tracker.snapshot(NOW)["in_game"]


def test_the_journal_reader_reports_lines_it_does_not_retain(settings: Settings) -> None:
    import threading

    from emerit.journal.tailer import JournalTailer, last_timestamp
    from emerit.storage.writer import Writer
    from tests.conftest import write_journal

    write_journal(
        settings.journal_dir,
        "Journal.2026-09-27T190000.01.log",
        [
            {"timestamp": "2026-09-27T19:00:00Z", "event": "Fileheader", "part": 1, "gameversion": "4.4", "build": "r"},
            {"timestamp": "2026-09-27T19:50:00Z", "event": "Music", "MusicTrack": "Exploration"},
        ],
    )
    assert last_timestamp(settings.journal_dir) == "2026-09-27T19:50:00Z"
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    writer = Writer(settings.db_path, flush_interval=0.05)
    writer.start()
    assert writer.wait_ready(10)
    seen: list[str] = []
    try:
        tailer = JournalTailer(settings, writer, None, threading.Event(), on_seen=seen.append)
        tailer.run_once()
        assert seen == ["2026-09-27T19:50:00Z"]  # la musique n'est pas retenue, mais elle date la session
    finally:
        writer.stop(timeout=10)


def test_opening_screen_changes_once_on_new_journals_then_never_again(settings: Settings, qapp: Any) -> None:
    from emerit.app.qt import OPENING_RECHECK_SECONDS, OPENING_SETTLE_MS
    from emerit.collector import prepare_database

    prepare_database(settings)
    clock = {"now": NOW}
    engine, window = _window(settings, clock=lambda: clock["now"])
    try:
        engine.live.feed_events([_arrive(20), {"timestamp": _stamp(NOW - timedelta(minutes=14)), "event": "Docked"}])
        window.strategy_page.show_subtab("power")  # un autre sous-onglet : l'ouverture ramène à « Maintenant »
        window.start_opening()
        assert window.tabs.currentWidget() is window.guide_page  # session en cours
        assert window._opening_deadline.interval() == OPENING_RECHECK_SECONDS * 1000
        # l'horloge seule ne change rien : la session se juge à l'instant de l'ouverture
        clock["now"] = NOW + timedelta(minutes=2)
        window._recheck_opening()
        assert window.tabs.currentWidget() is window.guide_page and window._opening_open
        # un lot de journaux (le rattrapage du démarrage) : le jeu s'était arrêté ; réévaluation en fin de rafale
        engine.live.feed_events([{"timestamp": _stamp(NOW - timedelta(minutes=13)), "event": "Shutdown"}])
        window.on_engine_event("journal", {"rows": 1})
        assert window._opening_settle.isActive() and window._opening_settle.interval() == OPENING_SETTLE_MS
        window._recheck_opening()
        assert window.tabs.currentWidget() is window.strategy_page and window.strategy_page.stack.currentIndex() == 0
        assert not window._opening_deadline.isActive() and not window._opening_settle.isActive()
        # ensuite, plus jamais de bascule d'elle-même : ni nouvelle session, ni minuterie
        engine.live.feed_events([_arrive(0)])
        window.on_engine_event("live", {})
        assert not window._opening_settle.isActive()
        window._recheck_opening(final=True)
        assert window.tabs.currentWidget() is window.strategy_page
    finally:
        _close(engine, window)


def test_a_game_started_after_emerit_is_caught_in_the_first_seconds(settings: Settings, qapp: Any) -> None:
    """Le jeu démarre après Emerit : le menu principal (un en-tête seul) ne décide rien, la partie qui commence à
    +10 s ramène à Ici ; à l'échéance, plus rien ne change."""
    from emerit.collector import prepare_database

    prepare_database(settings)
    clock = {"now": NOW}
    engine, window = _window(settings, clock=lambda: clock["now"])
    try:
        window.start_opening()
        assert window.tabs.currentWidget() is window.strategy_page
        clock["now"] = NOW + timedelta(seconds=3)
        engine.live.feed_events([{"timestamp": _stamp(clock["now"]), "event": "Fileheader"}])
        window.on_engine_event("journal", {"rows": 1})
        window._recheck_opening()  # fin de rafale : même écran, l'ouverture reste ouverte
        assert window.tabs.currentWidget() is window.strategy_page and window._opening_open
        clock["now"] = NOW + timedelta(seconds=10)
        engine.live.feed_events([{**_arrive(0), "timestamp": _stamp(clock["now"])}])
        window.on_engine_event("journal", {"rows": 1})
        window._recheck_opening()
        assert window.tabs.currentWidget() is window.guide_page and not window._opening_open
    finally:
        _close(engine, window)


def test_opening_without_new_journals_closes_at_the_deadline(settings: Settings, qapp: Any) -> None:
    from emerit.collector import prepare_database

    prepare_database(settings)
    engine, window = _window(settings, clock=lambda: NOW)
    try:
        engine.live.feed_events([{**_arrive(14), "timestamp": _stamp(NOW - timedelta(minutes=14, seconds=50))}])
        window.start_opening()
        assert window.tabs.currentWidget() is window.guide_page
        window._opening_deadline.timeout.emit()  # trente secondes plus tard, rien de neuf
        assert window.tabs.currentWidget() is window.guide_page and not window._opening_open
    finally:
        _close(engine, window)


def test_first_launch_opens_here_after_the_welcome(settings: Settings, qapp: Any) -> None:
    """Vérification de la décision 14 : au premier lancement, l'accueil puis Ici ; rien ne change ensuite."""
    engine, window = _window(settings, clock=lambda: NOW)
    try:
        window.start_opening(first_launch=True)
        assert window.tabs.currentWidget() is window.guide_page and not window._opening_open
    finally:
        _close(engine, window)


def test_a_click_in_the_first_seconds_keeps_the_screen(settings: Settings, qapp: Any) -> None:
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from emerit.collector import prepare_database

    prepare_database(settings)
    clock = {"now": NOW}
    engine, window = _window(settings, clock=lambda: clock["now"])
    try:
        for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.NonClientAreaMouseButtonPress):
            window.start_opening()
            assert window.tabs.currentWidget() is window.strategy_page  # aucune session : Stratégie › Maintenant
            press = QMouseEvent(
                kind,
                QPointF(5, 5),
                QPointF(5, 5),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            # un clic quelconque (sur un onglet, il changerait d'écran) ; ou sur la barre de titre, pour glisser la
            # fenêtre vers un autre écran
            qapp.sendEvent(window.statusBar() if kind == QEvent.Type.MouseButtonPress else window, press)
            assert not window._opening_open  # tu as cliqué : l'écran ne changera plus de lui-même
            engine.live.feed_events([{**_arrive(0), "timestamp": _stamp(clock["now"])}])  # une session commence
            window.on_engine_event("journal", {"rows": 1})
            window._recheck_opening(final=True)
            assert window.tabs.currentWidget() is window.strategy_page
            engine.live.feed_events([{"timestamp": _stamp(clock["now"]), "event": "Shutdown"}])
    finally:
        _close(engine, window)


# --- structure : les rangées passent à la ligne, les textes des données se coupent --------------------------------


def test_the_control_bars_wrap_and_the_data_labels_elide(settings: Settings, qapp: Any) -> None:
    """Hors écran, les largeurs ne prouvent rien (polices de secours) : ce garde-fou vérifie que les barres qui
    débordaient à 1536 px sont des rangées qui passent à la ligne, que les libellés remplis par les données se
    coupent ou passent à la ligne, et que la fenêtre ne descend pas sous la largeur de la décision 12."""
    from PySide6.QtWidgets import QLayout, QScrollArea, QWidget

    from emerit.app.fit import NO_LOSS_WIDTH, ElidedLabel, FlowLayout, ScrollBody

    engine, window = _window(settings)
    try:

        def flows(widget: Any) -> int:
            found = 0
            stack: list[QLayout] = [widget.layout()]
            while stack:
                layout = stack.pop()
                if layout is None:
                    continue
                found += isinstance(layout, FlowLayout)
                for index in range(layout.count()):
                    item = layout.itemAt(index)
                    stack.append(item.layout())
                    if item.widget() is not None:
                        stack.append(item.widget().layout())
                    if isinstance(item.widget(), QScrollArea):
                        content = item.widget().widget()
                        if content is not None:
                            stack.append(content.layout())
                    if item.widget() is window.detail_split:  # la table et son détail (lot B, tranche 8)
                        stack += [window.detail_split.widget(i).layout() for i in range(window.detail_split.count())]
            return found

        # « Ce que j'évalue », filtres rapides suivis des puces et du tri, panneau des filtres avancés, pied de table
        assert flows(window.candidates_rank_page) == 4
        # The search owns its header, form and detail-action bars independently.
        search = window.mineral_search_panel
        assert sum(isinstance(widget.layout(), FlowLayout) for widget in (search, *search.findChildren(QWidget))) == 3
        # l'en-tête de l'écran Ici (nom et boutons ; ligne en clair et recherche), les relevés de pénalités et de RES
        advice_row = window.here.acquisition_advice_row
        assert isinstance(advice_row.layout(), FlowLayout) and flows(advice_row) == 1
        # The new categorical rail and time markers wrap independently of the four inherited bars.
        state_rail = window.here.here_gauge.rail
        marker_row = window.here.here_gauge.marker_row
        assert isinstance(state_rail.layout(), FlowLayout) and flows(state_rail) == 1
        assert isinstance(marker_row.layout(), FlowLayout) and flows(marker_row) == 1
        assert flows(window.guide_page) - flows(advice_row) - flows(state_rail) - flows(marker_row) == 4
        assert flows(window.strategy_page) >= 1  # barre de l'écran Stratégie
        for label in (
            window.here.penalties_info,
            window.here.res_note_info,
            window.here.res_absent_info,
            window.here.here_line,
            window.here.verdict_phrase,
            window.here.verdict_sale,
            window.here.hold_text,
            window.here.verdict_warning,
            window.here.elsewhere_label,
            window.here.readings_summary,
            window.strategy_page.info,
            window.strategy_page.tables["power"].legend,
            window.squad_page.info,
        ):
            assert isinstance(label, ElidedLabel)
        # l'avertissement du tri passe à la ligne ; le pied de table (double-clic, taux de référence) se coupe
        assert window.sort_hint_label.wordWrap() and isinstance(window.table_hint, ElidedLabel)
        # d'où partent les distances : dans la ligne de résumé de « Ce que j'évalue », qui se coupe (texte entier en
        # infobulle) au lieu de renvoyer « Recalculer » seul à la ligne suivante ; un départ inconnu dit à part, avant
        # le résumé, en couleur d'avertissement, et coupable lui aussi
        assert isinstance(window.profile_summary, ElidedLabel) and isinstance(window.profile_warning, ElidedLabel)
        window._show_reference({"name": "Kamadhenu", "mode": "profil", "known": False})
        assert window.profile_warning.text().startswith("⚠ coordonnées de Kamadhenu (profil) inconnues")
        assert not window.profile_warning.isHidden() and "Kamadhenu" not in window.profile_summary.text()
        window._show_reference({"name": "Kamadhenu", "mode": "profil", "known": True})
        assert window.profile_warning.isHidden() and "distances depuis Kamadhenu" in window.profile_summary.text()
        # la pastille de fraîcheur et « Recalculer » passent à la ligne d'un bloc, jamais le bouton seul
        assert window.freshness.parentWidget() is window.recompute_button.parentWidget()
        # la tuile de puissance passe à la ligne entre deux nombres, jamais au milieu de l'un d'eux
        assert isinstance(window.strategy_page.summary_power.parts_row, FlowLayout)
        assert isinstance(window.strategy_page.scroll.widget(), ScrollBody)
        # aucune largeur minimale imposée : la fenêtre s'ancre sur une moitié d'écran de 1920 (choix du 28/09/2026)
        assert window.minimumWidth() == 0
        # garde-fou grossier mais du bon côté : hors écran, les glyphes de secours sont environ deux fois plus larges
        # que Segoe UI ; un écran qui tient ici sous la largeur minimale y tient aussi avec les vraies polices. Une
        # rangée de contrôles ajoutée sans passer à la ligne le ferait échouer.
        window.show()
        for index in range(window.tabs.count()):
            window.tabs.setCurrentIndex(index)
            qapp.processEvents()
            assert window.tabs.widget(index).minimumSizeHint().width() <= NO_LOSS_WIDTH, window.tabs.tabText(index)
    finally:
        _close(engine, window)


def test_the_dashboard_ends_with_its_last_card(settings: Settings, qapp: Any) -> None:
    """Le contenu défilant du tableau de bord a la hauteur que demande sa largeur visible : plus de page de vide sous
    la dernière carte (sa hauteur minimale, calculée à la largeur minimale où tout passe à la ligne, l'emportait)."""
    from PySide6.QtWidgets import QLabel

    engine, window = _window(settings)
    try:
        page = window.strategy_page
        cards = []
        for _ in range(30):  # des cartes de texte qui passent à la ligne, comme les vraies
            card = QLabel("un système à défendre avant le tick, sa puissance, son écart et ce qu'il faut y faire " * 3)
            card.setWordWrap(True)
            page.sections_host.addWidget(card)
            cards.append(card)
        window.tabs.setCurrentWidget(page)
        window.resize(1520, 790)
        window.show()
        for _ in range(3):
            qapp.processEvents()
        body = page.scroll.widget()
        assert body.minimumSizeHint().height() == 0
        bottom = cards[-1].mapTo(body, cards[-1].rect().bottomLeft()).y()
        assert body.height() > page.scroll.viewport().height()  # le tableau défile
        assert body.height() - bottom <= 40  # la marge du bas, pas une page de vide
        window.hide()
    finally:
        _close(engine, window)


def test_a_column_widened_by_hand_keeps_its_width_in_the_see_all_pages(settings: Settings, qapp: Any) -> None:
    """Pages en tableau de Stratégie : une colonne élargie à la main au-delà du tableau garde ta largeur, même quand la
    barre de défilement qui apparaît change la taille du tableau ; chaque page a son tableau, donc ses largeurs (lot B,
    tranche 5) : une autre page part des siennes, et celle-ci garde les tiennes."""
    engine, window = _window(settings)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        window.resize(1520, 790)
        window.show()
        page.show_subtab("tick")
        page.apply_table(
            {
                "kind": "tick",
                "title": "Au tick",
                "subtitle": "",
                "columns": ["Système", "Ce qui se passe", "Écart"],
                "numeric": [2],
                "rows": [
                    {"address": 1, "cells": [("Lumen Vale", "Lumen Vale"), ("renforcé " * 12, "r"), ("12 %", 12)]}
                ],
            }
        )
        qapp.processEvents()
        header = page.table.horizontalHeader()
        wide = page.table.viewport().width() + 300
        header.resizeSection(1, wide)
        for _ in range(5):
            qapp.processEvents()
        assert header.sectionSize(1) == wide
        page.current_table().fit_columns()  # un nouvel ajustement (autre largeur de fenêtre) garde ton geste
        assert header.sectionSize(1) == wide
        page.open_table("power")  # une autre page, son tableau : ses largeurs à elle
        assert page.tables["power"].table._manual == {} and page.tables["tick"].table._manual == {1: wide}
        window.hide()
    finally:
        _close(engine, window)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_faction_table_keeps_rivals_readable_with_influence_units_and_respects_manual_width(
    settings: Settings, qapp: Any, language: str
) -> None:
    from copy import deepcopy
    from types import SimpleNamespace

    from PySide6.QtGui import QFont

    from emerit import i18n, strategy
    from emerit.app.strategy_tables import StrategyTable
    from emerit.msg import say
    from tests.test_share import _view
    from tests.test_strategy import NOW as STRATEGY_NOW
    from tests.test_strategy import RULES, _prefs

    conn, _view_data = _view(settings)
    page = None
    try:
        data = strategy.table(conn, RULES, _prefs(conn), "faction", STRATEGY_NOW)
        i18n.install(language)
        lang = i18n.lang(language)
        page = StrategyTable(SimpleNamespace(), "faction", say=lambda value: say(value, lang), cards_of=lambda _: [])
        page.resize(944, 650)
        page.apply(data)
        page.show()
        page.fit_columns()
        qapp.processEvents()
        table = page.table
        assert table.keys[4] == "Rivale"
        for row in range(table.rowCount()):
            rival = table.item(row, 4)
            assert rival is not None
            assert table.columnWidth(4) >= table.fontMetrics().horizontalAdvance(rival.text()) + 6
            for column in (3, 5, 6):
                value = table.item(row, column)
                if value is not None and value.text() != "-":
                    assert table.columnWidth(column) >= table.fontMetrics().horizontalAdvance(value.text()) + 6
        page.setFont(QFont(page.font().family(), 12))
        qapp.processEvents()
        qapp.processEvents()
        for row in range(table.rowCount()):
            rival = table.item(row, 4)
            assert rival is not None
            assert table.columnWidth(4) >= table.fontMetrics().horizontalAdvance(rival.text()) + 6
        long_data = deepcopy(data)
        long_name = "W" * 150
        long_data["rows"][0]["cells"][4] = (long_name, long_name)
        page.apply(long_data)
        qapp.processEvents()
        assert table.item(0, 4).text() == long_name
        assert table._floors[4] <= table._caps[4]
        assert table._floors[4] <= table.fontMetrics().horizontalAdvance("W" * 24)
        assert table.columnWidth(4) < table.fontMetrics().horizontalAdvance(long_name)
        page.resize(700, 650)
        page.fit_columns()
        qapp.processEvents()
        assert table.horizontalScrollBar().maximum() > 0
        table.setColumnHidden(4, True)
        table._measure()
        assert table.isColumnHidden(4)
        table.setColumnHidden(4, False)
        table._measure()
        table.horizontalHeader().resizeSection(4, 90)
        page.fit_columns()
        qapp.processEvents()
        assert table.columnWidth(4) == 90
    finally:
        if page is not None:
            page.close()
            page.deleteLater()
            qapp.processEvents()
        i18n.install("fr")
        conn.close()


def test_rich_text_keeps_a_number_in_one_block(qapp: Any) -> None:
    """L'analyseur HTML de Qt change l'espace fine insécable des milliers en espace ordinaire : « 6 853 » se coupait sur
    deux lignes dans une tuile étroite à 1536 px ; `rich` la remplace par l'espace insécable, qui survit."""
    from PySide6.QtGui import QTextDocument

    from emerit.app.fit import rich

    def raw(text: str) -> str:
        document = QTextDocument()
        document.setHtml(text)
        return document.toRawText()

    assert raw("déstabilisation 6 853") == "déstabilisation 6 853"  # le défaut de Qt, que `rich` contourne
    assert raw(rich("déstabilisation <b>6 853</b>")) == "déstabilisation 6 853"
