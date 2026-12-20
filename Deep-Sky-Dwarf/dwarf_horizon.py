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
        if fr.get("ok", True) and gnd_lv is not None and sky_lv is not None and \
                fr.get("ground_level", 0) > gnd_lv + 0.5 * (sky_lv - gnd_lv):
            # its "dark" part is far brighter than the trees elsewhere: just an uneven sky (the twilight
            # glow, moonlight), no obstruction in this picture
            b = np.full(W, -1)
        elif not fr.get("ok", True):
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

# Saved maps: one per observing spot ("Back patio", "Driveway"...), each in its own folder under
# %APPDATA%\DWARF Live Viewer\horizons\<spot>\ : map.json, panorama.jpg and the scan's pictures (frames\),
# kept so lining up later can rebuild the map exactly. current.txt names the spot in use.

def sites_dir():
    d = os.path.join(data_dir(), "horizons")
    os.makedirs(d, exist_ok=True)
    return d


def slug(name):
    keep = "".join(c if c.isalnum() or c in " -_" else "_" for c in str(name)).strip()
    return keep or "spot"


def site_dir(name):
    d = os.path.join(sites_dir(), slug(name))
    os.makedirs(d, exist_ok=True)
    return d


def _migrate_old():
    old = os.path.join(data_dir(), "horizon.json")
    if os.path.exists(old):
        try:
            with open(old, encoding="utf-8") as fh:
                h = json.load(fh)
            h["name"] = h.get("name") or "My spot"
            save(h)
            oldp = os.path.join(data_dir(), "horizon_panorama.jpg")
            if os.path.exists(oldp):
                os.replace(oldp, panorama_path(h["name"]))
            os.remove(old)
            set_current(h["name"])
        except (OSError, ValueError):
            pass


def list_sites():
    _migrate_old()
    out = []
    for d in sorted(os.listdir(sites_dir())):
        p = os.path.join(sites_dir(), d, "map.json")
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    out.append(json.load(fh).get("name") or d)
            except (OSError, ValueError):
                pass
    return out


def current_site():
    _migrate_old()
    try:
        with open(os.path.join(sites_dir(), "current.txt"), encoding="utf-8") as fh:
            name = fh.read().strip()
        return name or None
    except OSError:
        return None


def set_current(name):
    with open(os.path.join(sites_dir(), "current.txt"), "w", encoding="utf-8") as fh:
        fh.write(name or "")


def horizon_path(name=None):
    name = name or current_site()
    return os.path.join(site_dir(name), "map.json") if name else os.path.join(sites_dir(), "_none.json")


def panorama_path(name=None):
    name = name or current_site()
    return os.path.join(site_dir(name or "spot"), "panorama.jpg")


def load(name=None):
    """The map for a spot (default: the spot in use), or None."""
    name = name or current_site()
    if not name:
        return None
    try:
        with open(horizon_path(name), encoding="utf-8") as fh:
            h = json.load(fh)
        if isinstance(h.get("alt"), list) and len(h["alt"]) == 360:
            h["name"] = h.get("name") or name
            return h
    except (OSError, ValueError):
        pass
    return None


def save(h):
    name = h.get("name") or current_site() or "My spot"
    h["name"] = name
    with open(os.path.join(site_dir(name), "map.json"), "w", encoding="utf-8") as fh:
        json.dump(h, fh, indent=1)


def rename_site(old, new):
    h = load(old)
    src, dst = os.path.join(sites_dir(), slug(old)), os.path.join(sites_dir(), slug(new))
    if slug(old) != slug(new):
        if os.path.exists(dst):
            raise ValueError(f'There is already a spot called "{new}".')
        os.replace(src, dst)
    if h:
        h["name"] = new
        save(h)
    if current_site() == old:
        set_current(new)


def delete_site(name):
    import shutil
    shutil.rmtree(os.path.join(sites_dir(), slug(name)), ignore_errors=True)
    if current_site() == name:
        rest = list_sites()
        set_current(rest[0] if rest else "")


def save_frames(name, meta):
    """Keep a scan's pictures (and where each was pointing) so the map can be rebuilt after lining up."""
    import shutil
    d = os.path.join(site_dir(name), "frames")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
    keep = []
    for i, m in enumerate(meta):
        fn = f"{i:04d}.jpg"
        cv2.imwrite(os.path.join(d, fn), m["img"], [cv2.IMWRITE_JPEG_QUALITY, 85])
        keep.append({"file": fn, "yaw": float(m["yaw"]), "pitch": float(m["pitch"]),
                     "alt_guess": float(m.get("alt_guess", 0)), "ring": m.get("ring", "")})
    with open(os.path.join(d, "frames.json"), "w", encoding="utf-8") as fh:
        json.dump(keep, fh)


def load_frames(name):
    d = os.path.join(site_dir(name), "frames")
    try:
        with open(os.path.join(d, "frames.json"), encoding="utf-8") as fh:
            keep = json.load(fh)
    except (OSError, ValueError):
        return []
    out = []
    for k in keep:
        img = cv2.imread(os.path.join(d, k["file"]))
        if img is not None:
            out.append({**k, "img": img})
    return out


def rebuild(h, fov):
    """Rebuild a spot's map and panorama from its saved pictures with its current offsets
    (h["az_offset"], h["alt_offset"]). Returns True if it could."""
    frames = load_frames(h["name"])
    if len(frames) < 10:
        return False
    fw, fh = fov
    meta = []
    for f in frames:
        gray = cv2.cvtColor(f["img"], cv2.COLOR_BGR2GRAY)
        r = analyze_frame(gray)
        hh, ww = gray.shape
        meta.append({**f, "W": ww, "H": hh, "gray": gray, **r})
    placed = sweep_frames_to_altaz(meta, h.get("az_offset", 0.0), h.get("alt_offset", 0.0))
    prof, missing = build_profile(placed, fw, fh)
    h["alt"] = prof
    pano = panorama([{"az": m["az"], "alt": m["alt"], "img": m["img"]} for m in placed], fw, fh)
    cv2.imwrite(panorama_path(h["name"]), pano, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return True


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


def landscape_id(h):
    return "deep_sky_dwarf_" + "".join(c.lower() if c.isalnum() else "_" for c in (h.get("name") or "horizon"))


def export_stellarium(h, lat=None, lon=None):
    """Write the horizon as a Stellarium 'polygonal' landscape (user landscapes folder). Returns its folder.
    In Stellarium: Sky and viewing options (F4) > Landscape > "Deep Sky Dwarf horizon"."""
    lid = landscape_id(h)
    base = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Stellarium", "landscapes", lid)
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "horizon.txt"), "w", encoding="utf-8") as fh:
        fh.write("# azimuth altitude (degrees) - made by Deep Sky Dwarf\n")
        for i, v in enumerate(h["alt"]):
            fh.write(f"{i} {v:.1f}\n")
        fh.write(f"360 {h['alt'][0]:.1f}\n")
    ini = ["[landscape]", f"name = Deep Sky Dwarf - {h.get('name') or 'horizon'}", "type = polygonal",
           "author = Deep Sky Dwarf",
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


def new_map(profile, lat, lon, model, missing, frames_used, low_contrast, name=None):
    return {"name": name or current_site() or "My spot", "alt": profile, "az_offset": 0.0, "alt_offset": 0.0, "lat": lat, "lon": lon, "model": model, "made": time.time(),
            "missing_deg": len(missing), "pictures": frames_used, "unclear_pictures": low_contrast,
            "edited": False}


# ================================================================= twilight sweep (video while turning)
# The telescope turns continuously (joystick) while the wide-angle video is read. Without calibration it
# doesn't know where it points, so directions are measured from the video itself: how far the picture
# shifts between frames (phase correlation), and when it comes back round to the first picture (one full
# turn = 360 degrees). North comes from the sunset/sunrise glow (the Sun's direction is known) and is
# refined - with the height - the first time the telescope is calibrated (align_with_view).

SWEEP_W = 320                # frames are tracked at this width


def deg_per_px(fov_deg, width_px):
    """Degrees per pixel at the centre of a gnomonic (ordinary lens) picture."""
    return math.degrees(2 * math.tan(math.radians(fov_deg / 2))) / width_px


def _prep(gray):
    g = cv2.resize(gray, (SWEEP_W, int(SWEEP_W * gray.shape[0] / gray.shape[1])), interpolation=cv2.INTER_AREA)
    g = cv2.GaussianBlur(g.astype(np.float32), (0, 0), 1.6)    # pixel noise differs frame to frame: drop it
    # keep edges only: a smooth sky gradient looks the same in every picture and would pull every
    # comparison towards "no movement"
    return g - cv2.GaussianBlur(g, (0, 0), 12)


def measure_shift(prev, cur):
    """Picture shift (dx, dy in pixels of the prepared frame) from prev to cur, and how sure (0..1)."""
    win = getattr(measure_shift, "_win", None)
    if win is None or win.shape != prev.shape[::-1]:
        win = cv2.createHanningWindow(prev.shape[::-1], cv2.CV_32F)
        measure_shift._win = win
    (dx, dy), resp = cv2.phaseCorrelate(prev, cur, win)
    return dx, dy, float(resp)


def sun_azalt(lat, lon, dt_utc):
    from dwarf_atlas import sun_radec
    ra, dec = sun_radec(dt_utc)
    return radec_to_altaz(ra, dec, lat, lon, dt_utc)


def glow_direction(frames, fov_h=None):
    """Relative yaw of the twilight glow over the (set) Sun, and how distinct it is (peak / median).
    Uses the sky only (above the skyline) in the upper half of each picture, binned every 5 degrees; the
    direction is the circular centre of the brightness above the median."""
    yaws, vals = [], []
    for fr in frames:
        g = fr["gray"].astype(np.float32)
        H, W = g.shape
        b = np.asarray(fr["boundary"])
        b = np.where(b < 0, H, b)
        rows = np.arange(H)[:, None]
        sky = rows < (b[None, :] - 3)
        if fov_h:                                       # the same altitudes (12-22 deg) in every picture
            ralt = (fr.get("alt_guess", 0) + fr.get("pitch", 0)) - (np.arange(H) - H / 2) * deg_per_px(fov_h, H)
            band = (ralt >= 12) & (ralt <= 22)
            if band.sum() < 3:
                band = np.arange(H) < H * 0.15
            sky &= band[:, None]
        else:
            sky[int(H * 0.15):] = False
        if sky.sum() < W * 2:
            continue
        yaws.append(fr["yaw"] % 360)
        vals.append(float(np.median(g[sky])))
    if len(vals) < 8:
        return None, 0.0
    bins, cnt = np.zeros(72), np.zeros(72)
    for y, v in zip(yaws, vals):
        i = int(y // 5) % 72
        bins[i] += v
        cnt[i] += 1
    prof = np.where(cnt > 0, bins / np.maximum(cnt, 1), np.nan)
    idx = np.arange(72)
    good = ~np.isnan(prof)
    prof = np.interp(idx, idx[good], prof[good], period=72)
    med = np.median(prof)
    ex = np.clip(prof - med, 0, None)
    if ex.sum() <= 0:
        return None, 1.0
    ang = np.radians(idx * 5 + 2.5)
    c = math.degrees(math.atan2(float((ex * np.sin(ang)).sum()), float((ex * np.cos(ang)).sum()))) % 360
    return c, float(prof.max() / max(med, 1.0))


def sweep_frames_to_altaz(meta, az_offset, alt_offset):
    """Sweep frames (relative yaw / pitch) -> frames with az / alt for build_profile / panorama."""
    out = []
    for m in meta:
        out.append({**m, "az": (m["yaw"] + az_offset) % 360, "alt": m["pitch"] + m.get("alt_guess", 0) + alt_offset})
    return out


def align_with_view(prof_rel, seg_az, seg_alt, max_turn=180):
    """Find the turn (azimuth shift) and height shift that best line the swept horizon (prof_rel, made
    with no offsets) up with a stretch of skyline seen with a calibrated telescope (seg_az, seg_alt
    arrays, true directions). Returns (az_shift, alt_shift, rms error deg, ambiguity 0..1)."""
    prof_rel = np.asarray(prof_rel, float)
    seg_az = np.asarray(seg_az, float)
    seg_alt = np.asarray(seg_alt, float)
    errs = []
    for s in [k % 360 for k in range(-int(max_turn), int(max_turn) + 1)] if max_turn < 180 else range(360):
        ref = np.array([blocked_below({"alt": list(prof_rel)}, (a - s) % 360) for a in seg_az])
        t = float(np.median(seg_alt - ref))
        e = float(np.median(np.abs(ref + t - seg_alt)))           # robust: stray edges don't count
        errs.append((e, s, t))
    errs.sort()
    best = errs[0]
    # ambiguous if a clearly different turn fits almost as well (a featureless horizon)
    other = next((e for e in errs[1:] if min(abs(e[1] - best[1]), 360 - abs(e[1] - best[1])) > 10), errs[-1])
    amb = max(0.0, min(1.0, 1 - (other[0] - best[0]) / max(other[0], 0.5)))
    return best[1], best[2], best[0], amb


def shift_map(h, az_shift, alt_shift):
    """Turn the map by az_shift degrees and raise it by alt_shift (also the saved panorama)."""
    s = int(round(az_shift)) % 360
    h["az_offset"] = (h.get("az_offset", 0.0) + s) % 360
    h["alt_offset"] = h.get("alt_offset", 0.0) + alt_shift
    a = np.roll(np.asarray(h["alt"], float), s) + alt_shift
    h["alt"] = [round(float(v), 1) for v in np.clip(a, 0, 90)]
    try:
        img = cv2.imread(panorama_path(h.get("name")))
        if img is not None:
            img = np.roll(img, s * PANO_PX_PER_DEG, axis=1)
            dy = int(round(alt_shift * PANO_PX_PER_DEG))
            if dy:
                img = np.roll(img, -dy, axis=0)
                if dy > 0:
                    img[-dy:] = 0
                else:
                    img[:-dy] = 0
            cv2.imwrite(panorama_path(h.get("name")), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
    except Exception:
        pass
    return h


class Rectifier:
    """Re-projects a wide-angle picture onto an azimuth / altitude grid (relative azimuth, real altitude).
    In that grid, turning the telescope is a plain sideways shift - unlike the picture itself, where the
    horizon curves and tilts across a wide lens pointed upwards - so shifts can be measured reliably."""
    _cache = {}

    def __init__(self, fov, W, H, alt, out_w=SWEEP_W):
        fw, fh = fov
        self.fov, self.alt = fov, alt
        self.az_span, self.alt_span = fw * 0.8, fh * 0.8
        self.deg_px = self.az_span / out_w
        out_h = max(16, int(round(self.alt_span / self.deg_px)))
        az = (np.arange(out_w) + 0.5) * self.deg_px - self.az_span / 2
        alts = alt + self.alt_span / 2 - (np.arange(out_h) + 0.5) * self.deg_px
        AZ, ALT = np.meshgrid(az % 360, alts)
        x, y = altaz_to_pix(AZ, ALT, W, H, 0.0, alt, fw, fh)
        x, y = np.nan_to_num(x, nan=-1), np.nan_to_num(y, nan=-1)
        # keep only the part of the grid that lies inside the picture everywhere: an edge that stays put
        # from picture to picture would look like "no movement"
        valid = (x >= 0) & (x < W - 1) & (y >= 0) & (y < H - 1)
        rows = np.where(valid.mean(axis=1) > 0.5)[0]
        r0, r1 = (rows[0], rows[-1] + 1) if len(rows) else (0, out_h)
        sub = valid[r0:r1]
        cols = np.where(sub.all(axis=0))[0]
        c0, c1 = (cols[0], cols[-1] + 1) if len(cols) else (0, out_w)
        sub = valid[r0:r1, c0:c1]
        rows = np.where(sub.all(axis=1))[0]
        if len(rows):
            r0, r1 = r0 + rows[0], r0 + rows[-1] + 1
        self.mx = x[r0:r1, c0:c1].astype(np.float32)
        self.my = y[r0:r1, c0:c1].astype(np.float32)
        self.top_alt = alt + self.alt_span / 2 - r0 * self.deg_px

    @classmethod
    def get(cls, fov, W, H, alt):
        key = (tuple(fov), W, H, round(alt * 2) / 2)
        r = cls._cache.get(key)
        if r is None:
            r = cls._cache[key] = cls(fov, W, H, key[3])
        return r

    def __call__(self, gray):
        g = cv2.remap(gray, self.mx, self.my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        g = cv2.GaussianBlur(g.astype(np.float32), (0, 0), 1.6)
        return g - cv2.GaussianBlur(g, (0, 0), 12)
