# -*- mode: python ; coding: utf-8 -*-
import os

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(SPEC)))

datas = [
    (os.path.join(APP_ROOT, "src", "manmantan"), "src/manmantan"),
]

runtime_zip = os.path.join(APP_ROOT, "resources", "runtime_win.zip")
if os.path.isfile(runtime_zip):
    datas.append((runtime_zip, "."))

a = Analysis(
    [os.path.join(APP_ROOT, "scripts", "app.py")],
    pathex=[APP_ROOT, os.path.join(APP_ROOT, "src")],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "manmantan",
        "manmantan.models",
        "manmantan.engines",
        "manmantan.pipeline",
        "manmantan.musicxml",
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
    name="ManManTan", console=False,
)
coll = COLLECT(exe, a.binaries, a.zipfiles, a.datas, name="ManManTan")
