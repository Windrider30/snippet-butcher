# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Snippet Butcher — macOS .app bundle.
# Bundles ffmpeg + ffprobe (mac binaries, no .exe suffix) from bin/.
# No app.manifest / codesign here — that's Windows-only privilege escalation.

from pathlib import Path

ROOT = Path(SPECPATH)
BIN  = ROOT / "bin"

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[
        (str(BIN / "ffmpeg"),  "bin"),
        (str(BIN / "ffprobe"), "bin"),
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
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SnippetButcher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    target_arch=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    name="SnippetButcher",
)

app = BUNDLE(
    coll,
    name="SnippetButcher.app",
    bundle_identifier="com.snippetbutcher.app",
    info_plist={
        "NSHighResolutionCapable": "True",
        "CFBundleShortVersionString": "1.0.0",
    },
)
