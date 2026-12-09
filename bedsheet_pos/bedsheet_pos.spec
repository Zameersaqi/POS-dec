# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir build specification for Bedsheet POS v3.3 (Windows 10/11 x64)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None
ROOT = Path(".").resolve()

datas = [
    (str(ROOT / "app" / "database" / "migrations"), "app/database/migrations"),
]
assets_dir = ROOT / "assets"
if assets_dir.exists():
    datas.append((str(assets_dir), "assets"))

hiddenimports = (
    collect_submodules("app")
    + [
        "argon2",
        "argon2._ffi",
        "PIL",
        "PIL.Image",
        "PIL.ImageDraw",
        "PIL.ImageFont",
        "openpyxl",
        "arabic_reshaper",
        "bidi",
        "bidi.algorithm",
        "win32print",
    ]
)

a = Analysis(
    [str(ROOT / "app" / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "tkinter"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="BedsheetPOS",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon='assets/logo.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="BedsheetPOS",
)
