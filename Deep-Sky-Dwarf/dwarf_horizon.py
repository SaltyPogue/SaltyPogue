"""
Horizon map: which parts of the sky the telescope can actually see from where it stands.

The telescope (calibrated, so it knows which way it faces) is sent round the sky in a grid of GoTos.
At each stop the wide-angle camera's picture is read, the sky is told apart from trees, roofs and other
obstructions, and the edge between them is turned into azimuth / altitude. The result is a horizon
profile: for every degree of azimuth, the altitude below which the view is blocked.

Pure logic here (no GUI, no network) so it can be tested on its own.
"""
import json
import math
import os
import time
from datetime import datetime, timezone

import numpy as np

try:
    import cv2
except ImportError:          # only the picture work needs OpenCV
    cv2 = None

# Wide-angle field of view (degrees, width x height) per model
WIDE_FOV = {"dwarf3": (45.1, 26.3), "mini": (45.06, 25.93), "draco": (73.20, 58.23)}
TOP_ALT = 60.0               # map up to here; obstructions higher than this are rare
PANO_PX_PER_DEG = 4          # panorama resolution
PANO_ALT_MIN = -5.0


def data_dir():
    folder = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "DWARF Live Viewer")
    os.makedirs(folder, exist_ok=True)
    return folder


# ---------------------------------------------------------------- where to point

def plan_pointings(fov_w, fov_h, top_alt=TOP_ALT):
    """Grid of (azimuth, altitude) picture centres covering 0..top_alt all the way round, with overlap.
    Rows go bottom to top; each row goes round the opposite way to the one before (shorter moves)."""
    rows = []
    alt = max(fov_h / 2 - 1.0, 6.0)          # bottom edge just above the ground
    while True:
        rows.append(round(alt, 1))
        if alt + fov_h / 2 >= top_alt:
            break
        alt += fov_h * 0.8
    out = []
    for i, alt in enumerate(rows):
        # a picture covers more azimuth higher up; its bottom edge (the narrowest part) sets the spacing
        span = fov_w / max(math.cos(math.radians(max(alt - fov_h / 2, 0))), 0.2)
        n = max(4, int(math.ceil(360 / (min(span, fov_w * 1.6) * 0.8))))
        azs = [round(k * 360 / n, 1) for k in range(n)]
        if i % 2:
            azs.reverse()
        out += [(az, alt) for az in azs]
    return out


def altaz_to_radec(az, alt, lat, lon, dt_utc):
    """Azimuth (from north, through east) / altitude -> RA (hours), Dec (degrees), at a time."""
    from dwarf_atlas import lst_hours
    A, h, phi = math.radians(az), math.radians(alt), math.radians(lat)
    sin_dec = math.sin(h) * math.sin(phi) + math.cos(h) * math.cos(phi) * math.cos(A)
    dec = math.asin(max(-1.0, min(1.0, sin_dec)))
    cos_ha = (math.sin(h) - math.sin(phi) * sin_dec) / max(math.cos(phi) * math.cos(dec), 1e-9)
    ha = math.degrees(math.acos(max(-1.0, min(1.0, cos_ha))))
    if math.sin(A) > 0:                       # east of the meridian: hour angle negative
        ha = -ha
    ra = (lst_hours(dt_utc, lon) - ha / 15.0) % 24
    return ra, math.degrees(dec)


def radec_to_altaz(ra_h, dec, lat, lon, dt_utc):
    from dwarf_atlas import lst_hours
    ha = math.radians((lst_hours(dt_utc, lon) - ra_h) * 15)
    d, phi = math.radians(dec), math.radians(lat)
    sin_alt = math.sin(d) * math.sin(phi) + math.cos(d) * math.cos(phi) * math.cos(ha)
    alt = math.asin(max(-1.0, min(1.0, sin_alt)))
    az = math.atan2(-math.cos(d) * math.sin(ha),
                    math.sin(d) * math.cos(phi) - math.cos(d) * math.sin(phi) * math.cos(ha))
    return math.degrees(az) % 360, math.degrees(alt)


# ---------------------------------------------------------------- picture geometry (gnomonic)

def _basis(az0, alt0):
    a, h = math.radians(az0), math.radians(alt0)
    f = np.array([math.cos(h) * math.sin(a), math.cos(h) * math.cos(a), math.sin(h)])   # (east, north, up)
    r = np.array([math.cos(a), -math.sin(a), 0.0])
    u = np.array([-math.sin(h) * math.sin(a), -math.sin(h) * math.cos(a), math.cos(h)])
    return f, r, u


def pix_to_altaz(x, y, W, H, az0, alt0, fov_w, fov_h):
    """Picture position(s) -> (az, alt) in degrees. Camera level with the horizon (alt-az mount)."""
    f, r, u = _basis(az0, alt0)
    fx = (W / 2) / math.tan(math.radians(fov_w / 2))
    fy = (H / 2) / math.tan(math.radians(fov_h / 2))
    xi = (np.asarray(x, float) - W / 2) / fx
    eta = (H / 2 - np.asarray(y, float)) / fy
    v = f[:, None] + np.outer(r, np.ravel(xi)) + np.outer(u, np.ravel(eta))
    v /= np.linalg.norm(v, axis=0)
    alt = np.degrees(np.arcsin(np.clip(v[2], -1, 1)))
    az = np.degrees(np.arctan2(v[0], v[1])) % 360
    return az.reshape(np.shape(xi)), alt.reshape(np.shape(xi))


def altaz_to_pix(az, alt, W, H, az0, alt0, fov_w, fov_h):
    """(az, alt) arrays -> picture x, y (NaN where behind the camera)."""
    f, r, u = _basis(az0, alt0)
    A, h = np.radians(np.asarray(az, float)), np.radians(np.asarray(alt, float))
    v = np.stack([np.cos(h) * np.sin(A), np.cos(h) * np.cos(A), np.sin(h)])
    d = np.tensordot(f, v, axes=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        xi = np.tensordot(r, v, axes=1) / d
        eta = np.tensordot(u, v, axes=1) / d
    fx = (W / 2) / math.tan(math.radians(fov_w / 2))
    fy = (H / 2) / math.tan(math.radians(fov_h / 2))
    x = W / 2 + xi * fx
    y = H / 2 - eta * fy
    bad = d <= 0.05
    x = np.where(bad, np.nan, x)
    y = np.where(bad, np.nan, y)
    return x, y


# ---------------------------------------------------------------- sky or obstruction?

def analyze_frame(gray):
    """gray: 2-D uint8 picture. Returns dict(boundary=per-column row of the top of the obstruction
    (-1 = clear all the way down, H = blocked all the way up), contrast=how clearly sky and ground
    differ (0..1), ok=bool).

    At night the sky (sky glow, moonlight, twilight) is brighter than the silhouettes of trees and
    buildings, and has stars; obstructions are darker and starless. Lit windows / porch lights are bright
    but small and saturated, so they count as obstructions too."""
    g = np.asarray(gray, np.uint8)
    H, W = g.shape
    small = cv2.resize(g, (max(W // 4, 32), max(H // 4, 18)), interpolation=cv2.INTER_AREA)
    # remove stars: grey opening, then smooth
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    bg = cv2.morphologyEx(small, cv2.MORPH_OPEN, k)
    bg = cv2.GaussianBlur(bg, (5, 5), 0)
    t, _ = cv2.threshold(bg, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    lo = bg[bg <= t]
    hi = bg[bg > t]
    sep = (float(hi.mean()) - float(lo.mean())) if lo.size and hi.size else 0.0
    spread = float(bg.std())
    contrast = max(0.0, min(1.0, sep / 40.0))
    dark = bg <= t
    lights = cv2.dilate((small >= 245).astype(np.uint8), k, iterations=2).astype(bool)
    mask = (dark | lights).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k).astype(bool)
    level = float(np.median(bg))
    if sep < 8 or spread < 3:
        # too little difference to tell sky from ground: the whole picture is one or the other.
        # build_profile decides which, by comparing its brightness with the sky in the other pictures
        return {"boundary": np.full(W, -1), "contrast": contrast, "ok": False, "level": level}
    h, w = mask.shape
    # per column: highest obstruction pixel with at least half of the column below it obstructed
    below = np.cumsum(mask[::-1, :], axis=0)[::-1, :]          # obstructed pixels from row y to the bottom
    rows_below = (h - np.arange(h))[:, None]
    frac = below / rows_below
    cand = mask & (frac >= 0.5)
    has = cand.any(axis=0)
    top = np.where(has, cand.argmax(axis=0), -1)
    top = np.where(mask.all(axis=0), 0, top)
    # smooth across columns (a few columns wide), back to full size
    if w >= 5:
        tt = np.where(top < 0, h, top).astype(np.float32)
        tt = cv2.medianBlur(tt.reshape(1, -1), 5).ravel() if w > 5 else tt
        top = np.where(tt >= h, -1, tt)
    cols = np.clip((np.arange(W) * w / W).astype(int), 0, w - 1)
    boundary = np.where(top[cols] < 0, -1, (top[cols] * (H / h)).astype(int))
    boundary = np.where(mask.all(axis=0)[cols], H, boundary)
    return {"boundary": boundary, "contrast": contrast, "ok": True, "level": level,
            "sky_level": float(hi.mean()), "ground_level": float(lo.mean())}


# ---------------------------------------------------------------- frames -> horizon profile

def build_profile(frames, fov_w, fov_h):
    """frames: list of dict(az, alt, W, H, boundary (per column), ok). Returns 360 altitudes (1 deg bins,
    index 0 = north) and a list of bins that no picture covered (filled in from their neighbours)."""
    found = [[] for _ in range(360)]
    clear_low = [None] * 360
    covered = [False] * 360
    # a picture with nothing to tell apart is all sky if it's about as bright as the sky elsewhere,
    # all obstruction if about as dark as the ground; otherwise it tells us nothing
    skies = [f["sky_level"] for f in frames if f.get("ok") and "sky_level" in f]
    grounds = [f["ground_level"] for f in frames if f.get("ok") and "ground_level" in f]
    sky_lv = float(np.median(skies)) if skies else None
    gnd_lv = float(np.median(grounds)) if grounds else None
    for fr in frames:
        W, H = fr["W"], fr["H"]
        b = np.asarray(fr["boundary"])
        if not fr.get("ok", True):
            lv = fr.get("level")
            if lv is None or sky_lv is None or gnd_lv is None:
                continue
            if abs(lv - sky_lv) < abs(lv - gnd_lv):
                b = np.full(W, -1)                      # all sky
            else:
                b = np.full(W, H)                       # all blocked
        xs = np.arange(0, W, max(1, W // 120))
        for x in xs:
            bx = int(b[min(x, len(b) - 1)])
            yb = H - 1 if bx < 0 else min(max(bx, 0), H - 1)
            az, alt = pix_to_altaz(x, yb if bx < H else 0, W, H, fr["az"], fr["alt"], fov_w, fov_h)
            i = int(round(float(az))) % 360
            covered[i] = True
            if bx < 0:                                      # clear down to the bottom of this picture
                a = float(alt)
                clear_low[i] = a if clear_low[i] is None else min(clear_low[i], a)
            else:                                           # obstruction top (or blocked to the top)
                found[i].append(float(alt))
    prof = np.full(360, np.nan)
    for i in range(360):
        if found[i]:
            prof[i] = max(found[i])
        elif clear_low[i] is not None:
            prof[i] = max(0.0, min(clear_low[i], 2.0))
    missing = [i for i in range(360) if np.isnan(prof[i])]
    if len(missing) < 360:
        idx = np.arange(360)
        good = ~np.isnan(prof)
        prof = np.interp(idx, idx[good], prof[good], period=360)
    else:
        prof = np.zeros(360)
    # gentle smoothing (3 deg median: removes single-degree spikes)
    sm = np.array([np.median(np.take(prof, range(i - 1, i + 2), mode="wrap")) for i in range(360)])
    prof = np.clip(sm, 0, 90)
    return [round(float(v), 1) for v in prof], missing


def panorama(frames_rgb, fov_w, fov_h, top_alt=TOP_ALT):
    """Stitch the pictures into one all-round strip (azimuth 0..360 across, altitude PANO_ALT_MIN..top_alt
    up the side). frames_rgb: list of dict(az, alt, img (H x W x 3 uint8))."""
    pw = 360 * PANO_PX_PER_DEG
    ph = int((top_alt - PANO_ALT_MIN) * PANO_PX_PER_DEG)
    out = np.zeros((ph, pw, 3), np.uint8)
    weight = np.zeros((ph, pw), np.float32)
    acc = np.zeros((ph, pw, 3), np.float32)
    az = (np.arange(pw) + 0.5) / PANO_PX_PER_DEG
    alt = top_alt - (np.arange(ph) + 0.5) / PANO_PX_PER_DEG
    AZ, ALT = np.meshgrid(az, alt)
    for fr in frames_rgb:
        img = fr["img"]
        H, W = img.shape[:2]
        x, y = altaz_to_pix(AZ, ALT, W, H, fr["az"], fr["alt"], fov_w, fov_h)
        inside = (x >= 0) & (x < W - 1) & (y >= 0) & (y < H - 1)
        if not inside.any():
            continue
        mx = np.where(inside, x, -1).astype(np.float32)
        my = np.where(inside, y, -1).astype(np.float32)
        warped = cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
        # feather: weight falls off towards the picture edges
        wx = np.clip(np.minimum(x, W - 1 - x) / (W * 0.15), 0, 1)
        wy = np.clip(np.minimum(y, H - 1 - y) / (H * 0.15), 0, 1)
        w = np.where(inside, np.nan_to_num(wx * wy) + 1e-3, 0).astype(np.float32)
        acc += warped.astype(np.float32) * w[..., None]
        weight += w
    ok = weight > 0
    out[ok] = (acc[ok] / weight[ok][:, None]).clip(0, 255).astype(np.uint8)
    return out


# ---------------------------------------------------------------- saving, using, exporting

def horizon_path():
    return os.path.join(data_dir(), "horizon.json")


def panorama_path():
    return os.path.join(data_dir(), "horizon_panorama.jpg")


def load():
    try:
        with open(horizon_path(), encoding="utf-8") as fh:
            h = json.load(fh)
        if isinstance(h.get("alt"), list) and len(h["alt"]) == 360:
            return h
    except (OSError, ValueError):
        pass
    return None


def save(h):
    with open(horizon_path(), "w", encoding="utf-8") as fh:
        json.dump(h, fh, indent=1)


def blocked_below(h, az):
    """Horizon altitude at an azimuth (interpolated), or 0 without a map."""
    if not h:
        return 0.0
    a = h["alt"]
    az %= 360
    i = int(az) % 360
    f = az - int(az)
    return a[i] * (1 - f) + a[(i + 1) % 360] * f


def is_visible(h, az, alt, margin=2.0):
    return alt > blocked_below(h, az) + margin


def export_stellarium(h, lat=None, lon=None):
    """Write the horizon as a Stellarium 'polygonal' landscape (user landscapes folder). Returns its folder.
    In Stellarium: Sky and viewing options (F4) > Landscape > "Deep Sky Dwarf horizon"."""
    base = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Stellarium", "landscapes",
                        "deep_sky_dwarf_horizon")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "horizon.txt"), "w", encoding="utf-8") as fh:
        fh.write("# azimuth altitude (degrees) - made by Deep Sky Dwarf\n")
        for i, v in enumerate(h["alt"]):
            fh.write(f"{i} {v:.1f}\n")
        fh.write(f"360 {h['alt'][0]:.1f}\n")
    ini = ["[landscape]", "name = Deep Sky Dwarf horizon", "type = polygonal", "author = Deep Sky Dwarf",
           "description = Trees, buildings and other obstructions mapped by the telescope's wide-angle camera.",
           "polygonal_horizon_list = horizon.txt", "polygonal_horizon_list_mode = azDeg_altDeg",
           "polygonal_angle_rotatez = 0", "ground_color = .12,.16,.12", "horizon_line_color = .17,.78,.58"]
    # no [location] section: with "landscape sets location" on, Stellarium would move you to it
    with open(os.path.join(base, "landscape.ini"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(ini) + "\n")
    return base


def sun_altitude(lat, lon, dt_utc=None):
    from dwarf_atlas import sun_radec, altitude
    dt_utc = dt_utc or datetime.now(timezone.utc)
    ra, dec = sun_radec(dt_utc)
    return altitude(ra, dec, lat, lon, dt_utc)


def new_map(profile, lat, lon, model, missing, frames_used, low_contrast):
    return {"alt": profile, "lat": lat, "lon": lon, "model": model, "made": time.time(),
            "missing_deg": len(missing), "pictures": frames_used, "unclear_pictures": low_contrast,
            "edited": False}
