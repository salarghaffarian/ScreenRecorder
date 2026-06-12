import sys
import os
import ctypes

# ── PyInstaller bundle: DLL search paths + CWD fix ────────────────────────────
# mediapipe bundles opencv_world*.dll inside mediapipe/python/ rather than
# at the root of _internal/.  Windows DLL search won't find it there
# automatically.  Register every subdirectory that contains a .dll BEFORE
# any import triggers the native binding load.
# Also chdir to _MEIPASS so mediapipe's C++ layer can resolve .tflite paths.
if hasattr(sys, '_MEIPASS'):
    _meipass = sys._MEIPASS
    os.chdir(_meipass)
    for _root, _dirs, _files in os.walk(_meipass):
        if any(_f.endswith('.dll') for _f in _files):
            try:
                os.add_dll_directory(_root)
            except (OSError, AttributeError):
                pass

# ── Single-instance guard ──────────────────────────────────────────────────────
# CreateMutex returns a handle; GetLastError() == 183 means one already exists.
_MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, 'Global\\ScreenRecorder_SingleInstance')
if ctypes.windll.kernel32.GetLastError() == 183:          # ERROR_ALREADY_EXISTS
    # Bring the existing window to the foreground and quit this copy.
    hwnd = ctypes.windll.user32.FindWindowW(None, 'Screen Recorder')
    if hwnd:
        ctypes.windll.user32.ShowWindow(hwnd, 9)          # SW_RESTORE
        ctypes.windll.user32.SetForegroundWindow(hwnd)
    sys.exit(0)

# ── Per-monitor DPI awareness ──────────────────────────────────────────────────
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except (AttributeError, OSError):
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tkinter as tk
from gui.main_window import MainWindow


def main():
    root = tk.Tk()
    app = MainWindow(root)
    root.mainloop()


if __name__ == '__main__':
    main()
