# -*- coding: utf-8 -*-
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import ctypes
import os
import threading

from recorder.recorder import Recorder

try:
    import mss
    HAS_MSS = True
except ImportError:
    HAS_MSS = False

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False

try:
    import sounddevice as sd
    HAS_SOUNDDEVICE = True
except ImportError:
    HAS_SOUNDDEVICE = False

from .region_selector import RegionSelector
from .webcam_preview import WebcamPreview


# ── Glass dark palette ─────────────────────────────────────────────────────────
BG     = '#0e0e14'   # deep space — near-black with subtle blue
CARD   = '#1c1c2e'   # frosted glass panel
CARD2  = '#28283e'   # secondary glass surface
SEP    = '#323248'   # separator
SEP2   = '#484860'   # lighter separator
GBORD  = '#383858'   # glass border (frosted edge)
GHIGH  = '#4848a0'   # glass top-edge highlight (glint / shimmer)

FG     = '#ffffff'   # primary text
FG2    = '#8888b0'   # secondary (cool gray-blue)
FG3    = '#404058'   # tertiary / placeholder

BLUE   = '#0a84ff'   # systemBlue
GREEN  = '#30d158'   # systemGreen
RED    = '#ff453a'   # systemRed
ORANGE = '#ff9f0a'   # systemOrange

def _lighten(c, n=14):
    c = c.lstrip('#')
    r, g, b = int(c[:2], 16), int(c[2:4], 16), int(c[4:], 16)
    return '#{:02x}{:02x}{:02x}'.format(min(255, r+n), min(255, g+n), min(255, b+n))


def _hover(w, normal, hot):
    w.bind('<Enter>', lambda _: w.config(bg=hot))
    w.bind('<Leave>', lambda _: w.config(bg=normal))


# ── Widgets ────────────────────────────────────────────────────────────────────

class SegmentedControl(tk.Frame):
    """macOS-style segmented control with 1 px separators between segments."""

    def __init__(self, parent, values, variable, fmt=str):
        super().__init__(parent, bg=SEP, padx=1, pady=1)
        inner = tk.Frame(self, bg=CARD2)
        inner.pack(fill='both')
        self._var  = variable
        self._btns = {}
        for i, v in enumerate(values):
            lbl = tk.Label(inner, text=fmt(v), cursor='hand2',
                           font=('Segoe UI', 8), padx=10, pady=3, relief='flat')
            lbl.pack(side='left')
            lbl.bind('<Button-1>', lambda _, val=v: variable.set(val))
            if i < len(values) - 1:
                tk.Frame(inner, bg=SEP, width=1).pack(side='left', fill='y')
            self._btns[v] = lbl
        variable.trace_add('write', lambda *_: self._refresh())
        self._refresh()

    def _refresh(self):
        cur = self._var.get()
        for v, lbl in self._btns.items():
            if v == cur:
                lbl.config(bg=BLUE, fg='white')
                lbl.unbind('<Enter>'); lbl.unbind('<Leave>')
            else:
                lbl.config(bg=CARD2, fg=FG2)
                _hover(lbl, CARD2, _lighten(CARD2))


class ToggleSwitch(tk.Canvas):
    W, H = 40, 22

    def __init__(self, parent, variable, bg=CARD, command=None):
        super().__init__(parent, width=self.W, height=self.H,
                         bg=bg, highlightthickness=0, cursor='hand2')
        self._var = variable
        self._cmd = command
        self.bind('<Button-1>', self._click)
        variable.trace_add('write', lambda *_: self._draw())
        self._draw()

    def _click(self, _=None):
        self._var.set(not self._var.get())
        if self._cmd:
            self._cmd()

    def _draw(self):
        self.delete('all')
        on  = bool(self._var.get())
        W, H = self.W, self.H
        r = H // 2
        col = GREEN if on else CARD2
        self.create_oval(0, 0, H, H, fill=col, outline='')
        self.create_oval(W-H, 0, W, H, fill=col, outline='')
        self.create_rectangle(r, 0, W-r, H, fill=col, outline='')
        kx = W-r-2 if on else r+2
        kr = r-3
        self.create_oval(kx-kr, H//2-kr, kx+kr, H//2+kr,
                         fill='white', outline='')


# ── Main window ────────────────────────────────────────────────────────────────

class MainWindow:

    def __init__(self, root):
        self.root = root
        self.root.title('Screen Recorder')
        self.root.configure(bg=BG)
        self.root.resizable(False, False)

        self._apply_styles()
        # Apply Acrylic glass + dark title bar once the window handle is live
        self.root.after(100, self._enable_glass)

        # App state
        self._is_recording  = False
        self._is_paused     = False
        self._elapsed       = 0
        self._timer_id      = None
        self.region         = None
        self.monitors       = []
        self._border_win    = None
        self.webcam_preview = None

        self.recorder = Recorder()
        self.recorder.on_finished = self._on_finished
        self.recorder.on_error    = self._on_error
        self.recorder.on_warning  = self._on_warning

        # Variables
        self.recording_mode   = tk.StringVar(value='monitor')
        self.fps_var          = tk.IntVar(value=10)
        self.audio_enabled    = tk.BooleanVar(value=True)
        self.audio_device_var = tk.StringVar()
        self.webcam_enabled   = tk.BooleanVar(value=False)
        self.camera_var       = tk.StringVar()
        self.webcam_size_var  = tk.IntVar(value=160)
        self.widen_var        = tk.BooleanVar(value=False)
        self.bg_blur_enabled  = tk.BooleanVar(value=False)
        self.bg_blur_amount   = tk.IntVar(value=15)
        self.output_dir       = tk.StringVar(value=self._default_output_dir())
        self._mon_var         = tk.StringVar()

        self._build_ui()
        self._detect_monitors()
        self._detect_cameras()
        self._detect_audio_devices()
        self._center_window()

        self.root.protocol('WM_DELETE_WINDOW', self._on_close)

    def _center_window(self):
        W, H = 492, 510
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x  = (sw - W) // 2
        y  = max(40, (sh - H) // 3)
        self.root.geometry(f'{W}x{H}+{x}+{y}')

    # ── Win32 setup ────────────────────────────────────────────────────────────

    def _enable_glass(self):
        """Apply Acrylic blur-behind + dark title bar via Win32 DWM."""
        try:
            hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2)
            if not hwnd:
                hwnd = ctypes.windll.user32.FindWindowW(None, 'Screen Recorder')

            # Dark title bar (Win10 build 18985+ / Win11)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, ctypes.byref(ctypes.c_int(1)), 4)

            # Acrylic blur-behind — works Windows 10 1903+ and Windows 11
            # GradientColor is AABBGGRR: A=CC (80%), tint matches BG (#0e0e14)
            class _Accent(ctypes.Structure):
                _fields_ = [
                    ('AccentState',   ctypes.c_int),
                    ('AccentFlags',   ctypes.c_int),
                    ('GradientColor', ctypes.c_int),
                    ('AnimationId',   ctypes.c_int),
                ]

            class _WCA(ctypes.Structure):
                _fields_ = [
                    ('Attribute',   ctypes.c_int),
                    ('Data',        ctypes.POINTER(ctypes.c_int)),
                    ('SizeOfData',  ctypes.c_size_t),
                ]

            accent = _Accent()
            accent.AccentState   = 4          # ACCENT_ENABLE_ACRYLICBLURBEHIND
            accent.AccentFlags   = 2
            accent.GradientColor = 0xCC140E0E  # 80% opacity, dark blue-black tint

            wca = _WCA()
            wca.Attribute  = 19               # WCA_ACCENT_POLICY
            wca.SizeOfData = ctypes.sizeof(accent)
            wca.Data = ctypes.cast(ctypes.pointer(accent), ctypes.POINTER(ctypes.c_int))

            ctypes.windll.user32.SetWindowCompositionAttribute(hwnd, ctypes.pointer(wca))
        except Exception:
            pass

    def _apply_styles(self):
        s = ttk.Style()
        try:
            s.theme_use('clam')
        except Exception:
            pass
        s.configure('TCombobox',
            fieldbackground=CARD2, background=CARD2,
            foreground=FG, arrowcolor=FG2,
            selectbackground=CARD2, selectforeground=FG,
            borderwidth=0, relief='flat', padding=(6, 4),
            insertcolor=FG)
        s.map('TCombobox',
            fieldbackground=[('readonly', CARD2), ('focus', CARD2)],
            foreground=[('readonly', FG)],
            selectbackground=[('readonly', CARD2)],
            background=[('readonly', CARD2)])

    @staticmethod
    def _default_output_dir():
        for d in ('Videos', 'Desktop'):
            p = os.path.join(os.path.expanduser('~'), d)
            if os.path.isdir(p):
                return p
        return os.path.expanduser('~')

    # ── Helpers ────────────────────────────────────────────────────────────────

    def _lbl(self, parent, text, fg=FG2, size=9, bold=False):
        font = ('Segoe UI', size, 'bold') if bold else ('Segoe UI', size)
        return tk.Label(parent, text=text, bg=parent['bg'], fg=fg, font=font)

    def _combo(self, parent, var, width=20):
        return ttk.Combobox(parent, textvariable=var, state='readonly',
                            width=width, font=('Segoe UI', 9))

    def _pill(self, parent, text, cmd, bg=CARD2, fg=FG, size=9):
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                      relief='flat', font=('Segoe UI', size),
                      cursor='hand2', padx=11, pady=4, bd=0,
                      activebackground=_lighten(bg), activeforeground=fg)
        _hover(b, bg, _lighten(bg))
        return b

    def _card(self, parent, pady=(4, 0)):
        """Glass card: GBORD border, 1 px GHIGH glint at top, CARD body."""
        outer = tk.Frame(parent, bg=GBORD, padx=1, pady=1)
        outer.pack(fill='x', padx=16, pady=pady)
        inner = tk.Frame(outer, bg=CARD)
        inner.pack(fill='x')
        # Top-edge glass shimmer — packs first so content rows follow below it
        tk.Frame(inner, bg=GHIGH, height=1).pack(fill='x')
        return inner

    def _section(self, parent, title, pady=(12, 0)):
        tk.Label(parent, text=title.upper(), bg=BG, fg=FG2,
                 font=('Segoe UI', 8, 'bold'), padx=20).pack(
            anchor='w', pady=pady)

    def _hsep(self, parent):
        tk.Frame(parent, bg=SEP, height=1).pack(fill='x')

    # ── Build UI ───────────────────────────────────────────────────────────────

    def _build_ui(self):
        self._build_timer()
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill='both', expand=True)
        self._build_capture(body)
        self._build_audio(body)
        self._build_webcam(body)
        self._build_output(body)
        tk.Frame(self.root, bg=GHIGH, height=1).pack(fill='x')
        self._build_controls()


    # ── Timer row ──────────────────────────────────────────────────────────────

    def _build_timer(self):
        row = tk.Frame(self.root, bg=BG, padx=20, pady=7)
        row.pack(fill='x')

        self._timer_lbl = tk.Label(row, text='00:00:00',
                                   font=('Segoe UI', 20, 'bold'),
                                   bg=BG, fg=FG)
        self._timer_lbl.pack(side='left')

        self._capture_lbl = tk.Label(row, text='',
                                     font=('Segoe UI', 9), bg=BG, fg=FG2)
        self._capture_lbl.pack(side='left', padx=(10, 0))

        right = tk.Frame(row, bg=BG)
        right.pack(side='right', anchor='s', pady=4)
        self._status_lbl = tk.Label(right, text='Ready',
                                    font=('Segoe UI', 9), bg=BG, fg=FG2)
        self._status_lbl.pack(side='right', padx=(5, 0))
        self._status_dot = tk.Canvas(right, width=7, height=7,
                                     bg=BG, highlightthickness=0)
        self._status_dot.create_oval(0, 0, 7, 7, fill=FG3, outline='', tags='dot')
        self._status_dot.pack(side='right')

    # ── Capture section ────────────────────────────────────────────────────────

    def _build_capture(self, body):
        card = self._card(body, pady=(6, 0))

        # Row 1: mode pill + monitor/region switcher
        r1 = tk.Frame(card, bg=CARD, padx=12, pady=6)
        r1.pack(fill='x')

        # Mode pill
        pill_outer = tk.Frame(r1, bg=SEP, padx=1, pady=1)
        pill_outer.pack(side='left')
        pill = tk.Frame(pill_outer, bg=CARD2)
        pill.pack(fill='both')

        self._mode_full = tk.Label(pill, text='  Full Screen  ',
                                   font=('Segoe UI', 8), cursor='hand2', pady=3)
        self._mode_full.pack(side='left')
        tk.Frame(pill, bg=SEP, width=1).pack(side='left', fill='y')
        self._mode_region = tk.Label(pill, text='  Custom  ',
                                     font=('Segoe UI', 8), cursor='hand2', pady=3)
        self._mode_region.pack(side='left')

        self._mode_full.bind('<Button-1>',   lambda _: self._set_mode('monitor'))
        self._mode_region.bind('<Button-1>', lambda _: self._set_mode('region'))
        self._refresh_mode()

        # Monitor combo + Identify button (shown in Full Screen)
        self._mon_frame = tk.Frame(r1, bg=CARD)
        self._mon_frame.pack(side='right', fill='x', expand=True, padx=(10, 0))
        self._monitor_combo = self._combo(self._mon_frame, self._mon_var, width=17)
        self._monitor_combo.pack(side='left', fill='x', expand=True)
        self._pill(self._mon_frame, 'Identify', self._identify_monitors,
                   size=8).pack(side='left', padx=(6, 0))

        # Region controls (shown in Custom mode, hidden initially)
        self._rgn_frame = tk.Frame(r1, bg=CARD)
        self._pill(self._rgn_frame, 'Draw Region', self._select_region,
                   bg=BLUE, fg='white', size=8).pack(side='left')
        self._region_lbl = self._lbl(self._rgn_frame, '', fg=FG3, size=8)
        self._region_lbl.pack(side='left', padx=(8, 0))

        # Row separator
        self._hsep(card)

        # Row 2: frame rate
        r2 = tk.Frame(card, bg=CARD, padx=12, pady=6)
        r2.pack(fill='x')
        self._lbl(r2, 'Frame rate', fg=FG2, size=9).pack(side='left', padx=(0, 12))
        SegmentedControl(r2, [5, 10, 15, 30, 60], self.fps_var, fmt=str).pack(side='left')

    # ── Audio section ──────────────────────────────────────────────────────────

    def _build_audio(self, body):
        card = self._card(body)

        # Toggle + device
        r1 = tk.Frame(card, bg=CARD, padx=12, pady=6)
        r1.pack(fill='x')
        self._lbl(r1, '\U0001f399', fg=FG2, size=11).pack(side='left', padx=(0, 6))
        ToggleSwitch(r1, self.audio_enabled, bg=CARD).pack(side='left', padx=(0, 10))
        self._audio_combo = self._combo(r1, self.audio_device_var, width=23)
        self._audio_combo.pack(side='left', fill='x', expand=True)

        # Level strip  (thin progress bar, no separator above)
        strip = tk.Frame(card, bg=CARD, padx=12)
        strip.pack(fill='x', pady=(0, 7))
        self._mic_canvas = tk.Canvas(strip, height=4, bg=CARD, highlightthickness=0)
        self._mic_canvas.pack(fill='x')
        self._mic_canvas.create_rectangle(0, 0, 4000, 4,
                                           fill=CARD2, outline='', tags='bg')
        self._mic_canvas.create_rectangle(0, 0, 0, 4,
                                           fill=FG3, outline='', tags='bar')

    # ── Webcam section ─────────────────────────────────────────────────────────

    def _build_webcam(self, body):
        card = self._card(body)

        r1 = tk.Frame(card, bg=CARD, padx=12, pady=6)
        r1.pack(fill='x')
        self._lbl(r1, '\U0001f4f7', fg=FG2, size=11).pack(side='left', padx=(0, 6))
        ToggleSwitch(r1, self.webcam_enabled, bg=CARD,
                     command=self._on_webcam_toggle).pack(side='left', padx=(0, 10))
        self._cam_combo = self._combo(r1, self.camera_var, width=23)
        self._cam_combo.pack(side='left', fill='x', expand=True)

        self._hsep(card)

        r2 = tk.Frame(card, bg=CARD, padx=12, pady=6)
        r2.pack(fill='x')
        self._lbl(r2, 'Size', fg=FG2, size=9).pack(side='left', padx=(0, 8))
        # showvalue=False keeps Scale compact; value shown in label
        self._size_lbl = self._lbl(r2, '160', fg=FG, size=9)
        tk.Scale(r2, from_=80, to=320, variable=self.webcam_size_var,
                 orient='horizontal', bg=CARD, fg=FG2, highlightthickness=0,
                 troughcolor=CARD2, activebackground=BLUE, length=100,
                 showvalue=False, command=self._on_webcam_size_change).pack(side='left')
        self._size_lbl.pack(side='left', padx=(4, 0))
        tk.Frame(r2, bg=SEP, width=1).pack(side='left', fill='y', padx=(10, 10))
        self._lbl(r2, 'Widen', fg=FG2, size=9).pack(side='left', padx=(0, 6))
        ToggleSwitch(r2, self.widen_var, bg=CARD,
                     command=self._on_widen_toggle).pack(side='left')

        self._hsep(card)

        r3 = tk.Frame(card, bg=CARD, padx=12, pady=6)
        r3.pack(fill='x')
        self._lbl(r3, 'BG Blur', fg=FG2, size=9).pack(side='left', padx=(0, 8))
        ToggleSwitch(r3, self.bg_blur_enabled, bg=CARD,
                     command=self._on_bg_blur_toggle).pack(side='left', padx=(0, 10))
        self._blur_lbl = self._lbl(r3, '15', fg=FG, size=9)
        tk.Scale(r3, from_=1, to=50, variable=self.bg_blur_amount,
                 orient='horizontal', bg=CARD, fg=FG2, highlightthickness=0,
                 troughcolor=CARD2, activebackground=BLUE, length=100,
                 showvalue=False, command=self._on_bg_blur_change).pack(side='left')
        self._blur_lbl.pack(side='left', padx=(4, 0))

    # ── Output section ─────────────────────────────────────────────────────────

    def _build_output(self, body):
        card = self._card(body, pady=(4, 10))

        r = tk.Frame(card, bg=CARD, padx=12, pady=6)
        r.pack(fill='x')
        entry_wrap = tk.Frame(r, bg=CARD2)
        entry_wrap.pack(side='left', fill='x', expand=True, padx=(0, 8))
        tk.Entry(entry_wrap, textvariable=self.output_dir,
                 bg=CARD2, fg=FG, insertbackground=FG,
                 relief='flat', font=('Segoe UI', 9), bd=4,
                 highlightthickness=0).pack(fill='x')
        self._pill(r, 'Browse', self._browse_output_dir).pack(side='left')

    # ── Control bar ────────────────────────────────────────────────────────────

    def _build_controls(self):
        bar = tk.Frame(self.root, bg=CARD, padx=16, pady=10)
        bar.pack(fill='x')

        # Start — full-width green pill
        self._start_btn = tk.Button(bar, text='⏺  Start Recording',
                                     command=self._start_recording,
                                     bg=GREEN, fg='#031a0b',
                                     relief='flat', font=('Segoe UI', 11, 'bold'),
                                     cursor='hand2', padx=20, pady=9, bd=0,
                                     activebackground=_lighten(GREEN),
                                     activeforeground='#031a0b')
        self._start_btn.pack(fill='x', pady=(0, 7))
        _hover(self._start_btn, GREEN, _lighten(GREEN))

        row2 = tk.Frame(bar, bg=CARD)
        row2.pack(fill='x')

        self._pause_btn = tk.Button(row2, text='⏸  Pause',
                                     command=self._toggle_pause,
                                     bg=CARD2, fg=FG2,
                                     relief='flat', font=('Segoe UI', 9, 'bold'),
                                     cursor='hand2', padx=16, pady=7, bd=0,
                                     state='disabled',
                                     activebackground=_lighten(CARD2),
                                     activeforeground=FG)
        self._pause_btn.pack(side='left', fill='x', expand=True, padx=(0, 6))
        _hover(self._pause_btn, CARD2, _lighten(CARD2))

        self._stop_btn = tk.Button(row2, text='⏹  Stop',
                                    command=self._stop_recording,
                                    bg=RED, fg='white',
                                    relief='flat', font=('Segoe UI', 9, 'bold'),
                                    cursor='hand2', padx=16, pady=7, bd=0,
                                    state='disabled',
                                    activebackground=_lighten(RED),
                                    activeforeground='white')
        self._stop_btn.pack(side='left', fill='x', expand=True)
        _hover(self._stop_btn, RED, _lighten(RED))

    # ── Device detection ───────────────────────────────────────────────────────

    def _detect_monitors(self):
        self.monitors = []
        if HAS_MSS:
            with mss.MSS() as sct:
                self.monitors = list(sct.monitors[1:])
        else:
            self.monitors = [{'left': 0, 'top': 0,
                              'width': self.root.winfo_screenwidth(),
                              'height': self.root.winfo_screenheight()}]
        strings = []
        for i, m in enumerate(self.monitors):
            star  = '  ★' if (m['left'] == 0 and m['top'] == 0) else ''
            label = f'Monitor {i+1}  ·  {m["width"]}×{m["height"]}{star}'
            strings.append(label)
        self._monitor_combo['values'] = strings
        if strings:
            self._monitor_combo.current(0)

    def _detect_cameras(self):
        cameras = []
        if HAS_CV2:
            for i in range(6):
                cap = cv2.VideoCapture(i, cv2.CAP_DSHOW)
                if cap.isOpened():
                    cameras.append(f'Camera {i}')
                    cap.release()
                else:
                    break
        self._cam_combo['values'] = cameras or ['No camera found']
        self._cam_combo.current(0)
        if not cameras:
            self.webcam_enabled.set(False)

    def _detect_audio_devices(self):
        if not HAS_SOUNDDEVICE:
            self._audio_combo['values'] = ['Default microphone']
            self._audio_combo.current(0)
            return
        try:
            devs = sd.query_devices()
            wasapi = None
            try:
                for i, h in enumerate(sd.query_hostapis()):
                    if 'WASAPI' in h['name']:
                        wasapi = i
                        break
            except Exception:
                pass
            if wasapi is not None:
                inputs = [f'{i}: {d["name"]}' for i, d in enumerate(devs)
                          if d['max_input_channels'] > 0 and d['hostapi'] == wasapi]
            else:
                inputs = [f'{i}: {d["name"]}' for i, d in enumerate(devs)
                          if d['max_input_channels'] > 0]
            if inputs:
                self._audio_combo['values'] = inputs
                default_in = sd.default.device[0]
                for idx, lbl in enumerate(inputs):
                    if lbl.split(':')[0].strip() == str(default_in):
                        self._audio_combo.current(idx)
                        break
                else:
                    self._audio_combo.current(0)
                return
        except Exception:
            pass
        self._audio_combo['values'] = ['Default microphone']
        self._audio_combo.current(0)

    # ── Mode toggle ────────────────────────────────────────────────────────────

    def _set_mode(self, mode):
        self.recording_mode.set(mode)
        self._refresh_mode()
        if mode == 'region':
            self._mon_frame.pack_forget()
            self._rgn_frame.pack(side='right', fill='x', expand=True, padx=(10, 0))
        else:
            self._rgn_frame.pack_forget()
            self._mon_frame.pack(side='right', fill='x', expand=True, padx=(10, 0))

    def _refresh_mode(self):
        cur = self.recording_mode.get()
        for btn, val in ((self._mode_full, 'monitor'), (self._mode_region, 'region')):
            if val == cur:
                btn.config(bg=BLUE, fg='white')
                btn.unbind('<Enter>'); btn.unbind('<Leave>')
            else:
                btn.config(bg=CARD2, fg=FG2)
                _hover(btn, CARD2, _lighten(CARD2))

    # ── Callbacks ──────────────────────────────────────────────────────────────

    def _select_region(self):
        idx     = max(0, self._monitor_combo.current())
        mon_inf = self.monitors[idx] if idx < len(self.monitors) else None
        self.root.withdraw()
        self.root.after(150, lambda: self._run_selector(mon_inf))

    def _run_selector(self, mon_inf):
        result = RegionSelector.select_region(self.root, mon_inf)
        self.root.deiconify()
        if result:
            self.region = result
            self._region_lbl.config(
                text=f'{result["width"]}×{result["height"]}  @({result["left"]},{result["top"]})',
                fg=FG2)
        elif not self.region:
            self._region_lbl.config(text='No region drawn', fg=FG3)

    def _identify_monitors(self):
        """Flash a numbered overlay on every monitor for 2.5 s (like Windows Identify)."""
        overlays = []
        for i, m in enumerate(self.monitors):
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes('-topmost', True)
            win.attributes('-alpha', 0.88)
            win.configure(bg=BG)
            win.geometry(
                f'{m["width"]}x{m["height"]}+{m["left"]}+{m["top"]}')

            # Glass card centred on the monitor
            card_outer = tk.Frame(win, bg=GBORD, padx=2, pady=2)
            card_outer.place(relx=0.5, rely=0.5, anchor='center')
            card_inner = tk.Frame(card_outer, bg=CARD, padx=48, pady=32)
            card_inner.pack()
            tk.Frame(card_inner, bg=GHIGH, height=2).pack(fill='x')

            tk.Label(card_inner, text=str(i + 1),
                     font=('Segoe UI', 96, 'bold'),
                     bg=CARD, fg=FG).pack(pady=(12, 0))
            tk.Label(card_inner, text=f'Monitor {i + 1}',
                     font=('Segoe UI', 16),
                     bg=CARD, fg=FG2).pack()
            tk.Label(card_inner,
                     text=f'{m["width"]} × {m["height"]}',
                     font=('Segoe UI', 10),
                     bg=CARD, fg=FG3).pack(pady=(2, 8))

            overlays.append(win)
            win.bind('<Button-1>', lambda _e: _dismiss())

        def _dismiss():
            for w in overlays:
                try:
                    w.destroy()
                except tk.TclError:
                    pass

        self.root.after(2500, _dismiss)

    def _on_webcam_toggle(self):
        if self.webcam_enabled.get():
            self.webcam_preview = WebcamPreview(
                self.root,
                camera_index=self._get_camera_index(),
                size=self.webcam_size_var.get())
            self.webcam_preview.stretch_enabled  = self.widen_var.get()
            self.webcam_preview.bg_blur_enabled  = self.bg_blur_enabled.get()
            self.webcam_preview.bg_blur_strength = self.bg_blur_amount.get()
            self.webcam_preview.start()
        else:
            if self.webcam_preview:
                self.webcam_preview.destroy()
                self.webcam_preview = None

    def _on_webcam_size_change(self, value):
        self._size_lbl.config(text=str(int(float(value))))
        if self.webcam_preview:
            self.webcam_preview.set_size(int(float(value)))

    def _on_widen_toggle(self):
        if self.webcam_preview:
            self.webcam_preview.stretch_enabled = self.widen_var.get()

    def _on_bg_blur_toggle(self):
        if self.webcam_preview:
            self.webcam_preview.bg_blur_enabled = self.bg_blur_enabled.get()

    def _on_bg_blur_change(self, value):
        v = int(float(value))
        self._blur_lbl.config(text=str(v))
        if self.webcam_preview:
            self.webcam_preview.bg_blur_strength = v

    def _browse_output_dir(self):
        initial = (self.output_dir.get()
                   if os.path.isdir(self.output_dir.get())
                   else os.path.expanduser('~'))
        path = filedialog.askdirectory(title='Select Output Directory',
                                       initialdir=initial)
        if path:
            self.output_dir.set(path)

    # ── Recording flow ─────────────────────────────────────────────────────────

    def _get_capture_region(self):
        if self.recording_mode.get() == 'monitor':
            idx = max(0, self._monitor_combo.current())
            return self.monitors[idx] if idx < len(self.monitors) else self.monitors[0]
        if not self.region:
            messagebox.showwarning('No Region',
                                   'Please draw a capture region first.')
            return None
        return self.region

    def _get_camera_index(self):
        val = self.camera_var.get()
        try:
            return int(val.split(':')[0]) if ':' in val else int(val.split()[-1])
        except (ValueError, IndexError):
            return 0

    def _get_audio_device_index(self):
        val = self.audio_device_var.get()
        try:
            return int(val.split(':')[0])
        except (ValueError, IndexError):
            return None

    def _start_recording(self):
        region = self._get_capture_region()
        if not region:
            return
        out = self.output_dir.get().strip()
        if not out:
            messagebox.showwarning('No Output', 'Please select an output directory.')
            return
        try:
            os.makedirs(out, exist_ok=True)
        except Exception as e:
            messagebox.showerror('Error', f'Cannot use output directory:\n{e}')
            return

        if self.webcam_preview:
            self.webcam_preview.stretch_enabled = self.widen_var.get()

        # Tell the recorder which monitor to use for dxcam output selection
        mon_idx = max(0, self._monitor_combo.current())
        if mon_idx < len(self.monitors):
            m = self.monitors[mon_idx]
            self.recorder.monitor_index  = mon_idx
            self.recorder.monitor_offset = (m['left'], m['top'])
            # Clamp the capture region to the selected monitor's physical bounds.
            # Prevents dxcam "Invalid Region" errors when the region extends beyond
            # the monitor edge (e.g. DPI scaling mismatch or stale custom region).
            m_right  = m['left'] + m['width']
            m_bottom = m['top']  + m['height']
            r_l = max(m['left'], region['left'])
            r_t = max(m['top'],  region['top'])
            r_r = min(m_right,   region['left'] + region['width'])
            r_b = min(m_bottom,  region['top']  + region['height'])
            if r_r > r_l and r_b > r_t:
                region = {'left': r_l, 'top': r_t,
                          'width': r_r - r_l, 'height': r_b - r_t}
        else:
            self.recorder.monitor_index  = 0
            self.recorder.monitor_offset = (0, 0)

        self.recorder.region         = region
        self.recorder.fps            = self.fps_var.get()
        self.recorder.audio_enabled  = self.audio_enabled.get()
        self.recorder.audio_device   = self._get_audio_device_index()
        self.recorder.webcam_enabled = False
        self.recorder.output_dir     = out
        self.recorder.start()

        self._show_border(region)

        if self.recording_mode.get() == 'monitor':
            idx = max(0, self._monitor_combo.current())
            m   = self.monitors[idx]
            tag = f'Monitor {idx+1}  ·  {m["width"]}×{m["height"]}'
        else:
            tag = f'Region {region["width"]}×{region["height"]}'
        self._capture_lbl.config(text=f'⏺ {tag}', fg=RED)

        self._is_recording = True
        self._is_paused    = False
        self._elapsed      = 0
        self._set_status('Recording', RED)
        self._start_btn.config(state='disabled')
        self._pause_btn.config(state='normal')
        self._stop_btn.config(state='normal')
        self._tick()
        if self.audio_enabled.get():
            self._update_mic_meter()

    def _toggle_pause(self):
        if not self._is_paused:
            self._is_paused = True
            if self._timer_id:
                self.root.after_cancel(self._timer_id)
            self.recorder.pause()
            self._pause_btn.config(text='▶  Resume')
            self._set_status('Paused', ORANGE)
        else:
            self._is_paused = False
            self.recorder.resume()
            self._pause_btn.config(text='⏸  Pause')
            self._set_status('Recording', RED)
            self._tick()

    def _stop_recording(self):
        if not self._is_recording:
            return
        self._is_recording = False
        if self._timer_id:
            self.root.after_cancel(self._timer_id)

        self._set_status('Saving…', BLUE)
        threading.Thread(target=self.recorder.stop, daemon=True).start()

        self._hide_border()
        self._update_mic_meter()

        self._capture_lbl.config(text='', fg=FG2)
        self._start_btn.config(state='normal')
        self._pause_btn.config(state='disabled', text='⏸  Pause')
        self._stop_btn.config(state='disabled')
        self._timer_lbl.config(text='00:00:00')
        self._elapsed = 0

    def _tick(self):
        if self._is_recording and not self._is_paused:
            self._elapsed += 1
            h, rem = divmod(self._elapsed, 3600)
            m, s   = divmod(rem, 60)
            self._timer_lbl.config(text=f'{h:02d}:{m:02d}:{s:02d}')
        self._timer_id = self.root.after(1000, self._tick)

    def _update_mic_meter(self):
        if not self._is_recording or not self.audio_enabled.get():
            self._mic_canvas.coords('bar', 0, 0, 0, 4)
            self._mic_canvas.itemconfig('bar', fill=FG3)
            return
        peak   = self.recorder._audio_peak
        self.recorder._audio_peak *= 0.55
        self._mic_canvas.update_idletasks()
        w      = self._mic_canvas.winfo_width() or 200
        width  = int(w * min(1.0, peak * 4))
        colour = GREEN if peak > 0.05 else (ORANGE if peak > 0.005 else RED)
        self._mic_canvas.coords('bar', 0, 0, width, 4)
        self._mic_canvas.itemconfig('bar', fill=colour)
        self.root.after(120, self._update_mic_meter)

    def _set_status(self, text, colour):
        self._status_lbl.config(text=text, fg=colour)
        self._status_dot.itemconfig('dot', fill=colour)

    # ── Border overlay ─────────────────────────────────────────────────────────

    def _show_border(self, region):
        self._hide_border()
        TRANS = '#010203'
        x, y  = region['left'], region['top']
        w, h  = region['width'], region['height']
        win   = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes('-topmost', True)
        win.attributes('-transparentcolor', TRANS)
        win.configure(bg=TRANS)
        win.geometry(f'{w}x{h}+{x}+{y}')
        cv = tk.Canvas(win, width=w, height=h, bg=TRANS, highlightthickness=0)
        cv.pack()
        bw = 3
        cv.create_rectangle(bw, bw, w-bw, h-bw, outline=RED, width=bw*2, fill='')
        cv.create_rectangle(bw+4, bw+4, bw+68, bw+24, fill='#aa2020', outline='')
        cv.create_text(bw+36, bw+13, text='⏺ REC', fill='white',
                       font=('Segoe UI', 8, 'bold'))
        self._border_win = win

    def _hide_border(self):
        try:
            if self._border_win:
                self._border_win.destroy()
        except tk.TclError:
            pass
        self._border_win = None

    # ── Recorder callbacks ─────────────────────────────────────────────────────

    def _on_finished(self, path):
        def _cb():
            self._set_status('Ready', FG2)
            messagebox.showinfo('Saved', f'Recording saved to:\n{path}')
        self.root.after(0, _cb)

    def _on_error(self, msg):
        self.root.after(0, lambda: messagebox.showerror('Recorder error', msg))

    def _on_warning(self, msg):
        self.root.after(0, lambda: messagebox.showwarning('Audio warning', msg))

    def _on_close(self):
        if self._is_recording:
            if not messagebox.askyesno('Quit',
                                       'A recording is in progress.\nStop and quit?'):
                return
            self._stop_recording()
        if self.webcam_preview:
            self.webcam_preview.destroy()
        self.root.destroy()
