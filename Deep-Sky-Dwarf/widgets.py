"""
Polished widgets shared by the whole app:

  RoundButton  - a tk.Button with a smooth rounded background (drawn by Pillow, anti-aliased),
                 hover colour, and the same options as a normal button (text, bg, state, command, width ...)
  style_window - dark title bar and rounded corners on Windows 10 / 11
"""
import sys
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

SS = 4
_cache = {}
try:
    from theme import C_ACCENT, C_ACCENT_HOVER
    NEBULA_COLORS = (C_ACCENT.lower(), C_ACCENT_HOVER.lower())   # buttons in these colours get the nebula fill
except Exception:
    NEBULA_COLORS = ()


def _rgb(color, widget=None):
    if isinstance(color, str) and color.startswith("#") and len(color) == 7:
        return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
    try:
        r, g, b = widget.winfo_rgb(color)
        return r // 256, g // 256, b // 256
    except Exception:
        return 42, 42, 46


def _mix(c, other, t):
    return tuple(int(a + (b - a) * t) for a, b in zip(c, other))


def rounded_image(w, h, fill, radius, edge=None, nebula=None):
    """A rounded rectangle w x h (anti-aliased) with a faint lighter top edge for depth.
    nebula = a brightness (e.g. 1.0) to fill it with the saltypogue.com nebula colours instead of `fill`."""
    key = (w, h, fill, radius, edge, nebula)
    if key in _cache:
        return _cache[key]
    im = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    r = min(radius, h / 2, w / 2) * SS
    if nebula:
        import sprites
        mask = Image.new("L", im.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), radius=r, fill=255)
        im.paste(sprites.nebula(w * 2, h * 2, bright=nebula).resize(im.size, Image.BILINEAR), (0, 0), mask)
        im = im.resize((w, h), Image.LANCZOS)
        ph = ImageTk.PhotoImage(im)
        _cache[key] = ph
        return ph
    d.rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), radius=r, fill=fill + (255,))
    if edge:
        # a 1 px highlight along the top, fading out at the corners
        d.rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), radius=r, outline=edge + (90,), width=SS)
        d.rounded_rectangle((0, SS * 1.2, w * SS - 1, h * SS - 1), radius=r, fill=fill + (255,))
    im = im.resize((w, h), Image.LANCZOS)
    ph = ImageTk.PhotoImage(im)
    if len(_cache) > 400:
        _cache.clear()
    _cache[key] = ph
    return ph


def ring_image(w, h, rgb, radius, width):
    """A rounded outline (the glow round the active button)."""
    key = ("ring", w, h, rgb, radius, width)
    if key in _cache:
        return _cache[key]
    im = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), radius=radius * SS, outline=rgb + (255,),
                        width=int(width * SS))
    im = im.resize((w, h), Image.LANCZOS)
    ph = ImageTk.PhotoImage(im)
    _cache[key] = ph
    return ph


class RoundButton(tk.Button):
    """Drop-in for tk.Button: bg / activebackground colour a rounded shape instead of the whole box.
    Text stays real Tk text (so cget("text") etc. work), drawn over the shape."""

    _MINE = ("bg", "background", "activebackground", "padx", "pady", "width", "height")

    def __init__(self, master=None, radius=9, **kw):
        self._shape = {"bg": kw.pop("bg", kw.pop("background", "#2a2a2e")),
                       "active": kw.pop("activebackground", None),
                       "padx": kw.pop("padx", 12), "pady": kw.pop("pady", 5),
                       "width": kw.pop("width", None), "height": kw.pop("height", None),
                       "radius": radius, "hover": False, "fit": None}
        try:
            base = master["bg"] if master is not None else "#1a1a1d"
        except Exception:
            base = "#1a1a1d"
        kw.setdefault("relief", "flat")
        kw.setdefault("bd", 0)
        kw.setdefault("highlightthickness", 0)
        kw.setdefault("cursor", "hand2")
        super().__init__(master, bg=base, activebackground=base, compound="center", padx=0, pady=0, **kw)
        self._base = base
        self.bind("<Enter>", lambda e: self._hover(True), add="+")
        self.bind("<Leave>", lambda e: self._hover(False), add="+")
        self.bind("<Configure>", self._resized, add="+")
        self._render()

    def _resized(self, e):
        # packed with fill / grid sticky: stretch the shape to the space the button really got
        img = getattr(self, "_img", None)
        try:
            iw, ih = img.width(), img.height()
        except Exception:
            return
        if (e.width > iw + 2 or e.height > ih + 2) and self._shape["fit"] != (e.width, e.height):
            self._shape["fit"] = (e.width, e.height)
            self._render()

    # -- options
    def configure(self, cnf=None, **kw):
        if cnf:
            kw.update(cnf)
        S = self._shape
        changed = False
        for k in list(kw):
            if k in ("bg", "background"):
                S["bg"] = kw.pop(k); changed = True
            elif k == "activebackground":
                S["active"] = kw.pop(k); changed = True
            elif k in ("padx", "pady", "width", "height"):
                S[k] = kw.pop(k); changed = True
        if any(k in kw for k in ("text", "font", "state")):
            changed = True
        r = super().configure(**kw) if kw else None
        if changed:
            self._render()
        return r

    config = configure

    def __setitem__(self, k, v):
        self.configure(**{k: v})

    def cget(self, k):
        if k in ("bg", "background"):
            return self._shape["bg"]
        if k == "activebackground":
            return self._shape["active"] or self._shape["bg"]
        if k in ("padx", "pady", "width", "height"):
            return self._shape[k]
        return super().cget(k)

    def __getitem__(self, k):
        if k in self._MINE or k == "activebackground":
            return self.cget(k)
        return super().__getitem__(k)

    # -- drawing
    def _hover(self, on):
        self._shape["hover"] = on
        self._render()

    def _text_size(self):
        text = str(super().cget("text"))
        font = super().cget("font")
        try:
            import tkinter.font as tkfont
            f = tkfont.Font(root=self, font=font)
            lines = text.split("\n") or [""]
            return max(f.measure(t) for t in lines), f.metrics("linespace") * len(lines), f.measure("0")
        except Exception:
            try:
                size = abs(int(font[1])) if isinstance(font, (tuple, list)) else 11
            except Exception:
                size = 11
            px = size * 1.34
            return int(len(text) * px * 0.58), int(px * 1.35), int(px * 0.58)

    def _render(self):
        S = self._shape
        try:
            disabled = str(super().cget("state")) == "disabled"
        except Exception:
            disabled = False
        tw, th, zero = self._text_size()
        w = tw + 2 * int(S["padx"]) + 4
        if S["width"]:
            w = max(w, int(S["width"]) * zero + 2 * int(S["padx"]))
        h = th + 2 * int(S["pady"]) + 4
        if S["height"]:
            h = max(h, int(S["height"]) * th + 2 * int(S["pady"]))
        if S["fit"]:
            w, h = max(w, S["fit"][0]), max(h, S["fit"][1])
        fill = _rgb(S["bg"], self)
        neb = None
        if str(S["bg"]).lower() in NEBULA_COLORS and not disabled:
            neb = 1.12 if (S["hover"] or str(S["bg"]).lower() == NEBULA_COLORS[1]) else 1.0
        if disabled:
            fill = _mix(fill, _rgb(self._base, self), 0.45)
        elif S["hover"]:
            fill = _rgb(S["active"], self) if S["active"] else _mix(fill, (255, 255, 255), 0.12)
        edge = _mix(fill, (255, 255, 255), 0.35)
        try:
            img = rounded_image(int(w), int(h), fill, S["radius"], edge, nebula=neb)
            super().configure(image=img)
            self._img = img
        except Exception:
            pass


def style_window(win, dark=True, round_corners=True):
    """Dark title bar + rounded corners (Windows 10 / 11). Does nothing elsewhere."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        set_attr = ctypes.windll.dwmapi.DwmSetWindowAttribute
        if dark:
            v = ctypes.c_int(1)
            for attr in (20, 19):                       # DWMWA_USE_IMMERSIVE_DARK_MODE (new / old Windows 10)
                if set_attr(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v)) == 0:
                    break
            cap = ctypes.c_int(0x001d1a1a)              # caption colour (BGR) = #1a1a1d, Windows 11
            set_attr(hwnd, 35, ctypes.byref(cap), ctypes.sizeof(cap))
        if round_corners:
            v = ctypes.c_int(2)                         # DWMWCP_ROUND, Windows 11
            set_attr(hwnd, 33, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        pass
