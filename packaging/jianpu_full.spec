# -*- mode: python ; coding: utf-8 -*-
import os

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(SPEC)))

a = Analysis(
    [os.path.join(APP_ROOT, "scripts", "app.py")],
    pathex=[APP_ROOT, os.path.join(APP_ROOT, "src")],
    binaries=[],
    datas=[
        (os.path.join(APP_ROOT, "src", "jianpu"), "src/jianpu"),
        (os.path.join(APP_ROOT, "resources", "runtime.tar.gz"), "."),
        (os.path.join(APP_ROOT, "resources", "icon.png"), "."),
    ],
    hiddenimports=[
        "jianpu",
        "jianpu.models",
        "jianpu.engines",
        "jianpu.pipeline",
        "jianpu.musicxml",
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["matplotlib", "PIL", "tkinter", "numpy", "torch", "transformers", "av", "scipy"],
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
    icon=os.path.join(APP_ROOT, "resources", "icon.icns"),
    bundle_identifier="com.jianpu.transcriber",
)
