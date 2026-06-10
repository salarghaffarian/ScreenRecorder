import sys
import os
import ctypes

# ── PyInstaller bundle: fix mediapipe resource path ───────────────────────────
# mediapipe's C++ layer resolves .tflite model paths relative to CWD.
# When the exe is double-clicked, CWD is the user's home — not the bundle.
# Changing to _MEIPASS (the _internal/ dir) lets the loader find the models.
if hasattr(sys, '_MEIPASS'):
    os.chdir(sys._MEIPASS)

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
