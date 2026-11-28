# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""One palette for the whole window (decision D166): named colours declined for a light and a dark base, chosen
from the palette Qt received from Windows, plus the stylesheet of the recurring frames (cards, summaries).

Modules never write a colour literal: they ask `color("muted")`, `severity("critique")`, `status("exclu")`, or
render HTML with `html_colors()`. Keeping the names small keeps the interface consistent: secondary text is one
grey, danger is one red, and both read on their background.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

from PySide6.QtCore import QLineF, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QFontInfo, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from emerit.sheet import QUOTE_AGE_TONES, status_tone


@dataclass(frozen=True, slots=True)
class Palette:
    text: str
    muted: str  # secondary text: hints, sub-titles, notes
    faint: str  # tertiary text: footers, empty states
    heading: str  # section titles, summary titles
    accent: str  # the followed thing, links, the sort column
    border: str
    border_hover: str
    card: str  # card and summary background
    highlight: str  # the retained row of a table
    stripe: str  # alternate table rows in HTML
    table_head: str
    ok: str
    warn: str
    danger: str
    info: str
    opportunity: str
    chart_line: str
    chart_grid: str
    chart_tick: str
    chart_state: str
    followed: str  # the followed faction in charts; your own part of a counter (dashed)
    # the Powerplay tracking of a system (29 September 2026): the reinforcement of your power's side, of another
    # power's side, the undermining; the gauge's zone under the floor and the next state's zone
    ally: str
    rival: str
    undermine: str
    series: tuple[str, ...]


LIGHT = Palette(
    text="#1b1f24",
    muted="#5f6b7a",
    faint="#8a94a6",
    heading="#2b5797",
    accent="#3b78c2",
    border="#c9d1dc",
    border_hover="#6f8fbf",
    card="#ffffff",
    highlight="#fff3c4",
    stripe="#f7f9fb",
    table_head="#e6ebf0",
    ok="#1f7a3a",
    warn="#886a00",
    danger="#b03a2e",
    info="#5f6b7a",
    opportunity="#2e7d32",
    chart_line="#4f9de0",
    chart_grid="#9aa5b5",
    chart_tick="#6b7686",  # un neutre : le jaune d'avant se confondait avec « Toi » pour un daltonien (29/09/2026)
    chart_state="#8a94a6",
    followed="#e0951a",
    ally="#2f78c4",
    rival="#8e4fb5",
    undermine="#c8412f",
    series=("#4f9de0", "#2ca02c", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf"),
)

DARK = Palette(
    text="#e6e8eb",
    muted="#a8b1c0",
    faint="#7d8794",
    heading="#8ab4f8",
    accent="#7fb0ee",
    border="#3d4653",
    border_hover="#7fa2d6",
    card="#262b33",
    highlight="#4d4212",
    stripe="#2b313a",
    table_head="#343b46",
    ok="#5ccb7a",
    warn="#e0b23a",
    danger="#f99386",
    info="#a3adbb",
    opportunity="#63c56d",
    chart_line="#6fb3ef",
    chart_grid="#5a6472",
    chart_tick="#a3adbb",
    chart_state="#8a94a6",
    followed="#f0b444",
    ally="#6fb3ef",
    rival="#c49bea",
    undermine="#f07b6e",
    series=("#6fb3ef", "#5ccb7a", "#b28be6", "#c49a80", "#f29fd8", "#a5a5a5", "#d6d65a", "#5fd2e0"),
)

SEVERITY = {"critique": "danger", "élevée": "warn", "moyenne": "warn", "opportunité": "opportunity", "info": "info"}
# tons des clés de statut et de verdict (celles de `emerit.sheet.STATUS_TONES`) : le mot affiché n'en a pas
STATUS = {
    "recommandable": "ok",
    "à vérifier": "warn",
    "exclu": "danger",
    "EXPLOITER": "ok",
    "RESTE": "ok",
    "NEXT": "warn",
    "STOP": "danger",
    "EXCLU": "danger",
}
HORIZON = {"urgent": "danger", "avant le tick": "warn", "moyen terme": "muted"}
# échelle typographique de la refonte (proposition, section 5.2) : rôle -> (corps, graisse), une seule famille, celle de
# la fenêtre
FONT_ROLES = {
    "display": (14, QFont.Weight.DemiBold),
    "title": (12, QFont.Weight.DemiBold),
    "subtitle": (10, QFont.Weight.DemiBold),
    "body": (9, QFont.Weight.Normal),
    "caption": (8, QFont.Weight.Normal),
}


def is_dark(app: Any = None) -> bool:
    """Dark when the window background Qt received from the system is dark; light without an application."""
    app = app or QApplication.instance()
    if app is None:
        return False
    return app.palette().color(QPalette.ColorRole.Window).lightness() < 128


def palette() -> Palette:
    return DARK if is_dark() else LIGHT


def color(name: str) -> str:
    return str(getattr(palette(), name))


def quote_age(band: str) -> str:
    return color(QUOTE_AGE_TONES[band])


def severity(level: str | None) -> str:
    return color(SEVERITY.get(str(level or ""), "info"))


def status(value: str | None) -> str:
    """The colour of a status or a verdict, chosen from its whole key ("à vérifier" holds a space), never from the
    word displayed for it (`emerit.candidates.status_label`)."""
    return color(status_tone(value, STATUS))


def horizon(value: str | None) -> str:
    return color(HORIZON.get(str(value or ""), "muted"))


def scaled_points(points: float, base: QFont | None = None) -> float:
    """Convert design points to the system body size. Qt handles the screen DPI separately."""
    if base is None:
        app = QApplication.instance()
        if not isinstance(app, QApplication):
            return float(points)
        base = app.font()
    body = base.pointSizeF()
    if body <= 0:
        body = QFontInfo(base).pointSizeF()
    reference = FONT_ROLES["body"][0]
    return points * body / reference if body > 0 else float(points)


def font(role: str, *, bold: bool = False) -> QFont:
    """Font for a theme role, using the family and body size supplied by the system."""
    app = QApplication.instance()
    base = app.font() if isinstance(app, QApplication) else QFont("Segoe UI", FONT_ROLES["body"][0])
    size, weight = FONT_ROLES[role]
    base.setPointSizeF(scaled_points(size, base))
    base.setWeight(QFont.Weight.DemiBold if bold else weight)
    return base


def _apply_placeholder_palette(widget: QWidget, native: QPalette) -> None:
    palette = widget.palette()
    role = QPalette.ColorRole.PlaceholderText
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        ink = native.color(group, role)
        ink.setAlpha(max(ink.alpha(), 195))
        palette.setColor(group, role, ink)
    widget.setPalette(palette)


def _system_placeholder_palette_changed(native: QPalette) -> None:
    for widget in QApplication.allWidgets():
        if widget.property("emeritReadablePlaceholder"):
            _apply_placeholder_palette(widget, native)


def readable_placeholder(widget: QWidget) -> None:
    """Keep an empty field legible using the Windows hint colour, including after a theme switch."""
    app = QApplication.instance()
    if not app.property("emeritTracksPlaceholderPalette"):
        app.paletteChanged.connect(_system_placeholder_palette_changed)
        app.setProperty("emeritTracksPlaceholderPalette", True)
    widget.setProperty("emeritReadablePlaceholder", True)
    _apply_placeholder_palette(widget, widget.palette())


def _apply_type(widget: QWidget, base: QFont, size: int, weight: int, monospace: bool) -> None:
    face = QFont("Consolas") if monospace else QFont(base)
    if monospace:
        face.setStyleHint(QFont.StyleHint.Monospace)
    face.setPointSizeF(scaled_points(size, base))
    face.setWeight(QFont.Weight(weight))
    widget.setFont(face)


def _system_font_changed(base: QFont) -> None:
    # Changing the system font is infrequent. Looking up the live widgets here keeps
    # ordinary navigation free of subscriptions to widgets that have already closed.
    widgets = QApplication.allWidgets()
    # Qt's stylesheet style retains the previous inherited font, even for a
    # colour-only rule. Reapply each outer stylesheet once for its descendants.
    styled = {widget for widget in widgets if widget.styleSheet()}
    for widget in styled:
        parent = widget.parentWidget()
        while parent is not None and parent not in styled:
            parent = parent.parentWidget()
        if parent is None:
            widget.setStyleSheet(widget.styleSheet())
    for widget in widgets:
        spec = widget.property("emeritTypeScale")
        if spec:
            _apply_type(widget, base, *spec)


def set_font(
    widget: QWidget, role: str | int, *, bold: bool = False, weight: QFont.Weight | None = None, monospace: bool = False
) -> None:
    """Assign a role that continues to follow system font changes on an open window."""
    size, normal = FONT_ROLES[role] if isinstance(role, str) else (role, QFont.Weight.Normal)
    spec = [size, int(weight if weight is not None else QFont.Weight.DemiBold if bold else normal), monospace]
    app = QApplication.instance()
    if not app.property("emeritTracksSystemFont"):
        app.fontChanged.connect(_system_font_changed)
        app.setProperty("emeritTracksSystemFont", True)
    widget.setProperty("emeritTypeScale", spec)
    _apply_type(widget, app.font(), *spec)


# Le viseur de la cible Powerplay de ta puissance, en fractions du côté du pictogramme : le rayon du cercle, le début
# et le bout des quatre traits (ils traversent le cercle et laissent le centre vide), l'épaisseur du trait et son
# plancher en pixels (lisible à 12 px). Le signe du jeu, redessiné : ce n'est pas son image.
FOCUS_MARK_RING = 0.29
FOCUS_MARK_TICK = (0.13, 0.47)
FOCUS_MARK_STROKE = 0.105
FOCUS_MARK_MIN_STROKE = 1.25


def focus_mark(size: int = 14, ink: str | None = None, ratio: float = 1.0) -> QPixmap:
    """The crosshair of your power's Powerplay target (Focused Undermining), drawn by Emerit: a ring and four ticks
    crossing it, the centre left empty, in the theme's accent colour (`ink` to override), `size` logical pixels wide
    (12 to 16 read well), rendered at the screen's pixel `ratio`. ★ and ☆ stay for the squadron and personal targets;
    texts without images use the character `powerplay.FOCUS_MARK`."""
    scale = max(1.0, float(ratio))
    pixmap = QPixmap(round(size * scale), round(size * scale))
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(ink or color("accent")))
    pen.setWidthF(max(FOCUS_MARK_MIN_STROKE, size * FOCUS_MARK_STROKE))
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    centre = size / 2.0
    radius = size * FOCUS_MARK_RING
    painter.drawEllipse(QPointF(centre, centre), radius, radius)
    near, far = (size * share for share in FOCUS_MARK_TICK)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        painter.drawLine(QLineF(centre + dx * near, centre + dy * near, centre + dx * far, centre + dy * far))
    painter.end()
    return pixmap


CHIP_TINT = 0.12


def chip_style(ink: str) -> str:
    """A passive status: semantic tint, readable body text and no command outline."""
    base, tint = QColor(color("card")), QColor(ink)
    background = QColor(
        *(
            round(start * (1.0 - CHIP_TINT) + end * CHIP_TINT)
            for start, end in zip(base.getRgb()[:3], tint.getRgb()[:3], strict=True)
        )
    ).name()
    # Removing the 1 px outline preserves its former outside height and width.
    return f"color: {color('text')}; background: {background}; border: none; border-radius: 9px; padding: 2px 9px;"


def _button_chip_style(ink: str, border: str, *, dashed: bool = False) -> str:
    """Share the command outline and stable keyboard focus without owning any controller state."""
    line = "dashed" if dashed else "solid"
    return (
        f"QToolButton {{ color: {ink}; border: 1px {line} {border}; border-radius: 9px; padding: 1px 8px;"
        " background: transparent; }"
        f" QToolButton:hover, QToolButton:focus {{ border: 1px {line} {color('accent')}; }}"
    )


def selection_chip_style(*, excluded: bool = False, muted: bool = False) -> str:
    """An included quote source or an excluded, still usable source; strike-through belongs to its font."""
    ink = color("muted") if excluded or muted else color("text")
    return _button_chip_style(ink, color("border_hover"), dashed=excluded)


def selection_chip_text(text: str, *, included: bool = True) -> str:
    """Compose the source-selection glyph from confirmed state, without interpreting its name or quote."""
    return f"✓ {text}" if included else text


def removable_chip_style(ink: str | None = None) -> str:
    """A removable filter or sort summary; its existing translated wording already contains its cross."""
    return _button_chip_style(color("text"), ink or color("accent"))


def command_chip_style(ink: str | None = None) -> str:
    """A local command with no selection or removal glyph, such as a section index."""
    return _button_chip_style(color("text"), ink or color("accent"))


def muted_style(size_pt: int | None = None) -> str:
    """The stylesheet of a secondary label."""
    return f"color: {color('muted')};" + (f" font-size: {scaled_points(size_pt):g}pt;" if size_pt else "")


def faint_style(size_pt: int | None = None) -> str:
    return f"color: {color('faint')};" + (f" font-size: {scaled_points(size_pt):g}pt;" if size_pt else "")


def frame_style(name: str, accent: str | None = None, *, hover: bool = True) -> str:
    """A card-like frame: thin border, rounded; `accent` colours its left edge. `hover` highlights it under the mouse,
    for frames that react to a click (Strategy cards); a frame that does nothing when clicked (the Here screen's
    banner, recap and empty state) passes False, so it never lights up like a button."""
    p = palette()
    left = f" border-left: 5px solid {accent};" if accent else ""
    style = f"QFrame#{name} {{ background: {p.card}; border: 1px solid {p.border};{left} border-radius: 6px; }}"
    if hover:
        style += (
            f" QFrame#{name}:hover {{ border-top-color: {p.border_hover}; border-right-color: {p.border_hover};"
            f" border-bottom-color: {p.border_hover}; }}"
        )
    return style


def nav_style() -> str:
    """The navigation bar's buttons: flat, the shown screen underlined in the accent colour and its
    name in the heading colour. No bold: a wider checked label would shift the other buttons at each switch."""
    p = palette()
    return (
        "QToolButton#nav { border: none; border-bottom: 2px solid transparent; padding: 5px 12px; }"
        f" QToolButton#nav:hover {{ background: {p.card}; }}"
        f" QToolButton#nav:checked {{ border-bottom: 2px solid {p.accent}; color: {p.heading}; }}"
    )


def html_colors() -> dict[str, str]:
    """Colours for the HTML documents rendered in text browsers (`emerit.sheet.render_html_doc`)."""
    p = palette()
    return {
        "text": p.text,
        "muted": p.muted,
        "heading": p.heading,
        "highlight": p.highlight,
        "stripe": p.stripe,
        "row": p.card,
        "table_head": p.table_head,
        "ok": p.ok,
        "warn": p.warn,
        "danger": p.danger,
    }


def ink_on(background: str) -> str:
    """The text colour on a coloured background (a sorted column header): dark on a light fill, white on a dark one
    (the proposal's on_accent role; white on the dark theme's light accent read at about 2:1)."""
    fill = QColor(background)
    return "#14181d" if fill.isValid() and fill.lightness() > 140 else "#ffffff"


def sort_color(level: int) -> str:
    """Tint of the sort columns of the candidates table: primary key, second, third and beyond."""
    order = (palette().accent, palette().ok, palette().warn)
    return order[min(max(level, 1), len(order)) - 1]


def names() -> tuple[str, ...]:
    return tuple(item.name for item in fields(Palette))
