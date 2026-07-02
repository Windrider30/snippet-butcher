# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Snippet Butcher
# Bundles ffmpeg.exe + ffprobe.exe from bin\ into the exe.
# Uses app.manifest to request highestAvailable privileges (bug #6).

import sys
from pathlib import Path

ROOT = Path(SPECPATH)
BIN  = ROOT / "bin"

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[
        (str(BIN / "ffmpeg.exe"),  "bin"),
        (str(BIN / "ffprobe.exe"), "bin"),
    ],
    datas=[],
    hiddenimports=[
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "cv2", "PIL"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=None,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=None)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    name="SnippetButcher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,                  # bug #20: no CMD window
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    manifest=str(ROOT / "app.manifest"),   # bug #6: admin rights request
    # icon=str(ROOT / "icon.ico"),         # uncomment if you add an icon
)
