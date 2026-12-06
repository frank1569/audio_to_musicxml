# -*- mode: python ; coding: utf-8 -*-
"""瘦身版打包配置：app 内不再附带 300MB 运行时，首次启动按清单下载。

与 jianpu.spec 的区别：
- datas 只放源码与 runtime_manifest.json；
- 主动排除未使用的 Qt 模块，进一步压缩包体。
"""

import os
import re

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(SPEC)))

# 版本号唯一来源：src/jianpu/__init__.py
_init = os.path.join(APP_ROOT, "src", "jianpu", "__init__.py")
with open(_init, encoding="utf-8") as fh:
    APP_VERSION = re.search(r'__version__\s*=\s*"([^"]+)"', fh.read()).group(1)

datas = [
    (os.path.join(APP_ROOT, "src", "jianpu"), "src/jianpu"),
]

manifest = os.path.join(APP_ROOT, "resources", "runtime_manifest.json")
if os.path.isfile(manifest):
    datas.append((manifest, "."))

# 窗口/任务栏图标兜底（macOS 与 Windows 的主图标由 icns / ico 提供）
window_icon = os.path.join(APP_ROOT, "resources", "icon.png")
if os.path.isfile(window_icon):
    datas.append((window_icon, "."))

app_icon = os.path.join(APP_ROOT, "resources", "icon.icns")
if not os.path.isfile(app_icon):
    app_icon = None

# 运行期只用到 Core / Gui / Widgets，其余 Qt 模块排除掉可省几十 MB
QT_EXCLUDES = [
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2", "PySide6.QtVirtualKeyboard",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender",
    "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning", "PySide6.QtLocation",
    "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtUiTools",
    "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtSerialPort",
]

a = Analysis(
    [os.path.join(APP_ROOT, "scripts", "app.py")],
    pathex=[APP_ROOT, os.path.join(APP_ROOT, "src")],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "jianpu",
        "jianpu.models",
        "jianpu.engines",
        "jianpu.pipeline",
        "jianpu.musicxml",
        "jianpu.online",
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=QT_EXCLUDES + [
        "matplotlib", "PIL", "tkinter", "numpy", "torch",
        "transformers", "av", "scipy", "pandas", "IPython",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="简谱助手", console=False,
)
coll = COLLECT(exe, a.binaries, a.zipfiles, a.datas, name="简谱助手")
app = BUNDLE(
    coll,
    name="简谱助手.app",
    icon=app_icon,
    bundle_identifier="com.jianpu.transcriber",
    info_plist={
        "CFBundleShortVersionString": APP_VERSION,
        "CFBundleVersion": APP_VERSION,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "11.0",
    },
)
