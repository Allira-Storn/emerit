# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""One palette for the window (decision D166): light and dark variants define the same names, the HTML documents
follow the chosen palette, and no window module writes a colour literal any more."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from emerit import sheet
from emerit.sheet import Document, Fact, Section, Table

WINDOW_MODULES = ("qt.py", "strategy_qt.py", "squad_qt.py", "welcome_qt.py")


def test_light_and_dark_palettes_define_the_same_names() -> None:
    from emerit.app import theme

    assert set(theme.names()) >= {"text", "muted", "danger", "ok", "warn", "heading", "series"}
    for name in theme.names():
        light, dark = getattr(theme.LIGHT, name), getattr(theme.DARK, name)
        assert type(light) is type(dark)
        if isinstance(light, str):
            assert re.fullmatch(r"#[0-9a-f]{6}", light) and re.fullmatch(r"#[0-9a-f]{6}", dark)
    assert len(theme.LIGHT.series) == len(theme.DARK.series) >= 6
    assert theme.SEVERITY["critique"] == "danger" and theme.STATUS["recommandable"] == "ok"
    assert set(theme.html_colors()) == set(sheet.HTML_COLORS)


def test_the_palette_follows_the_application_and_the_html_follows_the_palette(monkeypatch) -> None:
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication

    from emerit.app import theme

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    palette = QPalette(app.palette())
    palette.setColor(QPalette.ColorRole.Window, QColor("#ffffff"))
    app.setPalette(palette)
    assert not theme.is_dark() and theme.palette() is theme.LIGHT
    assert theme.color("danger") == theme.LIGHT.danger and theme.severity("critique") == theme.LIGHT.danger
    assert theme.status("exclu") == theme.LIGHT.danger and theme.status("recommandable") == theme.LIGHT.ok
    assert theme.sort_color(1) == theme.LIGHT.accent and theme.sort_color(9) == theme.LIGHT.warn
    assert "QFrame#card" in theme.frame_style(
        "card", "#123456"
    ) and "border-left: 5px solid #123456" in theme.frame_style("card", "#123456")
    palette.setColor(QPalette.ColorRole.Window, QColor("#202020"))
    app.setPalette(palette)
    assert theme.is_dark() and theme.palette() is theme.DARK
    assert theme.muted_style(8) == f"color: {theme.DARK.muted}; font-size: 8pt;"
    table = Table(("a",), [["1"], ["2"]], highlight=frozenset({1}))
    doc = Document(
        name="Doc",
        status="exclu",
        facts=[Fact("verdict", "Verdict", "STOP ici", strong=True)],
        sections=[Section("Titre", [("table", table)])],
    )
    dark_html = sheet.render_html_doc(doc, colors=theme.html_colors())
    assert theme.DARK.danger in dark_html and theme.DARK.highlight in dark_html and theme.DARK.heading in dark_html
    light_html = sheet.render_html_doc(doc)
    assert sheet.HTML_COLORS["danger"] in light_html and theme.DARK.danger not in light_html
    app.setPalette(QApplication.style().standardPalette())


def test_a_status_takes_the_colour_of_its_whole_key(monkeypatch) -> None:
    """« à vérifier » s'affichait gris : la valeur était coupée à la première espace, « à » n'est pas une clé."""
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication

    from emerit.app import theme

    assert sheet.STATUS_TONES == theme.STATUS
    tones = {
        "recommandable": "ok",
        "à vérifier": "warn",
        "exclu": "danger",
        "EXPLOITER": "ok",
        "RESTE": "ok",
        "NEXT": "warn",
    }
    for key, tone in {**tones, "STOP": "danger", "EXCLU": "danger"}.items():
        assert sheet.status_tone(key) == tone, key
        assert sheet.status_color(key) == sheet.HTML_COLORS[tone], key
    # la clé en tête de sa phrase : un verdict, un statut suivi de sa cause
    assert sheet.status_tone("STOP : soute pleine (64/64 t), va vendre") == "danger"
    assert sheet.status_tone("à vérifier ; score 412") == "warn"
    assert sheet.status_tone("exclu : permis requis") == "danger"
    # ni un mot qui commence comme une clé, ni un morceau de clé, ni une valeur vide
    for value in ("exclusif", "à", "à confirmer", "vérifier", "aucune vente exploitable connue", "?", "", None):
        assert sheet.status_tone(value) == "muted", value
        assert sheet.status_color(value) == sheet.HTML_COLORS["muted"], value
    # la clé la plus longue l'emporte quand l'une commence par l'autre
    assert sheet.status_tone("à vérifier", {"à": "danger", "à vérifier": "warn"}) == "warn"
    assert sheet.status_color("à vérifier", {"warn": "#123456", "muted": "#654321"}) == "#123456"
    document = Document(name="Doc", status="à vérifier", facts=[], sections=[])
    assert f'<span style="color:{sheet.HTML_COLORS["warn"]}">à confirmer sur place</span>' in sheet.render_html_doc(
        document
    )

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    palette = QPalette(app.palette())
    for window, shades in (("#ffffff", theme.LIGHT), ("#202020", theme.DARK)):
        palette.setColor(QPalette.ColorRole.Window, QColor(window))
        app.setPalette(palette)
        assert theme.status("à vérifier") == shades.warn != shades.muted
        assert theme.status("recommandable") == shades.ok and theme.status("exclu") == shades.danger
        assert theme.status("NEXT : ici Platinum") == shades.warn
        assert theme.status("à") == theme.status(None) == theme.status("inconnu") == shades.muted
    app.setPalette(QApplication.style().standardPalette())


def test_window_modules_write_no_colour_literal() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "emerit" / "app"
    for name in WINDOW_MODULES:
        text = (root / name).read_text(encoding="utf-8")
        if name == "qt.py":  # the fallback icon, drawn when the packaged image is missing
            text = text.replace('QColor("#14213d")', "").replace('QColor("#f2a900")', "")
        assert not re.search(r"#[0-9a-fA-F]{6}\b", text), f"colour literal left in {name}"


def test_a_status_shows_its_word_and_keeps_the_colour_of_its_key() -> None:
    """Lot A, décision du 27/09/2026 : tu lis « vérifié », « à confirmer sur place », « écarté » et les verdicts
    VENDRE, CHANGER D'ANNEAU, CONTINUER, À ÉVITER ; la base et le code gardent leurs clés, et la couleur vient de
    la clé : le mot affiché n'a pas de ton à lui (« à confirmer sur place » ne serait jamais ambre)."""
    from emerit import i18n
    from emerit.candidates import STATUS_LABELS, VERDICT_LABELS, status_label, status_title

    words = {key: status_label(key) for key in (*STATUS_LABELS, *VERDICT_LABELS)}
    assert words == {
        "recommandable": "vérifié",
        "à vérifier": "à confirmer sur place",
        "exclu": "écarté",
        "STOP": "VENDRE",
        "NEXT": "CHANGER D'ANNEAU",
        "EXPLOITER": "CONTINUER",
        "RESTE": "CONTINUER",
        "EXCLU": "À ÉVITER",
    }
    assert set(words) == set(sheet.STATUS_TONES)  # chaque clé qui a un mot a une couleur, et inversement
    for word in words.values():
        assert sheet.status_tone(word) == "muted", word
    assert status_label("critique") == "critique" and status_label(None) == "" and status_label("?") == "?"
    assert status_title("exclu") == "Écarté" and status_title("à vérifier") == "À confirmer sur place"
    # un fait coloré par sa clé : le verdict se lit CONTINUER, en vert
    doc = Document(
        name="Synthèse",
        status="EXPLOITER",
        facts=[
            Fact(
                "verdict",
                "Verdict",
                f"{status_label('EXPLOITER')} : viser Platinum",
                strong=True,
                status_key="EXPLOITER",
            )
        ],
        sections=[],
    )
    html = sheet.render_html_doc(doc)
    assert f'<span style="color:{sheet.HTML_COLORS["ok"]}"><b>CONTINUER : viser Platinum</b></span>' in html
    assert "EXPLOITER" not in html and "EXPLOITER" not in sheet.render_text(doc, heading="SYNTHÈSE")
    # sans clé, le même texte reste neutre
    plain = Document(
        name="Synthèse", status="", facts=[replace(fact, status_key="") for fact in doc.facts], sections=[]
    )
    assert sheet.HTML_COLORS["ok"] not in sheet.render_html_doc(plain)
    try:
        i18n.install("en")
        assert [status_label(key) for key in ("recommandable", "à vérifier", "exclu")] == [
            "verified",
            "to check on site",
            "excluded",
        ]
        assert [status_label(key) for key in ("STOP", "NEXT", "EXPLOITER", "RESTE", "EXCLU")] == [
            "SELL",
            "SWITCH RING",
            "KEEP MINING",
            "KEEP MINING",
            "AVOID",
        ]
        assert status_title("à vérifier") == "To check on site"
    finally:
        i18n.install("fr")


def test_the_power_target_crosshair_is_drawn_in_the_accent_colour(monkeypatch) -> None:
    """Le viseur de la cible Powerplay de ta puissance : un cercle, quatre traits en croix qui le traversent, le centre
    vide, dessiné par Emerit à la couleur d'accent du thème, en clair et en sombre, de 12 à 16 px ; jamais ★ ni ☆."""
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication

    from emerit import powerplay
    from emerit.app import theme

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert powerplay.FOCUS_MARK == "⌖" and powerplay.FOCUS_MARK not in "★☆"
    inks = {}
    for window, shades in (("#ffffff", theme.LIGHT), ("#202020", theme.DARK)):
        palette = QPalette(app.palette())
        palette.setColor(QPalette.ColorRole.Window, QColor(window))
        app.setPalette(palette)
        for size in (12, 14, 16):
            image = theme.focus_mark(size).toImage()
            assert (image.width(), image.height()) == (size, size)
            centre = size // 2
            assert image.pixelColor(centre, centre).alpha() < 40  # le centre reste vide
            assert image.pixelColor(0, 0).alpha() == 0 and image.pixelColor(size - 1, size - 1).alpha() == 0
            # les quatre traits, à mi-chemin du bord : pleins, à la couleur d'accent du thème
            reach = round(size * sum(theme.FOCUS_MARK_TICK) / 2)
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                spot = image.pixelColor(centre + dx * reach - (dx > 0), centre + dy * reach - (dy > 0))
                assert spot.alpha() > 150, (size, dx, dy)
                # à l'arrondi du fondu près (un pixel de bord n'est pas tout à fait opaque)
                wanted = QColor(shades.accent).getRgb()[:3]
                assert all(abs(got - want) <= 3 for got, want in zip(spot.getRgb()[:3], wanted, strict=True)), size
            # le cercle : de l'encre à son rayon, en diagonale, là où aucun trait ne passe
            ring = round(size * theme.FOCUS_MARK_RING * 0.7071)
            diagonal = [
                image.pixelColor(centre + ring + dx, centre + ring + dy).alpha() for dx in (-1, 0) for dy in (-1, 0)
            ]
            assert max(diagonal) > 90, size
        inks[window] = theme.color("accent")
    assert inks["#ffffff"] == theme.LIGHT.accent != inks["#202020"] == theme.DARK.accent
    # à la résolution de l'écran : deux fois plus de pixels, la même taille logique
    sharp = theme.focus_mark(14, ratio=2.0)
    assert sharp.width() == 28 and sharp.devicePixelRatio() == 2.0
    app.setPalette(QApplication.style().standardPalette())


def test_open_labels_chart_and_search_follow_system_font_changes():
    from PySide6.QtGui import QColor, QFont, QFontMetrics
    from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

    from emerit.app import theme
    from emerit.app.charts_qt import LineChart, Series
    from emerit.app.frame_qt import ContextBar

    app = QApplication.instance() or QApplication([])
    original = app.font()
    window = QWidget()
    try:
        app.setFont(QFont("Segoe UI", 9))
        layout = QVBoxLayout(window)
        bar = ContextBar()
        label = QLabel("Local notes")
        mono = QLabel("012345")
        chart = LineChart("Influence")
        for widget in (bar, label, mono, chart):
            layout.addWidget(widget)
        theme.set_font(label, "caption")
        theme.set_font(mono, "body", monospace=True)
        chart.set_data([Series("Example faction", QColor("grey"), [[(1, 0.3), (7, 0.4)]], end="40 %")])
        window.resize(944, 530)
        window.show()
        app.processEvents()
        bar.search.setFocus()
        bar.search.setText("Example")
        original_height = bar.search.height()
        for points in (14, 9):
            app.setFont(QFont("Segoe UI", points))
            app.processEvents()
            chart.grab()
            assert abs(label.font().pointSizeF() - 8 * points / 9) < 0.01
            assert mono.font().pointSizeF() == points and mono.font().styleHint() == QFont.StyleHint.Monospace
            assert bar.search.hasFocus() and bar.search.text() == "Example"
            assert bar.search.height() >= bar.search.fontMetrics().height()
            assert bar.search.height() > original_height if points == 14 else bar.search.height() == original_height
            assert chart.drawn and all(
                rect.height() >= QFontMetrics(chart._font()).height() for _text, rect in chart.drawn
            )
            assert chart._layout().plot.height() >= 100
    finally:
        window.close()
        app.setFont(original)


def test_system_and_pin_marks_follow_screen_density_at_the_same_logical_size(monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    from emerit.app import theme
    from emerit.app.focus_qt import FocusMark
    from emerit.app.pins_qt import PinButton

    app = QApplication.instance() or QApplication([])
    drawn = []
    paint_mark = theme.focus_mark

    def capture(*args):
        pixmap = paint_mark(*args)
        drawn.append((pixmap.width(), pixmap.deviceIndependentSize().width(), pixmap.devicePixelRatio()))
        return pixmap

    monkeypatch.setattr(theme, "focus_mark", capture)
    mark, pin = FocusMark(14), PinButton()
    pin.show_state(pinned=True, name="Example")
    original = pin.icon().cacheKey()
    for ratio in (2.0, 1.5):
        for widget in (mark, pin):
            monkeypatch.setattr(widget, "devicePixelRatioF", lambda ratio=ratio: ratio)
            QCoreApplication.sendEvent(widget, QEvent(QEvent.Type.DevicePixelRatioChange))
        assert drawn[-1] == (14 * ratio, 14, ratio)
        assert pin.icon().cacheKey() != original and pin.isChecked()
        original = pin.icon().cacheKey()
    mark.close()
    pin.close()
    del app


def test_profile_hint_follows_system_palette_without_changing_values_or_disabled_text():
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication

    from emerit.app.destinations_qt import ProfileEditor
    from emerit.rules import load_rules

    app = QApplication.instance()
    original = app.palette()
    editor = ProfileEditor(None, ["Example Power"], load_rules(), lambda _values: None)
    try:
        for shade, opacity in (("white", 112), ("black", 240)):
            native = QPalette(original)
            hint = QColor(shade)
            hint.setAlpha(opacity)
            native.setColor(QPalette.ColorRole.PlaceholderText, hint)
            app.setPalette(native)
            app.processEvents()
            for field in (editor.reference_edit, editor.power_box):
                assert field.property("emeritReadablePlaceholder")
                palette = field.palette()
                for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
                    actual = palette.color(group, QPalette.ColorRole.PlaceholderText)
                    assert actual.toRgb().getRgb()[:3] == hint.toRgb().getRgb()[:3]
                    assert actual.alpha() >= max(opacity, 190)
                    assert palette.color(group, QPalette.ColorRole.Text) == native.color(group, QPalette.ColorRole.Text)
                assert palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.PlaceholderText) == hint
            assert editor.power_box.currentIndex() == -1 and editor.reference_edit.text() == ""
    finally:
        app.setPalette(original)
        editor.close()
        editor.deleteLater()
