# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller build specification for GalleryGrabber (Linux AppDir & Windows .exe).
Usage:
    pyinstaller packaging/gallerygrabber.spec --noconfirm
"""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT_DIR = Path(SPECPATH).resolve().parent
hidden_imports = collect_submodules("gallery_dl")
build_meta = ROOT_DIR / "build_meta.json"
datas = [(str(build_meta), ".")] if build_meta.is_file() else []
datas += collect_data_files("certifi")

a = Analysis(
    [str(ROOT_DIR / "gallery_grabber" / "__main__.py")],
    pathex=[str(ROOT_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tests", "pytest", "pytestqt"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GalleryGrabber",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="GalleryGrabber",
)
