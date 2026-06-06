import tkinter as tk


class RegionSelector:
    """
    Fullscreen semi-transparent overlay for drawing a capture region.
    Shows on the chosen monitor. Returns mss-compatible dict or None.
    """

    OVERLAY_ALPHA = 0.35
    LINE_COLOR = '#4da6ff'
    LINE_WIDTH = 2
    FILL_COLOR = ''          # transparent fill inside selection
    DIM_COLOR = 'black'

    def __init__(self, parent, monitor_info=None):
        self.parent = parent
        self.result = None
        self._sx = self._sy = 0
        self._rect_id = None
        self._dim_ids = []   # four rectangles that darken area outside selection
        self._size_text_id = None

        mon = monitor_info or {}
        x = mon.get('left', 0)
        y = mon.get('top', 0)
        w = mon.get('width', parent.winfo_screenwidth())
        h = mon.get('height', parent.winfo_screenheight())
        self._mon_offset = (x, y)
        self._canvas_w = w
        self._canvas_h = h

        self.win = tk.Toplevel(parent)
        self.win.overrideredirect(True)
        self.win.attributes('-topmost', True)
        self.win.attributes('-alpha', self.OVERLAY_ALPHA)
        self.win.configure(bg=self.DIM_COLOR)
        self.win.geometry(f'{w}x{h}+{x}+{y}')

        self.canvas = tk.Canvas(self.win, cursor='crosshair', bg=self.DIM_COLOR,
                                highlightthickness=0)
        self.canvas.pack(fill='both', expand=True)

        # Instructions text
        cx = w // 2
        self.canvas.create_text(cx, 32, text="Drag to select the recording area",
                                 fill='white', font=('Segoe UI', 14, 'bold'))
        self.canvas.create_text(cx, 58, text="Press  ESC  to cancel",
                                 fill='#aaaaaa', font=('Segoe UI', 11))

        self.canvas.bind('<Button-1>', self._press)
        self.canvas.bind('<B1-Motion>', self._drag)
        self.canvas.bind('<ButtonRelease-1>', self._release)
        self.win.bind('<Escape>', self._cancel)

        self.win.focus_force()

    # ── event handlers ─────────────────────────────────────────────────────────

    def _press(self, event):
        self._sx, self._sy = event.x, event.y
        self._clear_overlay()

    def _drag(self, event):
        self._clear_overlay()
        x1, y1 = self._sx, self._sy
        x2, y2 = event.x, event.y

        # Selection rectangle
        self._rect_id = self.canvas.create_rectangle(
            x1, y1, x2, y2,
            outline=self.LINE_COLOR, width=self.LINE_WIDTH,
            fill='', dash=(6, 4)
        )

        # Size label
        w = abs(x2 - x1)
        h = abs(y2 - y1)
        lx = (x1 + x2) / 2
        ly = min(y1, y2) - 18 if min(y1, y2) > 24 else max(y1, y2) + 18
        self._size_text_id = self.canvas.create_text(
            lx, ly, text=f'{w} × {h}',
            fill='white', font=('Segoe UI', 10, 'bold')
        )

    def _release(self, event):
        x1 = min(self._sx, event.x)
        y1 = min(self._sy, event.y)
        x2 = max(self._sx, event.x)
        y2 = max(self._sy, event.y)

        if x2 - x1 < 16 or y2 - y1 < 16:
            self._clear_overlay()
            return  # too small – ignore

        ox, oy = self._mon_offset
        self.result = {
            'left':   ox + x1,
            'top':    oy + y1,
            'width':  x2 - x1,
            'height': y2 - y1,
        }
        self.win.destroy()

    def _cancel(self, event=None):
        self.result = None
        self.win.destroy()

    # ── helpers ────────────────────────────────────────────────────────────────

    def _clear_overlay(self):
        for item in self._dim_ids:
            self.canvas.delete(item)
        self._dim_ids.clear()
        if self._rect_id:
            self.canvas.delete(self._rect_id)
            self._rect_id = None
        if self._size_text_id:
            self.canvas.delete(self._size_text_id)
            self._size_text_id = None

    # ── public API ─────────────────────────────────────────────────────────────

    @classmethod
    def select_region(cls, parent, monitor_info=None):
        """Block until the user draws a region or presses ESC. Returns dict or None."""
        sel = cls(parent, monitor_info)
        parent.wait_window(sel.win)
        return sel.result
