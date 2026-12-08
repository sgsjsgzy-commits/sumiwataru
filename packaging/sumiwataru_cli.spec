# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building Sumiwataru-CLI.exe (--onefile --console)."""

from pathlib import Path

ROOT_DIR = Path(SPECPATH).resolve().parent

cli_modules = sorted(
    f"sumiwataru.{p.stem}"
    for p in (ROOT_DIR / "sumiwataru").glob("*.py")
    if p.stem != "__init__"
)

hidden_imports = sorted(
    set(cli_modules)
    | {
        "sumiwataru",
        "lxml.etree",
        "lxml._elementpath",
        "lxml.html",
        "yaml",
        "filelock",
        "requests",
        "urllib3",
        "certifi",
        "charset_normalizer",
        "idna",
    }
)

excluded_modules = [
    # CLI standalone binary excludes PyQt6 / GUI to stay compact and headless-safe
    "PyQt6",
    "PyQt6.sip",
    "PyQt6.QtCore",
    "PyQt6.QtGui",
    "PyQt6.QtWidgets",
    "sumiwataru.gui",
    # Heavy scientific / data / unrelated GUI toolkits
    "matplotlib",
    "torch",
    "torchvision",
    "torchaudio",
    "tensorflow",
    "numpy",
    "pandas",
    "scipy",
    "sklearn",
    "duckdb",
    "pyarrow",
    "geopandas",
    "shapely",
    "plotly",
    "openpyxl",
    "wx",
    "tkinter",
    "_tkinter",
    "IPython",
    "jupyter",
    "pytest",
]

datas = [
    (str(ROOT_DIR / "config.yaml"), "."),
    (str(ROOT_DIR / "skills"), "skills"),
]

a = Analysis(
    [str(ROOT_DIR / "translate_epub.py")],
    pathex=[str(ROOT_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excluded_modules,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Sumiwataru-CLI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
