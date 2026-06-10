# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller spec for Screen Recorder
# Build with:  pyinstaller screen_recorder.spec
# Output:      dist\ScreenRecorder\ScreenRecorder.exe
#
from PyInstaller.utils.hooks import collect_all, collect_data_files
import imageio_ffmpeg
import os

# ── Collect packages that carry data / native libs ─────────────────────────
mp_datas,  mp_bins,  mp_hidden  = collect_all('mediapipe')
dx_datas,  dx_bins,  dx_hidden  = collect_all('dxcam')
ct_datas,  ct_bins,  ct_hidden  = collect_all('comtypes')

# ── imageio-ffmpeg: include the bundled ffmpeg.exe ──────────────────────────
ffmpeg_exe  = imageio_ffmpeg.get_ffmpeg_exe()
ffmpeg_dest = os.path.join('imageio_ffmpeg', 'binaries')

block_cipher = None

a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=[
        (ffmpeg_exe, ffmpeg_dest),
        *mp_bins,
        *dx_bins,
        *ct_bins,
    ],
    datas=[
        *mp_datas,
        *dx_datas,
        *ct_datas,
    ],
    hiddenimports=[
        # mediapipe / dxcam / comtypes collected above
        *mp_hidden,
        *dx_hidden,
        *ct_hidden,
        # audio
        'sounddevice',
        'soundfile',
        'soundfile._soundfile',
        # imaging
        'PIL',
        'PIL.Image',
        'PIL.ImageDraw',
        'PIL.ImageTk',
        # misc
        'imageio_ffmpeg',
        'mss',
        'mss.windows',
        'pkg_resources',
        'pkg_resources.py2_stdlib',
    ],
    hookspath=[],
    runtime_hooks=[],
    # Strip heavy packages that mediapipe lists as deps but we never call
    excludes=[
        'matplotlib', 'scipy', 'pandas',
        'jax', 'jaxlib',
        'IPython', 'jupyter', 'notebook',
        'PyQt5', 'PyQt6', 'PySide2', 'PySide6',
        'wx', 'gi',
    ],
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
    name='ScreenRecorder',
    debug=False,
    strip=False,
    upx=False,           # UPX compression often triggers AV false-positives
    console=False,       # no black console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # icon='assets/icon.ico',  # uncomment and add an .ico file to enable
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='ScreenRecorder',
)
