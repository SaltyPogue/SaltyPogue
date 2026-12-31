"""
Reads live status from a DWARF telescope: battery, storage, temperature and capture progress.

Read-only and short-lived: connects to ws://<ip>:9900, asks once, listens a few seconds, disconnects.
It never takes the "master lock", so the DWARFLAB app can still connect whenever it wants.

Messages used (from the community dwarf_python_api project, MIT licence):
  16405 GET_DEVICE_STATE_INFO (module 14)  -> ResGetDeviceStateInfo
        6 device_state_info { 3 charging_state{1 state}  4 storage_info{1 available 2 total 4 is_valid}
                              7 temperature{1 code 2 temp_c}  9 battery_info{1 percentage}
                              10 polar axis{1 azimuth 2 altitude, degrees (doubles)} - only in EQ mode }
        2 tele / 3 wide camera_state_info { 1 exclusive_state{ 1 capture_raw_state{1 state} ... }
                                            7 cmos_temperature{1 temp_c} }
  Notifications the telescope pushes:
        15201 battery %  (ComResWithInt: 1 value)       15202 charging (ComResWithInt)
        15203 storage    (StorageInfo)                  15243 temperature (Temperature)
        15209 / 15237 / 15263 capture progress { 1 total 2 update_type 3 current 4 stacked 7 target_name }
                              5 exp_index 6 gain_index (old gain table: 18 = gain 60, also on DWARF 3 / mini)
                              (15263 mosaic also: 8 horizontal_scale 9 vertical_scale 11 fov_id 12 fov_total)
"""

import socket
import struct
import time

from dwarf_schedule import (_WebSocket, _Closed, _parse, _int, _str, build_packet, decode_packet,
                            decode_all_schedules, ScheduleError, TelescopeBusy, CONTROL_PORT,
                            MODULE_SHOOTING_SCHEDULE, CMD_GET_ALL_SHOOTING_SCHEDULE)

MODULE_DEVICE_CONFIG = 14
CMD_GET_DEVICE_STATE_INFO = 16405
CMD_NOTIFY_ELE = 15201
CMD_NOTIFY_CHARGE = 15202
CMD_NOTIFY_SDCARD_INFO = 15203
CMD_NOTIFY_TEMPERATURE = 15243
PROGRESS_CMDS = {15209: "Telephoto", 15237: "Wide angle", 15263: "Mosaic"}

BUSY_STATUS = "Paused while the DWARFLAB app is connected"


def _sub(fields, num):
    v = fields.get(num, [None])[-1]
    return _parse(v) if isinstance(v, bytes) else None


def _plausible_temp(t):
    return t is not None and -60 <= t <= 120


def _storage_gb(available, total):
    """The library logs these as GB; fall back to MB if the numbers look like MB."""
    if total > 4096:
        return available / 1024.0, total / 1024.0
    return float(available), float(total)


def _mount_mode(dev):
    """'EQ' or 'ALT/AZ'. Worked out from replies of both telescopes, not from a published description: tilted
    for EQ, the telescope reports where its axis points (seen: azimuth 359.9 / 0.7, altitude 28.2 / 29.0 at
    latitude 28.5, i.e. at the pole); replies 20 bytes shorter, without it, are taken as alt-az, and so is an
    axis that points straight up."""
    ax = _sub(dev, 10)
    v = ax.get(2, [None])[-1] if ax else None
    if not isinstance(v, int):
        return "ALT/AZ"
    alt = abs(struct.unpack("<d", struct.pack("<Q", v))[0])
    return "EQ" if 1 < alt < 80 else "ALT/AZ"


def _camera_capturing(cam):
    if not cam:
        return False
    ex = _sub(cam, 1)
    if not ex:
        return False
    for field in (1, 6):            # capture_raw_state, capture_cali_frame_state (darks)
        st = _sub(ex, field)
        if st is not None and _int(st, 1, bits=32) == 1:    # OPERATION_STATE_RUNNING
            return True
    return False


def decode_state_info(data):
    f = _parse(data)
    out = {"code": _int(f, 7, bits=32)}
    dev = _sub(f, 6)
    if dev:
        out["mount"] = _mount_mode(dev)
        bat = _sub(dev, 9)
        if bat is not None:
            out["battery"] = max(0, min(100, _int(bat, 1, bits=32)))
        chg = _sub(dev, 3)
        if chg is not None:
            out["charging"] = _int(chg, 1, bits=32) == 2
        sto = _sub(dev, 4)
        if sto is not None and _int(sto, 2):
            out["storage_free"], out["storage_total"] = _storage_gb(_int(sto, 1), _int(sto, 2))
        tmp = _sub(dev, 7)
        if tmp is not None and _int(tmp, 1, bits=32) == 0 and _plausible_temp(_int(tmp, 2, bits=32)):
            out["temp_c"] = _int(tmp, 2, bits=32)
    tele, wide = _sub(f, 2), _sub(f, 3)
    out["capturing"] = _camera_capturing(tele) or _camera_capturing(wide)
    for cam in (tele, wide):
        if cam:
            ct = _sub(cam, 7)
            if ct is not None and 1 in ct and _plausible_temp(_int(ct, 1, bits=32)):
                out.setdefault("sensor_temp_c", _int(ct, 1, bits=32))
    return out


def decode_progress(data, cmd):
    """One progress message. The telescope sends three kinds (field 2, update_type):
    0 = only the frame count is new, 1 = only the stacked count is new, 2 = both.
    A count that isn't part of the update is left out of the message, so it must not be read as 0."""
    f = _parse(data)
    ut = _int(f, 2, bits=32)
    return {
        "total": _int(f, 1, bits=32), "update_type": ut,
        "current": _int(f, 3, bits=32), "stacked": _int(f, 4, bits=32),
        "has_current": ut in (0, 2), "has_stacked": ut in (1, 2) or 4 in f,
        "target": _str(f, 7), "kind": PROGRESS_CMDS.get(cmd, ""), "at": time.time(),
        # the settings the telescope is really using (missing on anything that doesn't send them)
        **({"exp_index": _int(f, 5, bits=32)} if 5 in f else {}),
        **({"gain": _int(f, 6, bits=32) * 10 // 3} if 6 in f else {}),
        # mosaic only (15263): which panel of how many (field 11 fov_id, 12 fov_total)
        **({"panel": _int(f, 11, bits=32), "panels": _int(f, 12, bits=32)} if cmd == 15263 and 12 in f else {}),
    }


def panel_text(p):
    """'panel 2 of 4' for a mosaic, else ''. The panel number may be counted from 0 or 1; once a 0 is seen
    it's taken as counted from 0."""
    if not p or not p.get("panels"):
        return ""
    n = p.get("panel", 0)
    if p.get("panel0") or n == 0:
        n += 1
    return f"panel {min(max(n, 1), p['panels'])} of {p['panels']}"


def shoot_key(p):
    """What makes one shoot different from the next, as far as its settings go."""
    return tuple(p.get(k) for k in ("target", "total", "exp_index", "gain"))


def running_filter(schedules, target):
    """Filter of the scheduled target being shot now ('Duo-Band'), or '' if the shoot isn't from a schedule."""
    target = (target or "").strip()
    for s in schedules:
        if s.get("state") != 2:
            continue
        for t in s.get("tasks") or []:
            p = t.get("params") or {}
            if t.get("state") == 1 and target and target in (str(p.get("name") or "").strip(),
                                                             str(p.get("wellknownName") or "").strip()):
                return str(p.get("filterModeName") or "").replace(" Filter", "").strip()
    return ""


def merge_progress(old, new):
    """Fold one progress message into what we already know about the shoot."""
    same_shoot = bool(old) and old.get("kind") == new.get("kind") and (
        not new.get("target") or not old.get("target") or new["target"] == old["target"])
    if same_shoot and new.get("has_current") and 0 < new["current"] < old.get("current", 0):
        same_shoot = False        # the frame count started over: a new shoot of the same target
    if same_shoot and any(k in old and k in new and old[k] != new[k] for k in ("exp_index", "gain")):
        same_shoot = False        # same target, other settings
    if not same_shoot:
        out = dict(new)
        if not new.get("has_current"):
            out["current"] = 0
        if not new.get("has_stacked"):
            out["stacked"] = 0
        if new.get("panels"):
            out["panel0"] = new.get("panel") == 0
        return out
    out = dict(old)
    out["at"] = new["at"]
    out["update_type"] = new.get("update_type", 0)
    if new.get("total"):
        out["total"] = new["total"]
    if new.get("target"):
        out["target"] = new["target"]
    for k in ("exp_index", "gain", "filter"):
        if k in new:
            out[k] = new[k]
    if new.get("panels"):
        out["panel"], out["panels"] = new.get("panel", 0), new["panels"]
        out["panel0"] = bool(old.get("panel0") or new.get("panel") == 0)   # counted from 0?
    # a count never drops back to 0 in the middle of a shoot; a 0 here means the message didn't carry it
    if new.get("has_current") and (new["current"] or not old.get("current")):
        out["current"] = new["current"]
    if new.get("has_stacked") and (new["stacked"] or not old.get("stacked")):
        out["stacked"] = new["stacked"]
    # a merged result may itself be merged again (e.g. a status read into the screen's copy): keep track of
    # every count it holds, not just the ones in the last message
    out["has_current"] = bool(old.get("has_current") or new.get("has_current"))
    out["has_stacked"] = bool(old.get("has_stacked") or new.get("has_stacked"))
    return out


def fetch_status(ip, listen=2.0, capture_listen=7.0, timeout=6.0, want_filter=None):
    """One short visit to the telescope. Returns a dict of whatever it reported.
    want_filter(progress) -> True: also read the saved schedules on this visit, to learn the filter of the
    target being shot (the progress messages carry exposure and gain but not the filter)."""
    try:
        ws = _WebSocket(ip, CONTROL_PORT, timeout=timeout)
    except ScheduleError:
        raise
    except OSError:
        raise ScheduleError("Can't reach the telescope")
    status = {}
    try:
        ws.send_binary(build_packet(MODULE_DEVICE_CONFIG, CMD_GET_DEVICE_STATE_INFO))
        start = time.monotonic()
        deadline = start + timeout
        got_state = False
        asked = answered = False              # the schedule read
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            ws.sock.settimeout(max(0.05, remaining))
            try:
                op, payload = ws.recv_message()
            except socket.timeout:
                break
            if op != 0x2:
                continue
            try:
                pkt = decode_packet(payload)
                cmd, data = pkt["cmd"], pkt["data"]
                if cmd == CMD_GET_DEVICE_STATE_INFO:
                    info = decode_state_info(data)
                    for k, v in info.items():
                        status.setdefault(k, v)       # pushed notifications are fresher
                    got_state = True
                    # listen a little for pushed notifications; longer if a capture is running
                    wait = capture_listen if info.get("capturing") and "progress" not in status else listen
                    deadline = start + max(wait, time.monotonic() - start + 0.3)
                elif cmd == CMD_NOTIFY_ELE:
                    v = _int(_parse(data), 1, bits=32)
                    if 0 <= v <= 100:
                        status["battery"] = v
                elif cmd == CMD_NOTIFY_CHARGE:
                    status["charging"] = _int(_parse(data), 1, bits=32) == 2
                elif cmd == CMD_NOTIFY_SDCARD_INFO:
                    sf = _parse(data)
                    if _int(sf, 2):
                        status["storage_free"], status["storage_total"] = _storage_gb(_int(sf, 1), _int(sf, 2))
                elif cmd == CMD_NOTIFY_TEMPERATURE:
                    tf = _parse(data)
                    if _int(tf, 1, bits=32) == 0 and _plausible_temp(_int(tf, 2, bits=32)):
                        status["temp_c"] = _int(tf, 2, bits=32)
                elif cmd in PROGRESS_CMDS:
                    status["progress"] = merge_progress(status.get("progress"), decode_progress(data, cmd))
                    status["capturing"] = True
                    if want_filter and not asked and want_filter(status["progress"]):
                        asked = True
                        ws.send_binary(build_packet(MODULE_SHOOTING_SCHEDULE, CMD_GET_ALL_SHOOTING_SCHEDULE))
                        deadline = time.monotonic() + 3
                    elif got_state and (answered or not asked):
                        deadline = min(deadline, time.monotonic() + 0.3)
                elif cmd == CMD_GET_ALL_SHOOTING_SCHEDULE and asked:
                    answered = True
                    res = decode_all_schedules(data)
                    if res["code"] == 0:
                        status["progress"]["filter"] = running_filter(res["schedules"],
                                                                      status["progress"].get("target"))
                    if got_state:
                        deadline = min(deadline, time.monotonic() + 0.3)
            except ValueError:
                continue
        if not got_state and not status:
            raise ScheduleError("The telescope didn't answer")
        return status
    except _Closed as c:
        if c.code == 4409:
            raise TelescopeBusy(BUSY_STATUS)
        raise ScheduleError("The telescope closed the connection")
    except OSError:
        raise ScheduleError("Connection to the telescope dropped")
    finally:
        ws.close()
