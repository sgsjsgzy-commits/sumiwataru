# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building Sumiwataru.exe (--onefile --windowed)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

ROOT_DIR = Path(SPECPATH).resolve().parent

hidden_imports = sorted(
    set(collect_submodules("sumiwataru"))
    | {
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
        "PyQt6.sip",
        "PyQt6.QtCore",
        "PyQt6.QtGui",
        "PyQt6.QtWidgets",
    }
)

excluded_modules = [
    # Heavy unused PyQt6 modules
    "PyQt6.QtWebEngine",
    "PyQt6.QtWebEngineCore",
    "PyQt6.QtWebEngineWidgets",
    "PyQt6.QtWebChannel",
    "PyQt6.QtMultimedia",
    "PyQt6.QtMultimediaWidgets",
    "PyQt6.QtBluetooth",
    "PyQt6.QtNfc",
    "PyQt6.QtPositioning",
    "PyQt6.QtQuick",
    "PyQt6.QtQuickWidgets",
    "PyQt6.QtQml",
    "PyQt6.QtSql",
    "PyQt6.QtTest",
    "PyQt6.QtPdf",
    "PyQt6.QtPdfWidgets",
    "PyQt6.Qt3DCore",
    "PyQt6.Qt3DRender",
    "PyQt6.QtCharts",
    "PyQt6.QtDataVisualization",
    "PyQt6.Qsci",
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
    [str(ROOT_DIR / "gui_main.py")],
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
    name="Sumiwataru",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
