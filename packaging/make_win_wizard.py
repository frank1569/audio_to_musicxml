#!/usr/bin/env python3
"""生成 Inno Setup 安装向导的欢迎图，风格与 mac 的 DMG 背景保持一致。

产出（均为 24 位 BMP，Inno Setup 只认这个格式）：
- resources/win-wizard.bmp        164x314  左侧大图
- resources/win-wizard-small.bmp   55x55   右上角小图

依赖 PySide6（构建环境里已有），不依赖 PIL。
用法：.buildenv/bin/python packaging/make_win_wizard.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QImage, QLinearGradient,
                           QPainter, QPen)
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
SVG = ROOT / "resources" / "icon.svg"
OUT = ROOT / "resources"

WIDE = QSize(164, 314)
SMALL = QSize(55, 55)
# Inno 6.6 起 100% 下的图位就有 202x386，按 2 倍出图，高分屏下不会被放大糊掉
SCALE = 2
BRAND_BG = "#F7F6F1"


def paint_icon(p: QPainter, renderer: QSvgRenderer, box: QRectF) -> None:
    """把 icon.svg 等比缩放后画进 box。"""
    if not renderer.isValid():
        return
    default = renderer.defaultSize()
    if default.isEmpty():
        return
    scale = min(box.width() / default.width(), box.height() / default.height())
    w, h = default.width() * scale, default.height() * scale
    target = QRectF(box.center().x() - w / 2, box.center().y() - h / 2, w, h)
    renderer.render(p, target)


def make_wide(renderer: QSvgRenderer) -> QImage:
    image = QImage(WIDE * SCALE, QImage.Format_RGB32)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.scale(SCALE, SCALE)

    grad = QLinearGradient(0, 0, WIDE.width() * 0.6, WIDE.height())
    grad.setColorAt(0.0, QColor("#2F5A4C"))
    grad.setColorAt(0.55, QColor("#3A6B5C"))
    grad.setColorAt(1.0, QColor("#1B372F"))
    p.fillRect(QRectF(0, 0, WIDE.width(), WIDE.height()), grad)

    # 五线谱横线，极淡，作为底纹
    p.setPen(QPen(QColor(255, 255, 255, 14), 1))
    for i in range(5):
        y = 236 + i * 11
        p.drawLine(QPointF(0, y), QPointF(WIDE.width(), y))

    # 右下角简谱数字水印：超出画布的部分裁掉，做出「出血」的感觉
    p.save()
    p.setClipRect(QRectF(0, 0, WIDE.width(), WIDE.height()))
    font = QFont("PingFang SC")
    font.setPointSize(58)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor(255, 255, 255, 20))
    p.drawText(QRectF(-6, 198, 176, 112), int(Qt.AlignRight | Qt.AlignBottom), "1 5 6")
    p.restore()

    # 图标 + 名称
    paint_icon(p, renderer, QRectF(46, 44, 72, 72))

    font = QFont("PingFang SC")
    font.setPointSize(16)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor(255, 255, 255, 235))
    p.drawText(QRectF(0, 130, WIDE.width(), 28), int(Qt.AlignCenter), "简谱助手")

    font.setPointSize(9)
    font.setBold(False)
    p.setFont(font)
    p.setPen(QColor(255, 255, 255, 160))
    p.drawText(QRectF(0, 158, WIDE.width(), 22), int(Qt.AlignCenter), "音频转 MusicXML 曲谱")

    p.end()
    return image


def make_small(renderer: QSvgRenderer) -> QImage:
    image = QImage(SMALL * SCALE, QImage.Format_RGB32)
    image.fill(QColor(BRAND_BG))
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.scale(SCALE, SCALE)
    paint_icon(p, renderer, QRectF(6, 6, 43, 43))
    p.end()
    return image


def main() -> int:
    # CI 的 Windows 控制台默认是 cp1252，中文 print 会直接抛 UnicodeEncodeError
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    if not SVG.is_file():
        print(f"缺少图标源文件：{SVG}", file=sys.stderr)
        return 1

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    renderer = QSvgRenderer(str(SVG))
    if not renderer.isValid():
        print("icon.svg 解析失败", file=sys.stderr)
        return 1

    for name, image in (("win-wizard.bmp", make_wide(renderer)),
                        ("win-wizard-small.bmp", make_small(renderer))):
        path = OUT / name
        if not image.save(str(path), "BMP"):
            print(f"写入失败：{path}", file=sys.stderr)
            return 1
        print(f"{name} {path.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
