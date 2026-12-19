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
                rgbs.append({"az": az, "alt": alt, "img": small})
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
        cv2.imwrite(dh.panorama_path(), pano, [cv2.IMWRITE_JPEG_QUALITY, 88])
        hmap = dh.new_map(prof, lat, lon, ctl.model, missing, len(frames), unclear)
        dh.save(hmap)
        return hmap

    # ------------------------------------------------------------------ the window

    def open_horizon(self):
        d = self.dialog("Horizon map", CANVAS_W + 40, CANVAS_H + 330)
        self.lbl(d, "Your horizon", 15, C_TEXT, True).pack(pady=(14, 0))
        self.lbl(d, "Trees, roofs and anything else that blocks the sky, mapped by the telescope's wide-angle "
                    "camera. Drag on the picture to correct the line.", 10, C_DIM, wraplength=CANVAS_W).pack()
        cv = tk.Canvas(d, width=CANVAS_W, height=CANVAS_H, bg="#050507", highlightthickness=1,
                       highlightbackground=C_LINE)
        cv.pack(pady=8)
        status = self.lbl(d, "", 10, C_TEXT, wraplength=CANVAS_W, justify="left")
        status.pack()
        S = {"map": dh.load(), "photo": None, "pano": None, "stop": None, "dirty": False}
        top, bot = dh.TOP_ALT, dh.PANO_ALT_MIN
        sx = CANVAS_W / 360.0
        sy = CANVAS_H / (top - bot)

        def y_of(alt):
            return (top - alt) * sy

        def load_pano():
            try:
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
                status.configure(text="How: level the telescope (alt-az, not EQ mode), Calibrate it, then click "
                                      "Scan. It moves all the way round and takes about "
                                      f"{len(scan_points())} wide-angle pictures (10-25 min).", fg=C_DIM)
                return
            when = datetime.fromtimestamp(m["made"]).strftime("%b %d %Y, %I:%M %p")
            a = np.array(m["alt"])
            clear = int((a < 15).sum())
            txt = (f"Mapped {when} with {dc.MODEL_NAMES.get(m.get('model'), 'the telescope')}, {m.get('pictures')} "
                   f"pictures.  Clear down to 15\u00b0 over {clear}\u00b0 of the {360}\u00b0 around you; "
                   f"highest obstruction {a.max():.0f}\u00b0 at azimuth {int(a.argmax())}\u00b0.")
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

        def start_scan():
            ip = getattr(self, "current_ip", None)
            if not self.control or not self.in_control(ip):
                status.configure(text="Take Full Control of the telescope first (the scan moves it).", fg=C_WARN)
                return
            st = self.control.state
            if st.get("capturing"):
                status.configure(text="A shoot is running. Stop it first - the scan moves the telescope.",
                                 fg=C_WARN)
                return
            if not st.get("calibrated_at") and not S.get("cal_ok"):
                status.configure(text="Calibrate first, so the telescope knows which way it faces (GoTo tab > "
                                      "Calibrate). If you already calibrated in the phone app, click Scan again.",
                                 fg=C_WARN)
                S["cal_ok"] = True
                return
            stop = threading.Event()
            S["stop"] = stop
            scan_btn.configure(state="disabled")
            stop_btn.configure(state="normal")
            status.configure(text="Scanning... keep clear of the telescope; it moves all the way round.", fg=C_WARN)

            def progress(info):
                self.events.put(("bg", (progress_ui, info)))

            def done(res):
                S["stop"] = None
                scan_btn.configure(state="normal")
                stop_btn.configure(state="disabled")
                if isinstance(res, Exception):
                    status.configure(text=self.err_text(res), fg=C_BAD)
                    prog.configure(text="")
                    return
                S["map"], S["dirty"] = res, False
                load_pano()
                prog.configure(text="Done. Check the line against the picture and drag to fix anything it got "
                                    "wrong, then Save.")
                draw()
            self.run_bg(lambda: self.run_horizon_scan(progress, stop), done)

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
            status.configure(text=("Exported, and Stellarium was asked to show it. If it doesn't: Sky and viewing "
                                   "options (F4) > Landscape > \"Deep Sky Dwarf horizon\" (a new landscape may need "
                                   "Stellarium restarted once)." if picked else
                                   f"Exported to {folder}. In Stellarium: Sky and viewing options (F4) > Landscape "
                                   "> \"Deep Sky Dwarf horizon\" (restart Stellarium if it isn't listed)."),
                             fg=C_GOOD)

        def select_in_stellarium():
            import urllib.parse
            import urllib.request
            try:
                body = urllib.parse.urlencode({"id": "LandscapeMgr.currentLandscapeID",
                                               "value": "deep_sky_dwarf_horizon"}).encode()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(urllib.request.Request("http://127.0.0.1:8090/api/stelproperty/set", data=body),
                                 timeout=3) as r:
                    return r.status == 200
            except Exception:
                return False

        def clear():
            S["map"], S["dirty"] = None, False
            try:
                import os
                os.remove(dh.horizon_path())
            except OSError:
                pass
            draw()

        scan_btn = self.btn(row, "Scan with the Telescope", start_scan, "accent", 11)
        scan_btn.pack(side="left")
        stop_btn = self.btn(row, "Stop Scan", stop_scan, size=10)
        stop_btn.pack(side="left", padx=6)
        stop_btn.configure(state="disabled")
        self.btn(row, "Save", save, size=10).pack(side="left", padx=6)
        self.btn(row, "Export to Stellarium", export, size=10).pack(side="left", padx=6)
        self.btn(row, "Clear Map", clear, size=10).pack(side="left", padx=6)
        self.btn(row, "Close", d.destroy, size=10).pack(side="left", padx=6)
        load_pano()
        draw()
        self._horizon_dialog = {"dialog": d, "state": S, "start": start_scan, "stop": stop_scan, "save": save,
                                "export": export, "status": status, "progress": prog, "canvas": cv, "draw": draw}
        return d
