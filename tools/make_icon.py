# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Draw the application icon and write `src/emerit/data/emerit.png` (256 px) and `src/emerit/data/emerit.ico`
(16 to 256 px). Uses Qt only for drawing; run it once after changing the design.

Usage: `.venv\\Scripts\\python tools\\make_icon.py`
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "src" / "emerit" / "data"
SIZES = (16, 24, 32, 48, 64, 128, 256)


def draw(size: int) -> QImage:
    """A rounded dark tile, a rising merit chevron in gold, the initial letter."""
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    s = float(size)
    radius = s * 0.22
    gradient = QLinearGradient(0, 0, s, s)
    gradient.setColorAt(0.0, QColor("#1c2b4a"))
    gradient.setColorAt(1.0, QColor("#0f1730"))
    tile = QPainterPath()
    tile.addRoundedRect(QRectF(0, 0, s, s), radius, radius)
    painter.fillPath(tile, gradient)
    # the chevron: three rising bars, like merits climbing through the control bands
    gold = QColor("#f2a900")
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(gold)
    bar_w = s * 0.14
    gap = s * 0.06
    base = s * 0.80
    x0 = s * 0.18
    for index, height in enumerate((0.22, 0.38, 0.56)):
        x = x0 + index * (bar_w + gap)
        painter.drawRoundedRect(QRectF(x, base - s * height, bar_w, s * height), s * 0.03, s * 0.03)
    if size >= 32:
        painter.setPen(QPen(QColor("#ffffff")))
        font = QFont("Segoe UI", max(6, int(s * 0.30)), QFont.Weight.Bold)
        painter.setFont(font)
        painter.drawText(QRectF(s * 0.52, s * 0.10, s * 0.42, s * 0.42), Qt.AlignmentFlag.AlignCenter, "E")
    painter.end()
    return image


def png_bytes(image: QImage) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def write_ico(path: Path, images: list[tuple[int, bytes]]) -> None:
    """An .ico made of PNG-compressed entries (supported since Windows Vista)."""
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    payload = b""
    for size, data in images:
        entries += struct.pack(
            "<BBBBHHII", size if size < 256 else 0, size if size < 256 else 0, 0, 0, 1, 32, len(data), offset
        )
        payload += data
        offset += len(data)
    path.write_bytes(header + entries + payload)


def main() -> int:
    QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    images = [(size, png_bytes(draw(size))) for size in SIZES]
    write_ico(OUT_DIR / "emerit.ico", images)
    (OUT_DIR / "emerit.png").write_bytes(dict(images)[256])
    print(f"icon written: {OUT_DIR / 'emerit.ico'} ({len(images)} sizes), {OUT_DIR / 'emerit.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
