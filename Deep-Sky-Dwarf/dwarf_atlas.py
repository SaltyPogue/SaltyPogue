"""
Atlas: find targets for GoTo and schedules.

Sources:
  * Stellarium (if it is running on this PC with its Remote Control plugin on, port 8090):
    search anything Stellarium knows (Sharpless, NGC, IC, Messier, named stars, planets ...)
    and pick up whatever object is selected in Stellarium.
  * Built-in Messier list (always available, works offline).
  * Moon and planets: the telescope computes their positions itself.

Also: altitude and "best time tonight" from your location, with simple standard formulas.
"""

import json
import time
import math
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

STELLARIUM = "http://127.0.0.1:8090"


def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def load_messier():
    try:
        with open(resource_path("messier.json"), encoding="utf-8") as f:
            rows = json.load(f)
    except Exception:
        return []
    out = []
    for name, ngc, common, kind, ra, dec, mag in rows:
        out.append({"name": name, "common": common, "kind": kind, "ra": ra, "dec": dec, "mag": mag,
                    "also": ngc, "source": "Built-in"})
    return out


MESSIER = load_messier()


def search_builtin(text):
    t = text.strip().lower().replace(" ", "")
    if not t:
        return []
    res = []
    for o in MESSIER:
        keys = [o["name"].lower(), (o["also"] or "").lower().replace(" ", ""), (o["common"] or "").lower().replace(" ", ""),
                "messier" + o["name"][1:]]
        if any(t == k for k in keys):
            res.insert(0, o)
        elif any(t in k for k in keys) or t in (o["kind"] or "").lower().replace(" ", ""):
            res.append(o)
    return res[:40]


# ---------------------------------------------------------------- Stellarium Remote Control

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # Stellarium is on this PC


def _get(path, params=None, timeout=1.5):
    url = STELLARIUM + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Cache-Control": "no-cache", "Pragma": "no-cache"})
    with _NO_PROXY.open(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def stellarium_running():
    try:
        _get("/api/main/status", timeout=0.8)
        return True
    except Exception:
        return False


# Which catalogue designation to use as a target's name (Stellarium spells them like "SH 2-301").
_CATALOGS = (("M", "M{n}"), ("SH 2-", "Sh2-{n}"), ("NGC", "NGC {n}"), ("IC", "IC {n}"), ("C", "Caldwell {n}"),
             ("LBN", "LBN {n}"), ("LDN", "LDN {n}"), ("B", "Barnard {n}"), ("VDB", "vdB {n}"), ("CR", "Cr {n}"),
             ("MEL", "Mel {n}"), ("ABELL", "Abell {n}"), ("PGC", "PGC {n}"), ("UGC", "UGC {n}"))


def catalog_name(designations):
    """'C 9 - SH 2-155 - LBN 529' -> 'Sh2-155'. Messier first, then Sharpless, NGC, IC, ..."""
    if not designations:
        return ""
    parts = [d.strip() for d in str(designations).split(" - ") if d.strip()]
    for prefix, fmt in _CATALOGS:
        for d in parts:
            up = d.upper()
            if up.startswith(prefix):
                rest = d[len(prefix):].strip()
                if rest and (rest[0].isdigit() or prefix.endswith("-")):
                    return fmt.format(n=rest)
    return parts[0] if parts else ""


def _coord_name(ra_deg, dec):
    h = (ra_deg / 15.0) % 24
    return f"RA {int(h)}h{int(h % 1 * 60):02d}m Dec {dec:+.1f}\u00b0"


def _object_from_info(info):
    """Turn Stellarium's info map into our target dict. RA/Dec in J2000."""
    def num(*keys):
        for k in keys:
            v = info.get(k)
            if isinstance(v, (int, float)):
                return float(v)
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
        return None
    ra_deg = num("raJ2000", "ra_J2000", "ra")
    dec = num("decJ2000", "dec_J2000", "dec")
    if ra_deg is None or dec is None:
        return None
    catalog = catalog_name(info.get("designations"))
    proper = info.get("localized-name") or info.get("name") or ""
    name = catalog or info.get("name") or proper or _coord_name(ra_deg, dec)
    common = proper if proper and proper != name else ""
    kind = info.get("object-type") or info.get("type") or ""
    planet = None
    lname = str(name).lower()
    for pname, idx in (("moon", 8), ("mercury", 1), ("venus", 2), ("mars", 3), ("jupiter", 4), ("saturn", 5),
                       ("uranus", 6), ("neptune", 7), ("sun", 9)):
        if lname == pname:
            planet = idx
    return {"name": str(name), "common": common or "", "kind": str(kind).replace("-", " ").capitalize(),
            "ra": (ra_deg / 15.0) % 24, "dec": dec, "mag": num("vmag", "vmage"), "also": "",
            "source": "Stellarium", "planet_index": planet}


def stellarium_info(name=None):
    params = {"format": "json"}
    if name:
        params["name"] = name
    try:
        info = json.loads(_get("/api/objects/info", params, timeout=4.0))
    except Exception:
        return None
    if not isinstance(info, dict) or info.get("found") is False:
        return None
    return _object_from_info(info)


def stellarium_selection():
    """Ask Stellarium, right now, what is selected. Returns (target, None) or (None, reason)."""
    try:
        text = _get("/api/objects/info", {"format": "json"}, timeout=4.0)
    except Exception:
        return None, ("Couldn't reach Stellarium. Is it open, with the Remote Control plugin's server "
                      "turned on (port 8090)?")
    try:
        info = json.loads(text)
    except ValueError:
        info = None
    if not isinstance(info, dict) or info.get("found") is False:
        return None, "Nothing is selected in Stellarium. Click an object there, then try again."
    obj = _object_from_info(info)
    if not obj:
        return None, "Stellarium didn't give a position for the selected object."
    obj["read_at"] = time.time()
    return obj, None


def stellarium_search(text, limit=15):
    try:
        names = json.loads(_get("/api/objects/find", {"str": text}, timeout=2.0))
    except Exception:
        return []
    out = []
    for n in names[:limit]:
        o = stellarium_info(n)
        if o:
            out.append(o)
    return out


def stellarium_location():
    """(lat, lon, place name) from Stellarium's current location, or None."""
    try:
        st = json.loads(_get("/api/main/status", timeout=1.5))
        loc = st.get("location", {})
        return float(loc["latitude"]), float(loc["longitude"]), loc.get("name", "")
    except Exception:
        return None


def search_all(text):
    """Built-in first (instant), then Stellarium (if running)."""
    results = search_builtin(text)
    seen = {(round(o["ra"], 2), round(o["dec"], 1)) for o in results}
    for o in stellarium_search(text):
        k = (round(o["ra"], 2), round(o["dec"], 1))
        if k not in seen:
            results.append(o)
            seen.add(k)
    return results


# ---------------------------------------------------------------- sky math

def _jd(dt_utc):
    return dt_utc.timestamp() / 86400.0 + 2440587.5


def lst_hours(dt_utc, lon):
    d = _jd(dt_utc) - 2451545.0
    gmst = 18.697374558 + 24.06570982441908 * d
    return (gmst + lon / 15.0) % 24


def altitude(ra_h, dec, lat, lon, dt_utc):
    ha = math.radians((lst_hours(dt_utc, lon) - ra_h) * 15)
    la, de = math.radians(lat), math.radians(dec)
    s = math.sin(la) * math.sin(de) + math.cos(la) * math.cos(de) * math.cos(ha)
    return math.degrees(math.asin(max(-1, min(1, s))))


def sun_radec(dt_utc):
    n = _jd(dt_utc) - 2451545.0
    L = math.radians((280.460 + 0.9856474 * n) % 360)
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = L + math.radians(1.915) * math.sin(g) + math.radians(0.020) * math.sin(2 * g)
    eps = math.radians(23.439 - 0.0000004 * n)
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    dec = math.asin(math.sin(eps) * math.sin(lam))
    return (math.degrees(ra) / 15) % 24, math.degrees(dec)


def tonight(target, lat, lon, min_alt=25.0, start=None):
    """Best window tonight: when the sky is dark (sun below -12 deg) and the target is above min_alt.
    Returns dict(start, end, peak_alt, peak_time) as local datetimes, or None."""
    now = start or datetime.now(timezone.utc)
    # start scanning at local 14:00 today (or now if later), for 20 hours, every 5 minutes
    local_now = now.astimezone()
    base = local_now.replace(hour=14, minute=0, second=0, microsecond=0)
    if local_now.hour < 9:
        base -= timedelta(days=1)
    t = base.astimezone(timezone.utc)
    best = None
    cur = None
    for _ in range(20 * 12):
        sra, sdec = sun_radec(t)
        dark = altitude(sra, sdec, lat, lon, t) < -12
        alt = altitude(target["ra"], target["dec"], lat, lon, t)
        good = dark and alt >= min_alt and t >= now - timedelta(minutes=5)
        if good:
            if cur is None:
                cur = {"start": t, "end": t, "peak_alt": alt, "peak_time": t}
            cur["end"] = t
            if alt > cur["peak_alt"]:
                cur["peak_alt"], cur["peak_time"] = alt, t
        elif cur:
            if not best or (cur["end"] - cur["start"]) > (best["end"] - best["start"]):
                best = cur
            cur = None
        t += timedelta(minutes=5)
    if cur and (not best or (cur["end"] - cur["start"]) > (best["end"] - best["start"])):
        best = cur
    if not best:
        return None
    return {k: (v.astimezone() if isinstance(v, datetime) else v) for k, v in best.items()}


def describe_visibility(target, lat, lon):
    if lat is None or lon is None:
        return "Set your location to see when it's up"
    now = datetime.now(timezone.utc)
    alt = altitude(target["ra"], target["dec"], lat, lon, now)
    w = tonight(target, lat, lon)
    up = f"Now {alt:.0f}° up" if alt > 0 else "Below the horizon now"
    if not w:
        return up + "  ·  not well placed tonight"
    fmt = lambda d: d.strftime("%I:%M %p").lstrip("0")
    return f"{up}  ·  best tonight {fmt(w['start'])} - {fmt(w['end'])} (peaks {w['peak_alt']:.0f}°)"


def format_ra(h):
    h %= 24
    hh = int(h); mm = int((h - hh) * 60); ss = ((h - hh) * 60 - mm) * 60
    return f"{hh:02d}h {mm:02d}m {ss:04.1f}s"


def format_dec(d):
    s = "-" if d < 0 else "+"
    d = abs(d); dd = int(d); mm = int((d - dd) * 60); ss = ((d - dd) * 60 - mm) * 60
    return f"{s}{dd:02d}° {mm:02d}' {ss:02.0f}\""


def parse_coord(text, hours=False):
    """'05h35m17s', '5:35:17', '5 35 17', '83.82' -> float (hours if hours=True, else degrees)."""
    t = text.strip().lower()
    for ch in "hmsd°'\":":
        t = t.replace(ch, " ")
    parts = t.replace("+", " +").split()
    if not parts:
        raise ValueError("empty")
    sign = -1 if parts[0].startswith("-") else 1
    nums = [abs(float(p)) for p in parts[:3]]
    v = nums[0] + (nums[1] / 60 if len(nums) > 1 else 0) + (nums[2] / 3600 if len(nums) > 2 else 0)
    return sign * v


# ---------------------------------------------------------------- start Stellarium with the app (Windows)

def _stellarium_candidates():
    """Places stellarium.exe is usually installed: the registry first, then the usual program folders."""
    found = []
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\stellarium.exe") as k:
                    found.append(winreg.QueryValue(k, None))
            except OSError:
                pass
            for base in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
                try:
                    with winreg.OpenKey(root, base) as k:
                        for i in range(winreg.QueryInfoKey(k)[0]):
                            try:
                                with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sub:
                                    name = winreg.QueryValueEx(sub, "DisplayName")[0]
                                    if str(name).lower().startswith("stellarium"):
                                        loc = winreg.QueryValueEx(sub, "InstallLocation")[0]
                                        found.append(os.path.join(loc, "stellarium.exe"))
                            except OSError:
                                pass
                except OSError:
                    pass
    except ImportError:
        pass
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if not base:
            continue
        for folder in (base, os.path.join(base, "Programs")):
            try:
                for name in os.listdir(folder):
                    if name.lower().startswith("stellarium"):
                        found.append(os.path.join(folder, name, "stellarium.exe"))
            except OSError:
                pass
    return found


def find_stellarium(saved=None):
    """Full path of stellarium.exe, or None."""
    for p in ([saved] if saved else []) + _stellarium_candidates():
        p = str(p or "").strip().strip('"')
        if p and os.path.isfile(p):
            return p
    return None


def stellarium_process_running():
    """True if a copy of Stellarium is already open (even before its Remote Control answers)."""
    if os.name != "nt":
        return stellarium_running()
    import subprocess
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq stellarium.exe", "/NH"], capture_output=True,
                             stdin=subprocess.DEVNULL, text=True, timeout=10, creationflags=0x08000000).stdout
        return "stellarium.exe" in out.lower()
    except Exception:
        return stellarium_running()


def close_stellarium(log=lambda s: None):
    """Close Stellarium: first politely (its own Quit, through Remote Control, so it saves its settings),
    then by asking Windows to close it, and if it's still there a few seconds later, it's ended."""
    try:
        req = urllib.request.Request(STELLARIUM + "/api/stelaction/do",
                                     data=urllib.parse.urlencode({"id": "actionQuit_Global"}).encode())
        _NO_PROXY.open(req, timeout=1.5).read()
        log("Stellarium: asked it to quit")
    except Exception:
        pass
    if os.name != "nt":
        return
    import subprocess
    hidden = 0x08000000                         # CREATE_NO_WINDOW: no black console windows
    try:
        # ask Windows to close it (like clicking its X) - quick, hidden
        subprocess.run(["taskkill", "/IM", "stellarium.exe"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=5, creationflags=hidden)
    except Exception:
        pass
    try:
        # if it's still there 8 s later (by then Deep Sky Dwarf has gone), end it. One hidden helper, which
        # waits with ping (timeout.exe needs a visible console) and its children share its hidden console.
        subprocess.Popen('cmd /c ping -n 9 127.0.0.1 >nul & tasklist /FI "IMAGENAME eq stellarium.exe" | '
                         'find /I "stellarium.exe" >nul && taskkill /F /IM stellarium.exe >nul',
                         creationflags=hidden | 0x00000200, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    except Exception:
        pass


def start_stellarium_minimized(exe, log=lambda s: None):
    """Open Stellarium minimized, without taking the focus. Returns what happened, in words.
    Stellarium normally opens full screen, so its windows are also minimized as they appear."""
    if stellarium_process_running():
        return "already open"
    if not exe:
        return "not found"
    import subprocess
    import threading
    si = None
    flags = 0
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 7                               # SW_SHOWMINNOACTIVE
        flags = 0x00000200 | 0x00000008                  # new process group, detached: stays open after we close
    proc = subprocess.Popen([exe], cwd=os.path.dirname(exe), startupinfo=si, creationflags=flags, close_fds=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log(f"Stellarium started (pid {proc.pid}): {exe}")
    if os.name == "nt":
        threading.Thread(target=_keep_minimized, args=(proc.pid, log), daemon=True).start()
    return "started"


def _keep_minimized(pid, log, wait=120, hold=30):
    """Minimize Stellarium's windows as they show up (splash, then the main window, which may go full screen
    a few seconds later), for `hold` seconds after the first one."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    first = None
    t0 = time.time()
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    while time.time() - t0 < wait and (first is None or time.time() - first < hold):
        wins = []

        def each(hwnd, _):
            p = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value == pid and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                wins.append(hwnd)
            return True
        user32.EnumWindows(proto(each), 0)
        for hwnd in wins:
            user32.ShowWindow(hwnd, 6)                   # SW_MINIMIZE
            if first is None:
                first = time.time()
                log("Stellarium minimized")
        time.sleep(0.4)
