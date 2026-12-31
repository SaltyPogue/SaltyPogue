"""
Smooth (anti-aliased) pictures for the buttons on the live view.

Tk draws canvas circles and lines without anti-aliasing on Windows, so they look jagged. These are drawn
with Pillow at 4x size and shrunk, which gives soft edges, then shown as images. Letters use Windows'
own Segoe UI Semibold (so nothing extra is shipped); other fonts are only fallbacks.
"""
import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont

SS = 4                                   # supersampling factor

GREY_RING = (200, 204, 212, 255)         # the light grey circle around the letters
PANEL = (27, 27, 31, 215)                # rounded strips, slightly see-through
BTN = (8, 8, 10, 235)                    # button face
WHITE = (255, 255, 255, 255)
DIM = (170, 172, 180, 255)
ACCENT = (124, 108, 255, 255)          # nebula violet (saltypogue.com)
ACCENT_HI = (182, 166, 255, 255)       # soft violet glow
TEAL = (67, 229, 198, 255)

_FONT_FILES = [
    os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", n)
    for n in ("seguisb.ttf", "segoeuib.ttf", "segoeui.ttf", "arialbd.ttf")
] + ["/usr/share/fonts/opentype/inter/Inter-SemiBold.otf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVuSans-Bold.ttf"]
_fonts = {}


def font(px):
    """A smooth semibold font at `px` pixels (already supersampled)."""
    if px not in _fonts:
        f = None
        for path in _FONT_FILES:
            try:
                f = ImageFont.truetype(path, px)
                break
            except (OSError, IOError):
                continue
        if f is None:
            try:
                f = ImageFont.load_default(size=px)
            except TypeError:
                f = ImageFont.load_default()
        _fonts[px] = f
    return _fonts[px]


def _hex(h):
    return [int(h[i:i + 2], 16) for i in (1, 3, 5)]


def nebula(w, h, bright=1.0, shade=0.86):
    """The nebula fill from saltypogue.com's About Me button: a violet -> teal -> pink sweep with soft
    pink (top-left), teal (top-right) and violet (bottom) glows. Returns an RGBA image w x h."""
    import numpy as np
    v, u = np.mgrid[0:h, 0:w].astype(np.float32)
    u, v = (u + 0.5) / w, (v + 0.5) / h
    t = np.clip((u * 0.8 + v * 0.2) * 0.9 + 0.05, 0, 1)[..., None]
    c0, c1, c2 = (np.array(_hex(x), np.float32) for x in ("#8f7af2", "#43e5c6", "#ff6fae"))
    img = np.where(t < 0.5, c0 + (c1 - c0) * (t / 0.5), c1 + (c2 - c1) * ((t - 0.5) / 0.5))
    for x, y, sx, sy, stop, col in ((0.5, 1.0, 1.6, 1.8, 0.55, "#7c6cff"), (0.88, 0.10, 1.4, 1.6, 0.42, "#43e5c6"),
                                    (0.12, 0.15, 1.4, 1.6, 0.42, "#ff6fae")):
        dd = np.sqrt(((u - x) / sx) ** 2 + ((v - y) / sy) ** 2)
        a = (np.clip(1 - dd / stop, 0, 1)[..., None] ** 0.9) * 0.85
        img = img * (1 - a) + np.array(_hex(col), np.float32) * a
    img = np.clip(img * shade * bright, 0, 255).astype(np.uint8)
    out = Image.fromarray(img, "RGB").convert("RGBA")
    return out


def _canvas(w, h):
    im = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


def _done(im, shadow=True):
    """Shrink to real size; add a faint drop shadow so it stands out on any picture."""
    if shadow:
        a = im.split()[3].filter(ImageFilter.GaussianBlur(SS * 2.2))
        sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
        sh.putalpha(a.point(lambda v: v * 0.55))
        base = Image.new("RGBA", im.size, (0, 0, 0, 0))
        base.alpha_composite(sh, (0, SS))
        base.alpha_composite(im)
        im = base
    return im.resize((im.width // SS, im.height // SS), Image.LANCZOS)


def _text(d, cx, cy, text, px, fill):
    d.text((cx, cy), text, font=font(px), fill=fill, anchor="mm")


def _plus(d, cx, cy, r, width, fill, vertical=True):
    d.rounded_rectangle((cx - r, cy - width / 2, cx + r, cy + width / 2), radius=width / 2, fill=fill)
    if vertical:
        d.rounded_rectangle((cx - width / 2, cy - r, cx + width / 2, cy + r), radius=width / 2, fill=fill)


def round_button(r, label=None, active=False, glyph=None, filled=False):
    """One round button: dark face, light grey ring (violet when active), letters or a + / - glyph;
    filled = the nebula colours (like the AF button)."""
    pad = 6
    size = 2 * (r + pad)
    im, d = _canvas(size, size)
    c, R = size * SS / 2, r * SS
    ring = ACCENT if (active or filled) else GREY_RING
    face = ACCENT if filled else BTN
    if filled:
        m = Image.new("L", im.size, 0)
        ImageDraw.Draw(m).ellipse((c - R, c - R, c + R, c + R), fill=255)
        im.paste(nebula(im.width, im.height), (0, 0), m)
    else:
        d.ellipse((c - R, c - R, c + R, c + R), fill=face)
    w = 1.6 * SS
    if not filled:
        d.ellipse((c - R + w / 2, c - R + w / 2, c + R - w / 2, c + R - w / 2), outline=ring, width=int(round(w)))
    col = WHITE if filled else (ACCENT_HI if active else WHITE)
    if glyph in ("+", "-"):
        _plus(d, c, c, R * 0.42, 2.2 * SS, col, vertical=glyph == "+")
    elif label:
        _text(d, c, c + SS * 0.3, label, int(R * (0.80 if len(label) > 1 else 1.0)), col)
    return _done(im)


def pill(w, h):
    """The rounded dark strip behind a group of buttons."""
    im, d = _canvas(w + 12, h + 12)
    o = 6 * SS
    d.rounded_rectangle((o, o, o + w * SS, o + h * SS), radius=min(w, h) * SS / 2, fill=PANEL)
    return _done(im)


def focus_button(open_):
    """Corner brackets around a +, with "Focus" under it, on a soft rounded square."""
    w, h = 52, 56
    im, d = _canvas(w + 12, h + 12)
    o = 6 * SS
    d.rounded_rectangle((o, o, o + w * SS, o + h * SS), radius=14 * SS, fill=PANEL)
    col = ACCENT_HI if open_ else WHITE
    cx, cy = o + w * SS / 2, o + 21 * SS
    half, arm, lw = 13 * SS, 9 * SS, 2.2 * SS
    import math
    for sx in (-1, 1):
        for sy in (-1, 1):
            x, y = cx + sx * half, cy + sy * half          # outer corner
            rr = 4.5 * SS
            ox, oy = x - sx * rr, y - sy * rr              # centre of the rounded corner
            pts = [(x, y - sy * arm)]
            a0 = math.atan2(0, sx)                         # pointing out sideways
            a1 = math.atan2(sy, 0)                         # pointing out up/down
            for i in range(13):
                t = a0 + (a1 - a0 if abs(a1 - a0) <= math.pi else (a1 - a0) - math.copysign(2 * math.pi, a1 - a0)) * i / 12
                pts.append((ox + math.cos(t) * rr, oy + math.sin(t) * rr))
            pts.append((x - sx * arm, y))
            d.line(pts, fill=col, width=int(lw), joint="curve")
            for px, py in (pts[0], pts[-1]):
                d.ellipse((px - lw / 2, py - lw / 2, px + lw / 2, py + lw / 2), fill=col)
    _plus(d, cx, cy, 5 * SS, 2.2 * SS, col)
    _text(d, cx, o + 47 * SS, "Focus", 11 * SS, col)
    return _done(im)


def joystick_ring(R):
    size = 2 * R + 12
    im, d = _canvas(size, size)
    c, r = size * SS / 2, R * SS
    d.ellipse((c - r, c - r, c + r, c + r), fill=(20, 20, 24, 110))
    w = 2 * SS
    d.ellipse((c - r + w / 2, c - r + w / 2, c + r - w / 2, c + r - w / 2), outline=GREY_RING, width=int(w))
    import math
    for ang in (45, 135, 225, 315):
        a = math.radians(ang)
        d.line((c + math.cos(a) * 26 * SS, c + math.sin(a) * 26 * SS,
                c + math.cos(a) * (R - 5) * SS, c + math.sin(a) * (R - 5) * SS), fill=(110, 110, 118, 200),
               width=int(1.2 * SS))
    a = 9 * SS
    for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
        cx, cy = c + dx * (R - 18) * SS, c + dy * (R - 18) * SS
        px, py = -dy, dx
        pts = [(cx + dx * a, cy + dy * a), (cx - dx * a + px * a, cy - dy * a + py * a),
               (cx - dx * a - px * a, cy - dy * a - py * a)]
        d.polygon(pts, fill=(235, 235, 240, 255))
    return _done(im, shadow=False)


def joystick_knob(r=24):
    size = 2 * r + 12
    im, d = _canvas(size, size)
    c, R = size * SS / 2, r * SS
    # soft top-lit sphere
    for i in range(12):
        k = i / 11
        rr = R * (1 - k * 0.55)
        g = int(214 + 38 * k)
        oy = -R * 0.18 * k
        d.ellipse((c - rr, c + oy - rr, c + rr, c + oy + rr), fill=(g, g, g + 3, 255))
    return _done(im)


def faded(im, k):
    """The same picture at k (0..1) of its opacity."""
    im = im.copy()
    a = im.split()[3].point(lambda v: int(v * k))
    im.putalpha(a)
    return im


# ---------------------------------------------------------------- info-bar icons (16 px tall)

def _rgba(color):
    if isinstance(color, str):
        color = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
    return tuple(color[:3]) + (255,)


def icon_aperture(color="#ffffff"):
    """Exposure: a camera iris closing - six blades round a small hexagonal opening."""
    import math
    im, d = _canvas(18, 18)
    c, s = _rgba(color), SS
    o, R, r = 9 * s, 7.6 * s, 3.1 * s
    d.ellipse((o - R, o - R, o + R, o + R), outline=c, width=int(1.4 * s))
    pt = lambda rad, deg: (o + rad * math.cos(math.radians(deg)), o + rad * math.sin(math.radians(deg)))
    for k in range(6):                      # each blade edge: one side of the hexagon, run on to the rim
        a, b = pt(r, 60 * k), pt(r, 60 * k + 60)
        ux, uy = (b[0] - a[0]) / r, (b[1] - a[1]) / r
        t = -r / 2 + math.sqrt((R - 0.7 * s) ** 2 - (r * math.sqrt(3) / 2) ** 2)      # from b to the rim
        d.line((a[0], a[1], b[0] + ux * t, b[1] + uy * t), fill=c, width=int(1.2 * s))
    return _done(im, shadow=False)


def icon_bulb(color="#ffffff"):
    """Gain: a lightbulb."""
    im, d = _canvas(14, 18)
    c, s = _rgba(color), SS
    d.ellipse((1.5 * s, 1 * s, 12.5 * s, 12 * s), fill=c)
    d.polygon([(3.2 * s, 9.6 * s), (10.8 * s, 9.6 * s), (9.2 * s, 13 * s), (4.8 * s, 13 * s)], fill=c)
    for y in (13.9, 15.7):
        d.rounded_rectangle((4.8 * s, y * s, 9.2 * s, (y + 1.1) * s), radius=0.5 * s, fill=c)
    dark = (20, 20, 24, 255)                # filament
    d.line((5.3 * s, 7 * s, 6.3 * s, 8.6 * s, 7 * s, 7 * s, 7.7 * s, 8.6 * s, 8.7 * s, 7 * s), fill=dark,
           width=int(0.9 * s), joint="curve")
    d.line((7 * s, 8.6 * s, 7 * s, 12.6 * s), fill=dark, width=int(0.8 * s))
    return _done(im, shadow=False)


def expand_button(shrink=False):
    """Camera full screen: arrows to two corners pointing out (or in, to go back)."""
    im, d = _canvas(34, 30)
    s = SS
    d.rounded_rectangle((1 * s, 1 * s, 33 * s, 29 * s), radius=6 * s, fill=BTN)
    for sx, sy in ((1, -1), (-1, 1)):
        near, far = (17 * s + sx * 2.5 * s, 15 * s + sy * 2.5 * s), (17 * s + sx * 9 * s, 15 * s + sy * 9 * s)
        tip = near if shrink else far
        k = 1 if shrink else -1
        d.line((*near, *far), fill=ACCENT_HI, width=2 * s)
        d.line((tip[0] + k * sx * 5 * s, tip[1], *tip, tip[0], tip[1] + k * sy * 5 * s), fill=ACCENT_HI, width=2 * s,
               joint="curve")
    return _done(im, shadow=False)


def icon_thermo(color="#ffffff"):
    im, d = _canvas(12, 18)
    c = _rgba(color)
    s = SS
    d.rounded_rectangle((4 * s, 1 * s, 8 * s, 12 * s), radius=2 * s, outline=c, width=int(1.4 * s))
    d.ellipse((2 * s, 10 * s, 10 * s, 18 * s - 1), fill=c)
    d.line((6 * s, 5 * s, 6 * s, 12 * s), fill=c, width=int(1.6 * s))
    return _done(im, shadow=False)


def icon_battery(frac, color="#ffffff", charging=False):
    im, d = _canvas(26, 18)
    c = _rgba(color)
    s = SS
    d.rounded_rectangle((1 * s, 3 * s, 22 * s, 15 * s), radius=3 * s, outline=c, width=int(1.4 * s))
    d.rounded_rectangle((22.5 * s, 7 * s, 25 * s, 11 * s), radius=1 * s, fill=c)
    if frac > 0:
        d.rounded_rectangle((3.2 * s, 5.2 * s, (3.2 + 16.6 * max(0.08, min(1, frac))) * s, 12.8 * s),
                            radius=1.5 * s, fill=c)
    if charging:
        bolt = [(13 * s, 4 * s), (8 * s, 10 * s), (11.5 * s, 10 * s), (10 * s, 14.5 * s), (15 * s, 8 * s),
                (11.5 * s, 8 * s)]
        d.polygon(bolt, fill=(20, 20, 24, 255))
    return _done(im, shadow=False)


def icon_sd(color="#ffffff"):
    im, d = _canvas(14, 18)
    c = _rgba(color)
    s = SS
    d.polygon([(4 * s, 1 * s), (12 * s, 1 * s), (12 * s, 17 * s), (2 * s, 17 * s), (2 * s, 4 * s)], fill=c)
    d.rounded_rectangle((2 * s, 1 * s, 12 * s, 17 * s), radius=1.5 * s, outline=c, width=SS)
    for x in (5, 7.5, 10):
        d.rectangle(((x - 0.6) * s, 2.5 * s, (x + 0.6) * s, 6 * s), fill=(20, 20, 24, 255))
    return _done(im, shadow=False)


def icon_clock(color="#ffffff"):
    im, d = _canvas(18, 18)
    c = _rgba(color)
    s = SS
    d.ellipse((1.5 * s, 1.5 * s, 16.5 * s, 16.5 * s), outline=c, width=int(1.5 * s))
    d.line((9 * s, 9 * s, 9 * s, 4.5 * s), fill=c, width=int(1.5 * s))
    d.line((9 * s, 9 * s, 12.5 * s, 10.5 * s), fill=c, width=int(1.5 * s))
    return _done(im, shadow=False)


def info_strip(w, h=30):
    """The rounded bar under the live picture."""
    im, d = _canvas(w, h)
    d.rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), radius=h * SS / 2, fill=(22, 22, 26, 235),
                        outline=(48, 48, 54, 255), width=SS)
    return _done(im, shadow=False)


def toast(text, kind="info", px=14):
    """A rounded notice: coloured dot + text, sized to the text."""
    col = {"info": ACCENT_HI, "good": TEAL, "warn": (242, 193, 78, 255),
           "bad": (255, 107, 107, 255)}.get(kind, ACCENT_HI)
    f = font(px * SS)
    tw = f.getbbox(text)[2]
    h = px * 2 + 8
    w = int(tw / SS) + h + 26
    im, d = _canvas(w + 12, h + 12)
    o = 6 * SS
    d.rounded_rectangle((o, o, o + w * SS, o + h * SS), radius=h * SS / 2, fill=(24, 24, 28, 240),
                        outline=col[:3] + (150,), width=int(1.2 * SS))
    cy = o + h * SS / 2
    r = 4.5 * SS
    dx = o + h * SS / 2
    d.ellipse((dx - r, cy - r, dx + r, cy + r), fill=col)
    d.text((dx + h * SS / 2 - 4 * SS, cy), text, font=f, fill=WHITE, anchor="lm")
    return _done(im)
