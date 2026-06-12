import ctypes
import os
import sys
import threading
import time
import tkinter as tk
import traceback

import numpy as np

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False

try:
    from PIL import Image, ImageDraw, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# ── Diagnostic logger (active only in PyInstaller bundle) ──────────────────────
def _mp_log(msg: str) -> None:
    pass

try:
    _mp_log(f'CWD={os.getcwd()}  _MEIPASS={getattr(sys, "_MEIPASS", "N/A")}')
    import mediapipe as _mp
    _mp_log(f'mediapipe imported OK  version={_mp.__version__}')
    _mp_seg = _mp.solutions.selfie_segmentation
    _mp_log('selfie_segmentation module OK')
    HAS_MP = True
except Exception:
    HAS_MP = False
    _mp_log(f'mediapipe import FAILED:\n{traceback.format_exc()}')


# ── DPI helper ─────────────────────────────────────────────────────────────────

def _dpi_at(x, y):
    """Return the effective DPI of the monitor that contains screen point (x, y)."""
    try:
        class _PT(ctypes.Structure):
            _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]
        hmon = ctypes.windll.user32.MonitorFromPoint(_PT(int(x), int(y)), 2)  # NEAREST
        dx = ctypes.c_uint(96)
        dy = ctypes.c_uint(96)
        ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))
        return dx.value
    except Exception:
        return 96


class WebcamPreview:
    """
    Floating, borderless, always-on-top circular webcam preview window.

    Automatically rescales when dragged between monitors with different
    DPI settings so the circle always appears the same visual size.
    """

    TRANSPARENT_KEY = 'black'

    def __init__(self, parent, camera_index=0, size=150):
        self.parent       = parent
        self.camera_index = camera_index

        # _base_size = what the user wants at 100 % (96 DPI) — never changes
        # unless the slider moves.  _phys_size = actual window pixels on the
        # current monitor = _base_size * monitor_dpi / 96.
        self._base_size = size
        self._phys_size = size   # updated once window is placed
        self._dpi       = 96

        self._running  = False
        self._cap      = None
        self._lock     = threading.Lock()
        self._latest   = None
        self._pending  = False
        self._thread   = None
        self._img_ref  = None

        self._drag_x = self._drag_y = 0
        self.stretch_enabled  = False   # horizontal widen effect
        self.bg_blur_enabled  = False
        self.bg_blur_strength = 15
        self._segmenter       = None

        self._build_window()

    # ── window setup ───────────────────────────────────────────────────────────

    def _build_window(self):
        s = self._base_size
        self.window = tk.Toplevel(self.parent)
        self.window.overrideredirect(True)
        self.window.attributes('-topmost', True)
        self.window.attributes('-transparentcolor', self.TRANSPARENT_KEY)
        self.window.configure(bg=self.TRANSPARENT_KEY)
        self.window.resizable(False, False)

        # Place bottom-right of primary screen initially
        sw = self.parent.winfo_screenwidth()
        sh = self.parent.winfo_screenheight()
        ix = sw - s - 24
        iy = sh - s - 72
        self.window.geometry(f'{s}x{s}+{ix}+{iy}')

        self.canvas = tk.Canvas(self.window, width=s, height=s,
                                bg=self.TRANSPARENT_KEY, highlightthickness=0)
        self.canvas.pack()
        self._draw_placeholder()

        self.canvas.bind('<Button-1>', self._drag_start)
        self.canvas.bind('<B1-Motion>', self._drag_move)
        self.canvas.bind('<Button-3>', self._context_menu)

        # Detect the real DPI once the window is actually on screen
        self.window.after(120, self._apply_dpi_for_current_monitor)

    def _draw_placeholder(self):
        s = self._phys_size
        self.canvas.delete('all')
        self.canvas.create_oval(2, 2, s - 2, s - 2,
                                fill='#3a3a3a', outline='#555555', width=2)
        self.canvas.create_text(s // 2, s // 2, text='No cam',
                                fill='#888888', font=('Segoe UI', 9))

    # ── DPI scaling ────────────────────────────────────────────────────────────

    def _apply_dpi_for_current_monitor(self):
        """Query the monitor the window currently sits on and resize if needed."""
        cx = self.window.winfo_x() + self._phys_size // 2
        cy = self.window.winfo_y() + self._phys_size // 2
        dpi = _dpi_at(cx, cy)
        self._resize_to_dpi(dpi, move=False)

    def _resize_to_dpi(self, dpi, x=None, y=None, move=True):
        """Scale the window to the target DPI and optionally move it."""
        new_phys = max(40, int(self._base_size * dpi / 96))
        self._dpi      = dpi
        self._phys_size = new_phys
        self.canvas.config(width=new_phys, height=new_phys)
        if move and x is not None:
            self.window.geometry(f'{new_phys}x{new_phys}+{x}+{y}')
        else:
            wx = self.window.winfo_x()
            wy = self.window.winfo_y()
            self.window.geometry(f'{new_phys}x{new_phys}+{wx}+{wy}')

    # ── public API ─────────────────────────────────────────────────────────────

    def start(self):
        self.start_camera()

    def stop(self):
        self.stop_camera()
        try:
            self.window.destroy()
        except tk.TclError:
            pass

    def start_camera(self):
        if not HAS_CV2 or not HAS_PIL:
            return
        self._running = True
        self._cap = cv2.VideoCapture(self.camera_index, cv2.CAP_DSHOW)
        if HAS_MP:
            try:
                self._segmenter = _mp_seg.SelfieSegmentation(model_selection=0)
                _mp_log('SelfieSegmentation init OK')
            except Exception:
                self._segmenter = None
                _mp_log(f'SelfieSegmentation init FAILED:\n{traceback.format_exc()}')
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

    def stop_camera(self):
        self._running = False
        if self._cap:
            self._cap.release()
            self._cap = None
        if self._segmenter is not None:
            try:
                self._segmenter.close()
            except Exception:
                pass
            self._segmenter = None
        self._draw_placeholder()

    def get_position(self):
        """Return (x, y) top-left screen position (physical pixels)."""
        return self.window.winfo_x(), self.window.winfo_y()

    def set_size(self, new_base_size):
        """Change the logical base size (slider value) and rescale for current DPI."""
        self._base_size = new_base_size
        self._resize_to_dpi(self._dpi, move=False)
        self._draw_placeholder()

    def destroy(self):
        self.stop()

    # ── capture loop ───────────────────────────────────────────────────────────

    def _capture_loop(self):
        while self._running:
            t0 = time.monotonic()
            if self._cap and self._cap.isOpened():
                ret, frame = self._cap.read()
                if ret:
                    # Heavy work (MediaPipe + blur) stays on this background thread
                    frame = self._apply_bg_blur(frame)
                    with self._lock:
                        self._latest = frame
                    if not self._pending:
                        self._pending = True
                        try:
                            self.parent.after(0, self._update_canvas)
                        except RuntimeError:
                            break
            # Sleep only the remaining time in the 30 fps budget; if processing
            # took longer than 1/30 s we skip the sleep entirely.
            elapsed = time.monotonic() - t0
            remaining = (1 / 30) - elapsed
            if remaining > 0:
                time.sleep(remaining)

    def _apply_bg_blur(self, frame):
        """Segment the person and blur the background. Runs on the capture thread."""
        if not self.bg_blur_enabled or self._segmenter is None:
            return frame
        try:
            rgb    = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            result = self._segmenter.process(rgb)
            if result.segmentation_mask is None:
                return frame
            mask = cv2.GaussianBlur(result.segmentation_mask, (11, 11), 0)
            # stackBlur is O(1) per pixel regardless of kernel size — safe at max strength
            ksize = max(3, self.bg_blur_strength * 2 + 1)
            ksize = ksize if ksize % 2 == 1 else ksize + 1
            try:
                blurred = cv2.stackBlur(rgb, (ksize, ksize))
            except AttributeError:
                blurred = cv2.GaussianBlur(rgb, (0, 0), max(1, self.bg_blur_strength))
            mask3 = mask[:, :, np.newaxis]
            blended = (rgb * mask3 + blurred * (1.0 - mask3)).astype(np.uint8)
            return cv2.cvtColor(blended, cv2.COLOR_RGB2BGR)
        except Exception:
            return frame

    def _update_canvas(self):
        self._pending = False
        if not HAS_PIL:
            return
        with self._lock:
            frame = self._latest
        if frame is None:
            return

        s = self._phys_size

        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

        if self.stretch_enabled:
            # Stretch 20 % wider then centre-crop back to square
            wide = int(s * 1.20)
            img  = Image.fromarray(rgb).resize((wide, s), Image.LANCZOS)
            left = (wide - s) // 2
            img  = img.crop((left, 0, left + s, s))
        else:
            img = Image.fromarray(rgb).resize((s, s), Image.LANCZOS)

        mask = Image.new('L', (s, s), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, s - 1, s - 1), fill=255)

        result = Image.new('RGB', (s, s), (0, 0, 0))
        result.paste(img, mask=mask)

        ring = Image.new('RGBA', (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse((1, 1, s - 2, s - 2),
                                     outline=(255, 255, 255, 180), width=2)
        result = result.convert('RGBA')
        result.alpha_composite(ring)
        result = result.convert('RGB')

        photo = ImageTk.PhotoImage(result)
        self.canvas.delete('all')
        self.canvas.create_image(0, 0, anchor='nw', image=photo)
        self._img_ref = photo

    # ── drag ───────────────────────────────────────────────────────────────────

    def _drag_start(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def _drag_move(self, event):
        x = self.window.winfo_x() + event.x - self._drag_x
        y = self.window.winfo_y() + event.y - self._drag_y

        # Centre of the window in screen coords
        cx = x + self._phys_size // 2
        cy = y + self._phys_size // 2
        dpi = _dpi_at(cx, cy)

        if dpi != self._dpi:
            # Moved to a different DPI monitor — resize to match
            self._resize_to_dpi(dpi, x=x, y=y, move=True)
        else:
            self.window.geometry(f'+{x}+{y}')

    # ── context menu ───────────────────────────────────────────────────────────

    def _context_menu(self, event):
        menu = tk.Menu(self.window, tearoff=0, bg='#2d2d2d', fg='white',
                       activebackground='#4da6ff', activeforeground='white',
                       relief='flat')
        menu.add_command(label='Hide preview', command=self.window.withdraw)
        menu.add_separator()
        menu.add_command(label='Close webcam', command=self.destroy)
        menu.post(event.x_root, event.y_root)
