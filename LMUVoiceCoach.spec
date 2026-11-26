# -*- mode: python ; coding: utf-8 -*-
"""One-file windowed build. Entry is run_coach.py, not the package __main__."""

from PyInstaller.utils.hooks import collect_submodules

extra = [
    "pyttsx3.drivers",
    "pyttsx3.drivers.sapi5",
    "pyttsx3.drivers.dummy",
    "comtypes.client",
    "comtypes.client._generate",
    "comtypes.client._code_cache",
    "comtypes.stream",
    "win32com",
    "win32com.client",
    "pythoncom",
    "pywintypes",
    "tkinter",
    "tkinter.ttk",
    "tkinter.font",
]
try:
    extra += collect_submodules("win32com")
except Exception:
    pass
hiddenimports = sorted(
    set(
        collect_submodules("lmu_voice_coach")
        + collect_submodules("pyttsx3")
        + collect_submodules("comtypes")
        + extra
    )
)

a = Analysis(
    ["run_coach.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="LMUVoiceCoach",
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
