"""
Deep Sky Dwarf  (by SaltyPogue)
-------------------------------
A simple Windows desktop viewer for DWARFLAB smart telescopes (DWARF 3, DWARF mini, Draco).

How it works:
  * The telescope must be on the same Wi-Fi as this computer (DWARFLAB app -> STA mode),
    or this computer can join the telescope's own hotspot (address 192.168.88.1).
  * The telescope only sends a picture while LIVE is open in the DWARFLAB app.
  * Video comes from the telescope's built-in RTSP streams:
        Telephoto  -> rtsp://<ip>:554/ch0/stream0
        Wide angle -> rtsp://<ip>:554/ch1/stream0

Unofficial tool. Not made by or affiliated with DWARFLAB.
"""

import os
import re
import subprocess
import sys

# Low-latency settings for the video decoder. Must be set before cv2 is imported.
TRANSPORT_OPTIONS = [
    "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;500000",
    "rtsp_transport;udp|fflags;nobuffer|flags;low_delay|max_delay;500000",
]
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = TRANSPORT_OPTIONS[0]
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")

import ipaddress
import json
import queue
import socket
import threading
import time
import urllib.request
import webbrowser
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageTk

import tkinter as tk

import dwarf_control as dc
import dwarf_atlas as da
import dwarf_plans as dp
import dwarf_schedule as ds
import dwarf_status as dst
from control_ui import ControlUI, fmt_time as fmt_clock
from horizon_ui import HorizonUI
from live_controls import LiveControlsUI
from darks_ui import DarksUI
from download_ui import DownloadUI
from process_ui import ProcessUI
from widgets import RoundButton as SmoothButton, style_window
import sprites
from dwarf_control import ControlError as dc_errors
from dwarf_control import get_log as dc_log

APP_NAME = "Deep Sky Dwarf"
APP_VERSION = "2.48"
SITE_URL = "https://www.saltypogue.com"
COPYRIGHT = "Copyright \u00a9 2026 SaltyPogue. All rights reserved."
SETTINGS_FOLDER = "DWARF Live Viewer"   # kept from v1.0/1.1 so saved telescopes carry over

RTSP_PORT = 554
CONTROL_PORT = 9900          # DWARF command port; used to recognise a DWARF on the network
INFO_PORT = 8082             # DWARF device web server; used to guess the model name
HOTSPOT_IP = "192.168.88.1"  # address of the telescope when you join its own Wi-Fi

LENSES = {
    "tele": ("Telephoto", "/ch0/stream0", "/mainstream"),
    "wide": ("Wide Angle", "/ch1/stream0", "/secondstream"),
}
# How much of the wide-angle picture the telephoto sees (fraction of width, height), centred.
# From the official fields of view: DWARF mini tele 2.14 x 1.20 deg, wide 45.06 x 25.93 deg (DWARFLAB spec
# table); DWARF 3 tele 2.93 x 1.65 deg (IMX678 at 150 mm), wide ~45.1 x 26.3 deg (IMX307 at 6.7 mm).
def _fov_frac(tele_h, tele_v, wide_h, wide_v):
    t = lambda a: math.tan(math.radians(a / 2))
    return t(tele_h) / t(wide_h), t(tele_v) / t(wide_v)


# Draco: tele 1.649 x 1.238 deg (astro mode), wide 73.20 x 58.23 deg (published specifications).
TELE_IN_WIDE = {"DWARF mini": _fov_frac(2.14, 1.20, 45.06, 25.93),
                "DWARF 3": _fov_frac(2.93, 1.65, 45.1, 26.3),
                "Draco": _fov_frac(1.649, 1.238, 73.20, 58.23)}
MJPEG_PORT = 8092      # the telescope's HTTP JPEG stream (used when a lens isn't sending RTSP)
HTTP_OPTIONS = "fflags;nobuffer|flags;low_delay"

# Colours
C_TEXT = "#ffffff"
C_DIM = "#9a9aa2"
C_BTN = "#2a2a2e"
C_BTN_HOVER = "#3a3a40"
C_ACCENT = "#7c6cff"
C_ACCENT_HOVER = "#9a8cff"
C_ON_ACCENT = "#ffffff"
C_CARD = "#1e1e21"
C_CARD_HOVER = "#2c2c31"
C_LIVE = "#ff4d4d"
C_PANEL = "#1a1a1d"
C_LINE = "#2e2e33"
C_GOOD = "#43e5c6"
C_WARN_TXT = "#f2c14e"

FONT = "Segoe UI"
SPLASH_SECONDS = 3         # how long the splash screen shows at start-up
STATUS_INTERVAL = 30        # seconds between short status reads
SIDE_W = 360                # width of the control panel
FRAME_CLOCK_D = 112         # size of the frame clock on the live view


# --------------------------------------------------------------------------- helpers

def resource_path(name):
    """Find bundled files both when run as a script and as a packaged .exe."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


CAMERA_PICTURES = {"DWARF 3": "dwarf3.png", "DWARF mini": "mini.png", "Draco": "draco.png"}


def camera_picture(model_name):
    """The round picture of this telescope for the frame clock (camera_pictures folder), or None.
    Looked for next to the program and next to the scripts, so it can be swapped without rebuilding."""
    fname = CAMERA_PICTURES.get(model_name)
    if not fname:
        return None
    dirs = [os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else None,
            os.path.dirname(os.path.abspath(__file__)), getattr(sys, "_MEIPASS", None)]
    for d in dirs:
        if d and os.path.exists(os.path.join(d, "camera_pictures", fname)):
            try:
                return Image.open(os.path.join(d, "camera_pictures", fname)).convert("RGB")
            except OSError:
                return None
    return None


def _parse_exposure(text):
    """'60' -> 60.0, '1/10' -> 0.1; None if it isn't a number."""
    try:
        t = str(text or "").strip()
        if "/" in t:
            a, b = t.split("/", 1)
            return float(a) / float(b)
        return float(t) if t else None
    except (ValueError, ZeroDivisionError):
        return None


def settings_path():
    base = os.environ.get("APPDATA") or str(Path.home())
    folder = Path(base) / SETTINGS_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "settings.json"


def load_settings():
    try:
        with open(settings_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {"cameras": {}}


def save_settings(data):
    try:
        with open(settings_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def pictures_folder():
    folder = Path.home() / "Pictures" / "Deep Sky Dwarf"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def clean_address(text):
    """Accept '192.168.1.40', 'rtsp://192.168.1.40/ch0/stream0', etc. Return an IP string or None."""
    t = (text or "").strip()
    for prefix in ("rtsp://", "http://", "https://"):
        if t.lower().startswith(prefix):
            t = t[len(prefix):]
    t = t.split("/")[0].split(":")[0].strip()
    try:
        return str(ipaddress.IPv4Address(t))
    except ValueError:
        return None


# --------------------------------------------------------------------------- network discovery

def local_ipv4_addresses():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packets are sent; this just picks the main adapter
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.")))


def port_open(ip, port, timeout=0.6):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def guess_model(ip):
    """Best-effort model name: the telescope's deviceInfo (port 8082) first, then its built-in web page."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"http://{ip}:8082/deviceInfo", data=b"", method="POST")
        with opener.open(req, timeout=1.5) as r:
            info = (json.loads(r.read().decode("utf-8", "replace")) or {}).get("data") or {}
        name, did = str(info.get("deviceName") or "").lower(), info.get("deviceId")
        if "draco" in name:
            return "Draco"
        if did == 4 or "mini" in name:
            return "DWARF mini"
        if did == 2 or "dwarf3" in name or "dwarf_3" in name:
            return "DWARF 3"
        if isinstance(did, int) and did > 4:
            return "Draco"
    except Exception:
        pass
    try:
        with urllib.request.urlopen(f"http://{ip}:{INFO_PORT}/", timeout=1.5) as r:
            body = r.read(20000).decode("utf-8", "ignore").lower()
        if "mini" in body:
            return "DWARF mini"
        if "dwarf3" in body or "dwarf 3" in body or "dwarf_3" in body:
            return "DWARF 3"
        if "draco" in body:
            return "Draco"
    except Exception:
        pass
    return "DWARF Telescope"


def find_dwarfs():
    """Scan this computer's local network(s) for DWARF telescopes. Returns {ip: name}."""
    mine = set(local_ipv4_addresses())
    candidates = {HOTSPOT_IP}
    for ip in mine:
        prefix = ip.rsplit(".", 1)[0]
        candidates.update(f"{prefix}.{i}" for i in range(1, 255))
    candidates -= mine
    candidates = sorted(candidates, key=lambda a: tuple(int(p) for p in a.split(".")))

    with ThreadPoolExecutor(max_workers=128) as pool:
        hits = [ip for ip, ok in zip(candidates, pool.map(lambda a: port_open(a, CONTROL_PORT), candidates)) if ok]
        names = list(pool.map(guess_model, hits))
    return dict(zip(hits, names))


_MAC_RE = re.compile(r"([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})")


def mac_for(ip):
    """The telescope's Wi-Fi hardware (MAC) address, from this computer's own address table (ARP). It never
    changes, unlike the IP address the router hands out. None if it can't be found."""
    try:
        if os.name == "nt":
            out = subprocess.run(["arp", "-a", ip], capture_output=True, text=True, timeout=4,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            for line in out.splitlines():
                if line.split()[:1] == [ip]:
                    m = _MAC_RE.search(line)
                    if m:
                        return m.group(1).lower().replace("-", ":")
        else:
            with open("/proc/net/arp") as f:
                for line in f.read().splitlines()[1:]:
                    parts = line.split()
                    if parts and parts[0] == ip and parts[3] != "00:00:00:00:00:00":
                        return parts[3].lower()
    except Exception:
        pass
    return None


def merge_scan(cameras, macs, found, found_macs):
    """Fold a search into the saved telescopes. A telescope whose IP address changed is recognised by its MAC
    address (or, for one saved before MACs were kept, by being the only offline one of that model) and moved
    to its new address, keeping its name. Returns (cameras, macs, moved) with moved = [(old_ip, new_ip)]."""
    cameras, macs, moved = dict(cameras), dict(macs), []
    generic = "DWARF Telescope"
    for ip, name in found.items():
        mac = found_macs.get(ip)
        old = macs.get(mac) if mac else None
        if old and old != ip and old in cameras:
            moved.append((old, ip))
            keep = cameras.pop(old)
            cameras[ip] = keep if keep != generic else name
        elif ip not in cameras:
            known = set(macs.values())
            offline = [o for o in cameras if o not in found and o not in known and cameras[o] == name
                       and name != generic]
            if len(offline) == 1 and len([n for i, n in found.items() if n == name and i not in cameras]) == 1:
                moved.append((offline[0], ip))
                cameras.pop(offline[0])
            cameras[ip] = name
        elif cameras[ip] == generic:
            cameras[ip] = name
        if mac:
            for m, i in list(macs.items()):        # a MAC lives at one address only
                if i == ip and m != mac:
                    del macs[m]
            macs[mac] = ip
    # leftovers from before MAC addresses were kept: an offline entry of a model that is online right now,
    # with no MAC on record, is that same telescope at an old address
    known = set(macs.values())
    online_models = {n for n in found.values() if n != generic}
    for o in [o for o in cameras if o not in found and o not in known and cameras[o] in online_models]:
        new_ip = next((i for i, n in found.items() if n == cameras[o]), None)
        moved.append((o, new_ip))
        cameras.pop(o)
    return cameras, macs, moved


# --------------------------------------------------------------------------- video

def _jpeg_parts(resp, halt):
    """Complete JPEG pictures from an HTTP response: a multipart (MJPEG) stream, or a single image.
    Uses each part's Content-Length when given; otherwise the bytes between the JPEG start and end markers.
    A picture that isn't complete when the connection ends is dropped, never shown half-done."""
    ctype = resp.headers.get("Content-Type", "")
    if "multipart" not in ctype.lower():
        n = resp.headers.get("Content-Length")
        data = resp.read(int(n)) if n and n.isdigit() else resp.read()
        data = data.rstrip(b"\r\n")
        if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9") and (not n or len(data) >= int(n) - 2):
            yield data
        return
    buf = b""
    while not halt.is_set():
        # part headers
        while b"\r\n\r\n" not in buf:
            chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(4096)
            if not chunk:
                return
            buf += chunk
            if len(buf) > 1 << 16 and b"\xff\xd8" in buf:      # no headers at all: raw JPEGs back to back
                break
        head, sep, rest = buf.partition(b"\r\n\r\n")
        length = None
        for line in head.split(b"\r\n"):
            k, _, v = line.partition(b":")
            if k.strip().lower() == b"content-length" and v.strip().isdigit():
                length = int(v.strip())
        if length is not None:
            while len(rest) < length:
                chunk = resp.read1(1 << 20) if hasattr(resp, "read1") else resp.read(65536)
                if not chunk:
                    return                                       # cut off: drop the partial picture
                rest += chunk
            jpg, buf = rest[:length], rest[length:]
            if jpg.startswith(b"\xff\xd8") and jpg.rstrip(b"\r\n").endswith(b"\xff\xd9"):
                yield jpg.rstrip(b"\r\n")
            continue
        # no length: read up to the end marker that is followed by the next boundary (or the stream end)
        data = rest
        while True:
            s0 = data.find(b"\xff\xd8")
            e = data.find(b"\xff\xd9\r\n--", s0 + 2) if s0 >= 0 else -1
            if e >= 0:
                yield data[s0:e + 2]
                buf = data[e + 4:]
                break
            chunk = resp.read1(1 << 20) if hasattr(resp, "read1") else resp.read(65536)
            if not chunk:
                s0 = data.find(b"\xff\xd8")
                tail = data[s0:].rstrip(b"\r\n") if s0 >= 0 else b""
                if tail.endswith(b"\xff\xd9"):
                    yield tail
                return
            data += chunk


class StreamReader(threading.Thread):
    """Reads a lens's live view in the background, keeps only the newest frame, reconnects by itself.
    Tries, in turn: RTSP over TCP, the HTTP JPEG stream (port 8092), RTSP over UDP - and sticks with
    whichever delivers pictures. (A lens in JPEG mode, e.g. the DWARF mini telephoto, has no RTSP picture.)"""

    def __init__(self, ip, lens):
        super().__init__(daemon=True)
        _, rtsp_path, http_path = LENSES[lens]
        rtsp = f"rtsp://{ip}:{RTSP_PORT}{rtsp_path}"
        # (url, decoder options, name, seconds to wait for the next frame before reconnecting)
        # The HTTP JPEG stream sends a new picture only when the live stack updates while shooting
        # (seen on a DWARF mini: every 8-15 s, longer with long exposures), so give it plenty of time.
        self.sources = [(rtsp, TRANSPORT_OPTIONS[0], "RTSP/TCP", 8),
                        (f"http://{ip}:{MJPEG_PORT}{http_path}", HTTP_OPTIONS, "HTTP JPEG", 200),
                        (rtsp, TRANSPORT_OPTIONS[1], "RTSP/UDP", 8)]
        self.last_frame_time = 0.0
        self.lens = lens
        self.url = rtsp
        self.source_name = ""
        self.state = "connecting"      # connecting | live | waiting
        self.frame = None
        self.frame_id = 0
        self.failures = 0
        self._halt = threading.Event()
        self._lock = threading.Lock()

    def stop(self):
        self._halt.set()

    def latest(self):
        with self._lock:
            return self.frame, self.frame_id

    def _show(self, img):
        self.last_frame_time = time.time()
        with self._lock:
            self.frame = img
            self.frame_id += 1
        self.state = "live"
        self.failures = 0

    def _http_jpeg(self, url, read_wait, log):
        """The telescope's HTTP JPEG stream, read here instead of by FFmpeg. While stacking, a DWARF 3 sends one
        full 4K stacked picture per connection and closes it; FFmpeg showed such a picture before it had all
        arrived (the missing part came out green). Here a picture is shown only once all of it is in.
        Returns True if any picture arrived."""
        got_any = False
        while not self._halt.is_set():
            try:
                resp = urllib.request.urlopen(url, timeout=read_wait)
            except Exception:
                return got_any
            try:
                for jpg in _jpeg_parts(resp, self._halt):
                    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
                    if img is None:
                        continue
                    if not got_any:
                        log.write(f"video {self.lens}: LIVE via HTTP JPEG ({img.shape[1]}x{img.shape[0]})")
                        self.source_name = "HTTP JPEG"
                    got_any = True
                    self._show(img)
            except Exception:
                pass
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
            if not got_any:
                return False
            # one picture per connection (stacking): ask again shortly, keep the last picture meanwhile
            if time.time() - self.last_frame_time > read_wait:
                return got_any
            self._halt.wait(1.0)
        return got_any

    def run(self):
        log = dc_log()
        idx = 0
        while not self._halt.is_set():
            url, opts, name, read_wait = self.sources[idx % len(self.sources)]
            log.write(f"video {self.lens}: trying {name}  {url}")
            if name == "HTTP JPEG":
                got_any = self._http_jpeg(url, read_wait, log)
                if not got_any:
                    log.write(f"video {self.lens}: HTTP JPEG gave no picture")
                    self.failures += 1
                    idx += 1
                    self.state = self._after_loss()
                    self._halt.wait(1.0)
                else:
                    log.write(f"video {self.lens}: HTTP JPEG stopped; reconnecting")
                    self.state = self._after_loss()
                    self._halt.wait(1.5)
                continue
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = opts
            try:
                cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG,
                                       [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000,
                                        cv2.CAP_PROP_READ_TIMEOUT_MSEC, read_wait * 1000])
            except Exception:
                cap = None
            if cap is None or not cap.isOpened():
                if cap is not None:
                    cap.release()
                log.write(f"video {self.lens}: {name} gave no picture")
                self.failures += 1
                self.state = self._after_loss()
                idx += 1
                self._halt.wait(1.0 if idx % len(self.sources) else 2.5)
                continue

            got_any = False
            while not self._halt.is_set():
                ok, img = cap.read()
                if not ok or img is None:
                    break
                if not got_any:
                    log.write(f"video {self.lens}: LIVE via {name} ({img.shape[1]}x{img.shape[0]})")
                    self.source_name = name
                got_any = True
                self.last_frame_time = time.time()
                with self._lock:
                    self.frame = img
                    self.frame_id += 1
                self.state = "live"
                self.failures = 0
            cap.release()
            if not got_any:
                self.failures += 1
                log.write(f"video {self.lens}: {name} opened but sent no frames")
                idx += 1                      # try the next kind of stream
            else:
                log.write(f"video {self.lens}: {name} stopped; reconnecting")   # same kind again first
            if not self._halt.is_set():
                self.state = self._after_loss()
                self._halt.wait(1.5)

    def _after_loss(self):
        """Keep showing the last picture for a while during a reconnect, instead of blanking the view."""
        if self.last_frame_time and time.time() - self.last_frame_time < 45:
            return "reconnecting"
        return "waiting"


class StatusPoller(threading.Thread):
    """Every STATUS_INTERVAL seconds: a short, read-only visit to the telescope for its status."""

    def __init__(self, ip, events):
        super().__init__(daemon=True)
        self.ip, self.events = ip, events
        self._halt = threading.Event()
        self._filter_key, self._filter_tries = None, 0

    def stop(self):
        self._halt.set()

    def _want_filter(self, progress):
        """Read the schedules for the filter once per target; a few tries, as the telescope may not have
        marked the target as running yet (or the shoot isn't from a schedule at all)."""
        key = dst.shoot_key(progress)
        if key != self._filter_key:
            self._filter_key, self._filter_tries = key, 0
        self._filter_tries += 1
        return self._filter_tries <= 3

    def run(self):
        while not self._halt.is_set():
            try:
                result = dst.fetch_status(self.ip, want_filter=self._want_filter)
                if (result.get("progress") or {}).get("filter"):
                    self._filter_tries = 3        # known: no need to ask again for this target
            except ds.ScheduleError as e:
                result = e
            except Exception as e:
                result = ds.ScheduleError(str(e))
            if self._halt.is_set():
                break
            self.events.put(("status", (self.ip, result, time.time())))
            busy = isinstance(result, ds.TelescopeBusy)
            self._halt.wait(STATUS_INTERVAL * (2 if busy else 1))


def _round_points(x0, y0, x1, y1, r):
    return [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
            x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]


def _blend(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{int(x + (y - x) * t):02x}" for x, y in zip(a, b))


class RoundButton:
    """Pill-shaped button on the canvas, drawn smooth (anti-aliased). The active one pulses gently."""

    PULSE_STEPS = 12

    def __init__(self, app, text, command, width=184, height=44, size=13):
        self.app, self.cv, self.command = app, app.canvas, command
        self.w, self.h, self.active, self.hover, self.enabled = width, height, False, False, True
        self.tag = f"rb{next(_rb_ids)}"
        self.glow = self.cv.create_image(0, 0, anchor="center", state="hidden", tags=(self.tag,))
        self.shape = self.cv.create_image(0, 0, anchor="center", tags=(self.tag,))
        self.label = self.cv.create_text(0, 0, text=text, fill=C_TEXT, font=(FONT, size, "bold"), tags=(self.tag,))
        self.cv.tag_bind(self.tag, "<Button-1>", lambda e: self.enabled and self.command())
        self.cv.tag_bind(self.tag, "<Enter>", lambda e: self._hover(True))
        self.cv.tag_bind(self.tag, "<Leave>", lambda e: self._hover(False))
        app.items += [self.glow, self.shape, self.label]
        app.round_buttons.append(self)
        self._shown = None
        self.redraw(0)

    def _img(self, fill, glow=False, nebula=None):
        import widgets
        rgb = tuple(int(fill[i:i + 2], 16) for i in (1, 3, 5))
        if glow:
            return widgets.ring_image(self.w + 8, self.h + 8, rgb, (self.h + 8) / 2, 3)
        return widgets.rounded_image(self.w, self.h, rgb, self.h / 2, widgets._mix(rgb, (255, 255, 255), 0.3),
                                     nebula=nebula)

    def place(self, cx, cy):
        self.cv.coords(self.shape, cx, cy)
        self.cv.coords(self.glow, cx, cy)
        self.cv.coords(self.label, cx, cy)

    def _hover(self, on):
        self.hover = on
        self.cv.configure(cursor="hand2" if on and self.enabled else "")
        self.redraw(0)

    def set_text(self, text):
        self.cv.itemconfigure(self.label, text=text)

    def set_active(self, on):
        self.active = bool(on)
        self.cv.itemconfigure(self.glow, state="normal" if self.active else "hidden")
        self.redraw(0)

    def set_enabled(self, on):
        self.enabled = bool(on)
        self.cv.itemconfigure(self.label, fill=C_TEXT if on else "#6a6a72")

    def redraw(self, phase):
        try:
            if self.active:
                t = round((math.sin(phase) + 1) / 2 * self.PULSE_STEPS) / self.PULSE_STEPS   # 0..1, cached steps
                key = ("a", t)
                if key != self._shown:
                    # nebula fill that brightens and dims, with a soft violet glow round it
                    self.cv.itemconfigure(self.shape, image=self._img(C_ACCENT, nebula=round(0.95 + 0.2 * t, 3)))
                    self.cv.itemconfigure(self.glow, image=self._img(_blend("#241d4d", "#b6a6ff", t), True))
                self.cv.itemconfigure(self.label, fill=C_ON_ACCENT)
            else:
                key = ("h", self.hover)
                if key != self._shown:
                    self.cv.itemconfigure(self.shape, image=self._img(C_BTN_HOVER if self.hover else C_BTN))
                self.cv.itemconfigure(self.label, fill=C_TEXT if self.enabled else "#6a6a72")
            self._shown = key
        except Exception:
            pass


_rb_ids = __import__("itertools").count(1)


# --------------------------------------------------------------------------- space background

def make_space_background(w, h, style="home"):
    """Procedural starfield with soft nebula clouds. Looks the same at any window size."""
    w, h = max(int(w), 2), max(int(h), 2)
    rng = np.random.default_rng(20261208)

    ny = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    nx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    img = np.zeros((h, w, 3), np.float32)
    img[..., 0] = 3 + 5 * ny
    img[..., 1] = 4 + 7 * ny
    img[..., 2] = 12 + 20 * ny

    def noise(gh, gw, seed):
        small = np.random.default_rng(seed).random((gh, gw)).astype(np.float32)
        return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)

    texture = np.clip(0.55 * noise(9, 16, 1) + 0.45 * noise(24, 42, 2), 0, 1)
    aspect = w / h
    nebulae = [
        (0.15, 0.28, 0.24, (110, 35, 140)),   # violet
        (0.85, 0.72, 0.28, (25, 80, 150)),    # blue
        (0.62, 0.12, 0.17, (150, 45, 60)),    # hydrogen red
        (0.32, 0.88, 0.20, (25, 105, 115)),   # teal
    ]
    for cx, cy, r, col in nebulae:
        d2 = ((nx - cx) * aspect) ** 2 + (ny - cy) ** 2
        cloud = np.exp(-d2 / (2 * r * r)) * (0.25 + 0.75 * texture)
        for c in range(3):
            img[..., c] += cloud * col[c] * 0.5

    # faint stars
    n = 2600
    sx = (rng.random(n) * w).astype(int)
    sy = (rng.random(n) * h).astype(int)
    bright = (rng.random(n) ** 3) * 190 + 35
    tint = rng.random(n)
    colors = np.stack([
        np.where(tint < 0.2, 0.80, 1.0),
        np.where(tint < 0.2, 0.88, np.where(tint > 0.85, 0.92, 1.0)),
        np.where(tint > 0.85, 0.75, 1.0),
    ], axis=1)
    np.add.at(img, (sy, sx), bright[:, None] * colors)

    # brighter stars with a soft glow
    glow = np.zeros_like(img)
    m = 45
    bx = (rng.random(m) * w).astype(int)
    by = (rng.random(m) * h).astype(int)
    for x, y in zip(bx, by):
        rad = int(rng.integers(2, 5))
        col = (210, 220, 255) if rng.random() > 0.3 else (255, 230, 190)
        cv2.circle(glow, (int(x), int(y)), rad, col, -1)
    glow = cv2.GaussianBlur(glow, (0, 0), 3.0)
    img += glow * 0.8
    for x, y in zip(bx, by):
        cv2.circle(img, (int(x), int(y)), 1, (255, 255, 255), -1)

    return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))


class SkyAnimator:
    """Shooting meteors and slow satellites drifting over the starfield, drawn just above the background
    (everything else - buttons, the live picture - stays in front of them)."""
    TICK = 40                                    # ms between frames

    def __init__(self, app):
        self.app, self.cv = app, app.canvas
        self.rng = __import__("random").Random()
        self.meteors, self.sats = [], []
        now = time.time()
        self.next_meteor = now + self.rng.uniform(2, 6)
        self.next_sat = now + self.rng.uniform(3, 10)

    def start(self):
        self.app.root.after(self.TICK, self._tick)

    def _above_bg(self, item):
        self.cv.tag_raise(item, self.app.bg_item)

    def _spawn_meteor(self, w, h):
        x0, y0 = self.rng.uniform(0.05 * w, 0.95 * w), self.rng.uniform(0.02 * h, 0.45 * h)
        ang = math.radians(self.rng.choice([self.rng.uniform(20, 70), self.rng.uniform(110, 160)]))
        dist = self.rng.uniform(220, 520)
        tail = self.rng.uniform(70, 150)
        # tail drawn as segments that fade from white to the sky colour (Tk has no transparency)
        cols = ["#ffffff", "#c9d6ff", "#7d8cb8", "#3d4766"]
        segs = [self.cv.create_line(0, 0, 0, 0, fill=c, width=w_, capstyle="round")
                for c, w_ in zip(cols, (3, 2, 2, 1))]
        for it in segs:
            self._above_bg(it)
        self.meteors.append({"x": x0, "y": y0, "dx": math.cos(ang), "dy": math.sin(ang), "dist": dist,
                             "tail": tail, "t0": time.time(), "dur": self.rng.uniform(0.55, 1.0), "segs": segs})

    def _spawn_sat(self, w, h):
        edge = self.rng.choice(["left", "right"])
        y0, y1 = self.rng.uniform(0.05, 0.7) * h, self.rng.uniform(0.05, 0.7) * h
        x0, x1 = (-10, w + 10) if edge == "left" else (w + 10, -10)
        dot = self.cv.create_oval(0, 0, 0, 0, fill="#e8eeff", outline="")
        self._above_bg(dot)
        self.sats.append({"p0": (x0, y0), "p1": (x1, y1), "t0": time.time(),
                          "dur": self.rng.uniform(60, 110), "dot": dot, "flare": self.rng.random() < 0.3})

    def _tick(self):
        try:
            self._step()
        except Exception:
            pass                                 # never let decoration break the app
        self.app.root.after(self.TICK, self._tick)

    def _step(self):
        w, h = self.app.size()
        now = time.time()
        if now >= self.next_meteor:
            self._spawn_meteor(w, h)
            self.next_meteor = now + self.rng.uniform(4, 12)
        if now >= self.next_sat and len(self.sats) < 2:
            self._spawn_sat(w, h)
            self.next_sat = now + self.rng.uniform(25, 60)
        for m in list(self.meteors):
            f = (now - m["t0"]) / m["dur"]
            if f >= 1:
                for it in m["segs"]:
                    self.cv.delete(it)
                self.meteors.remove(m)
                continue
            head = m["dist"] * f
            fade = 1 - max(0.0, (f - 0.7) / 0.3)          # shrink at the end, like burning out
            seg_len = m["tail"] * min(1.0, f * 3) * fade / len(m["segs"])
            for k, it in enumerate(m["segs"]):
                a, b = head - k * seg_len, head - (k + 1) * seg_len
                self.cv.coords(it, m["x"] + m["dx"] * a, m["y"] + m["dy"] * a,
                               m["x"] + m["dx"] * b, m["y"] + m["dy"] * b)
        for sat in list(self.sats):
            f = (now - sat["t0"]) / sat["dur"]
            if f >= 1:
                self.cv.delete(sat["dot"])
                self.sats.remove(sat)
                continue
            (x0, y0), (x1, y1) = sat["p0"], sat["p1"]
            x, y = x0 + (x1 - x0) * f, y0 + (y1 - y0) * f
            r = 1.3
            if sat["flare"] and 0.45 < f < 0.52:          # an occasional brief glint
                r = 1.3 + 2.2 * math.sin((f - 0.45) / 0.07 * math.pi)
            self.cv.coords(sat["dot"], x - r, y - r, x + r, y + r)


# --------------------------------------------------------------------------- the app

class App(ControlUI, HorizonUI, LiveControlsUI, DarksUI, DownloadUI, ProcessUI):
    def __init__(self, root):
        self.root = root
        root.title(APP_NAME)
        root.geometry("1180x800")
        root.minsize(900, 640)
        root.configure(bg="black")
        try:
            root.iconbitmap(resource_path("app_icon.ico"))
        except Exception:
            pass

        self.canvas = tk.Canvas(root, highlightthickness=0, bd=0, bg="#121214")
        self.canvas.pack(fill="both", expand=True)
        self.bg_item = self.canvas.create_image(0, 0, anchor="nw")
        self.bg_photo = None
        self.footer_item = self.canvas.create_text(0, 0, text=COPYRIGHT, fill=C_DIM, font=(FONT, 9))
        self.round_buttons = []
        self._pulse_phase = 0.0
        # SaltyPogue site icon, lower-left corner, opens the website
        self.site_photo = None
        try:
            ic = Image.open(resource_path("deepsky_icon.png")).convert("RGBA")
            ic.thumbnail((46, 46), Image.LANCZOS)
            self.site_photo = ImageTk.PhotoImage(ic)
        except Exception:
            pass
        self.site_item = self.canvas.create_image(0, 0, anchor="sw", image=self.site_photo, tags=("site_icon",))
        self.canvas.tag_bind("site_icon", "<Button-1>", lambda e: webbrowser.open(SITE_URL))
        self.canvas.tag_bind("site_icon", "<Enter>", lambda e: self.canvas.configure(cursor="hand2"))
        self.canvas.tag_bind("site_icon", "<Leave>", lambda e: self.canvas.configure(cursor=""))
        try:
            self.logo_src = Image.open(resource_path("logo.png")).convert("RGBA")
        except Exception:
            self.logo_src = None
        self._logo_cache = {}
        self._bg_job = None
        self._bg_size = (0, 0)

        self.items = []
        self.widgets = []
        self.layout = lambda: None

        self.settings = load_settings()
        self.settings.setdefault("cameras", {})
        self.cameras = dict(self.settings["cameras"])   # ip -> name
        self.scanning = False
        self.events = queue.Queue()

        self.reader = None
        self.poller = None
        self.control = None            # ControlSession while Full Control is on
        self.control_ip = None
        self._panel = None
        self._sensors = None
        self._drive_angle = None
        self._drive_job = None
        self._drive_speed = 0.45
        self._keys = set()
        self.target = None
        self.icon_path = resource_path("app_icon.ico")
        self.StatusPollerClass = StatusPoller
        self.sensor_cache = {}      # ip -> {"data", "time", "error", "progress"}
        self.lens = "tele"
        self.current_ip = None
        self.video_photo = None
        self.last_frame_id = -1
        self.fullscreen = False
        self._cam_full = False      # camera full screen: only the picture and the bar under it

        self.canvas.bind("<Configure>", self._on_resize)
        root.bind("<Escape>", lambda e: self.set_cam_full(False) if self._cam_full else self.set_fullscreen(False))
        root.bind("<F11>", lambda e: self.set_fullscreen(not self.fullscreen))
        for key in ("Up", "Down", "Left", "Right"):
            root.bind(f"<KeyPress-{key}>", lambda e: self.on_key(e, True))
            root.bind(f"<KeyRelease-{key}>", lambda e: self.on_key(e, False))
        root.protocol("WM_DELETE_WINDOW", self.quit)

        self.show_home()
        self.start_scan()
        self._pump()
        self.sky = SkyAnimator(self)
        self.sky.start()
        root.after(500, self.maybe_welcome)
        root.after(900, self.auto_start_stellarium)
        self._pulse()

    def new_stream_reader(self, ip, lens):
        r = StreamReader(ip, lens)
        r.start()
        return r

    def auto_start_stellarium(self):
        """Open Stellarium minimized when the app starts (Settings), unless it's already open."""
        if not self.settings.get("start_stellarium", True) or os.name != "nt":
            return

        def work():
            exe = da.find_stellarium(self.settings.get("stellarium_path"))
            return exe, da.start_stellarium_minimized(exe, log=lambda m: dc_log().write(m))

        def done(res):
            if isinstance(res, Exception):
                dc_log().write(f"Stellarium start failed: {res}")
                return
            exe, what = res
            if exe and exe != self.settings.get("stellarium_path"):
                self.settings["stellarium_path"] = exe
                self.save()
            if what == "started":
                self.toast("Opening Stellarium (minimized)...")
            elif what == "not found":
                self.toast("Couldn't find Stellarium to open it - choose it in Settings.", 6)
        self.run_bg(work, done)

    def _pulse(self):
        self._pulse_phase += 0.24
        for b in self.round_buttons:
            if b.active:
                try:
                    b.redraw(self._pulse_phase)
                except tk.TclError:
                    pass
        self.root.after(60, self._pulse)

    def save(self):
        save_settings(self.settings)

    def pictures_folder(self):
        return pictures_folder()

    # ----- generic canvas helpers

    def size(self):
        return max(self.canvas.winfo_width(), 2), max(self.canvas.winfo_height(), 2)

    def set_bg_style(self, style):
        if getattr(self, "_bg_style", "home") != style:
            self._bg_style = style
            self._redraw_background()

    def clear_screen(self):
        if self._cam_full:
            self._cam_full = False
            self.set_fullscreen(self._full_before)
        self.set_bg_style("home")
        self.stop_stream()
        if self.poller:
            self.poller.stop()
            self.poller = None
        self.drive_stop()
        self._sensors = None
        self._panel = None
        for item in self.items:
            self.canvas.delete(item)
        for w in self.widgets:
            w.destroy()
        self.items, self.widgets = [], []
        self.round_buttons = []
        self.layout = lambda: None
        self._lock = None
        self.on_scan_done = None
        self.on_schedule_done = None
        self._tick_gen = getattr(self, "_tick_gen", 0) + 1

    def add_text(self, text, size=14, color=C_TEXT, bold=False, width=None, justify="center", anchor="center"):
        font = (FONT, size, "bold" if bold else "normal")
        item = self.canvas.create_text(0, 0, text=text, fill=color, font=font, anchor=anchor,
                                       justify=justify, width=width or 0)
        self.items.append(item)
        return item

    def add_button(self, text, command, size=14, kind="normal", width=None, padx=22, pady=10):
        bg, hover = {
            "normal": (C_BTN, C_BTN_HOVER),
            "accent": (C_ACCENT, C_ACCENT_HOVER),
            "card": (C_CARD, C_CARD_HOVER),
        }[kind]
        fg = C_ON_ACCENT if kind == "accent" else C_TEXT
        b = SmoothButton(self.canvas, text=text, command=command, font=(FONT, size, "bold"),
                        bg=bg, fg=fg, activebackground=hover, activeforeground=fg, padx=padx, pady=pady)
        if width:
            b.configure(width=width)
        b._colors = (bg, hover)
        item = self.canvas.create_window(0, 0, window=b)
        self.items.append(item)
        self.widgets.append(b)
        return b, item

    def set_button_kind(self, button, kind):
        bg, hover = {"normal": (C_BTN, C_BTN_HOVER), "accent": (C_ACCENT, C_ACCENT_HOVER)}[kind]
        fg = C_ON_ACCENT if kind == "accent" else C_TEXT
        button._colors = (bg, hover)
        button.configure(bg=bg, fg=fg, activebackground=hover, activeforeground=fg)

    def toast(self, message, seconds=3.5, kind="info"):
        """A short notice that slides down at the top of the live picture (or near the bottom on other
        screens), stays a moment and slides away. kind: info / good / warn / bad (the dot's colour)."""
        cv = self.canvas
        old = getattr(self, "_toast", None)
        if old:
            for a in old["afters"]:
                try:
                    self.root.after_cancel(a)
                except Exception:
                    pass
            cv.delete(old["item"])
        w, h = self.size()
        area = getattr(self, "_video_area", None) if getattr(self, "_viewer", None) else None
        x, y = ((area[0] + area[2]) / 2, area[1] + 34) if area else (w / 2, h - 132)
        T = {"afters": [], "msg": message, "kind": kind}
        try:
            T["photo"] = ImageTk.PhotoImage(sprites.toast(message, kind))
            item = cv.create_image(x, y - 22, image=T["photo"], anchor="center")
        except Exception:
            item = cv.create_text(x, y, text=message, fill=C_ACCENT_HOVER, font=(FONT, 13, "bold"))
        T["item"] = item
        self._toast = T
        cv.tag_raise(item)

        def move(dy, steps, then=None):
            def step(i):
                if self._toast is not T:
                    return
                cv.move(item, 0, dy / steps)
                if i + 1 < steps:
                    T["afters"].append(self.root.after(16, lambda: step(i + 1)))
                elif then:
                    then()
            step(0)

        def gone():
            if self._toast is T:
                cv.delete(item)
                self._toast = None
        if cv.type(item) == "image":
            move(22, 8)
            T["afters"].append(self.root.after(int(seconds * 1000), lambda: move(-22, 8, gone)))
        else:
            T["afters"].append(self.root.after(int(seconds * 1000), gone))

    # ----- background

    def logo_image(self, max_w, max_h):
        """SaltyPogue logo scaled to fit, cached per size."""
        if self.logo_src is None:
            return None
        key = (int(max_w), int(max_h))
        if key not in self._logo_cache:
            img = self.logo_src.copy()
            img.thumbnail((max(key[0], 10), max(key[1], 10)), Image.LANCZOS)
            self._logo_cache = {key: ImageTk.PhotoImage(img)}
        return self._logo_cache[key]

    def _on_resize(self, event):
        w, h = self.size()
        self.canvas.coords(self.footer_item, w / 2, h - 12)
        self.canvas.tag_raise(self.footer_item)
        self.canvas.coords(self.site_item, 12, h - 8)
        self.canvas.tag_raise(self.site_item)
        self.layout()
        if self._bg_job:
            self.root.after_cancel(self._bg_job)
        self._bg_job = self.root.after(120, self._redraw_background)

    def _redraw_background(self):
        self._bg_job = None
        w, h = self.size()
        style = getattr(self, "_bg_style", "home")
        if (w, h, style) == self._bg_size:
            return
        self._bg_size = (w, h, style)
        self.bg_photo = ImageTk.PhotoImage(make_space_background(w, h, style))
        self.canvas.itemconfigure(self.bg_item, image=self.bg_photo)
        self.canvas.tag_lower(self.bg_item)

    # ----- event pump (lets background threads talk to the window safely)

    def _pump(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "scan_done":
                    self.scanning = False
                    found, found_macs = data if isinstance(data, tuple) else (data, {})
                    self.cameras, macs, moved = merge_scan(self.cameras, self.settings.get("macs", {}),
                                                           found, found_macs)
                    self.settings["macs"] = macs
                    self.settings["cameras"] = dict(self.cameras)
                    for old, new in moved:
                        if self.settings.get("last") == old:
                            self.settings["last"] = new
                        self.sensor_cache.pop(old, None)
                    try:
                        save_settings(self.settings)
                    except OSError:
                        pass
                    self._moved = moved
                    self._found_now = set(found)
                    if getattr(self, "on_scan_done", None):
                        self.on_scan_done()
                elif kind == "status":
                    if not self.in_control(data[0]):
                        self._on_status(*data)
                elif kind == "bg":
                    callback, result = data
                    if callback:
                        try:
                            callback(result)
                        except tk.TclError:
                            pass        # its window was closed meanwhile
                elif kind == "download_done":
                    self._download_finished(data)
                elif kind == "control":
                    self.on_control_event(*data)
                elif kind == "schedule_done":
                    if getattr(self, "on_schedule_done", None):
                        self.on_schedule_done(*data)
        except queue.Empty:
            pass
        self.root.after(100, self._pump)

    def start_scan(self):
        if self.scanning:
            return
        self.scanning = True

        def work():
            try:
                found = find_dwarfs()
            except Exception:
                found = {}
            macs = {ip: m for ip, m in ((ip, mac_for(ip)) for ip in found) if m}
            self.events.put(("scan_done", (found, macs)))

        threading.Thread(target=work, daemon=True).start()

    # ----- home screen

    def show_home(self):
        if self.control:
            self.release_control()
        self.clear_screen()
        self.root.title(APP_NAME)
        logo = self.canvas.create_image(0, 0, anchor="center")
        self.items.append(logo)
        title = self.add_text(APP_NAME, 34, bold=True)
        sub = self.add_text("Watch your DWARF telescope's live view on this computer", 15, C_DIM)
        status = self.add_text("", 16, C_TEXT)
        tip = self.add_text(
            "Before you start:  1) Put your DWARF on your home Wi-Fi (DWARFLAB app > Settings > STA mode).   "
            "2) Open the DWARFLAB app and tap LIVE.",
            11, C_DIM, width=760)
        search_btn = RoundButton(self, "Search Again", self._rescan, 170)
        manual_btn = RoundButton(self, "Type in an Address", self.ask_address, 210)
        plan_btn = RoundButton(self, "Plan a Night", self.show_plans, 170)
        set_btn = RoundButton(self, "Settings", lambda: self.open_settings(), 130)
        help_btn = RoundButton(self, "Help", self.show_help, 100)

        cards = []   # list of (button, item)

        def rebuild_cards():
            for b, item in cards:
                self.canvas.delete(item)
                b.destroy()
                if item in self.items:
                    self.items.remove(item)
                if b in self.widgets:
                    self.widgets.remove(b)
            cards.clear()
            found_now = getattr(self, "_found_now", set())
            for ip, name in sorted(self.cameras.items()):
                label = f"{name}\n{ip}"
                if ip not in found_now and not self.scanning:
                    label += "\n(Currently Offline)"
                offline = ip not in found_now and not self.scanning
                b, item = self.add_button(label, (lambda i=ip: self.offline_card(i, rebuild_cards)) if offline
                                          else (lambda i=ip: self.show_viewer(i)), 15, kind="card", width=18, pady=18)
                cards.append((b, item))
            if self.scanning:
                self.canvas.itemconfigure(status, text="Looking for telescopes on your Wi-Fi...")
            elif self.cameras:
                moved = getattr(self, "_moved", [])
                self.canvas.itemconfigure(status, text="Click a telescope to watch its live view" + (
                    "\n" + "   ".join(f"{self.cameras.get(n, 'Telescope')} moved {o} \u2192 {n}" for o, n in moved)
                    if moved else ""))
            else:
                self.canvas.itemconfigure(
                    status,
                    text="No telescopes found.\nMake sure the DWARF is on and connected to the same Wi-Fi as this "
                         "computer, then click Search Again.\nYou can also type in the address shown in the "
                         "DWARFLAB app.")
            search_btn.set_enabled(not self.scanning)
            layout()

        def layout():
            w, h = self.size()
            photo = self.logo_image(w * 0.5, min(0.22 * h, 180))
            if photo:
                self.canvas.itemconfigure(logo, image=photo)
            self.canvas.coords(logo, w / 2, h * 0.13)
            self.canvas.coords(title, w / 2, h * 0.285)
            self.canvas.coords(sub, w / 2, h * 0.285 + 44)
            self.canvas.coords(status, w / 2, h * 0.42)
            self.canvas.itemconfigure(tip, width=min(w - 80, 900))
            # cards in rows of up to 4
            per_row = max(1, min(4, int((w - 80) // 260)))
            for idx, (b, item) in enumerate(cards):
                row, col = divmod(idx, per_row)
                in_row = min(per_row, len(cards) - row * per_row)
                x = w / 2 + (col - (in_row - 1) / 2) * 260
                y = h * 0.59 + row * 150
                self.canvas.coords(item, x, y)
            search_btn.place(w / 2 - 380, h - 112)
            manual_btn.place(w / 2 - 170, h - 112)
            plan_btn.place(w / 2 + 50, h - 112)
            set_btn.place(w / 2 + 240, h - 112)
            help_btn.place(w / 2 + 370, h - 112)
            self.canvas.coords(tip, w / 2, h - 62)

        self.layout = layout
        self.on_scan_done = rebuild_cards
        rebuild_cards()

    def _rescan(self):
        self.start_scan()
        if getattr(self, "on_scan_done", None):
            self.on_scan_done()

    def offline_card(self, ip, refresh):
        """A telescope that didn't answer the last search: try it anyway, or forget it."""
        name = self.cameras.get(ip, "DWARF Telescope")
        d = self._dialog("Telescope offline", 560, 270)
        tk.Label(d, text=f"{name}  \u00b7  {ip}", font=(FONT, 15, "bold"), bg=C_PANEL, fg=C_TEXT).pack(pady=(22, 6))
        tk.Label(d, text="It didn't answer the last search. It may be switched off, or it now has a different "
                         "address (click Search Again with it switched on - it's found at its new address).",
                 font=(FONT, 11), bg=C_PANEL, fg=C_DIM, wraplength=500, justify="center").pack(padx=20)
        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=18)

        def forget():
            self.cameras.pop(ip, None)
            self.settings["cameras"].pop(ip, None)
            self.settings["macs"] = {m: i for m, i in self.settings.get("macs", {}).items() if i != ip}
            try:
                save_settings(self.settings)
            except OSError:
                pass
            d.destroy()
            refresh()

        for text, cmd, bg in (("Try to Connect", lambda: (d.destroy(), self.show_viewer(ip)), C_ACCENT),
                              ("Forget It", forget, C_BTN), ("Cancel", d.destroy, C_BTN)):
            SmoothButton(row, text=text, command=cmd, font=(FONT, 12, "bold"), bg=bg,
                        activebackground=C_ACCENT_HOVER if bg == C_ACCENT else C_BTN_HOVER,
                        fg=C_ON_ACCENT if bg == C_ACCENT else C_TEXT, padx=18, pady=8).pack(side="left", padx=6)

    # ----- dialogs

    def _dialog(self, title, width=520, height=300):
        d = tk.Toplevel(self.root)
        d.title(title)
        d.configure(bg=C_PANEL)
        d.resizable(False, False)
        d.transient(self.root)
        try:
            d.iconbitmap(resource_path("app_icon.ico"))
        except Exception:
            pass
        self.root.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2
        d.geometry(f"{width}x{height}+{max(x, 0)}+{max(y, 0)}")
        self.dialog_chrome(d)
        d.grab_set()
        return d

    def ask_address(self):
        d = self._dialog("Type in an Address", 540, 290)
        tk.Label(d, text="Telescope address", font=(FONT, 16, "bold"), bg=C_PANEL, fg=C_TEXT).pack(pady=(22, 4))
        tk.Label(d, text="Find it in the DWARFLAB app under Settings > STA mode / IP address.\n"
                         "It looks like 192.168.1.42",
                 font=(FONT, 11), bg=C_PANEL, fg=C_DIM).pack()
        entry = tk.Entry(d, font=(FONT, 18), justify="center", width=18, bg=C_BTN, fg=C_TEXT,
                         insertbackground=C_TEXT, relief="flat")
        entry.pack(pady=14, ipady=6)
        entry.focus_set()
        error = tk.Label(d, text="", font=(FONT, 11, "bold"), bg=C_PANEL, fg=C_LIVE)
        error.pack()

        def go(event=None):
            ip = clean_address(entry.get())
            if not ip:
                error.configure(text="That doesn't look like an address. Example: 192.168.1.42")
                return
            if ip not in self.cameras:
                self.cameras[ip] = "DWARF Telescope"
            self.settings["cameras"][ip] = self.cameras[ip]
            save_settings(self.settings)
            d.destroy()
            self.show_viewer(ip)

        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=10)
        for text, cmd, bg in (("Connect", go, C_ACCENT), ("Cancel", d.destroy, C_BTN)):
            SmoothButton(row, text=text, command=cmd, font=(FONT, 13, "bold"), bg=bg,
                        activebackground=C_ACCENT_HOVER if bg == C_ACCENT else C_BTN_HOVER,
                        fg=C_ON_ACCENT if bg == C_ACCENT else C_TEXT, padx=24, pady=8).pack(side="left", padx=8)
        entry.bind("<Return>", go)

    def show_help(self):
        d = self._dialog("Help", 720, 780)
        text = (
            "GETTING A PICTURE\n"
            "1.  Turn on your DWARF and connect it to your home Wi-Fi.\n"
            "     In the DWARFLAB app this is called STA mode.\n"
            "2.  Make sure this computer is on the same Wi-Fi.\n"
            "3.  In the DWARFLAB app, tap LIVE so the camera view is showing.\n"
            "     The telescope only sends a picture while LIVE is open.\n"
            "4.  In this window, click your telescope.\n\n"
            "BUTTONS\n"
            "Telephoto / Wide Angle  -  switch between the two lenses.\n"
            "Save Picture  -  saves what you see to Pictures > Deep Sky Dwarf.\n"
            "Full Screen  -  fills the screen. Press Esc to go back.\n"
            "Arrows on the picture (top-right)  -  fills the screen with just the picture\n"
            "     and the bar under it. Press Esc to go back.\n"
            "Watch Only / Full Control  -  Full Control lets this PC drive the telescope\n"
            "     (Drive, GoTo, Shoot tabs and schedule editing); the phone app is locked out\n"
            "     while it's on. Switch back to Watch Only to hand control back.\n"
            "Schedules  -  view, create and edit the shooting schedules on the telescope.\n"
            "Gallery  -  browse and save the astro photos stored on the telescope.\n"
            "Status panel (right)  -  battery, storage left, temperature and capture\n"
            "     progress, checked every 30 seconds. It pauses while the DWARFLAB app\n"
            "     is connected, because the telescope only answers one app at a time.\n"
            "     (Close the DWARFLAB app first if it says the telescope is busy.)\n\n"
            "NOT WORKING?\n"
            "*  Telescope not found: click 'Type in an Address' and enter the\n"
            "    IP address shown in the DWARFLAB app.\n"
            "*  Found but no picture: open LIVE in the DWARFLAB app and wait a\n"
            "    few seconds. This window keeps trying on its own.\n"
            "*  No home Wi-Fi? Connect this computer to the DWARF's own Wi-Fi\n"
            "    network instead. It will appear at 192.168.88.1.\n"
            "*  Address keeps changing? Search Again finds it at its new address\n"
            "    (it's recognised by its Wi-Fi hardware address). To stop it changing,\n"
            "    reserve an address for it in your router (DHCP reservation).\n\n"
            f"{APP_NAME} {APP_VERSION}  -  {COPYRIGHT}\n"
            "Unofficial tool, not made by or affiliated with DWARFLAB."
        )
        tk.Label(d, text=text, font=(FONT, 11), bg=C_PANEL, fg=C_TEXT, justify="left").pack(padx=26, pady=(20, 10))
        SmoothButton(d, text="Close", command=d.destroy, font=(FONT, 13, "bold"), bg=C_ACCENT, fg=C_ON_ACCENT,
                    activebackground=C_ACCENT_HOVER, padx=26, pady=8).pack(pady=6)

    # ----- viewer screen

    def show_viewer(self, ip):
        self.clear_screen()
        self.current_ip = ip
        name = self.cameras.get(ip, "DWARF Telescope")
        self.root.title(f"{APP_NAME}  -  {name} ({ip})")
        self.settings["cameras"][ip] = name
        self.settings["last"] = ip
        save_settings(self.settings)

        back_btn, back_item = self.add_button("←  Back", self.show_home, 12, padx=16, pady=6)
        title = self.add_text(f"{name}   ·   {ip}", 15, C_TEXT, bold=True, anchor="w")
        live = self.add_text("", 13, C_DIM, bold=True)
        sched_btn, sched_item = self.add_button("Schedules", lambda: self.show_schedule(ip), 12, padx=16, pady=6)
        gal_btn, gal_item = self.add_button("Gallery", lambda: self.show_gallery(ip), 12, padx=16, pady=6)
        dl_btn, dl_item = self.add_button("Download All", lambda: self.download_all(ip), 12, kind="accent",
                                          padx=16, pady=6)
        pr_btn, pr_item = self.add_button("Process", lambda: self.open_process(ip), 12, padx=16, pady=6)

        self.video_item = self.canvas.create_image(0, 0, anchor="center")
        self.items.append(self.video_item)
        frame_box = self.canvas.create_rectangle(0, 0, 0, 0, outline="#1c1c20", width=1)
        self.items.append(frame_box)
        # black "screen" behind the picture: black until the camera sends a picture
        screen = self.canvas.create_rectangle(0, 0, 0, 0, fill="#000000", outline="")
        self.items.append(screen)
        self.canvas.tag_lower(screen, self.video_item)
        message = self.add_text("", 15, C_TEXT, width=640)
        # outline of what the telephoto sees, drawn over the wide-angle picture
        self._tele_box = {
            "rect": self.canvas.create_rectangle(0, 0, 0, 0, outline="#ffffff", width=2, state="hidden"),
            "label": self.canvas.create_text(0, 0, text="Telephoto view", fill=C_ACCENT_HOVER, font=(FONT, 9, "bold"),
                                             anchor="s", state="hidden"),
        }
        self.items += list(self._tele_box.values())
        lock_main = self.add_text("", 17, "#ff3b3b", bold=True)
        lock_sub = self.add_text("", 11, C_TEXT)
        self._lock = {"main": lock_main, "sub": lock_sub, "shown": None}
        self._build_pip()
        self._build_frame_clock(name)
        self._build_status_bar()
        self._build_live_controls()

        tele_btn = RoundButton(self, "Telephoto", lambda: self.switch_lens("tele"))
        wide_btn = RoundButton(self, "Wide Angle", lambda: self.switch_lens("wide"))
        snap_btn = RoundButton(self, "Save Picture", self.save_picture)
        full_btn = RoundButton(self, "Exit Full Screen" if self.fullscreen else "Full Screen",
                               lambda: self.set_fullscreen(not self.fullscreen))
        full_btn.set_active(self.fullscreen)
        self._full_btn = full_btn
        self._lens_buttons = {"tele": tele_btn, "wide": wide_btn}
        self._viewer = {"live": live, "message": message, "box": frame_box, "screen": screen}
        self._tick_gen = getattr(self, "_tick_gen", 0) + 1

        # --- sensor panel (battery, storage, temperature, capture)
        sn = {"ip": ip, "last_age_draw": 0}
        sn["panel"] = self.canvas.create_rectangle(0, 0, 0, 0, fill=C_PANEL, outline=C_LINE)
        self.items.append(sn["panel"])
        for key, label in (("battery", "Battery"), ("storage", "Storage"),
                           ("temp", "Temperature"), ("capture", "Capture")):
            sn[key] = {
                "label": self.add_text(label, 11, C_DIM, bold=True, anchor="w"),
                "value": self.add_text("--", 15, C_TEXT, bold=True, anchor="e"),
                "track": self.canvas.create_rectangle(0, 0, 0, 0, fill="#2a2a2e", outline=""),
                "fill": self.canvas.create_rectangle(0, 0, 0, 0, fill=C_ACCENT, outline=""),
                "sub": self.add_text("Waiting for the first reading...", 10, C_DIM, anchor="w"),
                "frac": 0.0, "base": label,
            }
            self.items += [sn[key]["track"], sn[key]["fill"]]
        # battery is drawn as a battery: outlined body + terminal nub
        self.canvas.itemconfigure(sn["battery"]["track"], fill="", outline=C_TEXT, width=2)
        sn["nub"] = self.canvas.create_rectangle(0, 0, 0, 0, fill=C_TEXT, outline="")
        self.items.append(sn["nub"])
        sn["updated"] = self.add_text("Checking the telescope...", 9, C_DIM, anchor="w", width=SIDE_W - 30)
        self._sensors = sn

        self.build_panel(ip)
        self._build_cam_full()

        def layout_sensors(w, h, top, bottom):
            x0, x1 = w - 20 - SIDE_W, w - 20
            self.canvas.coords(sn["panel"], x0, top, x1, bottom)
            ctop, cbottom = self.layout_panel(x0, top, x1, bottom)
            bh = (cbottom - ctop - 34) / 4
            for i, key in enumerate(("battery", "storage", "temp", "capture")):
                s_ = sn[key]
                y0 = ctop + 4 + i * bh
                self.canvas.coords(s_["label"], x0 + 16, y0 + 10)
                self.canvas.coords(s_["value"], x1 - 16, y0 + 10)
                bx0, bx1 = x0 + 16, x1 - 16
                by0, by1 = y0 + 26, y0 + 38
                if key == "battery":
                    bx1 -= 8
                    by0, by1 = y0 + 24, y0 + 40
                    self.canvas.coords(sn["nub"], bx1, by0 + 4, bx1 + 6, by1 - 4)
                s_["box"] = (bx0, by0, bx1, by1)
                self.canvas.coords(s_["track"], bx0, by0, bx1, by1)
                self.canvas.coords(s_["sub"], x0 + 16, y0 + 54)
                self.canvas.itemconfigure(s_["sub"], width=SIDE_W - 30)
                self._draw_bar(s_)
            self.canvas.coords(sn["updated"], x0 + 16, bottom - 18)

        def layout():
            w, h = self.size()
            self.canvas.coords(back_item, 70, 32)
            self.canvas.coords(title, 140, 32)
            self.canvas.coords(live, w - 70, 32)
            self.canvas.coords(sched_item, w - 200, 32)
            self.canvas.coords(gal_item, w - 320, 32)
            self.canvas.coords(dl_item, w - 460, 32)
            self.canvas.coords(pr_item, w - 590, 32)
            top, bottom = 64, h - 176
            vx1 = w - 20 - SIDE_W - 16
            self._video_area = (20, top, vx1, bottom)
            self.canvas.coords(frame_box, 20, top, vx1, bottom)
            self.canvas.coords(screen, 21, top + 1, vx1, bottom)
            self.canvas.coords(self.video_item, (20 + vx1) / 2, (top + bottom) / 2)
            self.canvas.coords(message, (20 + vx1) / 2, (top + bottom) / 2)
            self.canvas.itemconfigure(message, width=max(vx1 - 80, 200))
            self.canvas.coords(lock_main, (20 + vx1) / 2, bottom + 50)
            self.canvas.coords(lock_sub, (20 + vx1) / 2, bottom + 72)
            layout_sensors(w, h, top, h - 150)
            self._layout_live_overlay()
            y = h - 62
            gap = max(150, min(210, (w - 160) / 4))
            for i, b in enumerate((tele_btn, wide_btn, snap_btn, full_btn)):
                b.w = gap - 22
                b.place(w / 2 + (i - 1.5) * gap, y)
            self._layout_cam_full(w, h)
            self.last_frame_id = -1   # force redraw at new size

        self.layout = layout
        layout()
        self.switch_lens(self.lens)
        if ip in self.sensor_cache:
            self._render_sensors()
        if self.in_control(ip):
            self._on_status(ip, dict(self.control.state), time.time())
        else:
            self.poller = StatusPoller(ip, self.events)
            self.poller.start()
        self._tick(self._tick_gen)

    # ----- sensors

    def _draw_bar(self, s_):
        if "box" not in s_:
            return
        bx0, by0, bx1, by1 = s_["box"]
        inset = 3 if s_ is (self._sensors or {}).get("battery") else 0
        frac = max(0.0, min(1.0, s_["frac"]))
        x_end = bx0 + inset + (bx1 - bx0 - 2 * inset) * frac
        if frac <= 0:
            self.canvas.itemconfigure(s_["fill"], state="hidden")
        else:
            self.canvas.itemconfigure(s_["fill"], state="normal")
            self.canvas.coords(s_["fill"], bx0 + inset, by0 + inset, x_end, by1 - inset)

    def _set_sensor(self, key, value, sub, frac, color, label=None):
        s_ = self._sensors[key]
        self.canvas.itemconfigure(s_["value"], text=value)
        self.canvas.itemconfigure(s_["sub"], text=sub)
        self.canvas.itemconfigure(s_["label"], text=label or s_["base"])
        self.canvas.itemconfigure(s_["fill"], fill=color)
        s_["frac"] = frac
        self._draw_bar(s_)

    def _on_status(self, ip, result, when):
        entry = self.sensor_cache.setdefault(ip, {"data": {}, "time": None, "error": None, "progress": None})
        if isinstance(result, Exception):
            entry["error"] = result
        else:
            entry["error"] = None
            entry["data"] = result
            entry["time"] = when
            if result.get("progress") and self.in_control(ip):
                entry["progress"] = dict(result["progress"])     # already merged by the control connection
            elif result.get("progress"):
                entry["progress"] = dst.merge_progress(entry.get("progress"), result["progress"])
            elif not result.get("capturing"):
                entry["progress"] = None
        if self._sensors and self._sensors["ip"] == ip:
            self._render_sensors()
            self._render_status_bar()

    def _render_sensors(self):
        sn = self._sensors
        entry = self.sensor_cache.get(sn["ip"])
        if not entry:
            return
        d = entry["data"] or {}
        green, yellow, red, blue, grey = "#43e5c6", "#f2c14e", "#ff5c5c", C_ACCENT, "#55555c"

        # battery
        b = d.get("battery")
        if b is None:
            self._set_sensor("battery", "--", "Not reported yet", 0, grey)
        else:
            col = green if b > 50 else yellow if b > 20 else red
            self._set_sensor("battery", f"{b}%", "Charging" if d.get("charging") else "On battery", b / 100, col)

        # storage
        free, total = d.get("storage_free"), d.get("storage_total")
        if not total:
            self._set_sensor("storage", "--", "Not reported yet", 0, grey)
        else:
            used = max(0.0, min(1.0, 1 - free / total))
            col = blue if used < 0.75 else yellow if used < 0.9 else red
            free_txt = f"{free:.1f}" if free < 10 else f"{free:.0f}"
            self._set_sensor("storage", f"{free_txt} GB free",
                             f"of {total:.0f} GB   \u00b7   {used * 100:.0f}% used", used, col)

        # temperature
        tc = d.get("temp_c", d.get("sensor_temp_c"))
        if tc is None:
            self._set_sensor("temp", "--", "Not reported yet", 0, grey)
        else:
            tf = tc * 9 / 5 + 32
            col = blue if tc < 10 else green if tc < 40 else yellow if tc < 50 else red
            sub = f"{tc}\u00b0C"
            if "temp_c" in d and "sensor_temp_c" in d:
                sub += f"   \u00b7   camera sensor {d['sensor_temp_c']}\u00b0C"
            self._set_sensor("temp", f"{tf:.0f}\u00b0F", sub, (tc + 10) / 70, col)

        # capture
        p = entry.get("progress")
        if p:
            age = time.time() - p["at"]
            ago = f"   \u00b7   {int(age // 60)} min ago" if age > 120 else ""
            target = (p.get("target") or "").strip()
            label = "Capture" + (f"  \u00b7  {target[:20]}" if target else "")
            if p["total"] > 0:
                frac = p["current"] / p["total"]
                pan = dst.panel_text(p)
                self._set_sensor("capture", f"{frac * 100:.0f}%",
                                 f"{p['current']} / {p['total']} frames   \u00b7   {p['stacked']} stacked"
                                 f"{'   ' + chr(183) + '   ' + pan if pan else ''}{ago}",
                                 frac, yellow, label)
            else:
                self._set_sensor("capture", f"{p['current']} frames", f"{p['stacked']} stacked{ago}",
                                 1.0, "#3a3a40", label)
        elif d.get("capturing"):
            self._set_sensor("capture", "Capturing", "Frame count appears after the next frame", 1.0, "#3a3a40")
        elif entry["time"]:
            self._set_sensor("capture", "Idle", "Not capturing right now", 0, grey)
        self._render_sensor_age(force=True)

    def _render_sensor_age(self, force=False):
        sn = self._sensors
        if not sn:
            return
        now = time.time()
        if not force and now - sn["last_age_draw"] < 1:
            return
        sn["last_age_draw"] = now
        entry = self.sensor_cache.get(sn["ip"])
        if not entry:
            return
        err = entry.get("error")
        when = entry.get("time")
        ago = ""
        if when:
            secs = int(now - when)
            ago = f"{secs} s ago" if secs < 90 else f"{secs // 60} min ago"
        if self.in_control(sn["ip"]):
            text, col = "Live updates  \u00b7  Full Control is on", C_GOOD
        elif isinstance(err, ds.TelescopeBusy):
            text, col = "Paused: the DWARFLAB app is connected." + (f"  Last reading {ago}." if ago else ""), C_ACCENT_HOVER
        elif err and not when:
            text, col = f"No answer from the telescope yet  \u00b7  trying again every {STATUS_INTERVAL} s", C_ACCENT_HOVER
        elif err:
            text, col = f"{err}." + (f"  Last reading {ago}." if ago else ""), "#ff8a8a"
        else:
            text, col = f"Updated {ago}  \u00b7  checks every {STATUS_INTERVAL} s", C_DIM
        self.canvas.itemconfigure(sn["updated"], text=text, fill=col)

    # ----- schedule screen

    def show_schedule(self, ip):
        self.clear_screen()
        name = self.cameras.get(ip, "DWARF Telescope")
        self.root.title(f"{APP_NAME}  -  Schedule  -  {name} ({ip})")

        back_btn, back_item = self.add_button("\u2190  Back to Live View", lambda: self.show_viewer(ip), 12,
                                              padx=16, pady=6)
        title = self.add_text(f"Schedules   \u00b7   {name}", 18, C_TEXT, bold=True)
        refresh_btn, refresh_item = self.add_button("Refresh", lambda: fetch(), 12, kind="accent", padx=18, pady=6)
        new_btn, new_item = self.add_button("+ New Schedule", lambda: new_schedule(), 12, padx=16, pady=6)
        status = self.add_text("", 12, C_DIM)
        tip = self.add_text("Schedules run on the telescope by themselves. Creating, editing and deleting need "
                            "Full Control." if not self.in_control(ip) else
                            "Schedules run on the telescope by themselves, even after you close this program.",
                            11, C_DIM)

        def new_schedule():
            if self.in_control(ip):
                self.open_schedule_editor(ip, None, fetch)
            else:
                self.take_control(ip, then=lambda: self.show_schedule(ip))

        panel = tk.Frame(self.canvas, bg=C_PANEL, highlightthickness=1, highlightbackground=C_LINE)
        text = tk.Text(panel, bg=C_PANEL, fg=C_TEXT, relief="flat", bd=0, wrap="word", padx=24, pady=18,
                       font=(FONT, 12), cursor="arrow", highlightthickness=0, spacing1=2, spacing3=2)
        bar = tk.Scrollbar(panel, command=text.yview)
        text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        panel_item = self.canvas.create_window(0, 0, window=panel, anchor="nw")
        self.items.append(panel_item)
        self.widgets.append(panel)

        text.tag_configure("h1", font=(FONT, 16, "bold"), foreground=C_TEXT, spacing1=10)
        text.tag_configure("meta", font=(FONT, 11), foreground=C_DIM)
        text.tag_configure("target", font=(FONT, 13, "bold"), foreground=C_TEXT, lmargin1=24, lmargin2=24,
                           spacing1=8)
        text.tag_configure("detail", font=(FONT, 11), foreground=C_DIM, lmargin1=48, lmargin2=48)
        text.tag_configure("big", font=(FONT, 15), foreground=C_TEXT, justify="center", spacing1=40)
        text.tag_configure("rule", font=(FONT, 4), foreground=C_LINE)
        for kind, color in (("planned", "#8fb8ff"), ("active", "#ffd166"), ("done", "#43e5c6"),
                            ("expired", "#8a93a8"), ("failed", "#ff7070")):
            text.tag_configure(kind, font=(FONT, 12, "bold"), foreground=color)

        def show_message(msg):
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.insert("end", msg, "big")
            render_plans()
            text.configure(state="disabled")

        def render_plans():
            """Plans saved on this PC for this telescope that haven't been sent yet."""
            model = dc.model_key(name) if ("dwarf" in name.lower() or "draco" in name.lower()) and \
                "telescope" not in name.lower() else None
            waiting = [p for p in dp.load() if (model is None or p.get("model") == model)
                       and dp.state(p) in ("waiting", "ready", "missed")]
            if not waiting:
                return
            waiting.sort(key=lambda p: dp.first_start(p) or datetime.max)
            text.insert("end", "\n\n" + "\u2550" * 400 + "\n", "rule")
            text.insert("end", "Saved on this PC \u2013 waiting to be sent\n", "h1")
            text.insert("end", "Sent by themselves when Full Control connects, once within 12 hours of starting.\n",
                        "meta")
            for p in waiting:
                st = dp.state(p)
                head, line = dp.describe(p)
                text.insert("end", "\n" + p["name"] + "   ", "target")
                text.insert("end", {"waiting": "Waiting", "ready": "Ready to send", "missed": "Missed"}[st],
                            {"waiting": "planned", "ready": "active", "missed": "failed"}[st])
                self.plan_actions(text, p, ip, fetch)
                text.insert("end", "\n" + line + "\n", "detail")
                for i, t in enumerate(sorted(p["tasks"], key=lambda t: t["start"]), 1):
                    text.insert("end", f"{i}.  {t['name']}" + (f" ({t['common']})" if t.get("common") else "") +
                                f"   {dp.night_date(t['start']):%a} {fmt_clock(t['start'])} - "
                                f"{fmt_clock(t['end'])}   {t['frames']} x {t['exposure']} s\n", "detail")

        def render(schedules):
            text.configure(state="normal")
            text.delete("1.0", "end")
            if not schedules:
                text.insert("end", "No schedules are saved on this telescope.\n\n"
                                   "Click + New Schedule to plan a night of imaging.", "big")
            for n, sch in enumerate(ds.sort_schedules(schedules)):
                if n:
                    text.insert("end", "\n" + "\u2500" * 400 + "\n", "rule")
                label, kind = ds.SCHEDULE_STATE.get(sch["state"], ("Unknown", "planned"))
                text.insert("end", (sch["name"] or "Untitled schedule") + "\n", "h1")
                text.insert("end", label, kind)
                extra = [ds.format_window(sch["start"], sch["end"])]
                dur = ds.format_duration(sch["start"], sch["end"])
                if dur:
                    extra.append(dur)
                result = ds.SCHEDULE_RESULT.get(sch["result"], "")
                if result and sch["state"] in (3, 4):
                    extra.append(result)
                if sch["lock"]:
                    extra.append("locked")
                place = sch.get("params", {}).get("cityName")
                if place:
                    extra.append(str(place))
                text.insert("end", "     " + "   \u00b7   ".join(extra), "meta")
                self.schedule_actions(text, sch, ip, fetch)
                text.insert("end", "\n")
                if not sch["tasks"]:
                    text.insert("end", "No targets in this schedule.\n", "detail")
                for i, task in enumerate(sch["tasks"], 1):
                    t_title, t_details, (t_label, t_kind) = ds.describe_task(task)
                    text.insert("end", f"{i}.  {t_title}     ", "target")
                    text.insert("end", t_label + "\n", t_kind)
                    if t_details:
                        text.insert("end", t_details + "\n", "detail")
            render_plans()
            text.configure(state="disabled")
            count = len(schedules)
            self.canvas.itemconfigure(
                status, text=f"{count} schedule{'s' if count != 1 else ''} on the telescope   \u00b7   "
                             f"checked at {datetime.now().strftime('%I:%M %p').lstrip('0')}")

        def fetch():
            refresh_btn.configure(state="disabled")
            self.canvas.itemconfigure(status, text="Asking the telescope for its schedule...")
            show_message("Reading the schedule from the telescope...")

            def work():
                try:
                    result = self.control.get_schedules() if self.in_control(ip) else ds.fetch_schedules(ip)
                except (ds.ScheduleError, dc_errors) as e:
                    result = e
                except Exception as e:      # never let a surprise kill the window
                    result = ds.ScheduleError(f"Something unexpected went wrong: {e}")
                self.events.put(("schedule_done", (ip, result)))

            threading.Thread(target=work, daemon=True).start()

        def done(for_ip, result):
            if for_ip != ip or not refresh_btn.winfo_exists():
                return
            refresh_btn.configure(state="normal")
            if isinstance(result, Exception):
                show_message(str(result))
                self.canvas.itemconfigure(status, text="Couldn't read the schedule")
            else:
                render(result)

        def layout():
            w, h = self.size()
            self.canvas.coords(back_item, 110, 32)
            self.canvas.coords(title, w / 2, 32)
            self.canvas.coords(refresh_item, w - 70, 32)
            self.canvas.coords(new_item, w - 210, 32)
            self.canvas.coords(status, w / 2, 70)
            self.canvas.coords(panel_item, 30, 92)
            self.canvas.itemconfigure(panel_item, width=max(w - 60, 100), height=max(h - 92 - 76, 100))
            self.canvas.coords(tip, w / 2, h - 46)

        self.layout = layout
        self.on_schedule_done = done
        layout()
        fetch()

    def switch_lens(self, lens):
        self.lens = lens
        for key, btn in self._lens_buttons.items():
            btn.set_active(key == lens)
        self.stop_stream()
        self.reader = StreamReader(self.current_ip, lens)
        self.reader.start()
        self._start_pip()
        self.last_frame_id = -1
        self.canvas.itemconfigure(self.video_item, state="hidden")
        self._hide_tele_box()

    def stop_stream(self):
        if self.reader:
            self.reader.stop()
            self.reader = None
        pr = getattr(self, "_pip_reader", None)
        if pr:
            pr.stop()
            self._pip_reader = None

    def _tick(self, gen):
        if gen != self._tick_gen or not self.reader:
            return
        reader = self.reader
        v = self._viewer
        lens_name = LENSES[self.lens][0]
        self._render_sensor_age()
        self._update_lock_status()
        self._update_frame_clock()
        self._update_pip()
        self._update_live_controls()
        self._update_cam_icon()
        if int(time.time()) != getattr(self, "_bar_sec", 0):     # clock in the status bar, once a second
            self._bar_sec = int(time.time())
            self._render_status_bar()
        self.update_tracking_panel()
        if int(time.time()) != getattr(self, "_tl_sec", 0):      # timelapse clock, once a second
            self._tl_sec = int(time.time())
            if self.in_control(self.current_ip):
                self._show_timelapse_status()

        if reader.state in ("live", "reconnecting"):
            frame, fid = reader.latest()
            if frame is not None and fid != self.last_frame_id:
                self._draw_frame(frame)
                self.last_frame_id = fid
            self.canvas.itemconfigure(self.video_item, state="normal")
            self.canvas.itemconfigure(v["message"], text="")
            if reader.state == "live":
                self.canvas.itemconfigure(v["live"], text="● LIVE", fill=C_LIVE)
            else:
                self.canvas.itemconfigure(v["live"], text="Reconnecting...", fill=C_WARN_TXT)
        else:
            self.canvas.itemconfigure(self.video_item, state="hidden")
            self._hide_tele_box()
            if reader.state == "connecting":
                msg = f"Connecting to the {lens_name} camera..."
            else:
                msg = ("No live picture yet.\n\n"
                       "On your phone or tablet, open the DWARFLAB app and tap LIVE.\n"
                       "The picture will appear here by itself as soon as the telescope sends it.")
                if reader.failures >= 4:
                    msg += ("\n\nStill nothing? Check that the telescope and this computer are on the same Wi-Fi."
                            + "\nYou can also try the other lens with the buttons below.")
            self.canvas.itemconfigure(v["message"], text=msg)
            self.canvas.itemconfigure(v["live"], text="Waiting...", fill=C_DIM)
        self.root.after(30, self._tick, gen)

    def _telescope_state(self):
        """Latest known state: live from Full Control, otherwise from the Watch Only status checks."""
        if self.in_control(self.current_ip):
            return self.control.state
        entry = self.sensor_cache.get(self.current_ip) or {}
        st = dict(entry.get("data") or {})
        if entry.get("progress"):
            st["progress"] = entry["progress"]
        return st

    def _update_lock_status(self):
        L = getattr(self, "_lock", None)
        if not L:
            return
        st = self._telescope_state()
        p = st.get("progress")
        conn = getattr(self, "_connecting", None)
        tl = st.get("timelapse") or {}
        flash = getattr(self, "_photo_flash", None)
        if conn and conn.get("ip") == self.current_ip:
            main, sub = "CONNECTING TO THE TELESCOPE...", conn.get("step", "")
        elif flash and time.time() < flash["until"]:
            main, sub = "\u2713  PHOTO TAKEN", flash["text"]
        elif st.get("photo_busy"):
            main, sub = "\u25cf  TAKING PHOTO...", ""
        elif tl.get("running"):
            main, sub = "\u25cf  TIMELAPSE", self.timelapse_text(tl)
        elif st.get("capturing") and self._shoot_stalled(st, p):
            mins = int(self._shoot_stalled(st, p) // 60)
            main = "\u26a0  SHOOT STALLED"
            sub = (f"No new frames for {mins} min" + (f" ({p['current']} of {p['total']}, {p['stacked']} stacked)"
                                                       if p and p.get("total") else "") +
                   "  \u00b7  Stop and start the shoot again (stacked frames are kept)")
        elif st.get("capturing"):
            main = "\u25cf  SHOOTING"
            if p:
                target = (p.get("target") or st.get("tracking_target") or st.get("goto_target") or "").strip()
                count = f"{p['current']} of {p['total']}" if p.get("total") else f"{p['current']} frames"
                sub = "   \u00b7   ".join(x for x in (target, dst.panel_text(p).capitalize(), count,
                                                     f"{p['stacked']} stacked") if x)
            else:
                sub = (st.get("tracking_target") or st.get("goto_target") or "Waiting for the first frame...")
        elif st.get("tracking"):
            main = "\u25ce  LOCKED ON"
            sub = st.get("tracking_target") or st.get("goto_target") or ""
        else:
            main = sub = ""
        if L["shown"] != (main, sub):
            L["shown"] = (main, sub)
            self.canvas.itemconfigure(L["main"], text=main)
            self.canvas.itemconfigure(L["sub"], text=sub)
        if main:
            t = (math.sin(self._pulse_phase) + 1) / 2
            if main.startswith("CONNECTING"):
                self.canvas.itemconfigure(L["main"], fill=_blend("#5a4410", "#f2c14e", t))
            elif "PHOTO TAKEN" in main:
                self.canvas.itemconfigure(L["main"], fill=C_GOOD)
            elif "STALLED" in main:
                self.canvas.itemconfigure(L["main"], fill=_blend("#5a4410", "#f2c14e", t))
            else:
                self.canvas.itemconfigure(L["main"], fill=_blend("#6e1016", "#ff3b3b", t))

    def _shoot_stalled(self, st, p):
        """Seconds since the shoot last made progress, if that's far longer than a frame takes; else 0.
        Progress = the frame or stacked count going up, or (Full Control) the exposure countdown ticking."""
        ip = self.current_ip
        key = (p.get("current"), p.get("stacked"), p.get("target")) if p else None
        seen = self._progress_seen.get(ip) if hasattr(self, "_progress_seen") else None
        if not hasattr(self, "_progress_seen"):
            self._progress_seen = {}
        now = time.time()
        if seen is None or seen[0] != key:
            self._progress_seen[ip] = (key, now)
            return 0
        last = max(seen[1], st.get("exposing_at") or 0)
        exp = None
        try:
            exp = float(str((st.get("shoot") or {}).get("exposure") or "").split("/")[-1]) or None
        except ValueError:
            pass
        limit = max(dc.STALL_SECONDS, 2 * exp + 120) if exp else dc.STALL_SECONDS
        if p and p.get("panels"):
            limit += 300            # a mosaic moves, plate-solves and refocuses between panels
        idle = now - last
        return idle if idle > limit else 0

    # ----- live screen extras: picture-in-picture, frame clock, status bar (in the style of the DWARFLAB app)

    def _build_pip(self):
        """Small view of the other lens in the top-left corner; click it to swap. The square icon turns it on/off."""
        cv = self.canvas
        pp = {"photo": None, "fid": -1, "drawn": 0.0}
        pp["img"] = cv.create_image(0, 0, anchor="nw", state="hidden")
        pp["border"] = cv.create_rectangle(0, 0, 0, 0, outline="#8a8a92", width=1, state="hidden")
        pp["box"] = cv.create_rectangle(0, 0, 0, 0, outline=C_ACCENT_HOVER, width=2, state="hidden")
        pp["hint"] = cv.create_text(0, 0, text="", fill=C_DIM, font=(FONT, 8), anchor="nw", state="hidden")
        # toggle icon: a screen with a filled corner (picture-in-picture)
        pp["icon_bg"] = cv.create_rectangle(0, 0, 0, 0, fill="#000000", outline="")
        pp["icon"] = cv.create_rectangle(0, 0, 0, 0, outline=C_ACCENT, width=2)
        pp["icon_in"] = cv.create_rectangle(0, 0, 0, 0, fill=C_ACCENT, outline="")
        for k in ("img", "border", "box", "hint", "icon_bg", "icon", "icon_in"):
            self.items.append(pp[k])
        for k in ("img", "border", "box", "hint"):
            cv.tag_bind(pp[k], "<Button-1>", lambda e: self.switch_lens("wide" if self.lens == "tele" else "tele"))
        for k in ("icon_bg", "icon", "icon_in"):
            cv.tag_bind(pp[k], "<Button-1>", lambda e: self.toggle_pip())
        self._pip = pp

    def pip_on(self):
        return self.settings.get("pip", True)

    def toggle_pip(self):
        self.settings["pip"] = not self.pip_on()
        self.save()
        self._start_pip()
        self._layout_live_overlay()

    def _start_pip(self):
        pr = getattr(self, "_pip_reader", None)
        if pr:
            pr.stop()
            self._pip_reader = None
        pp = getattr(self, "_pip", None)
        if pp:
            pp["fid"] = -1
            for k in ("img", "border", "box", "hint"):
                self.canvas.itemconfigure(pp[k], state="hidden")
        if self.pip_on() and self.current_ip and pp:
            self._pip_reader = StreamReader(self.current_ip, "wide" if self.lens == "tele" else "tele")
            self._pip_reader.start()

    def _pip_rect(self):
        x0, y0, x1, y1 = self._video_area
        pw = max(140, min(360, (x1 - x0) * 0.27))
        return x0 + 46, y0 + 12, x0 + 46 + pw, y0 + 12 + pw * 9 / 16

    def _update_pip(self):
        pp, pr = getattr(self, "_pip", None), getattr(self, "_pip_reader", None)
        if self._cam_full or not pp or not pr or not getattr(self, "_video_area", None):
            return
        px0, py0, px1, py1 = self._pip_rect()
        if pr.state not in ("live", "reconnecting"):
            other = "Telephoto" if self.lens == "wide" else "Wide angle"
            self.canvas.itemconfigure(pp["border"], state="normal")
            self.canvas.itemconfigure(pp["hint"], state="normal", text=f"{other}: connecting...")
            self.canvas.itemconfigure(pp["img"], state="hidden")
            self.canvas.itemconfigure(pp["box"], state="hidden")
            return
        frame, fid = pr.latest()
        now = time.time()
        if frame is None or fid == pp["fid"] or now - pp["drawn"] < 0.2:      # at most 5 pictures a second
            return
        pp["fid"], pp["drawn"] = fid, now
        fh, fw = frame.shape[:2]
        pw, ph = int(px1 - px0), int(py1 - py0)
        scale = min(pw / fw, ph / fh)
        nw, nh = max(int(fw * scale), 1), max(int(fh * scale), 1)
        small = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
        pp["photo"] = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)))
        ix, iy = px0 + (pw - nw) / 2, py0 + (ph - nh) / 2
        cv = self.canvas
        cv.itemconfigure(pp["img"], image=pp["photo"], state="normal")
        cv.coords(pp["img"], ix, iy)
        cv.coords(pp["border"], ix - 1, iy - 1, ix + nw, iy + nh)
        cv.itemconfigure(pp["border"], state="normal")
        cv.itemconfigure(pp["hint"], state="hidden")
        if pr.lens == "wide":                    # where the telephoto is looking, inside the wide picture
            l, t, w, h = self._tele_box_frac(fw, fh)
            bx0, by0 = ix + l * nw, iy + t * nh
            cv.coords(pp["box"], bx0, by0, bx0 + max(w * nw, 6), by0 + max(h * nh, 4))
            cv.itemconfigure(pp["box"], state="normal")
        else:
            cv.itemconfigure(pp["box"], state="hidden")
        for k in ("img", "border", "box"):
            cv.tag_raise(pp[k])

    def _build_frame_clock(self, model_name):
        """Round picture of the telescope at the edge of the live view that fills from the bottom while a
        ring sweeps round, once per frame (exposure) - like the clock in the DWARFLAB app."""
        cv = self.canvas
        fc = {"model": model_name, "base": camera_picture(model_name), "key": None, "photo": None,
              "seen": {}, "shown": False}
        fc["disc"] = cv.create_oval(0, 0, 0, 0, fill="#0b0b0c", outline="", state="hidden")
        fc["img"] = cv.create_image(0, 0, anchor="center", state="hidden")
        fc["track"] = cv.create_oval(0, 0, 0, 0, outline="#2a2a2e", width=6, state="hidden")
        fc["arc"] = cv.create_arc(0, 0, 0, 0, start=90, extent=0, style="arc", outline=C_ACCENT_HOVER, width=6,
                                  state="hidden")
        fc["pill"] = cv.create_polygon(0, 0, 0, 0, smooth=True, fill=C_ACCENT, outline="", state="hidden")
        fc["text"] = cv.create_text(0, 0, text="", fill=C_ON_ACCENT, font=(FONT, 11, "bold"), state="hidden")
        fc["label"] = cv.create_text(0, 0, text="", fill=C_TEXT, font=(FONT, 9, "bold"), state="hidden")
        for k in ("disc", "img", "track", "arc", "pill", "text", "label"):
            self.items.append(fc[k])
        if fc["base"] is not None:
            size = FRAME_CLOCK_D - 16
            base = fc["base"].resize((size, size), Image.LANCZOS)
            mask = Image.new("L", (size, size), 0)
            from PIL import ImageDraw, ImageEnhance
            ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
            dim = ImageEnhance.Brightness(ImageEnhance.Color(base).enhance(0.15)).enhance(0.35)
            fc["bright"], fc["dim"], fc["mask"], fc["size"] = base, dim, mask, size
        self._fclock = fc

    def _frame_clock_state(self):
        """(fraction of the current frame done, seconds left, label, pill text, colour) or None to hide.
        Full Control: from the telescope's 'frame started' notice and the frame counts it pushes the moment a
        frame is done. Watch Only only reads the telescope every few seconds, so there the ring shows how far
        the whole shoot is instead."""
        st = self._telescope_state()
        p = st.get("progress")
        if not st.get("capturing"):
            return None
        fc = self._fclock
        now = time.time()
        stalled = self._shoot_stalled(st, p)
        cur = p.get("current") if p else None
        seen = fc["seen"].setdefault(self.current_ip, {"cur": None, "at": None, "gaps": []})
        if cur is not None and cur != seen["cur"]:
            if seen["cur"] is not None and cur > seen["cur"] and seen["at"]:
                seen["gaps"] = (seen["gaps"] + [(now - seen["at"]) / (cur - seen["cur"])])[-4:]
            seen["cur"], seen["at"] = cur, now
        count = (f"Frame {cur + 1} of {p['total']}" if p and p.get("total") and cur is not None and cur < p["total"]
                 else f"{cur} of {p['total']}" if p and p.get("total") else "")
        if stalled:
            return 0.0, None, count, "Stalled", "#f2c14e"
        if not self.in_control(self.current_ip):
            if p and p.get("total"):
                frac = min(1.0, p["current"] / p["total"])
                return frac, None, f"{p['stacked']} stacked", f"{p['current']}/{p['total']}", C_ACCENT
            return 0.0, None, "", "Shooting", C_ACCENT
        length = st.get("frame_len") or _parse_exposure((st.get("shoot") or {}).get("exposure"))
        if not length and seen["gaps"]:
            length = sorted(seen["gaps"])[len(seen["gaps"]) // 2]
        started = max(st.get("frame_started_at") or 0, seen["at"] or 0)
        if not length or not started:
            return 0.0, None, count, "Shooting", C_ACCENT
        el = now - started
        frac = min(1.0, max(0.0, el / length))
        left = max(0, length - el)
        pill = "Saving" if el > length + 3 else (f"{left:.0f} s" if length >= 2 else "")
        return frac, left, count, pill, C_ACCENT

    def _update_frame_clock(self):
        fc = getattr(self, "_fclock", None)
        if self._cam_full or not fc or not getattr(self, "_video_area", None):
            return
        cv = self.canvas
        res = self._frame_clock_state()
        keys = ("disc", "img", "track", "arc", "pill", "text", "label")
        if res is None:
            if fc["shown"]:
                for k in keys:
                    cv.itemconfigure(fc[k], state="hidden")
                fc["shown"] = False
            return
        frac, left, label, pill, colour = res
        cx, cy, r = fc["pos"]
        if not fc["shown"]:
            for k in keys:
                cv.itemconfigure(fc[k], state="normal" if (k != "img" or fc["base"] is not None) else "hidden")
            fc["shown"] = True
        for k in keys:
            cv.tag_raise(fc[k])
        cv.itemconfigure(fc["arc"], extent=-359.9 * frac if frac > 0 else 0,
                         state="normal" if frac > 0 else "hidden", outline=C_ACCENT_HOVER if colour == C_ACCENT else colour)
        cv.itemconfigure(fc["pill"], fill=colour, state="normal" if pill else "hidden")
        cv.itemconfigure(fc["text"], text=pill)
        cv.itemconfigure(fc["label"], text=label)
        if fc["base"] is not None:
            size = fc["size"]
            cut = int(round(size * (1 - frac)))
            if fc["key"] != cut:                 # the picture fills from the bottom up
                fc["key"] = cut
                img = fc["dim"].copy()
                if cut < size:
                    img.paste(fc["bright"].crop((0, cut, size, size)), (0, cut))
                    from PIL import ImageDraw
                    if 0 < cut < size - 1:
                        ImageDraw.Draw(img).line((0, cut, size, cut), fill=(182, 166, 255), width=1)
                rgba = img.convert("RGBA")
                rgba.putalpha(fc["mask"])
                fc["photo"] = ImageTk.PhotoImage(rgba)
                cv.itemconfigure(fc["img"], image=fc["photo"])

    # ----- camera full screen: the picture and the bar under it, nothing else

    def _build_cam_full(self):
        cv = self.canvas
        cf = {"curtain": cv.create_rectangle(0, 0, 0, 0, fill="#000000", outline="", state="hidden"), "shown": None}
        try:
            cf["imgs"] = [ImageTk.PhotoImage(sprites.expand_button(s)) for s in (False, True)]
        except Exception:
            cf["imgs"] = ["", ""]
        cf["icon"] = cv.create_image(0, 0, image=cf["imgs"][0], anchor="ne")
        cv.tag_bind(cf["icon"], "<Button-1>", lambda e: self.set_cam_full(not self._cam_full))
        self.items += [cf["curtain"], cf["icon"]]
        self._cf = cf

    def set_cam_full(self, on):
        on = bool(on)
        if on == self._cam_full:
            return
        if on:
            self._full_before = self.fullscreen
        self._cam_full = on
        self.set_fullscreen(True if on else self._full_before)
        cv, v = self.canvas, self._viewer
        if not on:                      # put the picture back under everything that is drawn on it
            cv.itemconfigure(self._cf["curtain"], state="hidden")
            cv.tag_lower(v["message"], self._tele_box["rect"])
            cv.tag_lower(self.video_item, v["box"])
            cv.tag_lower(v["screen"], self.video_item)
        self.layout()

    def _layout_cam_full(self, w, h):
        """Last step of the live screen's layout. In camera full screen a black curtain covers the rest of the
        screen, the picture and its bar go on top of it, and the ordinary buttons (always drawn over a
        canvas) move out of sight; the next ordinary layout puts them back."""
        cv, cf, v = self.canvas, self._cf, self._viewer
        if self._cam_full:
            x0, y0, x1, y1 = self._video_area = (8, 0, w - 8, h - 42)
            for item in cv.find_all():
                if cv.type(item) == "window":
                    cv.coords(item, -9000, -9000)
            cv.coords(cf["curtain"], 0, 0, w, h)
            cv.itemconfigure(cf["curtain"], state="normal")
            cv.coords(v["screen"], x0, y0, x1, y1)
            cv.coords(self.video_item, (x0 + x1) / 2, (y0 + y1) / 2)
            cv.coords(v["message"], (x0 + x1) / 2, (y0 + y1) / 2)
            for item in (cf["curtain"], v["screen"], self.video_item, v["message"]):
                cv.tag_raise(item)
            self._hide_tele_box()
            self._render_status_bar()
        cv.coords(cf["icon"], self._video_area[2] - 8, self._video_area[1] + 8)
        cv.itemconfigure(cf["icon"], image=cf["imgs"][1 if self._cam_full else 0])
        cv.tag_raise(cf["icon"])
        cf["shown"] = None
        self._update_cam_icon()

    def _update_cam_icon(self):
        """In camera full screen the button hides until the mouse moves."""
        cf = getattr(self, "_cf", None)
        if not cf:
            return
        moved = (getattr(self, "_lc", None) or {}).get("moved", 0)
        show = not self._cam_full or time.time() - moved < 4
        if show != cf["shown"]:
            cf["shown"] = show
            self.canvas.itemconfigure(cf["icon"], state="normal" if show else "hidden")

    def _build_status_bar(self):
        """One line under the live view, like the DWARFLAB app, on a rounded bar: the shoot's settings on
        the left; temperature, battery, storage and the time on the right, each with a small drawn icon."""
        cv = self.canvas
        sb = {"imgs": {}}
        sb["strip"] = cv.create_image(0, 0, anchor="w")
        for k in ("exp", "gain"):
            sb[k + "_ic"] = cv.create_image(0, 0, anchor="w", state="hidden")
            sb[k + "_txt"] = self.add_text("", 11, C_TEXT, bold=True, anchor="w")
            self.items.append(sb[k + "_ic"])
        sb["settings"] = self.add_text("", 11, C_TEXT, bold=True, anchor="w")       # filter and target
        sb["mount_txt"] = self.add_text("", 11, C_TEXT, bold=True, anchor="e")
        for k in ("temp", "batt", "store", "clock"):
            sb[k + "_ic"] = cv.create_image(0, 0, anchor="e")
            sb[k + "_txt"] = self.add_text("", 11, C_TEXT, bold=True, anchor="e")
        self.items += [sb["strip"]] + [sb[k + "_ic"] for k in ("temp", "batt", "store", "clock")]
        self._sbar = sb

    def _sbar_img(self, key, make):
        imgs = self._sbar["imgs"]
        if key not in imgs:
            try:
                imgs[key] = ImageTk.PhotoImage(make())
            except Exception:
                imgs[key] = ""
            if len(imgs) > 60:
                for k in list(imgs)[:20]:
                    imgs.pop(k, None)
        return imgs[key]

    def _text_w(self, item, fallback):
        try:
            b = self.canvas.bbox(item)
            return (b[2] - b[0]) if b else fallback
        except Exception:
            return fallback

    def _reported_settings(self, p):
        """(exposure, gain, filter) of a shoot started elsewhere (phone app or a schedule). Exposure and gain
        are what the telescope says it is using, not what was planned; anything it doesn't send is ''."""
        p, exp = p or {}, ""
        if p.get("exp_index") is not None:
            tables = dc.PHOTO_EXPOSURES + dc.EXPOSURES + dc.EXPOSURES_MINI_EXTRA + list(
                dc.exposures_for(dc.model_key(self.cameras.get(self.current_ip))))
            name = {i: n for n, i in tables}.get(p["exp_index"])
            exp = f"{name} s" if name else ""
        return exp, "" if p.get("gain") is None else str(p["gain"]), p.get("filter") or ""

    def _render_status_bar(self):
        sb = getattr(self, "_sbar", None)
        if not sb or not getattr(self, "_video_area", None):
            return
        cv = self.canvas
        entry = self.sensor_cache.get(self.current_ip) or {}
        d = entry.get("data") or {}
        st = self._telescope_state()
        green, yellow, red = "#43e5c6", "#f2c14e", "#ff5c5c"
        # left: settings of the shoot (from this app if it started it, else as the telescope reports them)
        shoot = st.get("shoot") if self.in_control(self.current_ip) and st.get("capturing") else None
        if shoot:
            exp, gain, filt = f"{shoot['exposure']} s", str(shoot.get("gain", "--")), shoot.get("filter") or ""
        else:
            exp, gain, filt = self._reported_settings(st.get("progress")) if st.get("capturing") else ("", "", "")
        filt = ds.filter_text(filt)
        target = (st.get("progress") or {}).get("target") or st.get("tracking_target") if st.get("capturing") else ""
        target = (target or "").strip()
        for k, text, make in (("exp", exp, sprites.icon_aperture), ("gain", gain, sprites.icon_bulb)):
            cv.itemconfigure(sb[k + "_txt"], text=text)
            cv.itemconfigure(sb[k + "_ic"], image=self._sbar_img(k, lambda: make(C_TEXT)),
                             state="normal" if text else "hidden")
        cv.itemconfigure(sb["mount_txt"], text=st.get("mount") or "")
        # right side
        tc = d.get("temp_c", d.get("sensor_temp_c"))
        tcol = C_TEXT if tc is None or tc < 45 else yellow
        cv.itemconfigure(sb["temp_txt"], text=f"{tc * 9 / 5 + 32:.0f}\u00b0F" if tc is not None else "--\u00b0F",
                         fill=tcol)
        b = d.get("battery")
        bcol = C_TEXT if b is None else green if d.get("charging") else C_TEXT if b > 20 else red
        cv.itemconfigure(sb["batt_txt"], text=f"{b}%" if b is not None else "--", fill=bcol)
        free = d.get("storage_free")
        scol = C_TEXT if free is None or free > 2 else red
        cv.itemconfigure(sb["store_txt"], text=(f"{free:.1f}GB" if free < 10 else f"{free:.0f}GB")
                         if free is not None else "--", fill=scol)
        cv.itemconfigure(sb["clock_txt"], text=datetime.now().strftime("%I:%M %p").lstrip("0"))
        frac = round(max(0.0, min(1.0, (b or 0) / 100)) * 10) / 10
        icons = {"temp": ("t", tcol, lambda: sprites.icon_thermo(tcol)),
                 "batt": (f"b{frac}{bcol}{bool(d.get('charging'))}", bcol,
                          lambda: sprites.icon_battery(frac, bcol, bool(d.get("charging")))),
                 "store": ("s" + scol, scol, lambda: sprites.icon_sd(scol)),
                 "clock": ("c", C_TEXT, lambda: sprites.icon_clock(C_DIM))}
        for k, (key, col, make) in icons.items():
            cv.itemconfigure(sb[k + "_ic"], image=self._sbar_img(key + col, make))
        # place right to left (widths change with the numbers)
        x0, _, x1, bottom = self._video_area
        y = bottom + 20
        if sb.get("strip_w") != int(x1 - x0):
            sb["strip_w"] = int(x1 - x0)
            sb["strip_img"] = self._sbar_img(f"strip{sb['strip_w']}", lambda: sprites.info_strip(sb["strip_w"], 30))
            cv.itemconfigure(sb["strip"], image=sb["strip_img"])
        cv.coords(sb["strip"], x0, y)
        words = lambda t: "    ".join(s for s in (filt, t) if s)
        cv.itemconfigure(sb["settings"], text=words(target))
        for gap in (18, 9):                      # closer together if the bar is too short for it all
            x = x1 - 16
            for k, fallback in (("clock", 64), ("store", 44), ("batt", 36), ("temp", 40)):
                cv.coords(sb[k + "_txt"], x, y)
                x -= self._text_w(sb[k + "_txt"], fallback) + 6
                cv.coords(sb[k + "_ic"], x, y)
                x -= {"clock": 18, "store": 14, "batt": 26, "temp": 12}[k] + gap
            cv.coords(sb["mount_txt"], x, y)
            right = x - (self._text_w(sb["mount_txt"], 50) + gap if st.get("mount") else 0)
            x = x0 + 16
            for k, text, iw in (("exp", exp, 18), ("gain", gain, 14)):
                if text:
                    cv.coords(sb[k + "_ic"], x, y)
                    cv.coords(sb[k + "_txt"], x + iw + 5, y)
                    x += iw + 5 + self._text_w(sb[k + "_txt"], 36) + gap
            cv.coords(sb["settings"], x, y)
            if x + self._text_w(sb["settings"], 150) <= right:
                break
        else:                                    # still too long: shorten the target's name
            for n in range(len(target) - 1, -1, -1):
                cv.itemconfigure(sb["settings"], text=words(target[:n].rstrip() + "\u2026" if n else ""))
                if x + self._text_w(sb["settings"], 150) <= right:
                    break
        cv.tag_raise(sb["strip"])
        for k in ("exp_txt", "exp_ic", "gain_txt", "gain_ic", "mount_txt", "settings", "temp_txt", "temp_ic", "batt_txt", "batt_ic", "store_txt", "store_ic", "clock_txt",
                  "clock_ic"):
            cv.tag_raise(sb[k])

    def _layout_live_overlay(self):
        if not getattr(self, "_video_area", None):
            return
        x0, y0, x1, y1 = self._video_area
        cv = self.canvas
        pp = getattr(self, "_pip", None)
        if pp:
            for k in ("icon_bg", "icon", "icon_in"):
                cv.tag_raise(pp[k])
            cv.coords(pp["icon_bg"], x0 + 6, y0 + 10, x0 + 38, y0 + 36)
            cv.coords(pp["icon"], x0 + 10, y0 + 14, x0 + 34, y0 + 32)
            cv.coords(pp["icon_in"], x0 + 12, y0 + 16, x0 + 22, y0 + 23)
            cv.itemconfigure(pp["icon_in"], state="normal" if self.pip_on() else "hidden")
            px0, py0, px1, py1 = self._pip_rect()
            cv.coords(pp["hint"], px0 + 6, py0 + 6)
            cv.coords(pp["border"], px0, py0, px1, py1)
            pp["fid"] = -1
        fc = getattr(self, "_fclock", None)
        if fc:
            r = FRAME_CLOCK_D / 2
            cx, cy = x1 - 22 - r, y1 - 30 - r
            fc["pos"] = (cx, cy, r)
            cv.coords(fc["disc"], cx - r, cy - r, cx + r, cy + r)
            cv.coords(fc["track"], cx - r + 3, cy - r + 3, cx + r - 3, cy + r - 3)
            cv.coords(fc["arc"], cx - r + 3, cy - r + 3, cx + r - 3, cy + r - 3)
            cv.coords(fc["img"], cx, cy)
            pw, ph = 70, 24
            cv.coords(fc["pill"], *_round_points(cx - pw / 2, cy + r - ph / 2 + 2, cx + pw / 2, cy + r + ph / 2 + 2, 11))
            cv.coords(fc["text"], cx, cy + r + 2)
            cv.coords(fc["label"], cx, cy - r - 12)
        self._render_status_bar()
        self._layout_live_controls()

    def flash_photo(self, text):
        """Brief white flash around the live picture, then PHOTO TAKEN under it for a few seconds."""
        self._photo_flash = {"until": time.time() + 5, "text": text}
        v = getattr(self, "_viewer", None)
        if v:
            box = v["box"]
            self.canvas.itemconfigure(box, outline="#ffffff", width=6)
            self.canvas.tag_raise(box)
            self.root.after(180, lambda: self.canvas.itemconfigure(box, outline="#c9d6ff", width=4))
            self.root.after(380, lambda: self.canvas.itemconfigure(box, outline="#1c1c20", width=1))
        self._update_lock_status()

    def _draw_frame(self, frame):
        x0, y0, x1, y1 = self._video_area
        aw, ah = max(x1 - x0 - 2, 10), max(y1 - y0 - 2, 10)
        fh, fw = frame.shape[:2]
        scale = min(aw / fw, ah / fh)
        nw, nh = max(int(fw * scale), 1), max(int(fh * scale), 1)
        interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
        small = cv2.resize(frame, (nw, nh), interpolation=interp)
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        self.video_photo = ImageTk.PhotoImage(Image.fromarray(rgb))
        self.canvas.itemconfigure(self.video_item, image=self.video_photo)
        self._place_tele_box(fw, fh, nw, nh)

    def _tele_box_frac(self, fw, fh):
        """(left, top, width, height) of the telephoto's view as fractions of the wide picture.
        Uses the telescope's own matching box when it sends one (notice 15200), otherwise the
        centred box from the two lenses' fields of view."""
        st = self.control.state if self.in_control(self.current_ip) else {}
        m = st.get("tele_box")
        if m:
            x, y, w, h = m
            ref_w, ref_h = (fw, fh) if x + w <= fw and y + h <= fh else (1920, 1080)
            if 0 < w <= ref_w and 0 < h <= ref_h and x + w <= ref_w and y + h <= ref_h:
                return x / ref_w, y / ref_h, w / ref_w, h / ref_h
        model = self.cameras.get(self.current_ip, "")
        fx, fy = TELE_IN_WIDE.get(model, TELE_IN_WIDE["DWARF 3"])
        return (1 - fx) / 2, (1 - fy) / 2, fx, fy

    def _place_tele_box(self, fw, fh, nw, nh):
        tb = getattr(self, "_tele_box", None)
        if not tb:
            return
        if self.lens != "wide" or self._cam_full:
            self._hide_tele_box()
            return
        cx, cy = self.canvas.coords(self.video_item)[:2]
        left, top = cx - nw / 2, cy - nh / 2
        l, t, w, h = self._tele_box_frac(fw, fh)
        x0, y0 = left + l * nw, top + t * nh
        x1, y1 = x0 + max(w * nw, 6), y0 + max(h * nh, 4)
        self.canvas.coords(tb["rect"], x0, y0, x1, y1)
        self.canvas.coords(tb["label"], (x0 + x1) / 2, y0 - 3)
        for item in tb.values():
            self.canvas.itemconfigure(item, state="normal")
            self.canvas.tag_raise(item)

    def _hide_tele_box(self):
        for item in (getattr(self, "_tele_box", None) or {}).values():
            self.canvas.itemconfigure(item, state="hidden")

    def save_picture(self):
        if not self.reader:
            return
        frame, _ = self.reader.latest()
        if frame is None or self.reader.state != "live":
            self.toast("Nothing to save yet - wait for the live picture first.")
            return
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path = pictures_folder() / f"DWARF_{self.lens}_{stamp}.png"
        ok, data = cv2.imencode(".png", frame)
        if ok:
            path.write_bytes(data.tobytes())
            self.toast(f"Saved to Pictures > Deep Sky Dwarf > {path.name}")
        else:
            self.toast("Sorry, the picture could not be saved.")

    def set_fullscreen(self, on):
        self.fullscreen = bool(on)
        self.root.attributes("-fullscreen", self.fullscreen)
        b = getattr(self, "_full_btn", None)
        if b is not None and b in self.round_buttons:
            b.set_text("Exit Full Screen" if self.fullscreen else "Full Screen")
            b.set_active(self.fullscreen)

    def quit(self):
        if self.settings.get("close_stellarium", True) and os.name == "nt":
            try:
                if da.stellarium_process_running():
                    da.close_stellarium(log=lambda m: dc_log().write(m))
            except Exception:
                pass
        self.stop_stream()
        if self.control:
            try:
                self.control.close()
            except Exception:
                pass
        self.root.destroy()


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    root.withdraw()                     # main window stays hidden during the start-up pause
    show_startup_screen(root, SPLASH_SECONDS, lambda: (root.deiconify(), style_window(root), App(root)))
    root.mainloop()


def show_startup_screen(root, seconds, then):
    """Brief splash screen: logo, name and version, then the main window opens."""
    w, h = 520, 300
    sp = tk.Toplevel(root)
    sp.overrideredirect(True)           # no title bar: a splash screen
    sp.configure(bg="black")
    x = (sp.winfo_screenwidth() - w) // 2
    y = (sp.winfo_screenheight() - h) // 2
    sp.geometry(f"{w}x{h}+{x}+{y}")
    try:
        sp.iconbitmap(resource_path("app_icon.ico"))
    except Exception:
        pass
    cv = tk.Canvas(sp, width=w, height=h, highlightthickness=1, highlightbackground=C_LINE, bd=0, bg="#121214")
    cv.pack(fill="both", expand=True)
    keep = []
    try:
        bg = ImageTk.PhotoImage(make_space_background(w, h))
        keep.append(bg)
        cv.create_image(0, 0, anchor="nw", image=bg)
    except Exception:
        pass
    try:
        logo = Image.open(resource_path("logo.png")).convert("RGBA")
        logo.thumbnail((240, 120), Image.LANCZOS)
        lp = ImageTk.PhotoImage(logo)
        keep.append(lp)
        cv.create_image(w / 2, 82, image=lp)
    except Exception:
        pass
    cv.create_text(w / 2, 168, text=APP_NAME, fill=C_TEXT, font=(FONT, 22, "bold"))
    cv.create_text(w / 2, 200, text=f"Version {APP_VERSION}", fill=C_DIM, font=(FONT, 10))
    x0, x1, yb = 120, w - 120, 236
    cv.create_rectangle(x0, yb, x1, yb + 4, fill="#2a2a2e", outline="")
    bar = cv.create_rectangle(x0, yb, x0, yb + 4, fill=C_ACCENT, outline="")
    cv.create_text(w / 2, h - 18, text=COPYRIGHT, fill=C_DIM, font=(FONT, 8))
    sp._keep = keep
    start = time.time()

    def tick():
        elapsed = time.time() - start
        left = max(0.0, seconds - elapsed)
        cv.coords(bar, x0, yb, x0 + (x1 - x0) * min(1.0, elapsed / max(seconds, 0.1)), yb + 4)
        if left <= 0:
            sp.destroy()
            then()
        else:
            root.after(40, tick)
    tick()


if __name__ == "__main__":
    main()
