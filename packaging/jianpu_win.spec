# -*- mode: python ; coding: utf-8 -*-
"""Windows 瘦身版：exe 只带界面与源码，运行时首次启动下载。

runtime_win.zip 不再打进 exe，改为放在镜像上，由 runtime_manifest.json 指向。
"""

import os

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(SPEC)))

datas = [
    (os.path.join(APP_ROOT, "src", "jianpu"), "src/jianpu"),
]

manifest = os.path.join(APP_ROOT, "resources", "runtime_manifest.json")
if os.path.isfile(manifest):
    datas.append((manifest, "."))

window_icon = os.path.join(APP_ROOT, "resources", "icon.png")
if os.path.isfile(window_icon):
    datas.append((window_icon, "."))

exe_icon = os.path.join(APP_ROOT, "resources", "icon.ico")
if not os.path.isfile(exe_icon):
    exe_icon = None

# 文件属性里的「简谱助手 1.1.0」，由 packaging/make_win_version.py 生成
version_file = os.path.join(APP_ROOT, "packaging", "win_version.txt")
if not os.path.isfile(version_file):
    version_file = None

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
        "jianpu.merge",
        "jianpu.beatgrid",
        "jianpu.separate",
        "jianpu.paths",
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
    name="JianpuAssistant", icon=exe_icon, version=version_file, console=False,
)
coll = COLLECT(exe, a.binaries, a.zipfiles, a.datas, name="JianpuAssistant")
