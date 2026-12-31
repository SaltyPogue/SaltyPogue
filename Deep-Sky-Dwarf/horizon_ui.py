"""
Horizon map window and the telescope scan that fills it (mixed into the App like ControlUI).

Scan: the telescope (calibrated, level, alt-az) is sent round a grid of directions; at each one the
wide-angle picture is read as soon as the move is done (no need to wait for plate solving, which can't
work on a tree anyway), and dwarf_horizon turns the pictures into a horizon profile and a panorama.
"""
import threading
import time
import tkinter as tk
from datetime import datetime, timezone

import numpy as np
from PIL import Image, ImageTk

import dwarf_control as dc
import dwarf_horizon as dh
from theme import (FONT, C_TEXT, C_DIM, C_ACCENT, C_ACCENT_HOVER, C_PANEL, C_FIELD, C_LINE, C_GOOD, C_WARN,
                   C_BAD)

try:
    import cv2
except ImportError:
    cv2 = None

CANVAS_W, CANVAS_H = 960, 300
SWEEP_SPEED = 0.3            # joystick speed (0..1). At full speed a DWARF 3 goes from stop to stop in about 10 s:
                             # too fast to measure in twilight (the video saw 49 degrees of it)
TILT = 0.75                  # second ring: tilted up by this much of the picture height (25 % overlap)


class SweepTrack:
    """Where the camera points, relative to where the sweep began, measured from the video: each new
    frame is compared with the last one (phase correlation). When the picture is too plain to measure
    (open sky), the turning rate fills in."""

    def __init__(self, reader, fov):
        self.reader, self.fov = reader, fov
        self.prev, self.last_id, self.t = None, -1, None
        self.yaw = self.pitch = 0.0
        self.rate = None                 # deg/s, once a ring has been timed
        self.rate_from_turn = False
        self.moving = (0, 0)             # commanded direction: (yaw sign, pitch sign)
        self.vel = (0.0, 0.0)            # last measured speed (deg/s)

    def step(self, alt_now):
        frame, fid = self.reader.latest()
        if frame is None or fid == self.last_id:
            time.sleep(0.03)
            return None, None
        self.last_id = fid
        now = time.time()
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        H0, W0 = gray.shape
        rect = dh.Rectifier.get(self.fov, W0, H0, alt_now)
        cur = rect(gray)
        dt = (now - self.t) if self.t else 0.0
        measured = False
        if self.prev is not None and self.prev.shape == cur.shape and dt > 0:
            dx, dy, resp = dh.measure_shift(self.prev, cur)
            h, w = cur.shape
            if resp > 0.35 and abs(dx) < w * 0.4 and abs(dy) < h * 0.4:
                # in the azimuth / altitude grid: turning right moves things left, tilting up moves them down
                vy, vp = -dx * rect.deg_px / dt, dy * rect.deg_px / dt
                self.yaw += vy * dt
                self.pitch += vp * dt
                self.vel = (0.7 * self.vel[0] + 0.3 * vy, 0.7 * self.vel[1] + 0.3 * vp)
                measured = True
        if not measured and dt > 0 and self.prev is not None:
            # too plain to measure (open sky, a long flat roof): carry on at the speed it was going
            if self.rate:
                vy, vp = self.rate * self.moving[0], self.rate * self.moving[1]
            else:
                vy, vp = self.vel
            self.yaw += vy * dt
            self.pitch += vp * dt
        self.prev, self.t = cur, now
        return frame, cur


class HorizonUI:
    # ------------------------------------------------------------------ the scan (background thread)

    def _grab_wide(self, reader, count=6, timeout=15.0):
        """Average a few new wide-angle pictures (less noise at night). BGR uint8, or None."""
        frames, last_id, t0 = [], -1, time.time()
        while len(frames) < count and time.time() - t0 < timeout:
            frame, fid = reader.latest()
            if frame is not None and fid != last_id:
                frames.append(frame.astype(np.float32))
                last_id = fid
            time.sleep(0.15)
        if not frames:
            return None
        return (sum(frames) / len(frames)).clip(0, 255).astype(np.uint8)

    def _goto_and_wait_moved(self, ra, dec, stop, limit=120):
        """Start a GoTo and return once the telescope has stopped moving (it then plate-solves, which can't
        work on trees; the picture is taken without waiting for that). Returns (moved_ok, note)."""
        ctl = self.control
        result = {}

        def run():
            try:
                ctl.goto_dso(ra, dec, "Horizon scan")
                result["ok"] = True
            except Exception as e:          # "ended without locking on" is normal here
                result["err"] = e
        th = threading.Thread(target=run, daemon=True)
        t0 = time.time()
        ctl.state["goto"] = "idle"
        th.start()
        seen_moving = False
        while time.time() - t0 < limit and not stop.is_set():
            g = ctl.state.get("goto")
            if g == "running":
                seen_moving = True
            elif seen_moving and g in ("plate solving", "stopped", "idle"):
                break
            if not th.is_alive():
                break
            time.sleep(0.25)
        err = result.get("err")
        if err is not None and not seen_moving:
            return False, str(err)
        return True, ""

    def run_horizon_scan(self, progress, stop):
        """Scan the horizon. progress(dict) is called (from this thread) with what's happening.
        Returns the new map (dict) - saved to disk already."""
        ctl = self.control
        loc = self.location()
        if not loc:
            raise dc.ControlError("Set your location in Settings first.")
        lat, lon = loc[0], loc[1]
        if dh.sun_altitude(lat, lon) > -8:
            raise dc.ControlError("The scan runs at night only: the telescope must never be pointed near the Sun.")
        fw, fh = dh.WIDE_FOV.get(ctl.model, dh.WIDE_FOV["dwarf3"])
        pts = dh.plan_pointings(fw, fh)
        reader = self.new_stream_reader(ctl.ip, "wide")
        frames, rgbs, unclear = [], [], 0
        try:
            progress({"stage": "Waiting for the wide-angle picture...", "i": 0, "n": len(pts)})
            t0 = time.time()
            while reader.latest()[0] is None and time.time() - t0 < 25 and not stop.is_set():
                time.sleep(0.3)
            if reader.latest()[0] is None:
                raise dc.ControlError("The wide-angle camera isn't sending a picture.")
            for i, (az, alt) in enumerate(pts, 1):
                if stop.is_set():
                    break
                ra, dec = dh.altaz_to_radec(az, alt, lat, lon, datetime.now(timezone.utc))
                progress({"stage": f"Picture {i} of {len(pts)}: moving to azimuth {az:.0f}\u00b0, "
                                   f"altitude {alt:.0f}\u00b0", "i": i - 1, "n": len(pts)})
                moved, note = self._goto_and_wait_moved(ra, dec, stop)
                if stop.is_set():
                    break
                if not moved:
                    ctl.log.write(f"   horizon scan: no move to az {az} alt {alt}: {note}")
                    progress({"stage": f"Picture {i}: the telescope didn't move there ({note[:60]})",
                              "i": i, "n": len(pts)})
                    continue
                time.sleep(2.5)                       # let the picture settle after the move
                img = self._grab_wide(reader)
                try:
                    ctl.stop_goto()                   # stop plate solving / tracking; on to the next one
                except Exception:
                    pass
                if img is None:
                    continue
                H0, W0 = img.shape[:2]
                scale = 640 / W0 if W0 > 640 else 1.0
                small = cv2.resize(img, (int(W0 * scale), int(H0 * scale)), interpolation=cv2.INTER_AREA)
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                r = dh.analyze_frame(gray)
                unclear += 0 if r["ok"] else 1
                h, w = gray.shape
                frames.append({"az": az, "alt": alt, "W": w, "H": h, **r})
                rgbs.append({"az": az, "alt": alt, "img": small, "yaw": az, "pitch": alt, "alt_guess": 0.0,
                             "ring": "Night"})
                ctl.log.write(f"   horizon scan {i}/{len(pts)}: az {az} alt {alt} contrast {r['contrast']:.2f}"
                              f"{'' if r['ok'] else ' (no clear edge)'}")
                progress({"stage": f"Picture {i} of {len(pts)} taken", "i": i, "n": len(pts), "frame": small})
        finally:
            reader.stop()
        if len(frames) < max(3, len(pts) // 3):
            raise dc.ControlError(f"Only {len(frames)} of {len(pts)} pictures were taken - not enough for a map."
                                  if not stop.is_set() else "Scan stopped.")
        progress({"stage": "Working out the horizon...", "i": len(pts), "n": len(pts)})
        prof, missing = dh.build_profile(frames, fw, fh)
        pano = dh.panorama(rgbs, fw, fh)
        name = dh.current_site() or "My spot"
        cv2.imwrite(dh.panorama_path(name), pano, [cv2.IMWRITE_JPEG_QUALITY, 88])
        hmap = dh.new_map(prof, lat, lon, ctl.model, missing, len(frames), unclear, name)
        hmap.update({"method": "night", "aligned": True, "height_checked": True, "north_from": "calibration",
                     "fov": [fw, fh]})
        dh.save(hmap)
        dh.save_frames(name, rgbs)
        return hmap

    # ------------------------------------------------------------------ twilight sweep (video while turning)

    def _joystick_holder(self, cmd, speed, done):
        """Repeats the current joystick command (cmd["angle"], or None = stopped) every 0.1 s."""
        def run():
            was = None
            while not done.is_set():
                ang = cmd.get("angle")
                try:
                    if ang is None:
                        if was is not None:
                            self.control.joystick_stop()
                    else:
                        self.control.joystick(ang, speed)
                except Exception:
                    break
                was = ang
                time.sleep(0.1)
            try:
                self.control.joystick_stop()
            except Exception:
                pass
        th = threading.Thread(target=run, daemon=True)
        th.start()
        return th

    def _ring(self, tr, cmd, direction, alt_guess, stop, progress, label, frames, full_turn=405.0, max_s=300.0,
              guard=None, from_end=False):
        """One full turn (+ overlap) at a steady speed. The stepper motor turns at a constant rate, so each
        picture's direction comes from its time; the rate comes from timing the turn (time_turn).
        If the turn can't be timed (a plain sky all round), the video-measured turning is kept.
        guard() is called every few seconds and raises to end the sweep (the Sun is coming up).
        Returns (True if the turn was timed, degrees turned, True if it came to the end of its range)."""
        fw, fh = tr.fov
        cmd["angle"] = 90 if direction > 0 else 270
        tr.moving = (direction, 0)
        t0 = time.time()
        first = None
        n0 = len(frames)
        last_keep = None
        track, blocked, checked = [], None, t0
        while not stop.is_set() and time.time() - t0 < max_s:
            frame, cur = tr.step(alt_guess + tr.pitch)
            if frame is None:
                continue
            now = tr.t
            if guard and now - checked > 3:
                guard()
                checked = now
            track.append((now, tr.yaw))
            blocked = self.control.joystick_blocked_since(t0)
            if blocked is None and now - t0 > 17:            # no pauses, but the picture isn't turning either
                past = [p for p in track if p[0] >= now - 15]
                ys = [p[1] for p in past]
                if abs(ys[-1] - ys[0]) < 5 and max(ys) - min(ys) < 20:       # still, or rocking in place
                    blocked = past[0][0]
            if blocked is not None:
                break
            if first is None and now - t0 > 1.2:        # past the speed-up
                first = (tr.yaw, now)
            turned = abs(tr.yaw - first[0]) if first else 0.0
            if last_keep is None or abs(tr.yaw - last_keep) >= 3.0 or now - frames[-1]["t"] >= 0.5:
                small = cv2.resize(frame, (dh.SWEEP_W * 2, int(dh.SWEEP_W * 2 * frame.shape[0] / frame.shape[1])),
                                   interpolation=cv2.INTER_AREA)
                frames.append({"yaw": tr.yaw, "pitch": tr.pitch, "alt_guess": alt_guess, "img": small, "ring": label,
                               "t": now, "steady": first is not None})
                last_keep = tr.yaw
                progress({"stage": f"{label}: turned about {min(turned, 360):.0f}\u00b0 of 360\u00b0"})
            if first is not None and turned >= full_turn:   # a little extra: the measured turning is approximate
                break
        cmd["angle"] = None
        tr.moving = (0, 0)
        t_end = tr.t
        if blocked is not None:                         # forget the bouncing at the end of the range
            tr.vel = (0.0, 0.0)
            frames[n0:] = [f for f in frames[n0:] if f["t"] <= blocked]
            tr.yaw = [p[1] for p in track if p[0] <= blocked][-1] if track[0][0] <= blocked else track[0][1]
            t_end = blocked
            self.control.log.write(f"   {label}: end of the turning range (or not turning) after "
                                   f"{blocked - t0:.1f} s")
        if first is None or t_end <= first[1]:
            return False, 0.0, blocked is not None
        ring = [f for f in frames[n0:] if f["steady"]]
        t_turn = self.time_turn(ring, tr.fov, alt_guess + tr.pitch, direction)
        try:
            self.control.log.write(f"   {label}: measured {abs(tr.yaw - first[0]):.0f} deg in {t_end - first[1]:.1f} s; "
                                   f"full turn timed at {t_turn if t_turn is None else round(t_turn, 2)} s")
        except Exception:
            pass
        y0, tf = first
        if t_turn:
            tr.rate = 360.0 / t_turn
            tr.rate_from_turn = True
        elif from_end and blocked is not None and 150 <= abs(tr.yaw - track[0][1]) < 330:
            # it went from one end of its range to the other. GoTo reaches every direction, so that is a full
            # turn at least; the video saw less of it than there was
            tr.rate = 360.0 / (t_end - t0)
            tr.rate_from_turn = True
        if tr.rate and tr.rate_from_turn:
            for f in frames[n0:]:
                if f["t"] >= tf:
                    f["yaw"] = y0 + direction * tr.rate * (f["t"] - tf)
            tr.yaw = y0 + direction * tr.rate * (t_end - tf)
        elif tr.rate is None and t_end - tf > 5:
            tr.rate = abs(tr.yaw - y0) / (t_end - tf)
        return bool(t_turn), abs(tr.yaw - y0), blocked is not None

    @staticmethod
    def time_turn(ring, fov, alt, direction):
        """Seconds for one full turn: each early picture is compared with the pictures taken about one turn
        later; where they line up (nearly no shift) gives the turn time. Many independent pairs must agree,
        so a stretch of trees that merely looks similar doesn't fool it."""
        fw, fh = fov
        if len(ring) < 20:
            return None
        y0, t0 = ring[0]["yaw"], ring[0]["t"]
        span = abs(ring[-1]["yaw"] - y0)
        if span < 360:
            return None
        r0 = span / (ring[-1]["t"] - t0)                # rough rate from the measured turning
        def prep(f):
            if "_p" not in f:
                g = cv2.cvtColor(f["img"], cv2.COLOR_BGR2GRAY)
                rect = dh.Rectifier.get(fov, g.shape[1], g.shape[0], alt)
                f["_p"], f["_dpx"] = rect(g), rect.deg_px
            return f["_p"]
        est = []
        early = [f for f in ring if abs(f["yaw"] - y0) < 40]
        for e in early[:14]:
            target = e["t"] + 360.0 / r0
            late = [f for f in ring if abs(f["t"] - target) < (360.0 / r0) * 0.1]
            best = None
            for l in late:
                dx, dy, resp = dh.measure_shift(prep(e), prep(l))
                beyond = -dx * e["_dpx"] * direction
                if resp > 0.25 and abs(beyond) < 8 and (best is None or abs(beyond) < abs(best[1])):
                    best = (l, beyond, resp)
            if best:
                l, beyond, _ = best
                est.append(l["t"] - e["t"] - beyond / r0)
        if len(est) < 3:
            return None
        med = float(np.median(est))
        agree = [x for x in est if abs(x - med) < med * 0.015]
        if len(agree) < max(3, len(est) * 0.6):
            return None
        t = float(np.mean(agree))
        # the measured turning is only approximate, but a timing far from it is a false match
        return t if abs(360.0 / t - r0) < r0 * 0.15 else None

    def _match_rings(self, ring1, ring2, fov, overlap):
        """Line ring 2 up with ring 1 using the band of sky and treetops both see, compared on the azimuth /
        altitude grid. Returns (yaw correction, pitch correction) in degrees, or (0, 0) if nothing matches."""
        if not ring1 or not ring2:
            return 0.0, 0.0
        y1 = np.array([f["yaw"] % 360 for f in ring1])
        dxs, dys = [], []
        for f2 in ring2[::2]:
            i = int(np.argmin(np.abs((y1 - f2["yaw"] % 360 + 180) % 360 - 180)))
            f1 = ring1[i]
            g1 = cv2.cvtColor(f1["img"], cv2.COLOR_BGR2GRAY)
            g2 = cv2.cvtColor(f2["img"], cv2.COLOR_BGR2GRAY)
            r1 = dh.Rectifier.get(fov, g1.shape[1], g1.shape[0], f1["alt_guess"] + f1["pitch"])
            r2 = dh.Rectifier.get(fov, g2.shape[1], g2.shape[0], f2["alt_guess"] + f2["pitch"])
            p1, p2 = r1(g1), r2(g2)
            lo = max(r1.top_alt - p1.shape[0] * r1.deg_px, r2.top_alt - p2.shape[0] * r2.deg_px)
            hi = min(r1.top_alt, r2.top_alt)
            rows = int((hi - lo) / r1.deg_px)
            if rows < 12:
                continue
            a1 = int((r1.top_alt - hi) / r1.deg_px)
            a2 = int((r2.top_alt - hi) / r2.deg_px)
            b1, b2 = p1[a1:a1 + rows], p2[a2:a2 + rows]
            if b1.shape != b2.shape:
                continue
            dx, dy, resp = dh.measure_shift(b1, b2)
            if resp < 0.15:
                continue
            seen = -dx * r1.deg_px                       # how far ring 2's picture really is from ring 1's
            thought = (f2["yaw"] - f1["yaw"] + 180) % 360 - 180
            dxs.append(seen - thought)
            dys.append(-dy * r1.deg_px)                  # >0: ring 2 is really higher than thought
        try:
            self.control.log.write(f"   ring match: {len(dxs)} matches; turn {np.round(dxs[:8], 1).tolist()}, "
                                   f"tilt {np.round(dys[:8], 1).tolist()}")
        except Exception:
            pass
        if len(dxs) < 3:
            return 0.0, 0.0
        q1, q3 = np.percentile(dxs, [25, 75])
        if q3 - q1 > 2.5 or abs(np.median(dxs)) > 10:
            return 0.0, 0.0                          # the matches disagree: trust the measured turning instead
        return float(np.median(dxs)), float(np.median(dys))

    def _settle(self, tr, seconds, alt_now):
        t0 = time.time()
        while time.time() - t0 < seconds:
            tr.step(alt_now)

    def run_horizon_sweep(self, progress, stop):
        """Twilight sweep: one or two full turns while reading the wide-angle video. Returns the new map."""
        ctl = self.control
        loc = self.location()
        if not loc:
            raise dc.ControlError("Set your location in Settings first.")
        lat, lon = loc[0], loc[1]
        now = datetime.now(timezone.utc)
        sun_az, sun_alt = dh.sun_azalt(lat, lon, now)
        if sun_alt > -0.5:
            raise dc.ControlError("Wait until the Sun has set: the telescope turns all the way round and must "
                                  "never sweep across the Sun. Best in the 30 minutes after sunset (or before "
                                  "sunrise).")

        def guard():
            if dh.sun_azalt(lat, lon, datetime.now(timezone.utc))[1] > -0.5:
                raise dc.ControlError("Sweep stopped: the Sun is about to come up, and the telescope must never "
                                      "sweep across it. Try again in the 30 minutes after sunset.")
        fov = dh.WIDE_FOV.get(ctl.model, dh.WIDE_FOV["dwarf3"])
        fw, fh = fov
        rows = 1 if fh >= 45 else 2
        alt_guess = fh / 2 - 2                       # bottom of the picture just at the ground (see the help)
        reader = self.new_stream_reader(ctl.ip, "wide")
        frames, closed = [], []
        cmd, done = {"angle": None}, threading.Event()
        holder = None
        try:
            progress({"stage": "Waiting for the wide-angle picture..."})
            t0 = time.time()
            while reader.latest()[0] is None and time.time() - t0 < 25 and not stop.is_set():
                time.sleep(0.3)
            if reader.latest()[0] is None:
                raise dc.ControlError("The wide-angle camera isn't sending a picture.")
            tr = SweepTrack(reader, fov)
            holder = self._joystick_holder(cmd, float(self.settings.get("sweep_speed", SWEEP_SPEED)), done)
            started = time.time()
            label = "Ring 1" if rows > 1 else "Sweep"
            way = +1
            timed, turned, blocked = self._ring(tr, cmd, way, alt_guess, stop, progress, label, frames, guard=guard)
            if blocked and not timed and not stop.is_set():
                # it can only turn so far each way and started too near that end. Now that it's at the end,
                # the other way has the whole range: start over from here.
                progress({"stage": "It can't turn further that way. Starting over, the other way round..."})
                self._settle(tr, 1.5, alt_guess)
                frames.clear()
                tr, way, started = SweepTrack(reader, fov), -1, time.time()
                timed, turned, blocked = self._ring(tr, cmd, way, alt_guess, stop, progress, label, frames,
                                                    guard=guard, from_end=True)
                if blocked and not timed and turned < 300 and not stop.is_set():
                    raise dc.ControlError(f"The telescope stopped turning both ways (about {turned:.0f}\u00b0 seen). "
                                          "Check that nothing is in its way and that it's in ALT/AZ, not EQ, "
                                          "then try again.")
            closed.append(timed)
            if rows > 1 and not stop.is_set():
                self._settle(tr, 1.0, alt_guess + tr.pitch)       # coming to a stop is measured too
                progress({"stage": "Tilting up for the second ring..."})
                cmd["angle"], tr.moving = 0, (0, 1)
                t1 = time.time()
                p0 = tr.pitch
                while not stop.is_set() and tr.pitch - p0 < fh * TILT and time.time() - t1 < 30:
                    tr.step(alt_guess + tr.pitch)
                cmd["angle"], tr.moving = None, (0, 0)
                self._settle(tr, 1.0, alt_guess + tr.pitch)
                n1 = len(frames)
                closed.append(self._ring(tr, cmd, -way, alt_guess, stop, progress, "Ring 2", frames,
                                         guard=guard)[0])
                r1 = [f for f in frames[:n1] if f["ring"] == "Ring 1"]
                r2 = frames[n1:]
                dyaw, dpitch = self._match_rings(r1, r2, fov, 1 - TILT)
                ctl.log.write(f"   horizon sweep: ring 2 lined up with ring 1: {dyaw:+.1f} deg turn, {dpitch:+.1f} deg tilt")
                for f in r2:
                    f["yaw"] += dyaw
                    f["pitch"] += dpitch
            took = time.time() - started
        finally:
            done.set()
            if holder:
                holder.join(timeout=2)
            reader.stop()
        if stop.is_set():
            raise dc.ControlError("Sweep stopped.")
        if len(frames) < 20:
            raise dc.ControlError(f"Only {len(frames)} pictures came in while turning - not enough for a map.")
        progress({"stage": "Working out the horizon..."})
        meta = []
        for f in frames:
            gray = cv2.cvtColor(f["img"], cv2.COLOR_BGR2GRAY)
            r = dh.analyze_frame(gray)
            h, w = gray.shape
            meta.append({"yaw": f["yaw"], "pitch": f["pitch"], "alt_guess": f["alt_guess"], "W": w, "H": h,
                         "gray": gray, "img": f["img"], "ring": f["ring"], **r})
        # north from the twilight glow over the (set) Sun
        az_off, north = 0.0, None
        glow, distinct = dh.glow_direction([m for m in meta if m.get("ring") in ("Ring 1", "Sweep")], fh)
        if glow is not None and distinct > 1.06 and sun_alt > -14:
            az_off, north = (sun_az - glow) % 360, "the twilight glow"
        placed = dh.sweep_frames_to_altaz(meta, az_off, 0.0)
        prof, missing = dh.build_profile(placed, fw, fh)
        pano = dh.panorama([{"az": m["az"], "alt": m["alt"], "img": m["img"]} for m in placed], fw, fh)
        name = dh.current_site() or "My spot"
        cv2.imwrite(dh.panorama_path(name), pano, [cv2.IMWRITE_JPEG_QUALITY, 88])
        hmap = dh.new_map(prof, lat, lon, ctl.model, missing, len(meta), sum(not m["ok"] for m in meta), name)
        hmap.update({"method": "sweep", "seconds": round(took), "north_from": north, "aligned": False,
                     "rings_closed": closed, "az_offset": az_off, "alt_offset": 0.0, "fov": [fw, fh]})
        dh.save_frames(name, meta)
        ctl.log.write(f"   horizon sweep: {len(meta)} pictures in {took:.0f} s, rings closed {closed}, "
                      f"north from {north or 'nothing yet'} (glow {glow}, {distinct:.2f}), sun az {sun_az:.0f}")
        dh.save(hmap)
        return hmap

    def run_horizon_align(self, progress, stop):
        """With the telescope calibrated: look at one stretch of skyline and line the map up with it
        (sets north and the height). Returns the updated map."""
        ctl = self.control
        hmap = dh.load()
        if not hmap:
            raise dc.ControlError("No horizon map to line up.")
        loc = self.location()
        lat, lon = loc[0], loc[1]
        fw, fh = dh.WIDE_FOV.get(ctl.model, dh.WIDE_FOV["dwarf3"])
        a = np.array(hmap["alt"])
        half = int(fw / 2)
        var = np.array([np.std(np.take(a, range(i - half, i + half), mode="wrap")) for i in range(360)])
        # three looks about 120 degrees apart, each where the skyline has the most shape nearby
        # (several stretches of skyline can't be mistaken for each other the way one can)
        looks = []
        base = int(np.argmax(var))
        for k in range(3):
            c = (base + 120 * k) % 360
            cand = [(c + d) % 360 for d in range(-40, 41)]
            az = max(cand, key=lambda i: var[i])
            near = np.take(a, range(az - half, az + half), mode="wrap")
            # skyline in the lower part of the picture, and the whole stretch of it in view
            alt = float(max(12.0, min(np.median(near) + fh * 0.25, near.min() + fh / 2 - 3)))
            looks.append((az, alt))
        reader = self.new_stream_reader(ctl.ip, "wide")
        seg_az, seg_alt = [], []
        try:
            for n, (az, alt) in enumerate(looks, 1):
                if stop.is_set():
                    break
                progress({"stage": f"Lining up: look {n} of 3, azimuth {az}\u00b0..."})
                ra, dec = dh.altaz_to_radec(az, alt, lat, lon, datetime.now(timezone.utc))
                moved, note = self._goto_and_wait_moved(ra, dec, stop)
                if not moved:
                    ctl.log.write(f"   horizon align: look {n} didn't move ({note})")
                    continue
                time.sleep(2.5)
                img = self._grab_wide(reader, count=8)
                try:
                    ctl.stop_goto()
                except Exception:
                    pass
                if img is None:
                    continue
                gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                H0, W0 = gray.shape
                if W0 > 640:
                    gray = cv2.resize(gray, (640, int(640 * H0 / W0)), interpolation=cv2.INTER_AREA)
                r = dh.analyze_frame(gray)
                if not r["ok"]:
                    ctl.log.write(f"   horizon align: look {n} - no clear skyline")
                    continue
                H, W = gray.shape
                xs = np.arange(0, W, 4)
                b = np.asarray(r["boundary"])[xs]
                keep = (b > 0) & (b < H - 1)
                if keep.sum() < len(xs) * 0.3:
                    continue
                sa, sl = dh.pix_to_altaz(xs[keep], b[keep], W, H, az, alt, fw, fh)
                seg_az += list(np.ravel(sa))
                seg_alt += list(np.ravel(sl))
        finally:
            reader.stop()
        if stop.is_set():
            raise dc.ControlError("Stopped.")
        if len(seg_az) < 40:
            raise dc.ControlError("The trees and the sky looked too much alike to line up in this light. Use the "
                                  "arrows to line it up by hand, or try under a brighter sky.")
        az, alt = looks[0]
        # north already roughly known (twilight glow, or lined up before): only look near it
        known = hmap.get("north_from")
        near = known in ("the twilight glow", "calibration", "by hand")
        span = 45 if known == "the twilight glow" else 25 if near else 180
        s, t, rms, amb = dh.align_with_view(hmap["alt"], seg_az, seg_alt, max_turn=span)
        if near:
            amb = min(amb, 0.5)
        ctl.log.write(f"   horizon align at az {az} alt {alt:.0f}: turn {s} deg, height {t:+.1f} deg, rms {rms:.1f}, "
                      f"ambiguity {amb:.2f}")
        if rms > 2.5:
            raise dc.ControlError(f"The skyline didn't match the map well (off by {rms:.0f}° typically). "
                                  "Line it up by hand with the arrows, or scan again.")
        if amb > 0.7:
            s = 0                                    # flat horizon: the turn can't be told, the height can
        fov = tuple(hmap.get("fov") or (fw, fh))
        dh.shift_map(hmap, s, t)                     # sets the offsets (and a quick shifted copy)
        if dh.rebuild(hmap, fov):                    # then the exact map from the scan's own pictures
            s2, t2, rms2, _ = dh.align_with_view(hmap["alt"], seg_az, seg_alt, max_turn=4)
            ctl.log.write(f"   horizon align, rebuilt: further {s2} deg, {t2:+.1f} deg, typical error {rms2:.1f}")
            if (s2 or abs(t2) > 0.3) and rms2 <= rms:
                hmap["az_offset"] = (hmap["az_offset"] + s2) % 360
                hmap["alt_offset"] += t2
                dh.rebuild(hmap, fov)
        hmap.update({"aligned": amb <= 0.7, "height_checked": True,
                     "north_from": "calibration" if amb <= 0.7 else hmap.get("north_from")})
        dh.save(hmap)
        return hmap

    # ------------------------------------------------------------------ the window

    def open_horizon(self):
        d = self.dialog("Horizon map", CANVAS_W + 40, CANVAS_H + 380)
        self.lbl(d, "Your horizon", 15, C_TEXT, True).pack(pady=(14, 0))
        self.lbl(d, "Trees, roofs and anything else that blocks the sky, mapped by the telescope's wide-angle "
                    "camera. Drag on the picture to correct the line.", 10, C_DIM, wraplength=CANVAS_W).pack()
        # observing spots: each has its own saved map
        srow = tk.Frame(d, bg=C_PANEL)
        srow.pack(pady=(8, 0))
        self.lbl(srow, "Spot:", 11, C_TEXT, True).pack(side="left")
        spot_var = tk.StringVar(value=dh.current_site() or "")
        spot_holder = tk.Frame(srow, bg=C_PANEL)
        spot_holder.pack(side="left", padx=6)
        cv = tk.Canvas(d, width=CANVAS_W, height=CANVAS_H, bg="#050507", highlightthickness=1,
                       highlightbackground=C_LINE)
        cv.pack(pady=8)
        status = self.lbl(d, "", 10, C_TEXT, wraplength=CANVAS_W, justify="left")
        status.pack()
        S = {"map": dh.load(), "photo": None, "pano": None, "stop": None, "dirty": False}

        def refresh_spots():
            for w in spot_holder.winfo_children():
                w.destroy()
            names = dh.list_sites()
            cur = dh.current_site()
            if cur and cur not in names:
                names.append(cur)
            if not names:
                self.lbl(spot_holder, "none yet - click New Spot", 10, C_DIM).pack()
                return
            spot_var.set(cur or names[0])
            self.option(spot_holder, spot_var, names, 18).pack()

        def spot_changed(*a):
            name = spot_var.get()
            if not name or name == dh.current_site():
                return
            dh.set_current(name)
            S["map"], S["dirty"] = dh.load(name), False
            load_pano()
            draw()
        spot_var.trace_add("write", spot_changed)

        def ask_name(title, initial, then):
            q = self.dialog(title, 460, 190, d)
            self.lbl(q, title, 13, C_TEXT, True).pack(pady=(16, 4))
            self.lbl(q, "Where the telescope stands, e.g. Back patio, Driveway, Dark site", 9, C_DIM).pack()
            e = self.entry(q, 30, initial)
            e.pack(pady=8)
            msg = self.lbl(q, "", 9, C_BAD)
            msg.pack()

            def ok():
                name = e.get().strip()
                if not name:
                    msg.configure(text="Type a name.")
                    return
                if name in dh.list_sites() and name != initial:
                    msg.configure(text="There's already a spot with that name.")
                    return
                q.destroy()
                then(name)
            self.btn(q, "OK", ok, "accent", 10).pack()

        def new_spot(then=None):
            def made(name):
                dh.set_current(name)
                dh.site_dir(name)
                S["map"], S["dirty"] = None, False
                refresh_spots()
                load_pano()
                draw()
                if then:
                    then()
            ask_name("New observing spot", "", made)

        def rename_spot():
            cur = dh.current_site()
            if not cur:
                return

            def done(name):
                try:
                    dh.rename_site(cur, name)
                except (OSError, ValueError) as e:
                    status.configure(text=str(e), fg=C_BAD)
                    return
                S["map"] = dh.load(name)
                refresh_spots()
                draw()
            ask_name("Rename this spot", cur, done)

        def delete_spot():
            cur = dh.current_site()
            if not cur:
                return
            if not S.get("confirm_delete"):
                S["confirm_delete"] = True
                status.configure(text=f'Click Delete Spot again to delete "{cur}" and its map.', fg=C_WARN)
                return
            S["confirm_delete"] = False
            dh.delete_site(cur)
            S["map"], S["dirty"] = dh.load(), False
            refresh_spots()
            load_pano()
            draw()
        top, bot = dh.TOP_ALT, dh.PANO_ALT_MIN
        sx = CANVAS_W / 360.0
        sy = CANVAS_H / (top - bot)

        def y_of(alt):
            return (top - alt) * sy

        def load_pano():
            try:
                if not dh.current_site():
                    raise OSError
                im = Image.open(dh.panorama_path()).convert("RGB").resize((CANVAS_W, CANVAS_H), Image.LANCZOS)
                S["pano"] = im
            except OSError:
                S["pano"] = None

        def draw():
            cv.delete("all")
            if S["pano"] is not None:
                S["photo"] = ImageTk.PhotoImage(S["pano"])
                cv.create_image(0, 0, anchor="nw", image=S["photo"])
            for alt in (0, 15, 30, 45, 60):
                cv.create_line(0, y_of(alt), CANVAS_W, y_of(alt), fill="#2a2a30", dash=(2, 4))
                cv.create_text(4, y_of(alt) - 2, text=f"{alt}\u00b0", anchor="sw", fill=C_DIM, font=(FONT, 8))
            for az, name in ((0, "N"), (45, "NE"), (90, "E"), (135, "SE"), (180, "S"), (225, "SW"), (270, "W"),
                             (315, "NW"), (360, "N")):
                cv.create_line(az * sx, 0, az * sx, CANVAS_H, fill="#2a2a30", dash=(2, 4))
                cv.create_text(min(max(az * sx, 10), CANVAS_W - 10), CANVAS_H - 4, text=name, anchor="s",
                               fill=C_TEXT, font=(FONT, 9, "bold"))
            m = S["map"]
            if m:
                pts = []
                for i, v in enumerate(m["alt"] + [m["alt"][0]]):
                    pts += [i * sx, y_of(v)]
                cv.create_polygon(*pts, CANVAS_W, CANVAS_H, 0, CANVAS_H, fill="#3a1414", stipple="gray25",
                                  outline="")
                cv.create_line(*pts, fill=C_ACCENT_HOVER, width=2)
            else:
                cv.create_text(CANVAS_W / 2, CANVAS_H / 2 - 20, text="No horizon map yet", fill=C_DIM,
                               font=(FONT, 14, "bold"))
            describe()

        def describe():
            m = S["map"]
            if not m:
                status.configure(text="Quick Sweep (best): in the 30 minutes after sunset, level the telescope "
                                      "(alt-az, not EQ) and aim it so the ground just shows at the bottom of the "
                                      "wide view. It turns round once or twice while filming (a few minutes); the "
                                      "first time you Calibrate afterwards it lines the map up with the stars. "
                                      f"Night Scan: after Calibrate, any night ({len(scan_points())} stops, "
                                      "10-25 min).", fg=C_DIM)
                return
            when = datetime.fromtimestamp(m["made"]).strftime("%b %d %Y, %I:%M %p")
            a = np.array(m["alt"])
            clear = int((a < 15).sum())
            txt = (f"\"{m.get('name')}\": mapped {when} with {dc.MODEL_NAMES.get(m.get('model'), 'the telescope')}, {m.get('pictures')} "
                   f"pictures.  Clear down to 15\u00b0 over {clear}\u00b0 of the {360}\u00b0 around you; "
                   f"highest obstruction {a.max():.0f}\u00b0 at azimuth {int(a.argmax())}\u00b0.")
            loc = self.location()
            if loc and m.get("lat") is not None:
                import math as _m
                km = 111.0 * _m.hypot(loc[0] - m["lat"], (loc[1] - m["lon"]) * _m.cos(_m.radians(loc[0])))
                if km > 2:
                    txt += f"  (Made {km:.0f} km from your location in Settings - pick the right spot.)"
            if m.get("method") == "sweep":
                if m.get("aligned") and m.get("north_from") == "calibration":
                    txt += "  Lined up with the stars."
                elif m.get("north_from") == "by hand":
                    txt += "  Lined up by hand."
                else:
                    txt += ("  North estimated from the twilight glow (roughly, within ~15\u00b0);" if m.get("north_from")
                            else "  North not known yet;") + \
                        (" height checked." if m.get("height_checked") else
                         " height not checked yet - Calibrate, then it lines itself up (or click Line Up).")
            if m.get("unclear_pictures"):
                txt += f"  {m['unclear_pictures']} pictures had no clear edge (worth a look)."
            if S["dirty"]:
                txt += "  Edited - click Save."
            status.configure(text=txt, fg=C_TEXT)

        def scan_points():
            model = self.control.model if self.control else "dwarf3"
            fw, fh = dh.WIDE_FOV.get(model, dh.WIDE_FOV["dwarf3"])
            return dh.plan_pointings(fw, fh)

        # drag to correct the line
        def edit(e):
            if not S["map"] or S["stop"]:
                return
            az = int(round(e.x / sx)) % 360
            alt = max(0.0, min(top, top - e.y / sy))
            for k in range(-2, 3):
                S["map"]["alt"][(az + k) % 360] = round(alt, 1)
            S["map"]["edited"] = True
            S["dirty"] = True
            draw()
        cv.bind("<B1-Motion>", edit)
        cv.bind("<Button-1>", edit)

        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=10)
        prog = self.lbl(d, "", 9, C_DIM)
        prog.pack()

        def progress_ui(info):
            prog.configure(text=info.get("stage", ""))

        def start_job(kind):
            """kind: 'sweep' (twilight video), 'scan' (night, GoTo grid) or 'align' (after Calibrate)."""
            if S["stop"] is not None:
                return                                   # one job at a time
            ip = getattr(self, "current_ip", None)
            if not self.control or not self.in_control(ip):
                status.configure(text="Take Full Control of the telescope first (this moves it).", fg=C_WARN)
                return
            st = self.control.state
            if st.get("capturing"):
                status.configure(text="A shoot is running. Stop it first - this moves the telescope.", fg=C_WARN)
                return
            if kind in ("scan", "align") and not st.get("calibrated_at") and not S.get("cal_ok"):
                status.configure(text="Calibrate first, so the telescope knows which way it faces (GoTo tab > "
                                      "Calibrate). If you already calibrated in the phone app, click again.",
                                 fg=C_WARN)
                S["cal_ok"] = True
                return
            if kind in ("sweep", "scan") and not dh.current_site():
                new_spot(lambda: start_job(kind))       # name the spot first, then go
                return
            if kind == "align" and not S["map"]:
                status.configure(text="Make a map first (Quick Sweep at twilight).", fg=C_WARN)
                return
            stop = threading.Event()
            S["stop"] = stop
            for b in (sweep_btn, scan_btn, align_btn):
                b.configure(state="disabled")
            stop_btn.configure(state="normal")
            status.configure(text={"sweep": "Sweeping... keep clear: the telescope turns all the way round.",
                                   "scan": "Scanning... keep clear: the telescope moves all the way round.",
                                   "align": "Lining the map up with the sky..."}[kind], fg=C_WARN)

            def progress(info):
                self.events.put(("bg", (progress_ui, info)))

            def done(res):
                S["stop"] = None
                for b in (sweep_btn, scan_btn, align_btn):
                    b.configure(state="normal")
                stop_btn.configure(state="disabled")
                if isinstance(res, Exception):
                    status.configure(text=self.err_text(res), fg=C_BAD)
                    prog.configure(text="")
                    return
                S["map"], S["dirty"] = res, False
                load_pano()
                if kind == "align":
                    prog.configure(text="Lined up with the sky." if res.get("aligned") else
                                   "Height checked. (Your skyline is too even to tell north from it; north stays "
                                   "as it was.)")
                else:
                    took = f" in {res['seconds'] // 60} min {res['seconds'] % 60:02d} s" if res.get("seconds") else ""
                    prog.configure(text=f"Done{took}. Check the line against the picture and drag to fix "
                                        "anything it got wrong, then Save.")
                draw()
            fn = {"sweep": self.run_horizon_sweep, "scan": self.run_horizon_scan,
                  "align": self.run_horizon_align}[kind]
            self.run_bg(lambda: fn(progress, stop), done)

        def nudge(daz, dalt):
            if not S["map"]:
                return
            dh.shift_map(S["map"], daz, dalt)
            S["map"]["north_from"] = "by hand"
            S["map"]["aligned"] = True
            S["dirty"] = True
            load_pano()
            draw()

        def stop_scan():
            if S["stop"]:
                S["stop"].set()
                prog.configure(text="Stopping after this picture...")

        def save():
            if S["map"]:
                dh.save(S["map"])
                S["dirty"] = False
                draw()

        def export():
            if not S["map"]:
                return
            loc = self.location()
            folder = dh.export_stellarium(S["map"], *(loc[:2] if loc else (None, None)))
            picked = select_in_stellarium()
            lname = f"Deep Sky Dwarf - {S['map'].get('name')}"
            status.configure(text=(f"Exported, and Stellarium was asked to show it. If it doesn't: Sky and viewing "
                                   f"options (F4) > Landscape > \"{lname}\" (a new landscape may need Stellarium "
                                   "restarted once)." if picked else
                                   f"Exported to {folder}. In Stellarium: Sky and viewing options (F4) > Landscape "
                                   f"> \"{lname}\" (restart Stellarium if it isn't listed)."),
                             fg=C_GOOD)

        def select_in_stellarium():
            import urllib.parse
            import urllib.request
            try:
                body = urllib.parse.urlencode({"id": "LandscapeMgr.currentLandscapeID",
                                               "value": dh.landscape_id(S["map"])}).encode()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(urllib.request.Request("http://127.0.0.1:8090/api/stelproperty/set", data=body),
                                 timeout=3) as r:
                    return r.status == 200
            except Exception:
                return False

        sweep_btn = self.btn(row, "Quick Sweep (twilight)", lambda: start_job("sweep"), "accent", 11)
        sweep_btn.pack(side="left")
        scan_btn = self.btn(row, "Night Scan", lambda: start_job("scan"), size=10)
        scan_btn.pack(side="left", padx=6)
        align_btn = self.btn(row, "Line Up", lambda: start_job("align"), size=10)
        align_btn.pack(side="left", padx=6)
        stop_btn = self.btn(row, "Stop", stop_scan, size=10)
        stop_btn.pack(side="left", padx=6)
        stop_btn.configure(state="disabled")
        self.btn(row, "Save", save, size=10).pack(side="left", padx=6)
        self.btn(row, "Export to Stellarium", export, size=10).pack(side="left", padx=6)
        self.btn(row, "Close", d.destroy, size=10).pack(side="left", padx=6)
        nrow = tk.Frame(d, bg=C_PANEL)
        nrow.pack()
        self.lbl(nrow, "Line up by hand:", 9, C_DIM).pack(side="left", padx=(0, 6))
        for text, daz, dalt in (("\u25c0 5\u00b0", -5, 0), ("\u25c0 1\u00b0", -1, 0), ("1\u00b0 \u25b6", 1, 0),
                                ("5\u00b0 \u25b6", 5, 0), ("\u25b2 1\u00b0", 0, 1), ("\u25bc 1\u00b0", 0, -1)):
            self.btn(nrow, text, lambda a=daz, b=dalt: nudge(a, b), size=9, padx=6).pack(side="left", padx=2)
        self.btn(srow, "New Spot", new_spot, size=9, padx=8).pack(side="left", padx=3)
        self.btn(srow, "Rename", rename_spot, size=9, padx=8).pack(side="left", padx=3)
        self.btn(srow, "Delete Spot", delete_spot, size=9, padx=8).pack(side="left", padx=3)
        refresh_spots()
        load_pano()
        draw()
        self._horizon_dialog = {"dialog": d, "state": S, "start": lambda: start_job("scan"),
                                "sweep": lambda: start_job("sweep"), "align": lambda: start_job("align"),
                                "nudge": nudge, "stop": stop_scan, "save": save, "new_spot": new_spot,
                                "rename": rename_spot, "delete": delete_spot, "spot_var": spot_var,
                                "export": export, "status": status, "progress": prog, "canvas": cv, "draw": draw}
        return d
