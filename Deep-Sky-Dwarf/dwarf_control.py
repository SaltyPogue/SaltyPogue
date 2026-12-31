"""
Full Control engine for DWARF 3 / DWARF mini.

Holds ONE persistent connection (ws://<ip>:9900). While it is open the telescope refuses other
controllers (the DWARFLAB app gets "device occupied"), which is what "Full Control" means.

Standalone: only the Python standard library. Message layouts and command numbers are protocol
facts documented by the community (dwarf_python_api, dwarflab-sdk); no code from them is used.
"""

import json
import os
import socket
import struct
import threading
import time
import uuid
from collections import deque
from datetime import datetime

import dwarf_errors
from dwarf_schedule import (_WebSocket, _Closed, _parse, _int, _str, _varint, _field_varint, _field_bytes,
                            decode_packet, decode_all_schedules, ScheduleError, TelescopeBusy, CLIENT_ID,
                            CONTROL_PORT)
import dwarf_status as dst

# ---------------------------------------------------------------- protobuf field encoders

def f_int(n, v):
    return _field_varint(n, int(v)) if v else b""


def f_double(n, v):
    return _varint((n << 3) | 1) + struct.pack("<d", float(v))


def f_str(n, s):
    return _field_bytes(n, s)


def f_bool(n, b):
    return _field_varint(n, 1) if b else b""


def f_msg(n, body):
    return _varint((n << 3) | 2) + _varint(len(body)) + body


# The DWARFLAB app introduces itself with one of these ids (DAF2 for DWARF II / 3, DAF4 for the mini).
CLIENT_IDS = (CLIENT_ID, "0000DAF4-0000-1000-8000-00805F9B34FB")
GOOD_CLIENT_ID = {}                     # ip -> the id a telescope last answered to


def packet(module, cmd, data=b"", client_id=CLIENT_ID):
    return (f_int(1, 1) + f_int(2, 20) + f_int(3, 4) + f_int(4, module) + f_int(5, cmd) + f_int(6, 0) +
            (f_msg(7, data) if data else b"") + f_str(8, client_id))


# ---------------------------------------------------------------- tables (per model)

# exposure name -> index (astro-relevant values; same on DWARF 3 and mini, mini adds 180 s)
EXPOSURES = [("1", 120), ("2", 129), ("4", 138), ("5", 141), ("8", 147), ("10", 150), ("13", 153),
             ("15", 156), ("30", 159), ("45", 160), ("60", 162), ("90", 163), ("120", 165)]
EXPOSURES_MINI_EXTRA = [("180", 168)]
GAINS = list(range(40, 241, 10))           # astro gain range (displayed value)
FILTERS = [("Astro Filter", 1, "Astro (broadband)"), ("Duo-Band Filter", 2, "Duo-Band (HO)")]
# DWARF 3 also has a VIS (daylight) filter in slot 0. The mini's slot 0 is its Dark filter, which the
# official app only uses inside "Take Dark", so it isn't offered here.
FILTERS_DWARF3 = [("VIS Filter", 0, "VIS (daylight)")] + FILTERS


# Models: what the telescope calls itself in its messages (device_id) -> our short key and display name.
# 1 DWARF II, 2 DWARF 3, 4 DWARF mini (field-confirmed). The Draco is newer than any published table, so any
# other number is taken as a Draco; the name from its web server (deviceInfo) confirms it when it answers.
DEVICE_MODELS = {1: "dwarf3", 2: "dwarf3", 4: "mini"}
MODEL_NAMES = {"dwarf3": "DWARF 3", "mini": "DWARF mini", "draco": "Draco"}


def model_key(name):
    """'DWARF mini' / 'DWARF 3' / 'Draco' (any spelling) -> 'mini' / 'dwarf3' / 'draco'."""
    n = str(name or "").lower()
    return "draco" if "draco" in n else "mini" if "mini" in n else "dwarf3"


# Exposure / gain / filter lists the telescope itself reports (web server, port 8082), per model, kept between
# runs. Used before the built-in tables, so a new model (Draco: up to 300 s) or a firmware update needs no
# code change.
LIVE_TABLES = {}


def _tables_path():
    folder = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "DWARF Live Viewer")
    return os.path.join(folder, "telescope_tables.json")


def _load_tables():
    try:
        with open(_tables_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        for k, v in data.items():
            LIVE_TABLES[k] = {"exposures": [tuple(x) for x in v.get("exposures") or []],
                              "gains": list(v.get("gains") or []),
                              "filters": [tuple(x) for x in v.get("filters") or []]}
    except (OSError, ValueError, AttributeError):
        pass


def _save_tables():
    try:
        os.makedirs(os.path.dirname(_tables_path()), exist_ok=True)
        with open(_tables_path(), "w", encoding="utf-8") as fh:
            json.dump(LIVE_TABLES, fh, indent=1)
    except OSError:
        pass


_load_tables()


def parse_param_tables(payload):
    """The telephoto's astro settings from POST /shootingMode/getParamAndSetting {"modeId": 2}:
    {"exposures": [(name, index)], "gains": [int], "filters": [(name, index, label)]} - only what was found."""
    data = (payload or {}).get("data") if isinstance(payload, dict) else None
    out = {}
    for cam in (data or {}).get("cameraParams") or []:
        if cam.get("cameraId") not in (0, None):
            continue
        sp = cam.get("specialParams") or {}
        exps = []
        for v in ((sp.get("exp") or {}).get("values") or []):
            name = str(v.get("name", "")).strip().rstrip("s\"").strip()
            try:
                secs = float(name.split("/")[0]) / float(name.split("/")[1]) if "/" in name else float(name)
            except (ValueError, ZeroDivisionError):
                continue
            if secs >= 1 and isinstance(v.get("value"), int):
                exps.append((name if "." not in name else name.rstrip("0").rstrip("."), v["value"]))
        if exps:
            out["exposures"] = exps
        g = sp.get("gain") or {}
        gains = [v.get("value") for v in (g.get("values") or []) if isinstance(v.get("value"), int)]
        if not gains and isinstance(g.get("minValue"), int) and isinstance(g.get("maxValue"), int):
            step = g.get("step") or 10
            gains = list(range(g["minValue"], g["maxValue"] + 1, step))
        if gains:
            out["gains"] = [x for x in gains if x >= 0]
        for gp in cam.get("generalParams") or []:
            nm = str(gp.get("name", "")).lower()
            vals = gp.get("values") or []
            if ("filter" in nm or "ircut" in nm) and vals:
                fl = []
                for v in vals:
                    label = str(v.get("name", "")).strip()
                    if not label or "dark" in label.lower() or not isinstance(v.get("value"), int):
                        continue
                    fl.append((label if "filter" in label.lower() else label + " Filter", v["value"], label))
                if fl:
                    out["filters"] = fl
    return out


def filters_for(model):
    live = (LIVE_TABLES.get(model) or {}).get("filters")
    if live:
        return [(n, i, "Duo-Band (HO)" if label.lower().startswith("duo") else label) for n, i, label in live]
    return FILTERS_DWARF3 if model == "dwarf3" else FILTERS


def gains_for(model):
    return (LIVE_TABLES.get(model) or {}).get("gains") or GAINS


# General (photo) mode, telephoto. Exposure = index in the DWARF exposure table, gain = shown value.
PHOTO_EXPOSURES = [("1/10000", 0), ("1/8000", 3), ("1/6400", 6), ("1/5000", 9), ("1/4000", 12), ("1/3200", 15),
                   ("1/2500", 18), ("1/2000", 21), ("1/1600", 24), ("1/1250", 27), ("1/1000", 30), ("1/800", 33),
                   ("1/640", 36), ("1/500", 39), ("1/400", 42), ("1/320", 45), ("1/250", 48), ("1/200", 51),
                   ("1/160", 54), ("1/125", 57), ("1/100", 60), ("1/80", 63), ("1/60", 66), ("1/50", 69),
                   ("1/40", 72), ("1/30", 75), ("1/25", 78), ("1/20", 81), ("1/15", 84), ("1/13", 87), ("1/10", 90),
                   ("1/8", 93), ("1/6", 96), ("1/5", 99), ("1/4", 102), ("1/3", 105), ("0.4", 108), ("0.5", 111),
                   ("0.6", 114), ("0.8", 117), ("1", 120), ("1.3", 123), ("1.6", 126), ("2", 129), ("2.5", 132),
                   ("3.2", 135), ("4", 138), ("5", 141), ("6", 144), ("8", 147), ("10", 150), ("13", 153), ("15", 156)]
PHOTO_GAINS = list(range(0, 241, 10))
TIMELAPSE_INTERVALS = [1, 2, 3, 4, 5, 8, 10, 15, 20, 25, 30, 60]                  # seconds between shots
TIMELAPSE_TOTALS = [0, 2, 5, 8, 10, 20, 30, 40, 50, 60, 120, 180, 240, 300]      # minutes (0 = until stopped)
PLANETS = [("Moon", 8), ("Mercury", 1), ("Venus", 2), ("Mars", 3), ("Jupiter", 4), ("Saturn", 5),
           ("Uranus", 6), ("Neptune", 7)]


def exposures_for(model):
    live = (LIVE_TABLES.get(model) or {}).get("exposures")
    if live:
        return live
    # the Draco goes to 300 s; until it has told us its own list, offer what's known to work (to 180 s)
    return EXPOSURES + (EXPOSURES_MINI_EXTRA if model in ("mini", "draco") else [])


def gain_index(gain):
    """Index in the OLD (DWARF II) gain table: 0->0, 10->3, ... 60->18. Only the older dark-frame commands
    use it. Schedules and the live gain setting take the gain value itself (60 means 60)."""
    return int(gain) // 10 * 3


# parameter ids (astro mode, tele camera)
P_ASTRO_EXPOSURE = 0x0201000000000001
P_ASTRO_GAIN = 0x0201000000000002
P_ASTRO_IR_FILTER = 0x020100000000000D
P_ASTRO_STACK_COUNT = 0x0202000000000010
P_ASTRO_MOSAIC_COUNT = 0x0202000000000011      # frames per mosaic panel (stackCount + 1, field-confirmed)
MOSAIC_SCALES = [100, 110, 120, 130, 140, 150, 160, 170, 180]   # 1.0x - 1.8x of one telephoto frame per side
# general (photo) mode - from network captures of the official app (dwarf_python_api, MIGRATION_V3.md)
P_PHOTO_EXPOSURE = 0x0101000000000001     # tele; mode 0 = auto, 1 = manual
P_PHOTO_GAIN = 0x0101000000000002
P_TIMELAPSE_INTERVAL = 0x0102F00000000019  # seconds
P_TIMELAPSE_TOTAL = 0x0102F0000000001A     # seconds, 0 = until stopped
MODE_DEEP_SKY, MODE_GENERAL = 2, 1
STALL_SECONDS = 240        # no new frame / exposure countdown for this long = the shoot isn't running
TECH_STACKING, TECH_PHOTO, TECH_TIMELAPSE = 2, 1, 5

# commands: (module, cmd)
C = {
    "set_time": (4, 13000), "set_tz": (4, 13001), "set_location": (4, 13010),
    "preview_quality": (1, 10050),
    "calibrate": (3, 11000), "stop_calibrate": (3, 11001), "goto_dso": (3, 11002),
    "goto_solar": (3, 11003), "stop_goto": (3, 11004),
    "start_capture": (3, 11005), "stop_capture": (3, 11006), "go_live": (3, 11010),
    "joystick": (6, 14006), "joystick_stop": (6, 14008),
    "normal_af": (8, 15000), "focus_step": (8, 15001), "focus_cont": (8, 15002), "focus_cont_stop": (8, 15003),
    "astro_af": (8, 15004), "astro_af_stop": (8, 15005),
    "sched_sync": (13, 16100), "sched_get_all": (13, 16102), "sched_delete": (13, 16108),
    "switch_mode": (14, 16402), "switch_tech": (14, 16403), "enter_camera": (14, 16404),
    "get_state": (14, 16405),
    "set_exposure": (15, 16700), "set_gain": (15, 16701), "set_int_param": (15, 16703),
    "set_ircut": (1, 10031),
    "eq_start": (3, 11018), "eq_stop": (3, 11019),
    "start_mosaic": (3, 11031),
    "reboot": (5, 13505),                 # restart the telescope
    # dark frames: the newer "calibration frame" commands (DWARFLAB app 3.4+) ...
    "cali_list": (3, 11043), "cali_del": (3, 11044), "cali_start": (3, 11045), "cali_stop": (3, 11046),
    # ... and the older per-camera dark commands, used when the telescope doesn't know the newer ones
    "dark_start": (3, 11021), "dark_stop": (3, 11022), "dark_list": (3, 11023), "dark_del": (3, 11024),
    "wdark_start": (3, 11025), "wdark_stop": (3, 11026), "wdark_list": (3, 11027), "wdark_del": (3, 11028),
    "photo_tele": (1, 10002), "photo_wide": (2, 12022),
    "timelapse_start_tele": (1, 10033), "timelapse_stop_tele": (1, 10034),
    "timelapse_start_wide": (2, 12025), "timelapse_stop_wide": (2, 12026),
}
# where each reply keeps its result code (default: field 1)
CODE_FIELD = {16405: 7, 16102: 2, 16100: 3, 16108: 2, 16101: 2, 11018: 3}

STEP_TEXT = {"set_time": "setting the clock", "set_tz": "setting the time zone", "set_location": "setting the location",
             "get_state": "reading its status", "switch_mode": "switching to astro mode",
             "enter_camera": "starting the camera", "switch_tech": "selecting deep-sky mode",
             "preview_quality": "setting preview quality", "calibrate": "calibrating", "stop_calibrate": "stopping the calibration", "goto_dso": "GoTo",
             "goto_solar": "GoTo", "start_capture": "starting the shoot", "sched_get_all": "reading schedules",
             "sched_sync": "sending the schedule", "sched_delete": "deleting the schedule",
             "astro_af": "autofocusing", "normal_af": "autofocusing", "go_live": "finishing the last shoot",
             "eq_start": "checking the EQ alignment", "eq_stop": "stopping the EQ check",
             "start_mosaic": "starting the mosaic",
             "cali_list": "reading the dark frames", "dark_list": "reading the dark frames",
             "wdark_list": "reading the dark frames", "cali_start": "starting dark frames",
             "dark_start": "starting dark frames", "wdark_start": "starting dark frames",
             "cali_del": "deleting dark frames", "dark_del": "deleting dark frames", "wdark_del": "deleting dark frames"}

LIVE_FIRST_TEXT = ("Has this telescope been opened in Live in the DWARFLAB app since it was turned on? "
                   "It won't take commands from anything else until it has.\n\n"
                   "Open the DWARFLAB app, connect to this telescope and go into its Live view until the "
                   "picture shows. Then close the DWARFLAB app completely (swipe it away) and click Full Control "
                   "again.")
SILENT_TEXT = ("The telescope accepted the connection but isn't answering anything (the live picture can still "
               "work while this happens).\n\n" + LIVE_FIRST_TEXT)

# "the telescope is still busy with the last shoot" - cleared by finishing it (GO_LIVE)
BUSY_CODES = (-11501, -11509, -10514, -10507)

ASTRO_STATE = {0: "idle", 1: "running", 2: "stopping", 3: "stopped", 4: "plate solving"}


def _dbl(fields, num):
    """A protobuf double (wire type 1, read as a raw 64-bit number) back to a float."""
    v = fields.get(num, [0])[0]
    return struct.unpack("<d", struct.pack("<Q", v))[0] if isinstance(v, int) else 0.0


class ControlError(Exception):
    pass


class TelescopeSilent(ControlError):
    """The connection opened but the telescope sent nothing back at all."""


def probe_status(ip):
    """A quick separate status visit (what Watch Only does). True if the telescope answered it."""
    try:
        st = dst.fetch_status(ip, listen=1.5, capture_listen=0, timeout=5)
        return bool(st)
    except Exception:
        return False


SILENT_STUCK_TEXT = ("The telescope isn't answering commands yet (the live picture still works).\n\n" +
                     LIVE_FIRST_TEXT + "\n\nIf it still won't answer after that, turn the telescope off and on, "
                     "open it in Live in the DWARFLAB app again, close the app, and retry.")
SILENT_BUSY_TEXT = ("The telescope answers quick checks but refuses a control connection.\n\n" + LIVE_FIRST_TEXT +
                    "\n\nIf the DWARFLAB app is still open somewhere (another phone or tablet, or its "
                    "end-of-shoot Finish screen), tap Finish and swipe it away there too.")


def program_folder():
    """The folder Deep Sky Dwarf runs from (next to the .exe, or next to this file)."""
    import sys
    if getattr(sys, "frozen", False):
        here = os.path.dirname(os.path.abspath(sys.executable))
        # the built app lives in an "App" subfolder; keep the log in the main folder above it
        return os.path.dirname(here) if os.path.basename(here).lower() == "app" else here
    return os.path.dirname(os.path.abspath(__file__))


_LOG_PATH = None


def log_path():
    """Log lives in the program's own folder (e.g. Desktop\\Deep_Sky_Dwarf). If that folder can't be
    written to, it falls back to %APPDATA%\\Deep_Sky_Dwarf."""
    global _LOG_PATH
    if _LOG_PATH:
        return _LOG_PATH
    for folder in (program_folder(),
                   os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Deep_Sky_Dwarf")):
        try:
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, "Deep_Sky_Dwarf_log.txt")
            with open(path, "a", encoding="utf-8"):
                pass
            _LOG_PATH = path
            return path
        except OSError:
            continue
    _LOG_PATH = os.devnull
    return _LOG_PATH


CMD_NAMES = {v[1]: k for k, v in C.items()}
CMD_NAMES.update({15239: "notify EQ state", 15273: "notify photo state", 15276: "notify timelapse state", 15287: "notify timelapse progress",
                  15200: "notify tele/wide matching", 15201: "notify battery", 15202: "notify charging", 15203: "notify storage",
                  15208: "notify capture state", 15209: "notify progress", 15210: "notify calibration",
                  15211: "notify goto", 15212: "notify tracking", 15243: "notify temperature",
                  15234: "notify stream type", 15255: "notify exposure countdown",
                  15261: "notify system task state", 15264: "notify camera setting",
                  15267: "notify shooting mode", 15288: "notify long-exposure progress",
                  15292: "notify sensor temperature", 11036: "shoot saved"})


class Log:
    """Plain-text log of telescope messages and video attempts (for troubleshooting).
    One shared log per program run; it starts fresh each time the program opens."""
    def __init__(self):
        self.lock = threading.Lock()
        try:
            self.f = open(log_path(), "w", encoding="utf-8")
        except OSError:
            self.f = None

    def write(self, text):
        if not self.f:
            return
        with self.lock:
            try:
                self.f.write(f"{datetime.now().strftime('%H:%M:%S.%f')[:-3]}  {text}\n")
                self.f.flush()
            except OSError:
                pass

    def close(self):
        pass        # shared for the whole run


_LOG = None


def get_log():
    global _LOG
    if _LOG is None:
        _LOG = Log()
    return _LOG


class ControlSession:
    """Persistent controller connection. All public methods are thread-safe and blocking."""

    def __init__(self, ip, on_event=None, client_id=None):
        self.ip = ip
        self.client_id = client_id or GOOD_CLIENT_ID.get(ip, CLIENT_ID)
        self.on_event = on_event or (lambda kind, data: None)
        self.ws = None
        self.alive = False
        self.device_id = None          # 2 = DWARF 3, 4 = DWARF mini (as reported by the scope)
        self.model_hint = None         # from the telescope's web server name, e.g. "draco"
        self._send_lock = threading.Lock()
        self._waiters = {}             # cmd -> [event, result]
        self._wlock = threading.Lock()
        self.state = {}                # live status (same keys as dwarf_status) + goto/calib/capture
        self._threads = []
        self._closed_code = None
        self._capture_running = False     # from the telescope's capture-state notices (cmd 15208)
        self._capture_started_at = 0.0
        self._last_progress_at = 0.0
        self._stop_seq = 0
        self._joy_replies = deque(maxlen=80)   # when the telescope answered each joystick command
        self._tracking_notice_at = 0.0
        self._last_rx = 0.0               # when the telescope last sent anything
        self._notice_at = {}              # notice cmd -> when it last arrived
        self._dark_api = None             # "new" (calibration-frame commands) or "old" (dark commands)
        self._dark_stop = False
        self._capture_state_at = {}       # 15208 state -> when it last arrived
        self._needs_finish = False        # a shoot ended and hasn't been "finished" (GO_LIVE) yet
        self._finish_lock = threading.Lock()
        self._user_stopping = False
        self.log = get_log()
        self.log.write(f"Deep Sky Dwarf control log - telescope {ip}")

    # ---------- connection

    def open(self, timeout=6.0):
        self.log.write(f"connecting to ws://{self.ip}:{CONTROL_PORT}  (client id ...{self.client_id[4:8]})")
        try:
            self.ws = _WebSocket(self.ip, CONTROL_PORT, timeout=timeout)
        except OSError as e:
            self.log.write(f"connect failed: {e!r}")
            raise ControlError("Couldn't reach the telescope. Check that it's on and on the same Wi-Fi.")
        self.log.write("connected (websocket open)")
        self.ws.sock.settimeout(None)
        self.alive = True
        for target in (self._reader, self._keepalive):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        # the telescope closes the socket at once (code 4409) if another controller is connected
        time.sleep(1.2)
        if getattr(self, "_closed_code", None) == 4409:
            self.log.write("refused: DEVICE_OCCUPIED (4409)")
            raise TelescopeBusy("The DWARFLAB app (or another program) is controlling the telescope.\n"
                                "Close it or disconnect it on your phone, then try again.")
        if not self.alive:
            raise ControlError("The telescope closed the connection.")

    def close(self):
        if self.alive:
            try:
                self.send_nowait("joystick_stop")
            except Exception:
                pass
        self.alive = False
        self.log.write("closing connection")
        if self.ws:
            self.ws.close()
            try:
                self.ws.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        with self._wlock:
            for w in self._waiters.values():
                w[0].set()

    @property
    def model(self):
        if self.model_hint:
            return self.model_hint
        if self.device_id is None:
            return "dwarf3"
        return DEVICE_MODELS.get(self.device_id, "draco")

    def learn_tables(self):
        """Ask the telescope's web server (port 8082) for its name and its astro exposure / gain / filter
        lists, and keep them for this model. Best effort: older firmware may not answer."""
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            req = urllib.request.Request(f"http://{self.ip}:8082/deviceInfo", data=b"", method="POST")
            with opener.open(req, timeout=4) as r:
                info = (json.loads(r.read().decode("utf-8", "replace")) or {}).get("data") or {}
            name = str(info.get("deviceName") or "")
            if "draco" in name.lower():
                self.model_hint = "draco"
            # never log the whole reply: it holds the Wi-Fi password
            self.log.write(f"   device info: name {name!r}, deviceId {info.get('deviceId')} -> {self.model}")
        except Exception as e:
            self.log.write(f"   device info not available ({e})")
        try:
            body = json.dumps({"modeId": 2}).encode()
            req = urllib.request.Request(f"http://{self.ip}:8082/shootingMode/getParamAndSetting", data=body,
                                         headers={"Content-Type": "application/json"}, method="POST")
            with opener.open(req, timeout=5) as r:
                tables = parse_param_tables(json.loads(r.read().decode("utf-8", "replace")))
            if tables:
                LIVE_TABLES[self.model] = {**LIVE_TABLES.get(self.model, {}), **tables}
                _save_tables()
            self.log.write(f"   settings lists from the telescope: "
                           + ", ".join(f"{k} {len(v)}" for k, v in tables.items()) if tables else
                           "   settings lists: none reported (using the built-in ones)")
        except Exception as e:
            self.log.write(f"   settings lists not available ({e})")

    # ---------- low level

    def send_nowait(self, name, data=b""):
        module, cmd = C[name]
        with self._send_lock:
            if not self.alive:
                raise ControlError("Not connected to the telescope.")
            self.ws.send_binary(packet(module, cmd, data, self.client_id))
        if cmd not in (14006,):
            self.log.write(f">> {name} (module {module}, cmd {cmd}, {len(data)} bytes)")

    def request(self, name, data=b"", timeout=30.0):
        """Send a command and wait for its reply. Returns (code, reply_bytes)."""
        module, cmd = C[name]
        ev = threading.Event()
        slot = [ev, None]
        with self._wlock:
            self._waiters[cmd] = slot
        try:
            self.send_nowait(name, data)
            if not ev.wait(timeout):
                self.log.write(f"!! no reply to {name} after {timeout:.0f} s")
                raise ControlError(f"The telescope didn't answer in time ({STEP_TEXT.get(name, name)}).")
            if slot[1] is None:
                raise ControlError("Lost the connection to the telescope.")
            return slot[1]
        finally:
            with self._wlock:
                if self._waiters.get(cmd) is slot:
                    del self._waiters[cmd]

    def ok(self, name, data=b"", timeout=30.0, what="That"):
        code, reply = self.request(name, data, timeout)
        if code != 0:
            err = ControlError(f"{what} didn't work: {dwarf_errors.describe(code)}.")
            err.code = code
            raise err
        return reply

    def _reader(self):
        try:
            while self.alive:
                op, payload = self.ws.recv_message()
                if op != 0x2:
                    continue
                try:
                    self._dispatch(decode_packet(payload))
                except ValueError:
                    continue
        except _Closed as c:
            self._closed_code = c.code
            self.log.write(f"telescope closed the connection: code {c.code} {c.reason}")
        except Exception as e:
            if self.alive:
                self.log.write(f"connection error: {e!r}")
        was_alive = self.alive
        self.alive = False
        with self._wlock:
            for w in self._waiters.values():
                w[0].set()
        if was_alive and getattr(self, "_closed_code", None) != 4409:
            self.on_event("disconnected", None)

    def _keepalive(self):
        n = 0
        while self.alive:
            time.sleep(1)
            n += 1
            if n % 10 == 0:
                try:
                    with self._send_lock:
                        if self.alive:
                            self.ws.send_binary(b"", opcode=0x9)          # websocket ping
                    self.send_nowait("get_state")                         # refreshes battery etc.
                except Exception:
                    pass

    def _dispatch(self, pkt):
        self._last_rx = time.time()
        cmd, data = pkt["cmd"], pkt["data"]
        if True:
            self.log.write(f"<< {CMD_NAMES.get(cmd, cmd)} (cmd {cmd}, type {pkt['type']}, device {pkt.get('device_id')}, "
                           f"{len(data)} bytes)")
        if isinstance(pkt.get("device_id"), int) and 0 < pkt["device_id"] < 64 and self.device_id is None:
            self.device_id = pkt["device_id"]
        f = _parse(data) if data else {}
        changed = None
        if cmd == 16405:
            info = dst.decode_state_info(data)
            # the status reply may not mention live stacking (DWARF mini), so don't let it cancel what the
            # capture notices say
            # The telescope re-sends its last progress numbers after every status read, even when the shoot has
            # ended and it's only tracking - so only real activity (counts going up, the exposure countdown)
            # keeps a shoot "running" here.
            active = time.time() - max(self._last_progress_at, self._notice_at.get(15255, 0)) < self.stall_limit()
            if self._capture_running and not active and not info.get("capturing"):
                self._capture_running = False
                self.log.write("   no new frames for a while and the telescope doesn't report a capture: shoot over")
            info["capturing"] = bool(info.get("capturing") or
                                     ((self._capture_running or self._last_progress_at) and active))
            self.state.update({k: v for k, v in info.items() if k != "code"})
            changed = "status"
        elif cmd == 14006:
            self._joy_replies.append(time.time())
        elif cmd == 15255:
            self._notice_at[15255] = time.time()          # exposure countdown: a frame is being taken
            self.state["exposing_at"] = time.time()
        elif cmd in (15278, 15279):                        # autofocus progress notices
            self._notice_at[cmd] = time.time()
        elif cmd in (15290, 15291, 15206, 15207, 15247):   # dark frames being taken
            dk = self.state.setdefault("dark", {})
            if cmd in (15290, 15291) and _int(f, 3, bits=32) != 0:
                pass                                       # a flat/bias calibration frame, not a dark
            elif cmd in (15291, 15207):
                dk["progress"] = _int(f, 1, bits=32)
                if cmd == 15207 and _int(f, 2, bits=32) > 0:
                    dk["remaining"] = _int(f, 2, bits=32)
                dk["at"] = time.time()
            else:
                dk["state"] = _int(f, 1, bits=32)
                dk["state_at"] = time.time()
                if dk["state"] == 1:
                    dk["seen_running"] = True
            self.log.write(f"   dark frames: {dict((k, v_[0]) for k, v_ in f.items() if isinstance(v_[0], int))}")
            changed = "status"
        elif cmd == 15257:                                 # focus position (shown on the live view)
            self.state["focus_pos"] = _int(f, 1, bits=32)
            changed = "status"
        elif cmd == 15288:
            # sent as each long exposure starts (about once per frame while stacking): the frame clock
            self.state["frame_started_at"] = time.time()
            v = _dbl(f, 1)
            if 0.05 <= v <= 3600:
                self.state["frame_len"] = v
            self.log.write(f"   frame started  (fields {dict((k, v_[0]) for k, v_ in f.items())})")
            changed = "status"
        elif cmd == 15201:
            v = _int(f, 1, bits=32)
            if 0 <= v <= 100:
                self.state["battery"] = v
                changed = "status"
        elif cmd == 15202:
            self.state["charging"] = _int(f, 1, bits=32) == 2
            changed = "status"
        elif cmd == 15203:
            if _int(f, 2):
                self.state["storage_free"], self.state["storage_total"] = dst._storage_gb(_int(f, 1), _int(f, 2))
                changed = "status"
        elif cmd == 15243:
            t = _int(f, 2, bits=32)
            if _int(f, 1, bits=32) == 0 and dst._plausible_temp(t):
                self.state["temp_c"] = t
                changed = "status"
        elif cmd in dst.PROGRESS_CMDS:
            new = dst.decode_progress(data, cmd)
            before = self.state.get("progress") or {}
            self.state["progress"] = pr = dst.merge_progress(self.state.get("progress"), new)
            moved = (pr.get("current"), pr.get("stacked"), pr.get("target")) != \
                (before.get("current"), before.get("stacked"), before.get("target"))
            self.log.write(f"   progress type {new['update_type']}: sent frames {new['current']} / {new['total']}, "
                           f"stacked {new['stacked']}  ->  showing {pr['current']} of {pr['total']}, "
                           f"{pr['stacked']} stacked")
            if moved:                                      # a repeat of the same numbers isn't progress
                self.state["capturing"] = True
                self._last_progress_at = time.time()
            changed = "status"
        elif cmd == 15239:
            self.state["eq_running"] = _int(f, 1, bits=32) == 1
            self.on_event("eq", dict(self.state))
        elif cmd in (15273, 15276):
            st = _int(f, 1, bits=32)                       # 1 = running, 0 (left out) = finished
            self._notice_at[cmd] = time.time()
            if cmd == 15273:
                self.state["photo_busy"] = st == 1
                self.log.write(f"   photo: {'taking' if st == 1 else 'done'}")
                self.on_event("photo", dict(self.state))
            else:
                tl = self.state.setdefault("timelapse", {})
                tl["running"] = st == 1
                self.log.write(f"   timelapse: {'running' if st == 1 else 'stopped'}")
                self.on_event("timelapse", dict(self.state))
        elif cmd in (15287, 15205, 15226):
            tl = self.state.setdefault("timelapse", {})
            tl.update(interval=_int(f, 1, bits=32) or tl.get("interval", 0),
                      elapsed=_int(f, 3, bits=32) or _int(f, 2, bits=32))
            self.on_event("timelapse", dict(self.state))
        elif cmd == 15208:
            st = _int(f, 1, bits=32)
            self.log.write(f"   capture state: {ASTRO_STATE.get(st, st)}")
            self._capture_state_at[st] = time.time()
            if st == 3:
                # the shoot ended (stopped or all frames done). The phone app now shows its Finish/Edit
                # screen, and the telescope treats the shoot as open until Finish (GO_LIVE) is sent.
                self._needs_finish = True
                if not self._user_stopping:
                    threading.Thread(target=self._finish_later, daemon=True).start()
            self._capture_running = st in (1, 2)
            if self._capture_running:
                self._capture_started_at = time.time()
            else:
                self._last_progress_at = 0.0
            self.state["capturing"] = self._capture_running
            self.state["capture_state"] = st
            changed = "capture"
        elif cmd == 15210:
            self.state["calibration"] = ASTRO_STATE.get(_int(f, 1, bits=32), "?")
            self.state["solves"] = _int(f, 2, bits=32)
            changed = "calibration"
        elif cmd == 15211:
            self._notice_at[15211] = time.time()
            self.state["goto"] = ASTRO_STATE.get(_int(f, 1, bits=32), "?")
            if _str(f, 2):
                self.state["goto_target"] = _str(f, 2)
            changed = "goto"
        elif cmd == 15200:
            # where the telephoto's view sits in the wide-angle picture (the telescope's own matching)
            box = tuple(_int(f, i, bits=32) for i in (1, 2, 3, 4))
            if box[2] > 0 and box[3] > 0:
                self.state["tele_box"] = box
                self.log.write(f"   telephoto box in wide view: x {box[0]}, y {box[1]}, {box[2]} x {box[3]}")
        elif cmd == 15212:
            self._tracking_notice_at = time.time()
            self.state["tracking"] = _int(f, 1, bits=32) == 1          # OPERATION_STATE_RUNNING
            if _str(f, 2):
                self.state["tracking_target"] = _str(f, 2)
            changed = "tracking"
        # wake whoever waits for this reply. Matched by command number like the official app does;
        # the telescope labels replies type 1 or 3 depending on the command.
        if pkt["type"] != 0:
            with self._wlock:
                slot = self._waiters.get(cmd)
            if slot:
                code = _int(f, CODE_FIELD.get(cmd, 1), bits=32) if f else 0
                self.log.write(f"   reply code {code} ({dwarf_errors.describe(code)})")
                slot[1] = (code, data)
                slot[0].set()
        if changed:
            self.on_event(changed, dict(self.state))

    # ---------- high level actions (call from a worker thread)

    def handshake(self, lat=None, lon=None, tz_name=None):
        """Sync clock, time zone and location, then read the state (identifies the model)."""
        now = time.time()
        offset_h = round((datetime.now() - datetime.utcnow()).total_seconds() / 3600 * 4) / 4
        steps = [("set_time", f_int(1, int(now)) + f_double(2, offset_h))]
        if tz_name:
            steps.append(("set_tz", f_str(1, tz_name)))
        if lat is not None and lon is not None:
            steps.append(("set_location", f_double(1, lat) + f_double(2, lon) + f_double(3, 0.0)))
        steps.append(("get_state", b""))
        answered = 0
        for name, data in steps:
            try:
                self.request(name, data, timeout=12)
                answered += 1
                GOOD_CLIENT_ID[self.ip] = self.client_id
            except ControlError as e:
                if not self.alive:
                    raise
                if not self._last_rx:
                    # not a single message back: waiting on the other steps won't help
                    self.log.write(f"!! telescope has sent nothing since the connection opened - giving up on it")
                    raise TelescopeSilent(SILENT_TEXT)
                self.log.write(f"   (continuing without {name}: {e})")
        if answered == 0:
            raise ControlError("The telescope accepted the connection but didn't answer any command.\n\n" +
                               LIVE_FIRST_TEXT)

    def enter_astro_mode(self):
        self.ok("switch_mode", f_int(1, MODE_DEEP_SKY), what="Switching to astro mode")
        self.ok("enter_camera", what="Starting the camera")
        self.ok("switch_tech", f_int(1, TECH_STACKING), what="Selecting deep-sky stacking")
        try:
            self.request("preview_quality", f_int(1, 1), timeout=4)
        except ControlError:
            pass
        self.state["astro_mode"] = True
        self.state["shooting_mode"] = "astro"
        self.on_event("mode", dict(self.state))

    def shoot_running(self, wait=2.5):
        """Is a shoot stacking right now? The status reply doesn't always say (DWARF mini), so also listen
        briefly for the exposure countdown (every second while exposing) or a progress notice."""
        end = time.time() + wait
        while True:
            if self.state.get("capturing") or self._capture_running or \
                    time.time() - self._notice_at.get(15255, 0) < 3 or time.time() - self._last_progress_at < 30:
                return True
            if time.time() >= end or not self.alive:
                return False
            time.sleep(0.2)

    def join_running_shoot(self):
        """Full Control taken while a shoot (or a schedule) is stacking: the telescope is already in astro
        mode. Re-sending the mode / camera / technique commands would reset its preview from the stacked
        picture to the plain live view, so leave everything as it is."""
        self.log.write("   a shoot is running - joining it without changing the telescope's mode")
        self.state["astro_mode"] = True
        self.state["shooting_mode"] = "astro"
        self._capture_running = True
        self.on_event("mode", dict(self.state))

    def ensure_astro(self):
        """GoTo, calibration, astro autofocus and deep-sky shoots need astro mode: switch back if needed."""
        if self.state.get("shooting_mode") != "astro":
            self.log.write("   switching back to astro mode")
            self.enter_astro_mode()

    def enter_general_mode(self, tech=TECH_PHOTO):
        """General (photo) mode, as the official app does it: mode 1, open the camera, then the technique
        (1 = photo, 5 = timelapse). The technique is chosen again before each kind of shot."""
        if self.state.get("shooting_mode") != "general":
            self.finish_session()
            self.ok("switch_mode", f_int(1, MODE_GENERAL), what="Switching to General mode")
            self.ok("enter_camera", what="Starting the camera")
            self.state["shooting_mode"] = "general"
            self.state["astro_mode"] = False
            self.state["tracking"] = False
            self.state["general_tech"] = None
        if self.state.get("general_tech") != tech:
            self.ok("switch_tech", f_int(1, tech), what="Choosing photo or timelapse")
            self.state["general_tech"] = tech
        self.on_event("mode", dict(self.state))

    def set_photo_settings(self, exposure="Auto", gain="Auto", filter_index=None):
        """Telephoto exposure / gain / filter for General mode. 'Auto' lets the camera decide."""
        if exposure == "Auto":
            self.ok("set_exposure", f_int(1, P_PHOTO_EXPOSURE), what="Setting auto exposure")
        else:
            idx = dict(PHOTO_EXPOSURES).get(str(exposure))
            if idx is None:
                raise ControlError(f"{exposure} s isn't a photo exposure this telescope offers.")
            self.ok("set_exposure", f_int(1, P_PHOTO_EXPOSURE) + f_int(2, 1) + f_int(3, idx), what="Setting exposure")
        if gain == "Auto":
            self.ok("set_gain", f_int(1, P_PHOTO_GAIN), what="Setting auto gain")
        else:
            self.ok("set_gain", f_int(1, P_PHOTO_GAIN) + f_int(2, 1) + f_int(3, int(gain)), what="Setting gain")
        if filter_index is not None:
            self.ok("set_ircut", f_int(1, int(filter_index)), what="Setting filter")

    def _send_wait(self, name, payload=b"", done_if=None, timeout=20, what=""):
        """Send a command; finished when it is answered OK, or when done_if() says the telescope has
        reported it (some firmware only sends the notice). Raises on an error code or no answer."""
        module, cmd = C[name]
        ev = threading.Event()
        slot = [ev, None]
        with self._wlock:
            self._waiters[cmd] = slot
        sent_at = time.time()
        try:
            self.send_nowait(name, payload)
            while time.time() < sent_at + timeout:
                if ev.wait(0.25):
                    code = slot[1][0] if slot[1] else 0
                    if code != 0:
                        err = ControlError(f"{what} didn't work: {dwarf_errors.describe(code)}.")
                        err.code = code
                        raise err
                    return
                if done_if and done_if(sent_at):
                    self.log.write(f"   (telescope reports {what.lower()} - done)")
                    return
                if not self.alive:
                    raise ControlError("Lost the connection to the telescope.")
            raise ControlError(f"The telescope didn't answer in time ({what.lower()}).")
        finally:
            with self._wlock:
                if self._waiters.get(cmd) is slot:
                    del self._waiters[cmd]

    def take_photo(self, camera="tele", exposure="Auto", gain="Auto", filter_index=None):
        self.enter_general_mode(TECH_PHOTO)
        if camera == "tele":
            self.set_photo_settings(exposure, gain, filter_index)
        sent = time.time()
        self._send_wait(f"photo_{camera}", done_if=lambda t: self._notice_at.get(15273, 0) >= t,
                        timeout=30, what="Taking a photo")
        # wait for the "photo done" notice (long exposures take a while); don't fail if it never comes
        end = time.time() + 40
        while time.time() < end and self.alive:
            seen = self._notice_at.get(15273, 0) >= sent
            if (seen and not self.state.get("photo_busy")) or (not seen and time.time() > sent + 6):
                break
            time.sleep(0.2)
        self.state["photo_busy"] = False

    def start_timelapse(self, camera="tele", interval_s=5, total_min=0, exposure="Auto", gain="Auto",
                        filter_index=None):
        self.enter_general_mode(TECH_TIMELAPSE)
        if camera == "tele":
            self.set_photo_settings(exposure, gain, filter_index)
        self.ok("set_int_param", f_int(1, P_TIMELAPSE_INTERVAL) + f_int(2, int(interval_s)),
                what="Setting the timelapse interval")
        self.ok("set_int_param", f_int(1, P_TIMELAPSE_TOTAL) + f_int(2, int(total_min) * 60),
                what="Setting the timelapse length")
        self.state["timelapse"] = {"running": True, "camera": camera, "interval": int(interval_s),
                                   "total": int(total_min) * 60, "elapsed": 0, "started": time.time()}
        try:
            self._send_wait(f"timelapse_start_{camera}", done_if=lambda t: self._notice_at.get(15276, 0) >= t,
                            timeout=20, what="Starting the timelapse")
        except Exception:
            self.state["timelapse"]["running"] = False
            raise
        self.on_event("timelapse", dict(self.state))

    def stop_timelapse(self):
        tl = self.state.get("timelapse") or {}
        camera = tl.get("camera", "tele")
        try:
            self._send_wait(f"timelapse_stop_{camera}",
                            done_if=lambda t: self._notice_at.get(15276, 0) >= t and not tl.get("running"),
                            timeout=20, what="Stopping the timelapse")
        finally:
            tl["running"] = False
            self.on_event("timelapse", dict(self.state))

    def eq_solve(self, lat, lon):
        """EQ (polar alignment) check, as in the official app's EQ wizard: the telescope plate-solves and
        reports how far its axis is from the pole, as azimuth and altitude errors in degrees."""
        if lat is None or lon is None:
            raise ControlError("Set your location first (Settings): EQ alignment needs it.")
        self.ensure_astro()
        self.state["eq_running"] = True
        try:
            code, data = self.request("eq_start", f_double(1, lon) + f_double(2, lat), timeout=300)
        finally:
            self.state["eq_running"] = False
        f = _parse(data or b"")
        azi, alt = _dbl(f, 1), _dbl(f, 2)
        if code != 0:
            why = {-11516: "it couldn't work out the alignment - make sure the sky is clear, the scope is "
                           "focused, and it's tilted to your latitude and facing the pole, then try again",
                   -11511: "it needs to be calibrated first (Calibrate)"}.get(code, dwarf_errors.describe(code))
            err = ControlError(f"EQ alignment didn't work: {why}.")
            err.code = code
            raise err
        self.state["eq"] = {"azi": azi, "alt": alt, "at": time.time()}
        self.log.write(f"   EQ alignment: azimuth error {azi:+.2f} deg, altitude error {alt:+.2f} deg")
        return azi, alt

    def eq_stop(self):
        try:
            self.request("eq_stop", timeout=8)
        finally:
            self.state["eq_running"] = False

    def calibrate(self):
        self.ensure_astro()
        self._cal_stop = False
        self.state["calibrating"] = True

        def stopped(t):
            if self._cal_stop:
                raise ControlError("Calibration stopped.")
            return False
        try:
            self._busy_retry(lambda: self._send_wait("calibrate", done_if=stopped, timeout=300, what="Calibration"))
        finally:
            self.state["calibrating"] = False
        self.state["calibrated_at"] = time.time()

    def stop_calibration(self):
        """Stop a calibration in progress (the telescope stops moving and taking test shots)."""
        self._cal_stop = True
        try:
            self.request("stop_calibrate", timeout=8)
        except ControlError as e:
            self.log.write(f"   stop calibration: {e}")

    def _locked(self, name):
        # a successful GoTo leaves the telescope tracking the target (it also reports this itself)
        self.state["tracking"] = True
        self.state["tracking_target"] = name
        self.on_event("tracking", dict(self.state))

    def _goto(self, cmd_name, payload, name):
        """Send a GoTo and wait until it's done: an OK reply, or - as a DWARF 3 does - only the "tracking"
        notice once it has locked on (it may never reply to the GoTo itself). If its GoTo notices say the
        move ended without locking on, that's reported instead of waiting out the full time."""
        def done_if(t):
            if self._tracking_notice_at >= t and self.state.get("tracking"):
                return True
            ended = self._notice_at.get(15211, 0)
            if ended >= t and self.state.get("goto") in ("stopped", "idle") and time.time() - ended > 20 \
                    and not self.state.get("tracking"):
                raise ControlError(f"GoTo {name} ended without locking on. Check that the target is above the "
                                   "horizon and the sky is clear, then try again.")
            return False
        self._send_wait(cmd_name, payload, done_if=done_if, timeout=300, what=f"GoTo {name}")

    def goto_dso(self, ra_hours, dec_deg, name):
        self.ensure_astro()
        seq = self._stop_seq
        self.state["tracking"] = False
        self.state["goto_target"] = name
        self._busy_retry(lambda: self._goto("goto_dso", f_double(1, ra_hours) + f_double(2, dec_deg) +
                                            f_str(3, name or "Target"), name))
        if seq == self._stop_seq:           # not stopped by the user while it was moving
            self._locked(name)

    def goto_solar(self, index, name, lat, lon):
        self.ensure_astro()
        seq = self._stop_seq
        self.state["tracking"] = False
        self.state["goto_target"] = name
        self._busy_retry(lambda: self._goto("goto_solar", f_int(1, index) + f_double(2, lon) + f_double(3, lat) +
                                            f_str(4, name), name))
        if seq == self._stop_seq:
            self._locked(name)

    def stop_goto(self):
        """Stops a GoTo that is moving, and stops tracking the target afterwards: the telescope uses the
        same command for both (CMD_ASTRO_STOP_GOTO, as in the official app)."""
        self._stop_seq += 1
        self.state["tracking"] = False
        self.state["tracking_target"] = ""
        if self.state.get("goto") in ("running", "plate solving"):
            self.state["goto"] = "idle"
        sent_at = time.time()
        try:
            self.request("stop_goto", timeout=8)
        except ControlError:
            # the telescope may only send its "tracking stopped" notice instead of a reply
            if self._tracking_notice_at < sent_at or self.state.get("tracking"):
                raise
            self.log.write("   (telescope reports tracking stopped - done)")
        finally:
            self.on_event("tracking", dict(self.state))

    stop_tracking = stop_goto

    def joystick(self, angle_deg, speed):
        """angle as on screen: 0 = up, 90 = right. speed 0..1. Repeat every ~0.1 s while held.
        The telescope measures angles from the right, counterclockwise (0 = right, 90 = up), so convert.
        (Field-confirmed on a DWARF 3: sending 0 moved right, 90 moved up.)"""
        device_angle = (90 - angle_deg) % 360
        self.state["tracking"] = False          # moving by hand ends tracking
        self.send_nowait("joystick", f_double(1, device_angle) + f_double(2, max(0.05, min(1.0, speed))))

    def joystick_blocked_since(self, since, now=None):
        """When the telescope began pushing against the end of its turning range, or None.
        It gives no error there: it bounces back and tries again about once a second, and each time leaves
        the joystick commands unanswered for about 0.55 s (normally it answers every 0.1 s). Seen on a
        DWARF 3, Dec 31 2026. Only answers after `since` count; five such pauses in a row are needed."""
        now = time.time() if now is None else now
        ts = [t for t in list(self._joy_replies) if t >= since]
        pauses = [a for a, b in zip(ts, ts[1:]) if b - a > 0.4]
        if len(pauses) < 5 or now - pauses[-1] > 4:
            return None
        run = [pauses[-1]]
        for t in reversed(pauses[:-1]):
            if run[-1] - t > 4:
                break
            run.append(t)
        return run[-1] if len(run) >= 5 else None

    def joystick_stop(self):
        self.send_nowait("joystick_stop")

    # ---------- focus (direction: 0 = far / infinity, 1 = near)

    def autofocus(self):
        """Star-based autofocus (astro mode). Blocks until it finishes."""
        self.ensure_astro()
        self.ok("astro_af", f_int(1, 0), timeout=240, what="Autofocus")

    def stop_autofocus(self):
        self.request("astro_af_stop", timeout=8)

    def normal_autofocus(self):
        """Ordinary (daytime / photo mode) autofocus on what's in the middle of the picture."""
        # done when answered, or once its autofocus notices (15279) have come and then stopped for 3 s
        self._send_wait("normal_af", timeout=30, what="Autofocus",
                        done_if=lambda t: self._notice_at.get(15279, 0) >= t and
                        time.time() - self._notice_at[15279] > 3)

    def focus_step(self, direction):
        self.send_nowait("focus_step", f_int(1, direction))

    def focus_start(self, direction):
        self.send_nowait("focus_cont", f_int(1, direction))

    def focus_stop(self):
        self.send_nowait("focus_cont_stop")

    # ---------------------------------------------------------------- dark frames

    def dark_resolutions(self, camera="tele"):
        """(name, code) choices; code is the calibration-frame resolution (0 = 4K, 1 = 1080p)."""
        if self.model == "mini":
            return [("1080p", 1)]
        return [("4K", 0), ("1080p", 1)]

    def dark_frames(self, camera="tele"):
        """The dark-frame sets saved on the telescope for one camera, as a list of dicts:
        exp (text), gain, res (text), temp (C or None), and what's needed to delete it."""
        cam = 0 if camera == "tele" else 1
        if self._dark_api != "old":
            try:
                code, reply = self.request("cali_list", f_int(1, cam), timeout=8)
                if code == 0:
                    self._dark_api = "new"
                    return self._parse_cali_list(reply, cam)
                self.log.write(f"   calibration-frame list answered {code}: trying the older dark commands")
            except ControlError:
                if self._dark_api == "new" or not self.alive:
                    raise
                self.log.write("   no answer to the calibration-frame list: trying the older dark commands")
        reply = self.ok("dark_list" if cam == 0 else "wdark_list", timeout=15, what="Reading the dark frames")
        self._dark_api = "old"
        return self._parse_old_dark_list(reply)

    @staticmethod
    def _exp_text(name):
        name = (name or "").strip()
        try:
            v = float(name.rstrip("s"))
            return (f"{v:g}s") if v >= 1 else name
        except ValueError:
            return name or "?"

    def _parse_cali_list(self, reply, cam):
        res_names = {0: "4K", 1: "1080p", 2: "720p"}
        out = []
        for raw in _parse(reply).get(2, []):
            if not isinstance(raw, bytes):
                continue
            g = _parse(raw)
            if _int(g, 6, bits=32) != 0:          # only darks (not flats / bias)
                continue
            if 4 in g and _int(g, 4, bits=32) != cam:
                continue
            temp = _int(g, 9, bits=32) if 9 in g else None
            out.append({"exp": self._exp_text(_str(g, 1)), "gain": _int(g, 2, bits=32),
                        "res": res_names.get(_int(g, 3, bits=32), "?"), "temp": temp,
                        "progress": _int(g, 5, bits=32), "ids": [_int(g, 8, bits=32)] if 8 in g else [],
                        "api": "new"})
        return out

    def _parse_old_dark_list(self, reply):
        out = []
        for raw in _parse(reply).get(2, []):
            if not isinstance(raw, bytes):
                continue
            g = _parse(raw)
            temp = _int(g, 7, bits=32) if 7 in g else None
            gain = _str(g, 5)
            out.append({"exp": self._exp_text(_str(g, 4)), "gain": int(gain) if gain.isdigit() else gain,
                        "res": _str(g, 6) or ("4K" if _int(g, 3) == 0 else "2K"), "temp": temp,
                        "key": (_int(g, 1), _int(g, 2), _int(g, 3)), "api": "old"})
        return out

    def capture_darks(self, camera, exposure_name, gain, res_code, count, on_progress=None):
        """Take `count` dark frames with these settings; returns when the telescope has finished.
        The lens has to be dark: the mini closes its own dark filter, the others need covering."""
        cam = 0 if camera == "tele" else 1
        idx = dict(exposures_for(self.model)).get(str(exposure_name))
        if idx is None:
            raise ControlError(f"Unknown exposure {exposure_name} s.")
        if self._dark_api is None:
            try:
                self.dark_frames(camera)
            except ControlError:
                pass
        self._dark_stop = False
        self.state["dark"] = {"started": time.time(), "count": int(count), "exp": float(exposure_name),
                              "camera": camera}
        if self._dark_api == "new":
            payload = (f_int(1, idx) + f_int(2, int(gain)) + f_int(3, int(res_code)) + f_int(4, int(count)) +
                       f_int(5, cam) + f_int(6, 0) + (f_int(7, 3) if self.model == "mini" else b"") + f_int(8, 0))
            self.ok("cali_start", payload, timeout=20, what="Starting the dark frames")
        else:
            payload = (f_int(1, idx) + f_int(2, gain_index(gain)) + f_int(3, 0 if int(res_code) == 0 else 1) +
                       f_int(4, int(count)))
            self.ok("dark_start" if cam == 0 else "wdark_start", payload, timeout=20,
                    what="Starting the dark frames")
        dk = self.state["dark"]
        dk["running"] = True
        est = int(count) * (float(exposure_name) + 3) + 20
        limit = time.time() + est * 1.6 + 180
        try:
            while self.alive and time.time() < limit:
                time.sleep(0.5)
                if self._dark_stop:
                    raise ControlError("Dark frames stopped.")
                st, prog = dk.get("state"), dk.get("progress")
                if dk.get("seen_running") and st in (0, 3):
                    break                                 # running -> stopped
                if st == 3 and time.time() - dk["started"] > 5:
                    break
                if prog is not None and prog >= 100 and not dk.get("seen_running"):
                    break
                if on_progress:
                    elapsed = time.time() - dk["started"]
                    on_progress(prog, max(0, est - elapsed) if dk.get("remaining") is None else dk["remaining"])
            else:
                if not self.alive:
                    raise ControlError("Lost the connection to the telescope.")
                raise ControlError("The telescope didn't say the dark frames were finished.")
        finally:
            dk["running"] = False
        return True

    def stop_darks(self, camera="tele"):
        self._dark_stop = True
        cam = 0 if camera == "tele" else 1
        if self._dark_api == "new":
            self.send_nowait("cali_stop", f_int(1, cam))
        else:
            self.send_nowait("dark_stop" if cam == 0 else "wdark_stop")

    def delete_darks(self, camera, sets):
        """Delete dark-frame sets (dicts from dark_frames)."""
        cam = 0 if camera == "tele" else 1
        new = [i for d in sets if d.get("api") == "new" for i in d.get("ids", [])]
        old = [d for d in sets if d.get("api") == "old"]
        if new:
            self.ok("cali_del", b"".join(f_int(1, i) or _field_varint(1, 0) for i in new), timeout=15,
                    what="Deleting the dark frames")
        if old:
            body = b""
            for d in old:
                e, g, b_ = d["key"]
                body += f_msg(1, f_int(1, e) + f_int(2, g) + f_int(3, b_) + f_int(4, d.get("temp") or 0))
            self.ok("dark_del" if cam == 0 else "wdark_del", body, timeout=15, what="Deleting the dark frames")

    def stall_limit(self):
        """How long a running shoot may go without a new frame or exposure countdown before it's treated as over."""
        try:
            exp = float(str((self.state.get("shoot") or {}).get("exposure") or "").split("/")[-1]) or None
        except ValueError:
            exp = None
        limit = max(STALL_SECONDS, 2 * exp + 120) if exp else STALL_SECONDS
        if (self.state.get("progress") or {}).get("panels") or (self.state.get("shoot") or {}).get("mosaic"):
            limit += 300            # a mosaic moves, plate-solves and refocuses between panels
        return limit

    def set_capture_settings(self, exposure_name, gain, filter_index, frames, mosaic=None):
        """mosaic: (width %, height %) of one telephoto frame, e.g. (180, 100); frames are then per panel."""
        self.ensure_astro()
        fname = next((n.replace(" Filter", "") for n, i, _ in filters_for(self.model) if i == int(filter_index)), "")
        self.state["shoot"] = {"exposure": exposure_name, "frames": frames, "gain": int(gain), "filter": fname,
                               "mosaic": mosaic}
        idx = dict(exposures_for(self.model)).get(str(exposure_name))
        if idx is None:
            raise ControlError(f"{exposure_name} s isn't available on this telescope.")
        self.ok("set_exposure", f_int(1, P_ASTRO_EXPOSURE) + f_int(2, 1) + f_int(3, idx), what="Setting exposure")
        self.ok("set_gain", f_int(1, P_ASTRO_GAIN) + f_int(2, 1) + f_int(3, int(gain)), what="Setting gain")
        self.ok("set_int_param", f_int(1, P_ASTRO_IR_FILTER) + f_int(2, int(filter_index)), what="Setting filter")
        if mosaic:
            self.ok("set_int_param", f_int(1, P_ASTRO_MOSAIC_COUNT) + f_int(2, int(frames)),
                    what="Setting frames per mosaic panel")
        else:
            self.ok("set_int_param", f_int(1, P_ASTRO_STACK_COUNT) + f_int(2, int(frames)), what="Setting frame count")

    def start_capture(self, filter_index):
        return self._busy_retry(lambda: self._start_capture(filter_index))

    def start_mosaic(self, filter_index, width, height):
        """Mosaic around where the telescope points now (do a GoTo first): width / height in % of one
        telephoto frame, 100-180. The telescope works out the panels (2 per side above 100 %) and stitches them."""
        width, height = int(width), int(height)
        if not (100 <= width <= 180 and 100 <= height <= 180) or (width == 100 and height == 100):
            raise ControlError("A mosaic needs a width or height above 1.0x (up to 1.8x).")
        payload = f_int(1, width) + f_int(2, height) + f_int(3, 0) + f_int(4, int(filter_index))
        return self._busy_retry(lambda: self._start_capture(filter_index, "start_mosaic", payload))

    def _start_capture(self, filter_index, cmd_name="start_capture", payload=None):
        """Start live stacking. Done as soon as the telescope replies OR reports that it is shooting:
        a DWARF mini starts but may never answer this command (field log, Dec 2026)."""
        self.state.pop("progress", None)
        module, cmd = C[cmd_name]
        ev = threading.Event()
        slot = [ev, None]
        with self._wlock:
            self._waiters[cmd] = slot
        sent_at = time.time()
        try:
            self.send_nowait(cmd_name, payload if payload is not None else f_int(1, int(filter_index)))
            deadline = sent_at + 15
            while time.time() < deadline:
                if ev.wait(0.25):
                    break
                if self._capture_started_at >= sent_at - 1 or self._last_progress_at >= sent_at:
                    self.log.write("   (telescope reports it is shooting - started)")
                    return
            if not self.alive:
                raise ControlError("Lost the connection to the telescope.")
            if slot[1] is None:
                self.log.write(f"!! no reply to {cmd_name} and no shooting notice after 15 s")
                raise ControlError("The telescope didn't answer in time (starting the shoot).")
            code = slot[1][0]
            if code != 0:
                err = ControlError(f"Starting the shoot didn't work: {dwarf_errors.describe(code)}.")
                err.code = code
                raise err
        finally:
            with self._wlock:
                if self._waiters.get(cmd) is slot:
                    del self._waiters[cmd]

    def stop_capture(self):
        """Stop the shoot, wait for the telescope to save it, then finish it (like Finish on the phone).
        A DWARF mini may not answer the stop command itself, so its 'stopped' notice also counts."""
        self._capture_running = False
        self._last_progress_at = 0.0
        self._user_stopping = True
        module, cmd = C["stop_capture"]
        ev = threading.Event()
        slot = [ev, None]
        with self._wlock:
            self._waiters[cmd] = slot
        sent_at = time.time()
        try:
            self.send_nowait("stop_capture")
            deadline = sent_at + 15
            while time.time() < deadline and not ev.is_set():
                if self._capture_state_at.get(3, 0) >= sent_at or self._capture_state_at.get(2, 0) >= sent_at:
                    self.log.write("   (telescope reports the shoot is stopping - done)")
                    break
                ev.wait(0.25)
            else:
                if not ev.is_set():
                    self.log.write("!! no reply to stop_capture and no stopped notice after 15 s")
            # wait (briefly) for it to finish saving the stacked image
            end = time.time() + 20
            while time.time() < end and self._capture_state_at.get(3, 0) < sent_at and self.alive:
                time.sleep(0.25)
            if self._capture_state_at.get(3, 0) >= sent_at or self._needs_finish:
                self._needs_finish = True
            self.finish_session()
        finally:
            self._user_stopping = False
            self.state["capturing"] = False
            with self._wlock:
                if self._waiters.get(cmd) is slot:
                    del self._waiters[cmd]

    def _finish_later(self):
        time.sleep(3)                         # let it finish saving first
        try:
            self.finish_session()
        except Exception as e:
            self.log.write(f"!! finishing the shoot failed: {e}")

    def finish_session(self, force=False):
        """Send GO_LIVE: the same as tapping Finish on the phone app's end-of-shoot screen. Without it
        the telescope refuses a new shoot as busy (CODE_ASTRO_FUNCTION_BUSY). Done = reply or the
        capture 'idle' notice. Never raises: returns True if the telescope confirmed."""
        if not (self._needs_finish or force) or not self.alive:
            return True
        with self._finish_lock:
            if not (self._needs_finish or force):
                return True
            module, cmd = C["go_live"]
            ev = threading.Event()
            slot = [ev, None]
            with self._wlock:
                self._waiters[cmd] = slot
            sent_at = time.time()
            self.log.write("   finishing the last shoot (same as Finish on the phone app)")
            try:
                self.send_nowait("go_live")
                deadline = sent_at + 15
                while time.time() < deadline:
                    if ev.wait(0.25):
                        code = slot[1][0] if slot[1] else -1
                        if code == 0:
                            break
                        self.log.write(f"   finish reply code {code} ({dwarf_errors.describe(code)})")
                        return False
                    if self._capture_state_at.get(0, 0) >= sent_at:
                        self.log.write("   (telescope reports idle - finished)")
                        break
                else:
                    self.log.write("!! no answer to finish after 15 s")
                    return False
                self._needs_finish = False
                return True
            finally:
                with self._wlock:
                    if self._waiters.get(cmd) is slot:
                        del self._waiters[cmd]

    def _busy_retry(self, fn):
        """Run fn; if the telescope says it's still busy with an old shoot, finish it and try once more."""
        self.finish_session()
        try:
            return fn()
        except ControlError as e:
            if getattr(e, "code", None) not in BUSY_CODES:
                raise
            self.log.write("   telescope busy with an earlier shoot: finishing it and trying again")
            self.finish_session(force=True)
            time.sleep(1)
            return fn()

    # ---------- schedules

    def get_schedules(self):
        code, data = self.request("sched_get_all", timeout=10)
        res = decode_all_schedules(data)
        if res["code"] != 0:
            raise ControlError(f"Couldn't read schedules: {dwarf_errors.describe(res['code'])}.")
        return res["schedules"]

    def delete_schedule(self, schedule_id):
        self.ok("sched_delete", f_str(1, schedule_id), what="Deleting the schedule")

    def sync_schedule(self, sched):
        """sched: dict from build_schedule(). Returns the reply code (0 = accepted)."""
        code, data = self.request("sched_sync", encode_schedule(sched, self.device_id or 2), timeout=15)
        if code != 0:
            friendly = {
                -16308: "The telescope only accepts a schedule within 12 hours of its start time.",
                -16301: "One of the time windows isn't valid (each must be whole minutes, end after start).",
            }.get(code, dwarf_errors.describe(code))
            raise ControlError(f"The telescope didn't accept the schedule: {friendly}")
        return code


# ---------------------------------------------------------------- schedule encoding

def minute(ts):
    ts = int(ts)
    return ts - ts % 60


def build_task(t, model):
    """t: {name, ra (hours), dec, start, end (epoch s), exposure (name), gain, filter_index, frames,
    mosaic: optional (width %, height %) 100-180 - frames are then per panel}"""
    idx = dict(exposures_for(model)).get(str(t["exposure"]))
    if idx is None:
        raise ControlError(f"{t['exposure']} s isn't available on this telescope ({t['name']}).")
    if int(t["filter_index"]) not in [f[1] for f in filters_for(model)]:
        raise ControlError(f"{t['name']}: that filter isn't on this telescope.")
    fname = next((f[0] for f in filters_for(model) if f[1] == int(t["filter_index"])), "Astro Filter")
    mw, mh = (t.get("mosaic") or (100, 100))
    mosaic = (int(mw), int(mh)) != (100, 100)
    return {
        "name": t["name"], "wellknownName": t.get("common") or t["name"],
        "ra": float(t["ra"]), "dec": float(t["dec"]),
        "startTime": minute(t["start"]), "endTime": minute(t["end"]),
        "shutterIndex": idx, "shutterName": str(t["exposure"]),
        # the gain value itself, like the official app (an old-table index here, e.g. 18 for 60, was read as
        # gain 18 and rounded to 20 - field-found Dec 29 2026)
        "gainIndex": int(t["gain"]), "gainName": str(int(t["gain"])),
        "count": int(t["frames"]), "stacked": None,
        "filterModeIndex": int(t["filter_index"]), "filterModeName": fname,
        "isMosaicMode": mosaic, "horizontalScale": int(mw) if mosaic else 100,
        "verticalScale": int(mh) if mosaic else 100, "rotation": -1,
        "atlasSortTypeValue": 0, "cometQueryName": "",
    }


def build_schedule(name, tasks, lat, lon, city, model, autofocus=False):
    built = [build_task(t, model) for t in tasks]
    for b in built:
        if b["endTime"] <= b["startTime"]:
            raise ControlError(f"{b['name']}: the end time must be after the start time.")
    built.sort(key=lambda b: b["startTime"])
    for a, b in zip(built, built[1:]):
        if b["startTime"] < a["endTime"] + 300:
            raise ControlError(f"Leave at least 5 minutes between {a['name']} and {b['name']}.")
    return {
        "id": str(uuid.uuid4()), "name": name, "tasks": built,
        "params": {"longitude": lon, "latitude": lat, "cityName": city or "", "focusMode": 1 if autofocus else 0,
                   "calibrationMode": 0},
    }


def encode_schedule(s, device_id):
    now = int(time.time())
    start = min(t["startTime"] for t in s["tasks"])
    end = max(t["endTime"] for t in s["tasks"])
    tasks = b"".join(
        f_msg(13, f_str(1, s["id"]) + f_str(2, json.dumps(t, ensure_ascii=False)) + f_int(5, now) + f_int(6, now) +
              f_str(7, str(uuid.uuid4())) + f_int(9, 1) + f_int(10, 2))      # param_version 1, like the official app
        for t in s["tasks"])
    msg = (f_str(1, s["id"]) + f_str(2, s["name"]) + f_int(3, device_id) + f_int(5, start) + f_int(6, end) +
           f_int(8, now) + f_int(9, now) + f_int(10, 1) + tasks + f_int(15, 1) +
           f_str(16, json.dumps(s["params"], ensure_ascii=False)) + f_int(17, now))
    return f_msg(1, msg)
