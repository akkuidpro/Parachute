# PyInstaller recipe for Parachute.exe (windowed, no console).
# Build on Windows with:  packaging\build.ps1
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = SPECPATH + "\\.."

datas = [(ROOT + "\\parachute\\default_config.toml", "parachute")]
datas += collect_data_files("faster_whisper")
datas += collect_data_files("_sounddevice_data")
binaries = collect_dynamic_libs("ctranslate2") + collect_dynamic_libs("_sounddevice_data")
hiddenimports = (
    collect_submodules("pynput")
    + collect_submodules("keyring.backends")
    + ["win32timezone", "webrtcvad", "pyperclip", "parachute.gui.app", "parachute.gui.hotkey", "PIL.ImageGrab"]
)

a = Analysis(
    [ROOT + "\\parachute_app.py"],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=[
        "tkinter", "pytest", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore",
        "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtMultimedia", "PySide6.QtCharts", "PySide6.QtDataVisualization",
        "PySide6.QtPdf", "PySide6.QtBluetooth", "PySide6.QtSql", "PySide6.QtTest",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Parachute",
    icon=ROOT + "\\packaging\\parachute.ico",
    console=False,          # no terminal window
    disable_windowed_traceback=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Parachute", upx=False)
