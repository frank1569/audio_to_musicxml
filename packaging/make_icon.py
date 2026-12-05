#!/usr/bin/env python3
"""由 resources/icon.svg 生成各平台图标。

产出：
- resources/icon.icns  （macOS，PyInstaller BUNDLE 用）
- resources/icon.ico   （Windows，PyInstaller EXE 用）
- resources/icon.png   （512px，窗口/Dock 兜底与文档用）

依赖 PySide6（构建环境里已有），不依赖 PIL。
用法：.buildenv/bin/python packaging/make_icon.py
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
SVG = ROOT / "resources" / "icon.svg"
OUT = ROOT / "resources"

ICONSET = {
    16: ["icon_16x16.png"],
    32: ["icon_16x16@2x.png", "icon_32x32.png"],
    64: ["icon_32x32@2x.png"],
    128: ["icon_128x128.png"],
    256: ["icon_128x128@2x.png", "icon_256x256.png"],
    512: ["icon_256x256@2x.png", "icon_512x512.png"],
    1024: ["icon_512x512@2x.png"],
}
ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]


def render(renderer: QSvgRenderer, size: int) -> QImage:
    image = QImage(QSize(size, size), QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    renderer.render(painter)
    painter.end()
    return image


def png_bytes(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def write_ico(path: Path, blobs: list[tuple[int, bytes]]) -> None:
    """手写 ICO 容器：每个条目都是 PNG（Vista 起支持），无需 PIL。"""
    header = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    entries = b""
    body = b""
    for size, blob in blobs:
        edge = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", edge, edge, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
        body += blob
    path.write_bytes(header + entries + body)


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

    iconset = OUT / "icon.iconset"
    if iconset.is_dir():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True)

    cache: dict[int, QImage] = {}

    def image(size: int) -> QImage:
        if size not in cache:
            cache[size] = render(renderer, size)
        return cache[size]

    for size, names in ICONSET.items():
        for name in names:
            image(size).save(str(iconset / name), "PNG")

    # icns 只有 macOS 的 iconutil 能做；Windows 构建机上没有，跳过即可
    icns = OUT / "icon.icns"
    if shutil.which("iconutil"):
        result = subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns)],
                                capture_output=True, text=True)
        if result.returncode != 0:
            print("iconutil 失败：" + result.stderr[-300:], file=sys.stderr)
            return 1
    else:
        print("跳过 icon.icns（非 macOS 环境）")
    shutil.rmtree(iconset, ignore_errors=True)

    write_ico(OUT / "icon.ico", [(s, png_bytes(image(s))) for s in ICO_SIZES])
    image(512).save(str(OUT / "icon.png"), "PNG")

    print(f"icon.ico {(OUT / 'icon.ico').stat().st_size // 1024} KB · "
          f"icon.png {(OUT / 'icon.png').stat().st_size // 1024} KB"
          + (f" · icon.icns {icns.stat().st_size // 1024} KB" if icns.is_file() else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
