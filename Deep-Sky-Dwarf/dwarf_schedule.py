"""
Reads the shooting schedule stored on a DWARF telescope (the "Schedule" feature of the DWARFLAB app).

Uses only the Python standard library: a tiny WebSocket client plus a tiny protobuf
encoder/decoder, so the viewer needs no extra packages.

Protocol (from the community dwarf_python_api project, MIT licence):
  ws://<ip>:9900  binary frames, each a protobuf WsPacket:
    1 major_version=1  2 minor_version=20  3 device_id=4  4 module_id  5 cmd  6 type  7 data  8 client_id
  Module 13 = shooting schedule.  CMD 16102 = get all shooting schedules (read only).
  Close code 4409 = DEVICE_OCCUPIED (another client, usually the official app, is connected).
"""

import base64
import json
import os
import socket
import struct
import time
from datetime import datetime

CONTROL_PORT = 9900
CLIENT_ID = "0000DAF2-0000-1000-8000-00805F9B34FB"
MODULE_SHOOTING_SCHEDULE = 13
CMD_GET_ALL_SHOOTING_SCHEDULE = 16102


class ScheduleError(Exception):
    """Error with a plain-English message for the user."""


class TelescopeBusy(ScheduleError):
    pass


# --------------------------------------------------------------------------- protobuf (wire format)

def _varint(n):
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _field_varint(num, value):
    return _varint(num << 3) + _varint(value) if value else b""


def _field_bytes(num, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return _varint((num << 3) | 2) + _varint(len(data)) + data if data else b""


def _read_varint(buf, i):
    shift = result = 0
    while True:
        if i >= len(buf):
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 70:
            raise ValueError("bad varint")


def _parse(buf):
    """Return {field_number: [values]} ; varints as int, length-delimited as bytes."""
    fields = {}
    i = 0
    while i < len(buf):
        key, i = _read_varint(buf, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            val, i = _read_varint(buf, i)
        elif wt == 2:
            ln, i = _read_varint(buf, i)
            val = bytes(buf[i:i + ln])
            i += ln
        elif wt == 1:
            val = struct.unpack_from("<Q", buf, i)[0]
            i += 8
        elif wt == 5:
            val = struct.unpack_from("<I", buf, i)[0]
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        fields.setdefault(num, []).append(val)
    return fields


def _int(fields, num, default=0, bits=64):
    v = fields.get(num, [default])[-1]
    if not isinstance(v, int):
        return default
    v &= (1 << 64) - 1
    if v >= 1 << 63:          # negative numbers are sent as 10-byte two's complement
        v -= 1 << 64
    if bits == 32:
        v = ((v + (1 << 31)) % (1 << 32)) - (1 << 31)
    return v


def _str(fields, num):
    v = fields.get(num, [b""])[-1]
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else ""


def build_packet(module_id, cmd, data=b"", msg_type=0):
    return (_field_varint(1, 1) + _field_varint(2, 20) + _field_varint(3, 4) +
            _field_varint(4, module_id) + _field_varint(5, cmd) + _field_varint(6, msg_type) +
            _field_bytes(7, data) + _field_bytes(8, CLIENT_ID))


def decode_packet(raw):
    f = _parse(raw)
    return {
        "module_id": _int(f, 4), "cmd": _int(f, 5), "type": _int(f, 6),
        "device_id": _int(f, 3), "data": f.get(7, [b""])[-1],
    }


# --------------------------------------------------------------------------- schedule messages

def _decode_task(raw):
    f = _parse(raw)
    try:
        params = json.loads(_str(f, 2) or "{}")
        if not isinstance(params, dict):
            params = {}
    except ValueError:
        params = {}
    return {
        "params": params,
        "state": _int(f, 3, bits=32),
        "code": _int(f, 4, bits=32),
        "task_id": _str(f, 7),
    }


def _decode_schedule(raw):
    f = _parse(raw)
    try:
        params = json.loads(_str(f, 16) or "{}")
        if not isinstance(params, dict):
            params = {}
    except ValueError:
        params = {}
    return {
        "id": _str(f, 1),
        "name": _str(f, 2),
        "start": _int(f, 5),
        "end": _int(f, 6),
        "result": _int(f, 7, bits=32),
        "state": _int(f, 10, bits=32),
        "lock": _int(f, 11, bits=32),
        "tasks": [_decode_task(t) for t in f.get(13, []) if isinstance(t, bytes)],
        "params": params,
    }


def decode_all_schedules(data):
    f = _parse(data)
    return {
        "code": _int(f, 2, bits=32),
        "schedules": [_decode_schedule(s) for s in f.get(1, []) if isinstance(s, bytes)],
    }


# --------------------------------------------------------------------------- minimal WebSocket client

class _WebSocket:
    def __init__(self, host, port, timeout=8.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ScheduleError("The telescope closed the connection.")
            resp += chunk
            if len(resp) > 65536:
                raise ScheduleError("Unexpected reply from the telescope.")
        head, self._buf = resp.split(b"\r\n\r\n", 1)
        if b" 101" not in head.split(b"\r\n", 1)[0]:
            raise ScheduleError("The telescope did not accept the connection.")

    def _recv_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ScheduleError("The telescope closed the connection.")
            self._buf += chunk
        data, self._buf = self._buf[:n], self._buf[n:]
        return data

    def send_binary(self, payload, opcode=0x2):
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + mask + masked)

    def recv_message(self):
        """Return (opcode, payload) for the next complete data message. Handles ping/close."""
        message, msg_op = b"", None
        while True:
            b0, b1 = self._recv_exact(2)
            fin, op = b0 & 0x80, b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if b1 & 0x80 else None
            payload = self._recv_exact(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if op == 0x8:   # close
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1000
                raise _Closed(code, payload[2:].decode("utf-8", "ignore"))
            if op == 0x9:   # ping -> pong
                self.send_binary(payload, opcode=0xA)
                continue
            if op == 0xA:
                continue
            if op in (0x1, 0x2):
                msg_op, message = op, payload
            elif op == 0x0:
                message += payload
            if fin:
                return msg_op, message

    def close(self):
        try:
            self.send_binary(struct.pack("!H", 1000), opcode=0x8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class _Closed(Exception):
    def __init__(self, code, reason=""):
        super().__init__(code, reason)
        self.code, self.reason = code, reason


BUSY_MESSAGE = ("The telescope is busy talking to the DWARFLAB app, so it won't share its schedule right now.\n"
                "Close the DWARFLAB app on your phone or tablet (or disconnect it), then click Refresh.")


def fetch_schedules(ip, timeout=8.0):
    """Ask the telescope for every shooting schedule it has stored. Returns a list of schedule dicts."""
    try:
        ws = _WebSocket(ip, CONTROL_PORT, timeout=timeout)
    except ScheduleError:
        raise
    except OSError:
        raise ScheduleError("Couldn't reach the telescope. Make sure it's turned on and on the same Wi-Fi.")
    try:
        ws.send_binary(build_packet(MODULE_SHOOTING_SCHEDULE, CMD_GET_ALL_SHOOTING_SCHEDULE))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            op, payload = ws.recv_message()
            if op != 0x2:
                continue
            try:
                pkt = decode_packet(payload)
            except ValueError:
                continue
            if pkt["cmd"] != CMD_GET_ALL_SHOOTING_SCHEDULE:
                continue        # status notifications etc.
            res = decode_all_schedules(pkt["data"])
            if res["code"] != 0:
                raise ScheduleError(f"The telescope couldn't read its schedule (error {res['code']}).")
            return res["schedules"]
        raise ScheduleError("The telescope didn't answer in time. Click Refresh to try again.")
    except _Closed as c:
        if c.code == 4409:
            raise TelescopeBusy(BUSY_MESSAGE)
        raise ScheduleError(f"The telescope ended the connection (code {c.code}). Click Refresh to try again.")
    except socket.timeout:
        raise ScheduleError("The telescope didn't answer in time. Click Refresh to try again.")
    except OSError:
        raise ScheduleError("The connection to the telescope dropped. Click Refresh to try again.")
    finally:
        ws.close()


# --------------------------------------------------------------------------- plain-English formatting

SCHEDULE_STATE = {
    0: ("Saved", "planned"),
    1: ("Planned", "planned"),
    2: ("Shooting now", "active"),
    3: ("Finished", "done"),
    4: ("Expired", "expired"),
}
SCHEDULE_RESULT = {
    0: "",
    1: "all targets completed",
    2: "some targets completed",
    3: "no targets completed",
}
TASK_STATE = {
    0: ("Waiting", "planned"),
    1: ("Shooting now", "active"),
    2: ("Done", "done"),
    3: ("Failed", "failed"),
    4: ("Interrupted", "failed"),
}


def to_datetime(t):
    """Device times may be epoch seconds or milliseconds."""
    if not t or t <= 0:
        return None
    if t > 10 ** 11:
        t = t / 1000.0
    try:
        return datetime.fromtimestamp(t)
    except (OverflowError, OSError, ValueError):
        return None


def _clock(dt):
    return dt.strftime("%I:%M %p").lstrip("0")


def format_window(start, end):
    s, e = to_datetime(start), to_datetime(end)
    if not s:
        return "time not set"
    day = s.strftime("%a %b %d, %Y").replace(" 0", " ")
    if not e:
        return f"{day}  {_clock(s)}"
    if e.date() == s.date():
        return f"{day}   {_clock(s)} - {_clock(e)}"
    return f"{day} {_clock(s)}  to  {e.strftime('%a %b %d').replace(' 0', ' ')} {_clock(e)}"


def format_duration(start, end):
    s, e = to_datetime(start), to_datetime(end)
    if not s or not e or e <= s:
        return ""
    mins = int((e - s).total_seconds() // 60)
    h, m = divmod(mins, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def sort_schedules(schedules):
    """Running first, then upcoming (soonest first), then past ones (most recent first)."""
    now = time.time()

    def key(s):
        st = s.get("state", 0)
        start = to_datetime(s.get("start"))
        ts = start.timestamp() if start else 0
        if st == 2:
            return (0, ts)
        if st in (0, 1) and (not ts or ts >= now - 86400):
            return (1, ts)
        return (2, -ts)

    return sorted(schedules, key=key)


def filter_text(name):
    """How a filter is shown: 'Astro', 'VIS', 'Duo-Band (HO)' (it goes by both names)."""
    name = str(name or "").replace(" Filter", "").strip()
    return "Duo-Band (HO)" if name.lower().replace(" ", "-").startswith("duo") else name


def describe_task(task):
    """Return (title, details, (state_label, state_kind)) for one target in a schedule."""
    p = task.get("params", {})
    name = p.get("name") or p.get("wellknownName") or "Unnamed target"
    common = p.get("wellknownName")
    title = name if not common or common == name else f"{name}  ({common})"
    bits = []
    win = format_window(p.get("startTime"), p.get("endTime"))
    if p.get("startTime"):
        s, e = to_datetime(p.get("startTime")), to_datetime(p.get("endTime"))
        if s:
            bits.append(f"{_clock(s)} - {_clock(e)}" if e else _clock(s))
    elif win != "time not set":
        bits.append(win)
    if p.get("shutterName"):
        bits.append(f"{p['shutterName']} s exposures")
    if p.get("gainName") not in (None, ""):
        bits.append(f"gain {p['gainName']}")
    if p.get("count"):
        bits.append(f"{p['count']} frames")
    if p.get("filterModeName"):
        bits.append(f"filter: {filter_text(p['filterModeName'])}")
    if p.get("isMosaicMode"):
        bits.append("mosaic")
    state = TASK_STATE.get(task.get("state", 0), ("Unknown", "planned"))
    if task.get("code") and state[1] == "failed":
        state = (f"{state[0]} (error {task['code']})", state[1])
    return title, "   ·   ".join(bits), state
