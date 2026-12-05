#!/usr/bin/env python3
"""生成 DMG 安装窗口的背景图。

产出（窗口尺寸与 packaging/dmg_settings.py 的 window_rect 一致，660x400）：
- resources/dmg-background.png     1x，660x400
- resources/dmg-background@2x.png  2x，1320x800（dmgbuild 会合成 HiDPI tiff）
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QImage, QLinearGradient,
                           QPainter, QPainterPath, QPen)

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "resources"

WIDTH, HEIGHT = 660, 400
LEFT_ICON = QPointF(170, 200)
RIGHT_ICON = QPointF(490, 200)


def draw_text(painter: QPainter, text: str, rect: QRectF, size: int, color: str,
              weight: QFont.Weight = QFont.Normal) -> None:
    font = QFont("PingFang SC")
    font.setPixelSize(size)
    font.setWeight(weight)
    painter.setFont(font)
    painter.setPen(QPen(QColor(color)))
    painter.drawText(rect, int(Qt.AlignHCenter | Qt.AlignVCenter), text)


def render(scale: int) -> QImage:
    image = QImage(WIDTH * scale, HEIGHT * scale, QImage.Format_ARGB32)
    image.fill(QColor("#FAF7F0"))

    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.TextAntialiasing, True)
    painter.scale(scale, scale)

    glow = QLinearGradient(0, 0, 0, HEIGHT)
    glow.setColorAt(0.0, QColor("#FFFFFF"))
    glow.setColorAt(0.55, QColor("#FAF7F0"))
    glow.setColorAt(1.0, QColor("#F2ECDE"))
    painter.fillRect(QRectF(0, 0, WIDTH, HEIGHT), glow)

    draw_text(painter, "安装简谱助手", QRectF(0, 26, WIDTH, 40), 22, "#2A3B34", QFont.Bold)
    draw_text(painter, "把左边的图标拖到右边的「应用程序」文件夹",
              QRectF(0, 68, WIDTH, 26), 13, "#6B7C74")

    pen = QPen(QColor("#C3B7A1"))
    pen.setWidth(3)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    start_x, end_x, y = LEFT_ICON.x() + 86, RIGHT_ICON.x() - 86, LEFT_ICON.y()
    painter.drawLine(QPointF(start_x, y), QPointF(end_x, y))

    head = QPainterPath()
    head.moveTo(end_x - 12, y - 9)
    head.lineTo(end_x + 2, y)
    head.lineTo(end_x - 12, y + 9)
    head.closeSubpath()
    painter.fillPath(head, QColor("#C3B7A1"))

    draw_text(painter, "拖动完成后，在「应用程序」里双击即可使用",
              QRectF(0, 300, WIDTH, 24), 12, "#8A968F")
    draw_text(painter, "首次启动会自动下载运行环境（约 300 MB），请保持网络畅通",
              QRectF(0, 326, WIDTH, 24), 12, "#A5AEA8")

    painter.end()
    return image


def main() -> int:
    QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    for scale, name in ((1, "dmg-background.png"), (2, "dmg-background@2x.png")):
        target = OUT / name
        render(scale).save(str(target), "PNG")
        print(f"{name} {target.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
