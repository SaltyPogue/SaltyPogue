"""
Full Control screens for Deep Sky Dwarf: mode switch, control panel tabs (Drive / GoTo / Shoot),
Atlas picker, schedule editor, gallery, settings and the first-run welcome guide.

Mixed into the App class in dwarf_viewer.py (uses its canvas, event queue and helpers).
"""

import io
import math
import os
import re
import threading
import time
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageTk

from widgets import RoundButton, style_window

import dwarf_album as dal
import dwarf_atlas as da
import dwarf_status as dst
import dwarf_control as dc
import dwarf_errors
import dwarf_plans as dp
import dwarf_schedule as ds
from theme import (FONT, C_TEXT, C_DIM, C_BTN, C_BTN_HOVER, C_ACCENT, C_ACCENT_HOVER, C_PANEL, C_FIELD,
                   C_LINE, C_GOOD, C_WARN, C_BAD, C_ON_ACCENT)


def _blend(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{int(x + (y - x) * t):02x}" for x, y in zip(a, b))

TZ_BY_OFFSET = {-10: "Pacific/Honolulu", -9: "America/Anchorage", -8: "America/Los_Angeles", -7: "America/Denver",
                -6: "America/Chicago", -5: "America/New_York", -4: "America/Halifax", -3: "America/Sao_Paulo",
                0: "Europe/London", 1: "Europe/Paris", 2: "Europe/Athens", 3: "Europe/Moscow", 5.5: "Asia/Kolkata",
                8: "Asia/Shanghai", 9: "Asia/Tokyo", 10: "Australia/Sydney", 12: "Pacific/Auckland"}
TZ_CHOICES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles",
              "America/Anchorage", "Pacific/Honolulu", "America/Halifax", "Europe/London", "Europe/Paris",
              "Europe/Berlin", "Asia/Tokyo", "Australia/Sydney"]

FRIENDLY = {
    -11511: "The telescope needs to be calibrated first. Use Calibrate on the GoTo tab.",
    -11513: "Do a GoTo to a target first, then start the shoot.",
    -11518: "Do a GoTo to a deep-sky target first, then start the shoot.",
    -11504: "Calibration failed. Make sure the telescope is level, has a clear view of the sky, and it's dark.",
    -11505: "GoTo failed. Check the sky is clear and the target is above the horizon.",
    -11500: "The telescope couldn't recognise the stars (plate solving failed). Check for clouds or obstructions.",
    -11529: "Too few stars visible. Check for clouds, or wait until it's darker.",
}


def guess_tz():
    off = -time.timezone / 3600
    return TZ_BY_OFFSET.get(off, "America/New_York")


def fmt_time(dt):
    return dt.strftime("%I:%M %p").lstrip("0")


def parse_clock(text, day):
    """'9:30 pm', '21:30', '930pm' on the given date -> datetime."""
    t = text.strip().lower().replace(".", "").replace(" ", "")
    ampm = None
    if t.endswith(("am", "pm")):
        ampm, t = t[-2:], t[:-2]
    elif t.endswith(("a", "p")):
        ampm, t = t[-1] + "m", t[:-1]
    if ":" in t:
        h, m = t.split(":", 1)
    elif len(t) > 2:
        h, m = t[:-2], t[-2:]
    else:
        h, m = t, "0"
    h, m = int(h), int(m)
    if ampm == "pm" and h < 12:
        h += 12
    if ampm == "am" and h == 12:
        h = 0
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError("bad time")
    return datetime(day.year, day.month, day.day, h, m)


def round5(dt):
    dt = dt.replace(second=0, microsecond=0)
    return dt + timedelta(minutes=(5 - dt.minute % 5) % 5)


class ControlUI:
    # ------------------------------------------------------------------ small helpers

    def run_bg(self, fn, done=None):
        def work():
            try:
                res = fn()
            except Exception as e:      # handed to `done`
                res = e
            self.events.put(("bg", (done, res)))
        threading.Thread(target=work, daemon=True).start()

    def err_text(self, e):
        msg = str(e)
        for code, text in FRIENDLY.items():
            if dwarf_errors.describe(code).lower() in msg.lower():
                return text
        return msg

    def dialog(self, title, w, h, parent=None):
        parent = parent or self.root
        d = tk.Toplevel(parent)
        d.title(title)
        d.configure(bg=C_PANEL)
        d.transient(parent)
        try:
            d.iconbitmap(self.icon_path)
        except Exception:
            pass
        parent.update_idletasks()
        x = parent.winfo_rootx() + max((parent.winfo_width() - w) // 2, 0)
        y = parent.winfo_rooty() + max((parent.winfo_height() - h) // 2, 0)
        d.geometry(f"{w}x{h}+{x}+{y}")
        d.minsize(min(w, 600), min(h, 400))
        self.dialog_chrome(d)
        return d

    def dialog_chrome(self, d):
        """The look every window shares: dark title bar, rounded corners (Windows 11), thin violet line on top."""
        tk.Frame(d, bg=C_ACCENT, height=3).place(x=0, y=0, relwidth=1)
        style_window(d)

    def lbl(self, parent, text="", size=11, color=C_TEXT, bold=False, **kw):
        return tk.Label(parent, text=text, font=(FONT, size, "bold" if bold else "normal"), bg=parent["bg"],
                        fg=color, **kw)

    def btn(self, parent, text, cmd, kind="normal", size=11, padx=12, **kw):
        bg, hover = (C_ACCENT, C_ACCENT_HOVER) if kind == "accent" else (C_BTN, C_BTN_HOVER)
        fg = C_ON_ACCENT if kind == "accent" else C_TEXT
        b = RoundButton(parent, text=text, command=cmd, font=(FONT, size, "bold"), bg=bg, fg=fg,
                        activebackground=hover, activeforeground=fg, padx=padx, pady=5,
                        disabledforeground="#6a6a72", **kw)
        b._c = (bg, hover)
        return b

    def entry(self, parent, width=12, text=""):
        e = tk.Entry(parent, width=width, font=(FONT, 12), bg=C_FIELD, fg=C_TEXT, insertbackground=C_TEXT,
                     relief="flat", highlightthickness=1, highlightbackground=C_LINE, highlightcolor=C_ACCENT)
        if text:
            e.insert(0, text)
        return e

    def option(self, parent, var, values, width=10):
        m = tk.OptionMenu(parent, var, *values)
        m.configure(font=(FONT, 11), bg=C_FIELD, fg=C_TEXT, activebackground=C_BTN_HOVER, activeforeground=C_TEXT,
                    relief="flat", highlightthickness=0, width=width, anchor="w")
        m["menu"].configure(font=(FONT, 11), bg=C_FIELD, fg=C_TEXT, activebackground=C_BTN_HOVER)
        return m

    def info(self, title, message, parent=None, kind="info"):
        d = self.dialog(title, 600, 290 + max(0, len(message) - 260) // 70 * 22, parent)
        color = {"info": C_TEXT, "error": C_BAD, "warn": C_WARN}[kind]
        self.lbl(d, title, 15, color, True).pack(pady=(20, 6))
        self.lbl(d, message, 11, C_TEXT, wraplength=470, justify="center").pack(padx=20, pady=4, expand=True)
        self.btn(d, "OK", d.destroy, "accent", 12).pack(pady=14)
        d.grab_set()

    def confirm(self, title, message, yes_text, on_yes, parent=None, kind="accent"):
        d = self.dialog(title, 560, 260, parent)
        self.lbl(d, title, 15, C_TEXT, True).pack(pady=(20, 6))
        self.lbl(d, message, 11, C_TEXT, wraplength=500, justify="center").pack(padx=20, pady=4, expand=True)
        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=14)

        def yes():
            d.destroy()
            on_yes()
        self.btn(row, yes_text, yes, kind, 12).pack(side="left", padx=8)
        self.btn(row, "Cancel", d.destroy, "normal", 12).pack(side="left", padx=8)
        d.grab_set()

    # ------------------------------------------------------------------ location / settings

    def location(self):
        loc = self.settings.get("location") or {}
        if "lat" in loc and "lon" in loc:
            return loc["lat"], loc["lon"], loc.get("place", ""), loc.get("tz") or guess_tz()
        return None

    def open_settings(self, on_saved=None, reason=""):
        d = self.dialog("Settings", 580, 560)
        self.lbl(d, "Your observing location", 15, C_TEXT, True).pack(pady=(18, 2))
        self.lbl(d, reason or "The telescope needs this to calibrate, find targets and plan schedules.", 10,
                 C_WARN if reason else C_DIM, wraplength=500).pack()
        grid = tk.Frame(d, bg=C_PANEL)
        grid.pack(pady=14)
        cur = self.settings.get("location") or {}
        fields = {}
        for r, (key, label, hint) in enumerate((("place", "Place name", "e.g. Backyard"),
                                                 ("lat", "Latitude", "e.g. 28.49  (north is +)"),
                                                 ("lon", "Longitude", "e.g. -81.08  (west is -)"))):
            self.lbl(grid, label, 11, C_TEXT, True).grid(row=r, column=0, sticky="e", padx=8, pady=6)
            e = self.entry(grid, 18, str(cur.get(key, "")))
            e.grid(row=r, column=1, pady=6)
            self.lbl(grid, hint, 9, C_DIM).grid(row=r, column=2, sticky="w", padx=6)
            fields[key] = e
        self.lbl(grid, "Time zone", 11, C_TEXT, True).grid(row=3, column=0, sticky="e", padx=8, pady=6)
        tzv = tk.StringVar(value=cur.get("tz") or guess_tz())
        self.option(grid, tzv, sorted(set(TZ_CHOICES + [tzv.get()])), 18).grid(row=3, column=1, pady=6, sticky="w")
        # Stellarium: open it with the app
        st_box = tk.Frame(d, bg=C_PANEL)
        st_box.pack(pady=(0, 6))
        st_var = tk.BooleanVar(value=self.settings.get("start_stellarium", True))
        tk.Checkbutton(st_box, text="Open Stellarium (minimized) when Deep Sky Dwarf starts", variable=st_var,
                       bg=C_PANEL, fg=C_TEXT, selectcolor=C_FIELD, activebackground=C_PANEL, activeforeground=C_TEXT,
                       font=(FONT, 10)).pack(anchor="w")
        cl_var = tk.BooleanVar(value=self.settings.get("close_stellarium", True))
        tk.Checkbutton(st_box, text="Close Stellarium when Deep Sky Dwarf closes", variable=cl_var,
                       bg=C_PANEL, fg=C_TEXT, selectcolor=C_FIELD, activebackground=C_PANEL, activeforeground=C_TEXT,
                       font=(FONT, 10)).pack(anchor="w")
        st_path = {"v": self.settings.get("stellarium_path") or ""}
        prow = tk.Frame(st_box, bg=C_PANEL)
        prow.pack(anchor="w", pady=(2, 0))
        st_lbl = self.lbl(prow, "", 9, C_DIM, wraplength=400, justify="left")
        st_lbl.pack(side="left")

        def show_path():
            st_lbl.configure(text=("Stellarium: " + st_path["v"]) if st_path["v"] else
                             "Stellarium: not found yet - it's looked for when the app starts, or choose it.")

        def browse():
            from tkinter import filedialog
            p = filedialog.askopenfilename(parent=d, title="Find stellarium.exe",
                                           filetypes=[("Stellarium", "stellarium.exe"), ("Programs", "*.exe")])
            if p:
                st_path["v"] = os.path.normpath(p)
                show_path()
        self.btn(prow, "Choose...", browse, size=9, padx=8).pack(side="left", padx=(8, 0))
        show_path()
        msg = self.lbl(d, "", 10, C_BAD)
        msg.pack()

        def from_stellarium():
            def got(res):
                if isinstance(res, Exception) or not res:
                    msg.configure(text="Stellarium isn't running (or its Remote Control plugin is off).", fg=C_BAD)
                    return
                lat, lon, place = res
                for k, v in (("lat", f"{lat:.4f}"), ("lon", f"{lon:.4f}"), ("place", place)):
                    fields[k].delete(0, "end")
                    fields[k].insert(0, v)
                msg.configure(text="Copied your location from Stellarium.", fg=C_GOOD)
            self.run_bg(da.stellarium_location, got)

        def save():
            try:
                lat = float(fields["lat"].get())
                lon = float(fields["lon"].get())
                assert -90 <= lat <= 90 and -180 <= lon <= 180
            except Exception:
                msg.configure(text="Latitude must be -90 to 90 and longitude -180 to 180 (decimal degrees).", fg=C_BAD)
                return
            self.settings["location"] = {"lat": lat, "lon": lon, "place": fields["place"].get().strip(),
                                         "tz": tzv.get()}
            self.settings["start_stellarium"] = bool(st_var.get())
            self.settings["close_stellarium"] = bool(cl_var.get())
            if st_path["v"]:
                self.settings["stellarium_path"] = st_path["v"]
            self.save()
            d.destroy()
            if on_saved:
                on_saved()

        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=10)
        self.btn(row, "Get from Stellarium", from_stellarium).pack(side="left", padx=6)
        self.btn(row, "Save", save, "accent", 12).pack(side="left", padx=6)
        self.btn(row, "Cancel", d.destroy).pack(side="left", padx=6)
        self.lbl(d, "Tip: in Stellarium, turn on the Remote Control plugin (Configuration > Plugins)\n"
                    "to search its catalogs from Deep Sky Dwarf.", 9, C_DIM).pack(pady=(6, 0))
        d.grab_set()

    def maybe_welcome(self):
        if self.settings.get("welcomed"):
            return
        d = self.dialog("Welcome to Deep Sky Dwarf", 640, 560)
        self.lbl(d, "Welcome to Deep Sky Dwarf", 18, C_TEXT, True).pack(pady=(22, 4))
        self.lbl(d, "Three quick steps and you're observing.", 11, C_DIM).pack()
        steps = tk.Frame(d, bg=C_PANEL)
        steps.pack(padx=30, pady=16, fill="x")
        for n, (head, body) in enumerate((
                ("Turn on your DWARF", "Power it on and set it level with a clear view of the sky."),
                ("Put it on your Wi-Fi", "Once, in the DWARFLAB phone app: Settings > STA mode, pick your home Wi-Fi.\n"
                                         "No home Wi-Fi? Join this PC to the DWARF's own Wi-Fi instead."),
                ("Choose how to connect", "Watch Only: see the live view and status while you use the phone app.\n"
                                          "Full Control: drive, GoTo, shoot and plan schedules from this PC."),
        ), 1):
            row = tk.Frame(steps, bg=C_PANEL)
            row.pack(fill="x", pady=7)
            tk.Label(row, text=str(n), font=(FONT, 16, "bold"), bg=C_ACCENT, fg=C_ON_ACCENT, width=2).pack(side="left", anchor="n")
            col = tk.Frame(row, bg=C_PANEL)
            col.pack(side="left", padx=12, fill="x")
            self.lbl(col, head, 12, C_TEXT, True).pack(anchor="w")
            self.lbl(col, body, 10, C_DIM, justify="left").pack(anchor="w")
        self.lbl(d, "Full Control also needs your location. You can set it now or later in Settings.", 10, C_DIM).pack()

        def done(then_settings=False):
            self.settings["welcomed"] = True
            self.save()
            d.destroy()
            if then_settings:
                self.open_settings()
        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=18)
        self.btn(row, "Set my location", lambda: done(True), "accent", 12).pack(side="left", padx=8)
        self.btn(row, "Start", lambda: done(False), "normal", 12).pack(side="left", padx=8)

    # ------------------------------------------------------------------ Full Control lifecycle

    def in_control(self, ip=None):
        return self.control is not None and self.control.alive and (ip is None or self.control_ip == ip)

    def take_control(self, ip, then=None):
        if not self.location():
            self.open_settings(on_saved=lambda: self.take_control(ip, then),
                               reason="Full Control needs your location first.")
            return
        self.confirm(
            "Turn on Full Control?",
            "This computer will drive the telescope. The DWARFLAB phone app can't control it while Full Control "
            "is on (it will show the telescope as busy). Switch back to Watch Only any time to hand it back.\n\n"
            "If the phone app is connected now, close it first.",
            "Take Control", lambda: self._connect_control(ip, then))

    def _connect_control(self, ip, then=None):
        lat, lon, place, tz = self.location()
        self._connecting = {"ip": ip, "step": "Opening the connection..."}   # shown under the picture
        old_poller = self.poller
        if self.poller:
            self.poller.stop()
            self.poller = None

        def step(text):
            self._connecting = {"ip": ip, "step": text}

        def work():
            if old_poller is not None:
                old_poller.join(timeout=10)      # let its last short status read finish first
            time.sleep(1.0)
            first_id = dc.GOOD_CLIENT_ID.get(ip, dc.CLIENT_ID)
            other_id = next(c for c in dc.CLIENT_IDS if c != first_id)
            for attempt in (1, 2):
                step("Opening the connection..." if attempt == 1 else
                     "No answer yet. Trying a fresh connection (2nd try)...")
                # the 2nd try introduces itself the other way the DWARFLAB app does (DWARF 3 vs mini id)
                cs = dc.ControlSession(ip, on_event=lambda k, d: self.events.put(("control", (ip, k, d))),
                                       client_id=first_id if attempt == 1 else other_id)
                cs.open()
                try:
                    step("Setting the telescope's clock and location..." + ("  (2nd try)" if attempt == 2 else ""))
                    cs.handshake(lat, lon, tz)
                    step("Checking whether a shoot is running...")
                    if cs.shoot_running():
                        cs.join_running_shoot()     # don't touch the mode: it would reset the stacked view
                    else:
                        step("Switching to astro mode...")
                        cs.enter_astro_mode()
                    step("Reading the telescope's settings lists...")
                    cs.learn_tables()
                    return cs
                except dc.TelescopeSilent:
                    cs.close()
                    if attempt == 2:
                        # tell apart "something else holds control" from "the telescope is stuck"
                        step("Checking whether the telescope answers quick status checks...")
                        time.sleep(2)
                        answers = dc.probe_status(ip)
                        try:
                            cs.log.write(f"   quick status check {'ANSWERED' if answers else 'got no answer either'}")
                        except Exception:
                            pass
                        raise dc.TelescopeSilent(dc.SILENT_BUSY_TEXT if answers else dc.SILENT_STUCK_TEXT)
                    time.sleep(3)
                except Exception:
                    cs.close()
                    raise

        def done(res):
            self._connecting = None
            self._update_lock_status()
            if isinstance(res, Exception):
                self.control = None
                self.set_panel_note("")
                title = ("Telescope is busy" if isinstance(res, ds.TelescopeBusy) else
                         "The telescope isn't answering - open it in Live in the DWARFLAB app first"
                         if isinstance(res, dc.TelescopeSilent) else
                         "Couldn't take control")
                extra = "" if isinstance(res, ds.TelescopeBusy) else \
                    f"\n\nA log of what happened was saved to:\n{dc.log_path()}"
                self.info(title, self.err_text(res) + extra, kind="warn")
                self.refresh_mode()
                self.restart_poller()
                return
            self.control, self.control_ip = res, ip
            self.cameras[ip] = dc.MODEL_NAMES.get(res.model, "DWARF 3")
            self.set_panel_note("")
            self.refresh_mode()
            self._on_status(ip, dict(res.state), time.time())
            if then:
                then()
            self.push_ready_plans(ip)
            self._plan_watch(ip)
        self.run_bg(work, done)

    # ----- plans made on this PC, sent when the telescope is connected

    def default_plan_model(self):
        models = {dc.model_key(n) for n in self.cameras.values() if "dwarf" in n.lower() or "draco" in n.lower()}
        return models.pop() if len(models) == 1 else "dwarf3"

    def push_ready_plans(self, ip, only=None, then=None):
        """Send every saved plan for this telescope's model that is within 12 hours of starting."""
        if not self.in_control(ip) or getattr(self, "_pushing_plans", False):
            return
        ctl = self.control
        ready = [p for p in dp.ready_for(ctl.model) if only is None or p["id"] == only]
        if not ready:
            return
        self._pushing_plans = True
        lat, lon, place, tz = self.location()

        def work():
            results = []
            for p in ready:
                try:
                    sched = dc.build_schedule(p["name"], [dict(t, start=t["start"].timestamp(),
                                                               end=t["end"].timestamp()) for t in p["tasks"]],
                                              lat, lon, place, ctl.model, p.get("autofocus", True))
                    ctl.sync_schedule(sched)
                    dp.mark(p["id"], status="sent", sent_at=datetime.now().strftime("%b %d at %I:%M %p"),
                            sent_to=ip, last_error=None)
                    ctl.log.write(f"   saved plan '{p['name']}' sent to the telescope")
                    results.append((p, None))
                except Exception as e:
                    dp.mark(p["id"], last_error=str(e))
                    ctl.log.write(f"!! saved plan '{p['name']}' not sent: {e}")
                    results.append((p, e))
            return results

        def done(res):
            self._pushing_plans = False
            if isinstance(res, Exception) or not res:
                return
            ok = [p for p, e in res if e is None]
            bad = [(p, e) for p, e in res if e is not None]
            lines = []
            if ok:
                lines.append("Sent to the telescope:\n" + "\n".join(
                    f"  \u2022 {p['name']}  (starts {fmt_time(dp.first_start(p))})" for p in ok))
            if bad:
                lines.append("Not sent:\n" + "\n".join(f"  \u2022 {p['name']}: {self.err_text(e)}" for p, e in bad))
            self.info("Saved plans", "\n\n".join(lines) + ("\n\nThey run on the telescope by themselves; see "
                                                           "Schedules." if ok else ""),
                      kind="info" if not bad else "warn")
            if then:
                then()
        self.run_bg(work, done)

    def _plan_watch(self, ip):
        """While Full Control stays on, send plans as they come within their 12-hour window."""
        if not self.in_control(ip):
            return
        self.push_ready_plans(ip)
        self.root.after(60_000, lambda: self._plan_watch(ip))

    def show_plans(self):
        d = self.dialog("Planned nights", 860, 560)
        top = tk.Frame(d, bg=C_PANEL)
        top.pack(fill="x", padx=16, pady=(14, 4))
        self.lbl(top, "Planned nights", 16, C_TEXT, True).pack(side="left")
        self.lbl(d, "Plan schedules here without the telescope, using Stellarium or the Atlas. Each plan is saved "
                    "on this PC and sent to the telescope by itself when Full Control connects, once it's within "
                    "12 hours of starting (the earliest the telescope accepts it).", 10, C_DIM,
                 wraplength=800, justify="left").pack(anchor="w", padx=16)
        lb = tk.Listbox(d, font=(FONT, 11), bg=C_FIELD, fg=C_TEXT, selectbackground=C_BTN_HOVER, relief="flat",
                        highlightthickness=0, activestyle="none", exportselection=False, height=10)
        lb.pack(fill="both", expand=True, padx=16, pady=8)
        info = self.lbl(d, "", 10, C_DIM, wraplength=800, justify="left")
        info.pack(anchor="w", padx=16)
        row = tk.Frame(d, bg=C_PANEL)
        row.pack(fill="x", padx=16, pady=12)
        plans = []

        def refresh():
            plans[:] = sorted(dp.load(), key=lambda p: dp.first_start(p) or datetime.max)
            lb.delete(0, "end")
            for p in plans:
                head, _ = dp.describe(p)
                mark = {"sent": "\u2713", "missed": "\u2715", "ready": "\u25b6", "waiting": "\u25f7"}[dp.state(p)]
                lb.insert("end", f"  {mark}  {head}")
            info.configure(text="No plans yet. Click + New Plan." if not plans else "Select a plan to see its status.")

        def chosen():
            s = lb.curselection()
            return plans[s[0]] if s else None

        def on_select(_=None):
            p = chosen()
            if p:
                head, line = dp.describe(p)
                info.configure(text=line, fg={"missed": C_BAD, "ready": C_GOOD}.get(dp.state(p), C_DIM))

        def new():
            self.open_schedule_editor(None, plan=dp.new_plan("", self.default_plan_model(), []), on_saved=refresh)

        def edit():
            p = chosen()
            if p:
                self.open_schedule_editor(None, plan=p, on_saved=refresh)

        def delete():
            p = chosen()
            if p:
                self.confirm("Delete plan?", f"Delete the plan \"{p['name']}\" from this PC?\n"
                             "(If it was already sent, it stays on the telescope.)", "Delete",
                             lambda: (dp.delete(p["id"]), refresh()))

        self.btn(row, "+ New Plan", new, "accent", 11).pack(side="left")
        self.btn(row, "Edit", edit, size=11).pack(side="left", padx=6)
        self.btn(row, "Delete", delete, size=11).pack(side="left")
        self.btn(row, "Close", d.destroy, size=11).pack(side="right")
        lb.bind("<<ListboxSelect>>", on_select)
        lb.bind("<Double-Button-1>", lambda e: edit())
        refresh()

    def do_restart_telescope(self):
        """Restart (reboot) the telescope. Click twice: the first click asks."""
        P = getattr(self, "_panel", None) or {}
        b = P.get("restart_btn")
        ip = self.current_ip
        if not (self.control and self.in_control(ip)):
            self.set_panel_note("Restart needs Full Control.")
            return
        now = time.time()
        if now - getattr(self, "_restart_armed", 0) > 5:
            self._restart_armed = now
            shooting = self.control.shoot_running(wait=0)
            if b:
                b.configure(text="Sure? Click again")
            self.set_panel_note(("A shoot is running - restarting ends it. " if shooting else "") +
                                "Click Restart again within 5 seconds to restart the telescope.")
            self.root.after(5200, lambda: b and b.winfo_exists() and b.configure(text="Restart"))
            return
        self._restart_armed = 0
        if b:
            b.configure(text="Restart")
        c = self.control
        try:
            c.send_nowait("reboot")
        except Exception as e:
            self.set_panel_note("Restart didn't go through: " + self.err_text(e))
            return
        name = self.cameras.get(ip, "The telescope")
        self.set_panel_note(f"{name} is restarting - about a minute. Then open it in Live in the DWARFLAB app, "
                            "close that app, and click Full Control again.")
        self.toast("Telescope restarting - about a minute", 5, kind="warn")
        self.root.after(1500, lambda: self.release_control(quiet=True))

    def release_control(self, quiet=False):
        self.drive_stop()
        if self.control:
            c = self.control
            self.control = None
            threading.Thread(target=c.close, daemon=True).start()
        self.refresh_mode()
        self.restart_poller()

    def restart_poller(self):
        sn = getattr(self, "_sensors", None)
        if sn and not self.in_control(sn["ip"]) and not self.poller:
            self.poller = self.StatusPollerClass(sn["ip"], self.events)
            self.poller.start()

    def on_control_event(self, ip, kind, data):
        if kind == "disconnected":
            if self.control_ip == ip:
                self.control = None
                self.drive_stop()
                self.refresh_mode()
                self.restart_poller()
                self.info("Connection lost", "The connection to the telescope dropped, so Full Control is off.\n"
                          "Check it's still on and in Wi-Fi range, then turn Full Control on again.", kind="warn")
            return
        if data is not None and kind in ("status", "capture"):
            self._on_status(ip, data, time.time())
        P = getattr(self, "_panel", None)
        if not P or data is None:
            return
        if kind == "calibration":
            st = data.get("calibration", "")
            text = {"running": "Calibrating... the telescope will move and take a few test shots.",
                    "plate solving": f"Calibrating: recognising stars (attempt {data.get('solves', 0)})...",
                    "stopped": "Calibration finished.", "idle": "Ready"}.get(st, st)
            P["cal_status"].configure(text=text, fg=C_GOOD if st == "stopped" else C_TEXT)
        if kind in ("tracking", "goto", "status", "capture"):
            self.update_tracking_panel()
        if kind == "mode":
            self._update_photo_mode()
        if kind in ("timelapse", "photo"):
            self._update_photo_buttons()
            self._update_lock_status()
        if kind == "timelapse":
            tl = data.get("timelapse") or {}
            P_ = getattr(self, "_panel", None)
            if tl.get("running"):
                self._show_timelapse_status()
            elif P_ and P_["photo_status"].cget("text").startswith("Timelapse running"):
                P_["photo_status"].configure(text="Timelapse finished. It's saved on the telescope.", fg=C_GOOD)
        if kind == "goto":
            st = data.get("goto", "")
            text = {"running": "Moving to the target...", "plate solving": "Fine-tuning position (recognising stars)...",
                    "stopped": "Arrived on target. You can start a shoot.", "idle": ""}.get(st, st)
            P["goto_status"].configure(text=text, fg=C_GOOD if st == "stopped" else C_TEXT)
            if st == "stopped" and getattr(self, "_last_goto_st", None) in ("running", "plate solving"):
                self.toast("Arrived on target", kind="good")
            self._last_goto_st = st
        if kind in ("status", "capture"):
            p = data.get("progress")
            if data.get("capturing") and p:
                tot = f" of {p['total']}" if p["total"] else ""
                pan = dst.panel_text(p)
                P["shoot_status"].configure(text=f"Shooting {p.get('target') or ''}: {p['current']}{tot} frames, "
                                                 f"{p['stacked']} stacked" + (f" ({pan})" if pan else ""), fg=C_WARN)
            elif data.get("capturing"):
                P["shoot_status"].configure(text="Shooting...", fg=C_WARN)
            elif kind == "capture" and not getattr(self, "_stopping_shoot", False) and \
                    not P["shoot_status"].cget("text").startswith("Shoot stopped and saved"):
                if not P["shoot_status"].cget("text").startswith("Shoot finished"):
                    self.toast("Shoot finished - saved on the telescope", kind="good")
                P["shoot_status"].configure(text="Shoot finished. It's saved on the telescope.", fg=C_GOOD)

    # ------------------------------------------------------------------ control panel (right side of viewer)

    TABS = ("Status", "Drive", "GoTo", "Shoot", "Photo")

    def build_panel(self, ip):
        P = {"ip": ip, "tab": "Status"}
        cv = self.canvas
        P["mode_head"] = self.add_text("MODE", 10, C_DIM, bold=True, anchor="w")
        P["watch"], P["watch_item"] = self.add_button("Watch Only", lambda: self.set_mode("watch"), 11, padx=12, pady=5)
        P["full"], P["full_item"] = self.add_button("Full Control", lambda: self.set_mode("full"), 11, padx=12, pady=5)
        P["tabs"] = {}
        for t in self.TABS:
            b, item = self.add_button(t, lambda t=t: self.show_tab(t), 10, padx=8, pady=3)
            P["tabs"][t] = (b, item)
        P["note"] = self.add_text("", 10, C_WARN, anchor="w")
        tools = tk.Frame(cv, bg=C_PANEL)
        # one row that fits the panel: the focus buttons are the same height and font as the others
        P["cal_btn_top"] = self.btn(tools, "Calibrate", self.do_calibrate, size=9, padx=7)
        P["cal_btn_top"].pack(side="left")
        # focus, autofocus and EQ Mode are on the live view (Focus button, EQ / DK)
        P["restart_btn"] = self.btn(tools, "Restart", self.do_restart_telescope, size=9, padx=7)
        P["restart_btn"].pack(side="left", padx=(6, 0))
        self.lbl(tools, "Focus, AF, EQ: on the picture", 9, C_DIM).pack(side="left", padx=(8, 0))
        P["tools"] = tools
        P["tools_item"] = cv.create_window(0, 0, window=tools, anchor="w", state="hidden")
        self.items.append(P["tools_item"])
        self.widgets.append(tools)

        # locked view (Watch Only)
        lock = tk.Frame(cv, bg=C_PANEL)
        self.lbl(lock, "Full Control is off", 13, C_TEXT, True).pack(pady=(40, 6))
        self.lbl(lock, "Driving, GoTo and shooting need Full Control.\nWhile it's on, the phone app can't control "
                       "the telescope.", 10, C_DIM, justify="center").pack(pady=4)
        self.btn(lock, "Turn on Full Control", lambda: self.set_mode("full"), "accent", 11).pack(pady=14)
        P["lock"] = lock
        P["frames"] = {"Drive": self._drive_frame(P), "GoTo": self._goto_frame(P), "Shoot": self._shoot_frame(P),
                       "Photo": self._photo_frame(P)}
        P["win"] = {}
        for name, fr in list(P["frames"].items()) + [("lock", lock)]:
            item = cv.create_window(0, 0, window=fr, anchor="nw", state="hidden")
            self.items.append(item)
            self.widgets.append(fr)
            P["win"][name] = item
        self._panel = P
        self.refresh_mode()
        return P

    def layout_panel(self, x0, top, x1, bottom):
        """Places mode/tabs; returns the content area (top, bottom) for the Status sensors."""
        P = self._panel
        cv = self.canvas
        cv.coords(P["mode_head"], x0 + 16, top + 22)
        cv.coords(P["watch_item"], x0 + 120, top + 22)
        cv.coords(P["full_item"], x0 + 240, top + 22)
        full = self.in_control(P["ip"])
        cv.coords(P["tools_item"], x0 + 12, top + 56)
        cv.itemconfigure(P["tools_item"], state="normal" if full else "hidden")
        shift = 38 if full else 0
        n = len(self.TABS)
        tw = (x1 - x0 - 24) / n
        for i, t in enumerate(self.TABS):
            cv.coords(P["tabs"][t][1], x0 + 12 + tw * (i + 0.5), top + 60 + shift)
            P["tabs"][t][0].configure(width=max(int(tw / 10), 5))
        cv.coords(P["note"], x0 + 16, top + 86 + shift)
        ctop = top + 100 + shift
        for item in P["win"].values():
            cv.coords(item, x0 + 2, ctop)
            cv.itemconfigure(item, width=x1 - x0 - 4, height=bottom - ctop - 28)
        return ctop, bottom

    def set_panel_note(self, text):
        P = getattr(self, "_panel", None)
        if P:
            self.canvas.itemconfigure(P["note"], text=text)

    def set_mode(self, mode):
        P = getattr(self, "_panel", None)
        ip = P["ip"] if P else self.current_ip
        if mode == "full" and not self.in_control(ip):
            self.take_control(ip)
        elif mode == "watch" and self.in_control(ip):
            self.release_control()

    def refresh_mode(self):
        P = getattr(self, "_panel", None)
        if not P:
            return
        full = self.in_control(P["ip"])
        self.set_button_kind(P["full"], "accent" if full else "normal")
        self.set_button_kind(P["watch"], "normal" if full else "accent")
        self.show_tab(P["tab"])
        self.layout()

    def show_tab(self, tab):
        P = self._panel
        P["tab"] = tab
        for t, (b, _) in P["tabs"].items():
            self.set_button_kind(b, "accent" if t == tab else "normal")
        full = self.in_control(P["ip"])
        for name, item in P["win"].items():
            visible = (tab != "Status") and ((name == tab and full) or (name == "lock" and not full))
            self.canvas.itemconfigure(item, state="normal" if visible else "hidden")
        if tab == "Shoot" and full:
            self._refresh_shoot_options()
        if tab == "Photo" and full:
            self._refresh_photo_options()

    # ----- Drive tab (virtual D-pad)

    def _drive_frame(self, P):
        f = tk.Frame(self.canvas, bg=C_PANEL)
        self.lbl(f, "Hold an arrow to move. Let go to stop.", 10, C_DIM).pack(pady=(10, 6))
        pad = tk.Frame(f, bg=C_PANEL)
        pad.pack(pady=4)
        arrows = [("↖", 315), ("↑", 0), ("↗", 45), ("←", 270), (None, None), ("→", 90),
                  ("↙", 225), ("↓", 180), ("↘", 135)]
        for i, (sym, angle) in enumerate(arrows):
            r, c = divmod(i, 3)
            if sym is None:
                b = RoundButton(pad, text="STOP", font=(FONT, 10, "bold"), bg="#5a1f2a", fg=C_TEXT, relief="flat",
                              width=6, height=3, activebackground="#7a2a38", command=self.drive_stop, cursor="hand2")
            else:
                b = RoundButton(pad, text=sym, font=(FONT, 18, "bold"), bg=C_BTN, fg=C_TEXT, relief="flat", width=3,
                              height=1, activebackground=C_BTN_HOVER, cursor="hand2")
                b.bind("<ButtonPress-1>", lambda e, a=angle: self.drive_start(a))
                b.bind("<ButtonRelease-1>", lambda e: self.drive_stop())
                b.bind("<Leave>", lambda e: self.drive_stop() if self._drive_angle is not None and not self._keys else None)
            b.grid(row=r, column=c, padx=3, pady=3, sticky="nsew")
        self.lbl(f, "Speed", 10, C_TEXT, True).pack(pady=(10, 2))
        sp = tk.Frame(f, bg=C_PANEL)
        sp.pack()
        P["speed_btns"] = {}
        for name, val in (("Slow", 0.15), ("Medium", 0.45), ("Fast", 1.0)):
            b = self.btn(sp, name, lambda v=val, n=name: self.set_speed(v, n), size=10)
            b.pack(side="left", padx=3)
            P["speed_btns"][name] = b
        self.set_speed(0.45, "Medium", P)
        self.lbl(f, "You can also hold the arrow keys on your keyboard.\nAfter driving by hand, run Calibrate again "
                    "before a GoTo.", 9, C_DIM, justify="center").pack(pady=(12, 0))
        return f

    def set_speed(self, value, name, P=None):
        P = P or self._panel
        self._drive_speed = value
        for n, b in P["speed_btns"].items():
            bg = C_ACCENT if n == name else C_BTN
            b._c = (bg, C_ACCENT_HOVER if n == name else C_BTN_HOVER)
            b.configure(bg=bg, activebackground=b._c[1], fg=C_ON_ACCENT if n == name else C_TEXT)

    def drive_start(self, angle):
        if not self.control:
            return
        self._drive_angle = angle
        if not self._drive_job:
            self._drive_tick()

    def _drive_tick(self):
        if self._drive_angle is None or not self.in_control():
            self._drive_job = None
            return
        try:
            self.control.joystick(self._drive_angle, self._drive_speed)
        except Exception:
            pass
        self._drive_job = self.root.after(100, self._drive_tick)

    def drive_stop(self):
        was = self._drive_angle is not None
        self._drive_angle = None
        if self._drive_job:
            self.root.after_cancel(self._drive_job)
            self._drive_job = None
        if was and self.control:
            try:
                self.control.joystick_stop()
            except Exception:
                pass

    KEY_DIRS = {"Up": (0, 1), "Down": (0, -1), "Left": (-1, 0), "Right": (1, 0)}

    def on_key(self, event, down):
        if event.keysym not in self.KEY_DIRS:
            return
        P = getattr(self, "_panel", None)
        if not P or P["tab"] != "Drive" or not self.in_control(P["ip"]):
            return
        focus = self.root.focus_get()
        if focus is not None and focus.winfo_class() in ("Entry", "Text", "Spinbox"):
            return
        if down:
            self._keys.add(event.keysym)
        else:
            self._keys.discard(event.keysym)
        x = sum(self.KEY_DIRS[k][0] for k in self._keys)
        y = sum(self.KEY_DIRS[k][1] for k in self._keys)
        if x == 0 and y == 0:
            self.drive_stop()
        else:
            import math
            self.drive_start(math.degrees(math.atan2(x, y)) % 360)

    # ----- GoTo tab

    def _goto_frame(self, P):
        f = tk.Frame(self.canvas, bg=C_PANEL)
        pad = {"padx": 14, "anchor": "w"}
        box = tk.Frame(f, bg=C_FIELD, highlightthickness=1, highlightbackground=C_LINE)
        box.pack(fill="x", padx=14, pady=(10, 0))
        self.lbl(box, "TRACKING", 9, C_DIM, True).pack(anchor="w", padx=10, pady=(8, 0))
        P["track_main"] = self.lbl(box, "Not tracking anything", 13, C_DIM, True, wraplength=280, justify="left")
        P["track_main"].pack(anchor="w", padx=10, pady=(2, 0))
        P["track_sub"] = self.lbl(box, "", 9, C_DIM, wraplength=280, justify="left")
        P["track_sub"].pack(anchor="w", padx=10, pady=(0, 8))
        P["track_shown"] = None
        self.lbl(f, "1  Calibrate (once per setup)", 11, C_TEXT, True).pack(pady=(10, 2), **pad)
        row = tk.Frame(f, bg=C_PANEL)
        row.pack(fill="x", **pad)
        P["cal_btn"] = self.btn(row, "Calibrate", self.do_calibrate, size=10)
        P["cal_btn"].pack(side="left")
        P["cal_status"] = self.lbl(row, "Level the scope, clear sky, then click (also at the top).", 9, C_DIM,
                                   wraplength=190,
                                   justify="left")
        P["cal_status"].pack(side="left", padx=8)
        self.lbl(f, "2  Choose a target", 11, C_TEXT, True).pack(pady=(14, 2), **pad)
        P["target_lbl"] = self.lbl(f, "No target chosen", 12, C_ACCENT_HOVER, True, wraplength=290, justify="left")
        P["target_lbl"].pack(**pad)
        P["target_vis"] = self.lbl(f, "", 9, C_DIM, wraplength=290, justify="left")
        P["target_vis"].pack(**pad)
        row = tk.Frame(f, bg=C_PANEL)
        row.pack(fill="x", pady=4, **pad)
        self.btn(row, "Open Atlas", lambda: self.open_atlas(self.set_target), size=10).pack(side="left")
        self.btn(row, "Stellarium selection", self.target_from_stellarium, size=10).pack(side="left", padx=6)
        self.lbl(f, "3  Go", 11, C_TEXT, True).pack(pady=(14, 2), **pad)
        row = tk.Frame(f, bg=C_PANEL)
        row.pack(fill="x", **pad)
        self.btn(row, "GoTo Target", self.do_goto, "accent", 11).pack(side="left")
        self.btn(row, "Stop", self.do_stop_goto, size=10).pack(side="left", padx=6)
        P["goto_status"] = self.lbl(f, "", 10, C_TEXT, wraplength=290, justify="left")
        P["goto_status"].pack(pady=8, **pad)
        self.lbl(f, "Horizon", 11, C_TEXT, True).pack(pady=(10, 2), **pad)
        row = tk.Frame(f, bg=C_PANEL)
        row.pack(fill="x", **pad)
        self.btn(row, "Horizon Map", self.open_horizon, size=10).pack(side="left")
        self.lbl(row, "Map the trees and roofs around you (after Calibrate).", 9, C_DIM, wraplength=170,
                 justify="left").pack(side="left", padx=8)
        return f

    def set_target(self, target):
        self.target = target
        P = getattr(self, "_panel", None)
        if not P:
            return
        name = target["name"] + (f"  ({target['common']})" if target.get("common") else "")
        P["target_lbl"].configure(text=name)
        loc = self.location()
        if target.get("ra") is not None and loc:
            P["target_vis"].configure(text=da.describe_visibility(target, loc[0], loc[1]))
        else:
            P["target_vis"].configure(text="Position is calculated by the telescope." if target.get("planet_index")
                                      else "")
        P["shoot_target"].configure(text=name)

    def target_from_stellarium(self):
        """Every press asks Stellarium again what is selected right now."""
        P = getattr(self, "_panel", None)
        if P:
            P["target_vis"].configure(text="Checking Stellarium for the selected object...")

        def got(res):
            obj, why = res if isinstance(res, tuple) else (None, str(res))
            P = getattr(self, "_panel", None)
            if not obj:
                if P and getattr(self, "target", None):
                    self.set_target(self.target)          # put back what was shown
                self.info("Stellarium", why + "\n\nStellarium setup: Configuration > Plugins > Remote Control > "
                          "Load at startup, then in its settings turn on the server.", kind="warn")
                return
            self.set_target(obj)
            if P:
                P["target_vis"].configure(text=f"Read from Stellarium at {datetime.now():%H:%M:%S}.   "
                                          + P["target_vis"].cget("text"))
        self.run_bg(da.stellarium_selection, got)

    # ----- EQ mode (polar alignment), opened from the tools row after focusing

    def open_eq_wizard(self):
        ip = self._panel["ip"] if getattr(self, "_panel", None) else self.current_ip
        if not self.in_control(ip):
            self.info("Full Control needed", "Turn on Full Control to set up EQ mode.", kind="warn")
            return
        lat, lon, place, tz = self.location()
        d = self.dialog("EQ mode setup", 700, 640)
        self.lbl(d, "EQ mode setup (polar alignment)", 16, C_TEXT, True).pack(pady=(18, 4))
        north = lat is None or lat >= 0
        lat_txt = f"{abs(lat):.1f}\u00b0" if lat is not None else "your latitude (set your location first)"
        steps = [
            "Focus first: point at a star field and use Auto Focus.",
            f"Mount the DWARF on a tripod head or wedge and tilt it to your latitude: {lat_txt}.",
            f"Turn it to face true {'north (toward Polaris)' if north else 'south (toward the south celestial pole)'}"
            " - a compass or an app like PS Align Pro helps.",
            "Click Measure Alignment. The telescope turns and recognises stars (a minute or two).",
            "Turn and tilt the tripod head the way the app says (Clockwise / Counterclockwise, Higher / Lower), "
            "a little at a time, then Measure again. Aim for both under 1\u00b0.",
        ]
        box = tk.Frame(d, bg=C_PANEL)
        box.pack(fill="x", padx=24, pady=6)
        for n, text in enumerate(steps, 1):
            row = tk.Frame(box, bg=C_PANEL)
            row.pack(fill="x", pady=3)
            tk.Label(row, text=str(n), font=(FONT, 11, "bold"), bg=C_ACCENT, fg=C_ON_ACCENT, width=2) \
                .pack(side="left", anchor="n")
            self.lbl(row, text, 10, C_TEXT, wraplength=600, justify="left").pack(side="left", padx=10)
        read = tk.Frame(d, bg=C_FIELD)
        read.pack(fill="x", padx=24, pady=(10, 4))
        vals = {}
        hints = {}
        for key, title in (("azi", "Turn (azimuth)"), ("alt", "Tilt (altitude)")):
            cell = tk.Frame(read, bg=C_FIELD)
            cell.pack(side="left", expand=True, fill="x", pady=10)
            self.lbl(cell, title, 10, C_DIM).pack()
            hints[key] = tk.Label(cell, text="", font=(FONT, 15, "bold"), bg=C_FIELD, fg=C_TEXT)
            hints[key].pack()
            vals[key] = tk.Label(cell, text="--", font=(FONT, 28, "bold"), bg=C_FIELD, fg=C_DIM)
            vals[key].pack()
        # Which way each sign means isn't documented by DWARFLAB. Default: the usual polar-alignment convention
        # (+ altitude = aimed too high -> Lower; + azimuth = aimed east of the pole -> Counterclockwise).
        # If the app's directions make the numbers grow, this box flips them, remembered per telescope model.
        flip_key = self.control.model or "dwarf"
        flips = self.settings.setdefault("eq_flip", {})
        flip_var = tk.BooleanVar(value=bool(flips.get(flip_key)))

        def flip_changed():
            flips[flip_key] = bool(flip_var.get())
            self.save()
            if self.control.state.get("eq"):
                show(self.control.state["eq"]["azi"], self.control.state["eq"]["alt"])
        tk.Checkbutton(d, text="Directions backwards? (the numbers grow when I follow them) - tick to flip",
                       variable=flip_var, command=flip_changed, bg=C_PANEL, fg=C_DIM, selectcolor=C_FIELD,
                       activebackground=C_PANEL, activeforeground=C_TEXT, font=(FONT, 9)).pack()
        verdict = self.lbl(d, "Not measured yet.", 11, C_DIM, True, wraplength=640)
        verdict.pack(pady=6)
        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=8)
        measure_b = self.btn(row, "Measure Alignment", lambda: measure(), "accent", 12)
        measure_b.pack(side="left")
        self.btn(row, "Stop", lambda: stop(), size=11).pack(side="left", padx=8)
        self.btn(row, "Done", d.destroy, size=11).pack(side="left")
        self.lbl(d, "When you're done, don't move the tripod - that would undo the alignment.", 9, C_DIM).pack()

        def color(v):
            a = abs(v)
            return C_GOOD if a <= 1 else C_WARN if a <= 3 else C_BAD

        def show(azi, alt):
            sign = -1 if flip_var.get() else 1
            for key, v in (("azi", azi), ("alt", alt)):
                vals[key].configure(text=f"{abs(v):.2f}\u00b0", fg=color(v))
                if abs(v) <= 1:
                    hints[key].configure(text="\u2714 Good", fg=C_GOOD)
                elif key == "alt":
                    hints[key].configure(text="\u25bc Lower" if v * sign > 0 else "\u25b2 Higher", fg=color(v))
                else:
                    hints[key].configure(text="\u21ba Counterclockwise" if v * sign > 0 else "\u21bb Clockwise",
                                         fg=color(v))
            worst = max(abs(azi), abs(alt))
            verdict.configure(text=("Aligned. EQ mode is ready - you can GoTo and shoot." if worst <= 1 else
                                    "Close. Make a small adjustment and measure again." if worst <= 3 else
                                    "Still off. Adjust the tripod head and measure again."),
                              fg=color(worst))

        def measure():
            measure_b.configure(state="disabled")
            verdict.configure(text="Measuring... the telescope is turning and recognising stars.", fg=C_TEXT)

            def done(r):
                if not d.winfo_exists():
                    return
                measure_b.configure(state="normal", text="Measure Again")
                if isinstance(r, Exception):
                    verdict.configure(text=self.err_text(r), fg=C_BAD)
                else:
                    show(*r)
            self.run_bg(lambda: self.control.eq_solve(lat, lon), done)

        def stop():
            verdict.configure(text="Stopping...", fg=C_TEXT)
            self.run_bg(self.control.eq_stop, lambda r: d.winfo_exists() and verdict.configure(
                text="Stopped." if not isinstance(r, Exception) else self.err_text(r),
                fg=C_DIM if not isinstance(r, Exception) else C_BAD))

        last = self.control.state.get("eq")
        if last:
            show(last["azi"], last["alt"])

    def _cal_buttons(self, running):
        """While calibrating, both Calibrate buttons become red Stop buttons."""
        P = self._panel
        for key, label in (("cal_btn_top", "Calibrate"), ("cal_btn", "Calibrate")):
            b = P.get(key)
            if not b:
                continue
            try:
                if running:
                    b._c = ("#c0392b", "#e04a3a")
                    b.configure(text="Stop Cal." if key == "cal_btn_top" else "Stop Calibrating",
                                bg=b._c[0], activebackground=b._c[1], fg="#ffffff", activeforeground="#ffffff",
                                command=self.do_stop_calibrate)
                else:
                    b._c = (C_BTN, C_BTN_HOVER)
                    b.configure(text=label, bg=C_BTN, activebackground=C_BTN_HOVER, fg=C_TEXT,
                                activeforeground=C_TEXT, command=self.do_calibrate)
            except tk.TclError:
                pass

    def do_stop_calibrate(self):
        P = self._panel
        if not self.control:
            return
        P["cal_status"].configure(text="Stopping the calibration...", fg=C_WARN)
        self.run_bg(self.control.stop_calibration, lambda res: None)

    def do_calibrate(self):
        P = self._panel
        if not self.in_control(P["ip"]):
            return
        P["cal_status"].configure(text="Starting calibration...", fg=C_TEXT)
        self.set_panel_note("Calibrating... the telescope will move and take test shots.")
        self._cal_buttons(True)

        def done(res):
            self._cal_buttons(False)
            if isinstance(res, Exception) and "stopped" in str(res).lower():
                P["cal_status"].configure(text="Calibration stopped.", fg=C_WARN)
                self.set_panel_note("Calibration stopped.")
                self.toast("Calibration stopped", kind="warn")
            elif isinstance(res, Exception):
                P["cal_status"].configure(text=self.err_text(res), fg=C_BAD)
                self.set_panel_note("Calibration failed: " + self.err_text(res)[:60])
                self.toast("Calibration failed", 5, kind="bad")
            else:
                P["cal_status"].configure(text="Calibrated. Ready for GoTo.", fg=C_GOOD)
                self.set_panel_note("Calibrated. Ready for GoTo.")
                self.toast("Calibrated - ready for GoTo", kind="good")
                self._auto_align_horizon()
        self.run_bg(self.control.calibrate, done)

    def _auto_align_horizon(self):
        """After a calibration: a swept horizon map that hasn't been lined up with the sky yet is lined up now
        (one look at the skyline, about a minute)."""
        import dwarf_horizon as dh
        m = dh.load()
        if not m or m.get("method") != "sweep" or m.get("height_checked") or m.get("north_from") == "by hand":
            return
        self.set_panel_note("Calibrated. Lining your horizon map up with the sky (about a minute)...")

        def done(res):
            if isinstance(res, Exception):
                self.set_panel_note("Calibrated. Horizon map not lined up: " + self.err_text(res)[:70])
            else:
                self.set_panel_note("Calibrated, and your horizon map is lined up with the sky.")
        self.run_bg(lambda: self.run_horizon_align(lambda i: None, threading.Event()), done)

    def do_autofocus(self):
        P = self._panel
        if not self.in_control(P["ip"]):
            return
        self.set_panel_note("Autofocusing on stars... (point at a star field)")

        def done(res):
            self.set_panel_note(("Autofocus failed: " + self.err_text(res)[:60]) if isinstance(res, Exception)
                                else "Focus set.")
            self.toast("Autofocus failed" if isinstance(res, Exception) else "Focus set",
                       kind="bad" if isinstance(res, Exception) else "good")
        self.run_bg(self.control.autofocus, done)

    def focus_press(self, direction):
        """Tap = one small step; hold = keep moving until released. direction 0 = far, 1 = near."""
        if not self.in_control():
            return
        try:
            self.control.focus_step(direction)
        except Exception:
            return
        self._focus_cont = False
        self._focus_job = self.root.after(450, lambda: self._focus_hold(direction))

    def _focus_hold(self, direction):
        self._focus_job = None
        if self.in_control():
            try:
                self.control.focus_start(direction)
                self._focus_cont = True
            except Exception:
                pass

    def focus_release(self):
        job = getattr(self, "_focus_job", None)
        if job:
            self.root.after_cancel(job)
            self._focus_job = None
        if getattr(self, "_focus_cont", False) and self.control:
            self._focus_cont = False
            try:
                self.control.focus_stop()
            except Exception:
                pass

    def do_goto(self):
        P = self._panel
        t = getattr(self, "target", None)
        if not t:
            self.open_atlas(lambda tg: (self.set_target(tg), self.do_goto()))
            return
        lat, lon, place, tz = self.location()
        P["goto_status"].configure(text=f"Sending GoTo {t['name']}...", fg=C_TEXT)
        if t.get("planet_index"):
            fn = lambda: self.control.goto_solar(t["planet_index"], t["name"], lat, lon)
        else:
            fn = lambda: self.control.goto_dso(t["ra"], t["dec"], t["name"])

        def done(res):
            if isinstance(res, Exception):
                P["goto_status"].configure(text=self.err_text(res), fg=C_BAD)
            else:
                P["goto_status"].configure(text=f"On target: {t['name']}. Go to the Shoot tab to start.", fg=C_GOOD)
        self.run_bg(fn, done)

    def do_stop_goto(self):
        self.run_bg(self.control.stop_goto, lambda r: self._panel["goto_status"].configure(
            text=self.err_text(r) if isinstance(r, Exception) else "GoTo stopped.",
            fg=C_BAD if isinstance(r, Exception) else C_TEXT))

    @staticmethod
    def tracking_name(st):
        p = (st.get("progress") or {}) if st.get("capturing") else {}
        # while shooting, the name the telescope reports for the shoot is the most reliable
        return (p.get("target") or st.get("tracking_target") or st.get("goto_target") or "").strip()

    def update_tracking_panel(self, force=False):
        """Keep the TRACKING box on the GoTo tab in step with the telescope (called many times a second)."""
        P = getattr(self, "_panel", None)
        if not P or "track_main" not in P:
            return
        st = self.control.state if self.control and self.in_control(P.get("ip")) else {}
        name = self.tracking_name(st)
        if st.get("goto") in ("running", "plate solving"):
            mode, main, sub = "moving", f"Moving to {st.get('goto_target') or name or 'the target'}...", \
                "It will lock on when it gets there."
        elif st.get("capturing"):
            mode, main, sub = "tracking", "\u25cf  " + (name or "Current target"), "Locked on and shooting"
        elif st.get("tracking"):
            mode, main, sub = "tracking", "\u25cf  " + (name or "Current target"), "Locked on: the telescope is " \
                "following it across the sky"
        else:
            mode, main, sub = "idle", "Not tracking anything", ("" if st else "Turn on Full Control to see this.")
        shown = (mode, main, sub)
        if shown != P["track_shown"] or force:
            P["track_shown"] = shown
            P["track_main"].configure(text=main, fg={"moving": C_WARN, "idle": C_DIM}.get(mode, "#ff3b3b"))
            P["track_sub"].configure(text=sub)
        if mode == "tracking":           # gentle red pulse, like LOCKED ON under the picture
            t = (math.sin(time.time() * 3.2) + 1) / 2
            P["track_main"].configure(fg=_blend("#7a1a20", "#ff3b3b", t))

    # ----- Shoot tab

    def _shoot_frame(self, P):
        f = tk.Frame(self.canvas, bg=C_PANEL)
        pad = {"padx": 14, "anchor": "w"}
        self.lbl(f, "Target", 10, C_DIM, True).pack(pady=(10, 0), **pad)
        P["shoot_target"] = self.lbl(f, "Do a GoTo first", 12, C_ACCENT_HOVER, True, wraplength=290, justify="left")
        P["shoot_target"].pack(**pad)
        grid = tk.Frame(f, bg=C_PANEL)
        grid.pack(pady=8, **pad)
        P["exp_var"] = tk.StringVar(value="30")
        P["gain_var"] = tk.StringVar(value="80")
        P["filter_var"] = tk.StringVar(value=dc.FILTERS[0][2])
        P["frames_var"] = tk.StringVar(value="100")
        self.lbl(grid, "Exposure (s)", 10, C_TEXT).grid(row=0, column=0, sticky="w", pady=3)
        P["exp_menu_holder"] = tk.Frame(grid, bg=C_PANEL)
        P["exp_menu_holder"].grid(row=0, column=1, sticky="w", padx=6)
        self.lbl(grid, "Gain", 10, C_TEXT).grid(row=1, column=0, sticky="w", pady=3)
        P["gain_menu_holder"] = tk.Frame(grid, bg=C_PANEL)
        P["gain_menu_holder"].grid(row=1, column=1, sticky="w", padx=6)
        self.lbl(grid, "Filter", 10, C_TEXT).grid(row=2, column=0, sticky="w", pady=3)
        P["filter_menu_holder"] = tk.Frame(grid, bg=C_PANEL)
        P["filter_menu_holder"].grid(row=2, column=1, sticky="w", padx=6)
        P["frames_lbl"] = self.lbl(grid, "Frames", 10, C_TEXT)
        P["frames_lbl"].grid(row=3, column=0, sticky="w", pady=3)
        sp = tk.Spinbox(grid, from_=1, to=9999, textvariable=P["frames_var"], width=8, font=(FONT, 11), bg=C_FIELD,
                        fg=C_TEXT, buttonbackground=C_BTN, relief="flat", insertbackground=C_TEXT)
        sp.grid(row=3, column=1, sticky="w", padx=6)
        # mosaic: how much bigger than one telephoto frame, per side (the telescope shoots and stitches the panels)
        self.lbl(grid, "Mosaic", 10, C_TEXT).grid(row=4, column=0, sticky="w", pady=3)
        mrow = tk.Frame(grid, bg=C_PANEL)
        mrow.grid(row=4, column=1, sticky="w", padx=6)
        scales = [f"{v / 100:.1f}x" for v in dc.MOSAIC_SCALES]
        P["mos_w"], P["mos_h"] = tk.StringVar(value="1.0x"), tk.StringVar(value="1.0x")
        self.lbl(mrow, "W", 9, C_DIM).pack(side="left")
        self.option(mrow, P["mos_w"], scales, 5).pack(side="left", padx=(2, 6))
        self.lbl(mrow, "H", 9, C_DIM).pack(side="left")
        self.option(mrow, P["mos_h"], scales, 5).pack(side="left", padx=2)
        for v in (P["mos_w"], P["mos_h"]):
            v.trace_add("write", lambda *a: self._update_estimate())
        P["est"] = self.lbl(f, "", 9, C_DIM)
        P["est"].pack(**pad)
        for v in (P["exp_var"], P["frames_var"]):
            v.trace_add("write", lambda *a: self._update_estimate())
        row = tk.Frame(f, bg=C_PANEL)
        row.pack(pady=8, **pad)
        self.btn(row, "Start Shoot", self.do_start_shoot, "accent", 11).pack(side="left")
        self.btn(row, "Stop", self.do_stop_shoot, size=10).pack(side="left", padx=6)
        P["shoot_status"] = self.lbl(f, "Progress also shows on the Status tab.", 10, C_DIM, wraplength=290,
                                     justify="left")
        P["shoot_status"].pack(pady=4, **pad)
        return f

    # ----- Photo tab (General mode: photos and timelapses)

    def _photo_frame(self, P):
        f = tk.Frame(self.canvas, bg=C_PANEL)
        pad = {"padx": 14, "anchor": "w"}
        self.lbl(f, "GENERAL MODE", 10, C_DIM, True).pack(pady=(10, 0), **pad)
        P["photo_mode"] = self.lbl(f, "", 11, C_ACCENT_HOVER, True, wraplength=290, justify="left")
        P["photo_mode"].pack(**pad)
        self.lbl(f, "Photos and timelapses (daytime, landscapes, the Moon). GoTo, Calibrate and deep-sky shoots "
                    "switch the telescope back to astro mode by themselves.", 9, C_DIM, wraplength=290,
                 justify="left").pack(pady=(2, 6), **pad)
        g = tk.Frame(f, bg=C_PANEL)
        g.pack(**pad)
        P["ph_cam"] = tk.StringVar(value="Telephoto")
        P["ph_exp"] = tk.StringVar(value="Auto")
        P["ph_gain"] = tk.StringVar(value="Auto")
        P["ph_filter"] = tk.StringVar(value="")
        P["ph_interval"] = tk.StringVar(value="5 s")
        P["ph_total"] = tk.StringVar(value="Until stopped")
        cam = self.option(g, P["ph_cam"], ["Telephoto", "Wide Angle"], 11)
        self.lbl(g, "Camera", 10, C_TEXT).grid(row=0, column=0, sticky="w", pady=2)
        cam.grid(row=0, column=1, sticky="w", padx=6)
        self.lbl(g, "Exposure", 10, C_TEXT).grid(row=1, column=0, sticky="w", pady=2)
        P["ph_exp_w"] = self.option(g, P["ph_exp"], ["Auto"] + [n for n, _ in dc.PHOTO_EXPOSURES], 8)
        P["ph_exp_w"].grid(row=1, column=1, sticky="w", padx=6)
        self.lbl(g, "Gain", 10, C_TEXT).grid(row=2, column=0, sticky="w", pady=2)
        P["ph_gain_w"] = self.option(g, P["ph_gain"], ["Auto"] + [str(x) for x in dc.PHOTO_GAINS], 8)
        P["ph_gain_w"].grid(row=2, column=1, sticky="w", padx=6)
        self.lbl(g, "Filter", 10, C_TEXT).grid(row=3, column=0, sticky="w", pady=2)
        P["ph_filter_holder"] = tk.Frame(g, bg=C_PANEL)
        P["ph_filter_holder"].grid(row=3, column=1, sticky="w", padx=6)
        P["ph_wide_note"] = self.lbl(f, "", 9, C_DIM, wraplength=290, justify="left")
        P["ph_wide_note"].pack(**pad)
        P["ph_cam"].trace_add("write", lambda *a: self._photo_camera_changed())
        P["ph_take"] = self.btn(f, "\u25c9  Take Photo", self.do_take_photo, "accent", 12)
        P["ph_take"].pack(pady=(6, 8), fill="x", padx=14)
        self.lbl(f, "TIMELAPSE", 10, C_DIM, True).pack(pady=(4, 0), **pad)
        tg = tk.Frame(f, bg=C_PANEL)
        tg.pack(**pad)
        self.lbl(tg, "Every", 10, C_TEXT).grid(row=0, column=0, sticky="w", pady=2)
        self.option(tg, P["ph_interval"], [f"{x} s" for x in dc.TIMELAPSE_INTERVALS], 6).grid(row=0, column=1,
                                                                                              sticky="w", padx=6)
        self.lbl(tg, "For", 10, C_TEXT).grid(row=1, column=0, sticky="w", pady=2)
        self.option(tg, P["ph_total"], ["Until stopped"] + [f"{x} min" for x in dc.TIMELAPSE_TOTALS if x], 12) \
            .grid(row=1, column=1, sticky="w", padx=6)
        trow = tk.Frame(f, bg=C_PANEL)
        trow.pack(pady=6, fill="x", padx=14)
        big = dict(font=(FONT, 11, "bold"), relief="flat", cursor="hand2", pady=6, fg="#ffffff",
                   disabledforeground="#6a6a72")
        P["tl_start"] = RoundButton(trow, text="\u25b6  Start Timelapse", bg=C_ACCENT, activebackground=C_ACCENT_HOVER,
                                  activeforeground="#ffffff", command=self.do_start_timelapse, **big)
        P["tl_stop"] = RoundButton(trow, text="\u25a0  Stop Timelapse", bg="#c0392b", activebackground="#e04a3a",
                                 activeforeground="#ffffff", command=self.do_stop_timelapse, **big)
        P["tl_start"].pack(side="left", expand=True, fill="x")
        P["tl_stop"].pack(side="left", expand=True, fill="x", padx=(6, 0))
        P["tl_buttons"] = None
        P["photo_status"] = self.lbl(f, "Photos and timelapses are saved on the telescope (see Gallery / the "
                                        "DWARFLAB app).", 9, C_DIM, wraplength=290, justify="left")
        P["photo_status"].pack(pady=4, **pad)
        return f

    def _refresh_photo_options(self):
        P = self._panel
        self._update_photo_buttons()
        model = self.control.model if self.control else "dwarf3"
        fh = P["ph_filter_holder"]
        if getattr(fh, "_model", None) != model:
            for w in fh.winfo_children():
                w.destroy()
            fh._model = model
            names = [x[2] for x in dc.filters_for(model)]
            P["ph_filter"].set(names[0])
            self.option(fh, P["ph_filter"], names, 14).pack()
        self._photo_camera_changed()
        self._update_photo_mode()

    def _photo_camera_changed(self):
        P = getattr(self, "_panel", None)
        if not P or "ph_cam" not in P:
            return
        wide = P["ph_cam"].get() == "Wide Angle"
        for w in [P["ph_exp_w"], P["ph_gain_w"]] + list(P["ph_filter_holder"].winfo_children()):
            w.configure(state="disabled" if wide else "normal")
        P["ph_wide_note"].configure(text="Wide Angle uses automatic exposure and gain." if wide else "")
        lens = "wide" if wide else "tele"
        if getattr(self, "lens", None) != lens and getattr(self, "_lens_buttons", None):
            self.switch_lens(lens)          # show the camera you're about to use

    def _update_photo_mode(self):
        P = getattr(self, "_panel", None)
        if not P or "photo_mode" not in P:
            return
        st = self.control.state if self.control and self.in_control(P["ip"]) else {}
        mode = st.get("shooting_mode")
        P["photo_mode"].configure(text="The telescope is in General mode" if mode == "general" else
                                  "The telescope is in astro mode - it switches to General mode when you take a "
                                  "photo or start a timelapse")

    def _update_photo_buttons(self, busy=None):
        """Start is clickable only when no timelapse runs, Stop only while one does."""
        P = getattr(self, "_panel", None)
        if not P or "tl_start" not in P:
            return
        st = self.control.state if self.control and self.in_control(P["ip"]) else {}
        running = bool((st.get("timelapse") or {}).get("running"))
        want = (running, busy)
        if P["tl_buttons"] == want:
            return
        P["tl_buttons"] = want
        P["tl_start"].configure(state="disabled" if running or busy else "normal",
                                bg="#3a3a40" if running or busy else C_ACCENT)
        P["tl_stop"].configure(state="normal" if running else "disabled", bg="#c0392b" if running else "#3a3a40")
        P["ph_take"].configure(state="disabled" if running or busy else "normal")

    def _photo_args(self):
        P = self._panel
        cam = "wide" if P["ph_cam"].get() == "Wide Angle" else "tele"
        fname = P["ph_filter"].get()
        model = self.control.model if self.control else "dwarf3"
        fidx = next((x[1] for x in dc.filters_for(model) if x[2] == fname), None)
        return dict(camera=cam, exposure=P["ph_exp"].get(), gain=P["ph_gain"].get(),
                    filter_index=fidx if cam == "tele" else None)

    def do_take_photo(self):
        P = self._panel
        if self.control.state.get("capturing"):
            P["photo_status"].configure(text="A deep-sky shoot is running. Stop it on the Shoot tab first.", fg=C_BAD)
            return
        args = self._photo_args()
        P["photo_status"].configure(text="Taking a photo...", fg=C_TEXT)
        P["ph_take"].configure(text="Taking photo...", state="disabled")

        def done(r):
            P = getattr(self, "_panel", None)
            if not P:
                return
            P["ph_take"].configure(text="\u25c9  Take Photo", state="normal")
            self._update_photo_mode()
            if isinstance(r, Exception):
                P["photo_status"].configure(text=self.err_text(r), fg=C_BAD)
            else:
                when = f"{datetime.now():%I:%M:%S %p}".lstrip("0")
                cam = "Telephoto" if args["camera"] == "tele" else "Wide Angle"
                P["photo_status"].configure(text=f"Photo taken at {when} ({cam}). It's saved on the telescope.",
                                            fg=C_GOOD)
                self.flash_photo(f"{cam}   \u00b7   {when}")
        self.run_bg(lambda: self.control.take_photo(**args), done)

    def do_start_timelapse(self):
        P = self._panel
        if self.control.state.get("capturing"):
            P["photo_status"].configure(text="A deep-sky shoot is running. Stop it on the Shoot tab first.", fg=C_BAD)
            return
        args = self._photo_args()
        interval = int(P["ph_interval"].get().split()[0])
        total = 0 if P["ph_total"].get() == "Until stopped" else int(P["ph_total"].get().split()[0])
        P["photo_status"].configure(text="Starting the timelapse...", fg=C_TEXT)
        self._update_photo_buttons(busy=True)

        def done(r):
            P = getattr(self, "_panel", None)
            if not P:
                return
            self._update_photo_buttons(busy=False)
            self._update_photo_mode()
            if isinstance(r, Exception):
                P["photo_status"].configure(text=self.err_text(r), fg=C_BAD)
            else:
                self._show_timelapse_status()
        self.run_bg(lambda: self.control.start_timelapse(interval_s=interval, total_min=total, **args), done)

    def do_stop_timelapse(self):
        P = self._panel
        P["photo_status"].configure(text="Stopping the timelapse...", fg=C_TEXT)
        P["tl_stop"].configure(state="disabled")

        def done(r):
            P = getattr(self, "_panel", None)
            self._update_photo_buttons(busy=False)
            if P:
                P["photo_status"].configure(text=self.err_text(r) if isinstance(r, Exception) else
                                            "Timelapse stopped. It's saved on the telescope.",
                                            fg=C_BAD if isinstance(r, Exception) else C_GOOD)
        self.run_bg(self.control.stop_timelapse, done)

    def _show_timelapse_status(self):
        P = getattr(self, "_panel", None)
        if not P or not self.control:
            return
        self._update_photo_buttons()
        tl = self.control.state.get("timelapse") or {}
        if not tl.get("running"):
            return
        P["photo_status"].configure(text="Timelapse running: " + self.timelapse_text(tl), fg=C_WARN)

    @staticmethod
    def timelapse_text(tl):
        """'12 min 30 s  ·  about 75 shots  ·  every 10 s  ·  of 30 min'"""
        started = tl.get("started")
        el = int(time.time() - started) if started else int(tl.get("elapsed") or 0)
        shots = el // max(tl.get("interval") or 1, 1)
        total = tl.get("total") or 0
        parts = [f"{el // 60} min {el % 60:02d} s", f"about {shots} shots", f"every {tl.get('interval', '?')} s",
                 f"of {total // 60} min" if total else "until stopped"]
        return "   \u00b7   ".join(parts)

    @staticmethod
    def _fidx(model, label):
        fl = dc.filters_for(model)
        return next((x[1] for x in fl if x[2] == label), fl[0][1])

    @staticmethod
    def _flabel(model, idx):
        fl = dc.filters_for(model)
        return next((x[2] for x in fl if x[1] == idx), fl[0][2])

    @staticmethod
    def mosaic_panels(w, h):
        """Panels the telescope shoots for a mosaic of w x h % (2 per side above 100 %)."""
        return (2 if int(w) > 100 else 1) * (2 if int(h) > 100 else 1)

    def _refresh_shoot_options(self):
        P = self._panel
        holder = P["exp_menu_holder"]
        model = self.control.model if self.control else "dwarf3"
        if getattr(holder, "_model", None) == model:
            return
        for w in holder.winfo_children():
            w.destroy()
        holder._model = model
        exps = [n for n, _ in dc.exposures_for(model)]
        if P["exp_var"].get() not in exps:
            P["exp_var"].set("30" if "30" in exps else exps[0])
        self.option(holder, P["exp_var"], exps, 8).pack()
        gh = P["gain_menu_holder"]
        for w in gh.winfo_children():
            w.destroy()
        gains = [str(g) for g in dc.gains_for(model)]
        if P["gain_var"].get() not in gains:
            P["gain_var"].set("80" if "80" in gains else gains[len(gains) // 3])
        self.option(gh, P["gain_var"], gains, 8).pack()
        fh = P["filter_menu_holder"]
        for w in fh.winfo_children():
            w.destroy()
        names = [x[2] for x in dc.filters_for(model)]
        if P["filter_var"].get() not in names:
            P["filter_var"].set(names[0])
        self.option(fh, P["filter_var"], names, 14).pack()
        self._update_estimate()

    def _update_estimate(self):
        P = getattr(self, "_panel", None)
        if not P:
            return
        try:
            mw, mh = self._mosaic_choice()
            panels = self.mosaic_panels(mw, mh)
            P["frames_lbl"].configure(text="Frames per panel" if panels > 1 else "Frames")
            secs = float(P["exp_var"].get()) * int(P["frames_var"].get()) * panels
            h, m = divmod(int(secs // 60), 60)
            txt = f"About {h} h {m:02d} min of exposure" if h else f"About {m} min of exposure"
            if panels > 1:
                txt += f"  \u00b7  mosaic {mw / 100:.1f} x {mh / 100:.1f} = {panels} panels"
            P["est"].configure(text=txt)
        except (ValueError, tk.TclError, KeyError):
            P["est"].configure(text="")

    def _mosaic_choice(self):
        P = self._panel
        w = int(round(float(P["mos_w"].get().rstrip("x")) * 100))
        h = int(round(float(P["mos_h"].get().rstrip("x")) * 100))
        return w, h

    def do_start_shoot(self):
        P = self._panel
        try:
            frames = int(P["frames_var"].get())
            assert frames > 0
        except Exception:
            P["shoot_status"].configure(text="Frames must be a whole number above 0.", fg=C_BAD)
            return
        fidx = self._fidx(self.control.model, P["filter_var"].get())
        exp, gain = P["exp_var"].get(), int(P["gain_var"].get())
        mw, mh = self._mosaic_choice()
        mosaic = (mw, mh) if (mw, mh) != (100, 100) else None
        st = self.control.state
        if mosaic and not (st.get("tracking") and st.get("goto_target")):
            P["shoot_status"].configure(text="A mosaic is centred on a GoTo target: do a GoTo first (GoTo tab), "
                                             "then start the mosaic.", fg=C_WARN)
            return
        P["shoot_status"].configure(text="Setting up the camera...", fg=C_TEXT)

        stalled = st.get("capturing") and self._shoot_stalled(st, st.get("progress"))
        if st.get("capturing") and not stalled:
            P["shoot_status"].configure(text="A shoot is already running. Click Stop first if you want to start a "
                                             "new one.", fg=C_WARN)
            return

        def work():
            if stalled:                     # stuck shoot: stop it (keeps what's stacked), then start fresh
                self.control.stop_capture()
            self.control.set_capture_settings(exp, gain, fidx, frames, mosaic=mosaic)
            if mosaic:
                self.control.start_mosaic(fidx, *mosaic)
            else:
                self.control.start_capture(fidx)

        def done(res):
            if isinstance(res, Exception):
                P["shoot_status"].configure(text=self.err_text(res), fg=C_BAD)
            elif mosaic:
                n = self.mosaic_panels(*mosaic)
                P["shoot_status"].configure(text=f"Mosaic started: {mw / 100:.1f} x {mh / 100:.1f} ({n} panels), "
                                                 f"{frames} x {exp} s per panel. The telescope moves between panels "
                                                 "and stitches them itself.", fg=C_WARN)
            else:
                P["shoot_status"].configure(text=f"Shooting started: {frames} x {exp} s. Progress shows here and on "
                                                 "the Status tab.", fg=C_WARN)
        self.run_bg(work, done)

    def do_stop_shoot(self):
        P = self._panel
        self._stopping_shoot = True
        P["shoot_status"].configure(text="Stopping the shoot and saving the stacked image... (up to a minute)",
                                    fg=C_TEXT)

        def done(r):
            self._stopping_shoot = False
            P = getattr(self, "_panel", None)
            if not P:
                return
            if isinstance(r, Exception):
                P["shoot_status"].configure(text=self.err_text(r), fg=C_BAD)
            else:
                P["shoot_status"].configure(text="Shoot stopped and saved on the telescope. Ready for the next "
                                                 "GoTo. (You can close the Finish screen on the phone.)", fg=C_GOOD)
        self.run_bg(self.control.stop_capture, done)

    # ------------------------------------------------------------------ Atlas picker

    def open_atlas(self, on_pick, parent=None, allow_planets=True, title="Atlas"):
        d = self.dialog(title, 900, 600, parent)
        loc = self.location()
        top = tk.Frame(d, bg=C_PANEL)
        top.pack(fill="x", padx=14, pady=(14, 6))
        self.lbl(top, "Find a target", 14, C_TEXT, True).pack(side="left")
        e = self.entry(top, 26)
        e.pack(side="left", padx=10, ipady=3)
        self.btn(top, "Search", lambda: search(), "accent").pack(side="left")
        st_lbl = self.lbl(top, "Checking Stellarium...", 9, C_DIM)
        st_lbl.pack(side="left", padx=10)
        quick = tk.Frame(d, bg=C_PANEL)
        quick.pack(fill="x", padx=14)
        self.btn(quick, "Stellarium selection", lambda: from_st(), size=9).pack(side="left", padx=(0, 6))
        if allow_planets:
            for name, idx in dc.PLANETS[:6]:
                self.btn(quick, name, lambda n=name, i=idx: pick_planet(n, i), size=9).pack(side="left", padx=2)
        self.btn(quick, "Type coordinates", lambda: by_coords(), size=9).pack(side="right")

        body = tk.Frame(d, bg=C_PANEL)
        body.pack(fill="both", expand=True, padx=14, pady=10)
        left = tk.Frame(body, bg=C_PANEL)
        left.pack(side="left", fill="both", expand=True)
        lb = tk.Listbox(left, font=(FONT, 11), bg=C_FIELD, fg=C_TEXT, selectbackground=C_BTN_HOVER,
                        relief="flat", highlightthickness=0, activestyle="none")
        sb = tk.Scrollbar(left, command=lb.yview)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True)
        right = tk.Frame(body, bg=C_PANEL, width=330)
        right.pack(side="left", fill="y", padx=(14, 0))
        right.pack_propagate(False)
        name_l = self.lbl(right, "", 16, C_ACCENT_HOVER, True, wraplength=310, justify="left")
        name_l.pack(anchor="w")
        det = self.lbl(right, "Pick an object from the list.", 10, C_TEXT, wraplength=310, justify="left")
        det.pack(anchor="w", pady=6)
        use = self.btn(right, "Use this target", lambda: choose(), "accent", 12, state="disabled")
        use.pack(anchor="w", pady=10)
        hint = self.lbl(d, "Showing the built-in Messier list, best placed first. Search finds anything in "
                           "Stellarium too (Sharpless: type Sh2-155).", 9, C_DIM)
        hint.pack(pady=(0, 10))
        results = []
        chosen = {}

        def fill(items, sort_by_alt=False):
            if sort_by_alt and loc:
                now = datetime.now().astimezone()
                items = sorted(items, key=lambda o: -da.altitude(o["ra"], o["dec"], loc[0], loc[1], now))
            results[:] = items
            lb.delete(0, "end")
            now = datetime.now().astimezone()
            for o in items:
                extra = ""
                if loc and o.get("ra") is not None:
                    alt = da.altitude(o["ra"], o["dec"], loc[0], loc[1], now)
                    extra = f"   · up {alt:.0f}°" if alt > 0 else "   · below horizon"
                common = f"  {o['common']}" if o.get("common") else ""
                lb.insert("end", f"  {o['name']}{common}   [{o.get('kind') or ''}]{extra}")
            if not items:
                lb.insert("end", "  Nothing found. Try another name, or Type coordinates.")

        def select(_=None):
            sel = lb.curselection()
            if not sel or sel[0] >= len(results):
                return
            show(results[sel[0]])

        def show(o):
            chosen.clear()
            chosen.update(o)
            name_l.configure(text=o["name"])
            lines = []
            if o.get("common"):
                lines.append(o["common"])
            if o.get("kind"):
                lines.append(o["kind"])
            if o.get("ra") is not None:
                lines.append(f"RA {da.format_ra(o['ra'])}   Dec {da.format_dec(o['dec'])}")
            if o.get("mag"):
                lines.append(f"Brightness: magnitude {o['mag']:.1f}")
            if o.get("also"):
                lines.append(f"Also: {o['also']}")
            lines.append(f"From: {o.get('source', '')}")
            if loc and o.get("ra") is not None:
                lines.append("")
                lines.append(da.describe_visibility(o, loc[0], loc[1]))
            elif o.get("planet_index"):
                lines.append("\nThe telescope calculates the planet's position itself.")
            det.configure(text="\n".join(lines))
            ok = allow_planets or (o.get("ra") is not None and not o.get("planet_index"))
            use.configure(state="normal" if ok else "disabled")
            if not ok:
                det.configure(text=det["text"] + "\n\nSchedules can only use deep-sky targets.")

        def choose():
            if chosen:
                d.destroy()
                on_pick(dict(chosen))

        def search():
            text = e.get().strip()
            if not text:
                fill(da.MESSIER, True)
                return
            lb.delete(0, "end")
            lb.insert("end", "  Searching...")
            self.run_bg(lambda: da.search_all(text), lambda r: fill([] if isinstance(r, Exception) else r)
                        if d.winfo_exists() else None)

        def from_st():
            det.configure(text="Checking Stellarium for the selected object...")

            def got(res):
                if not d.winfo_exists():
                    return
                obj, why = res if isinstance(res, tuple) else (None, str(res))
                if not obj:
                    det.configure(text=why)
                    return
                fill([obj])
                show(obj)
            self.run_bg(da.stellarium_selection, got)

        def pick_planet(name, idx):
            o = {"name": name, "common": "", "kind": "Solar system", "ra": None, "dec": None, "planet_index": idx,
                 "source": "Telescope"}
            show(o)

        def by_coords():
            c = self.dialog("Type coordinates", 460, 300, d)
            self.lbl(c, "Enter J2000 coordinates", 13, C_TEXT, True).pack(pady=(16, 8))
            g = tk.Frame(c, bg=C_PANEL)
            g.pack()
            es = {}
            for r, (k, lab, hint_) in enumerate((("name", "Name", "My target"), ("ra", "RA", "05h 35m 17s"),
                                                  ("dec", "Dec", "-05 23 28"))):
                self.lbl(g, lab, 11, C_TEXT, True).grid(row=r, column=0, sticky="e", padx=6, pady=5)
                es[k] = self.entry(g, 16)
                es[k].grid(row=r, column=1, pady=5)
                self.lbl(g, hint_, 9, C_DIM).grid(row=r, column=2, sticky="w", padx=6)
            m = self.lbl(c, "", 10, C_BAD)
            m.pack()

            def ok():
                try:
                    o = {"name": es["name"].get().strip() or "Custom target", "common": "", "kind": "Coordinates",
                         "ra": da.parse_coord(es["ra"].get(), True) % 24, "dec": da.parse_coord(es["dec"].get()),
                         "source": "Typed in"}
                    assert -90 <= o["dec"] <= 90
                except Exception:
                    m.configure(text="Couldn't read those coordinates.")
                    return
                c.destroy()
                fill([o])
                show(o)
            self.btn(c, "Use", ok, "accent").pack(pady=10)
            c.grab_set()

        lb.bind("<<ListboxSelect>>", select)
        lb.bind("<Double-Button-1>", lambda ev: (select(), choose()))
        e.bind("<Return>", lambda ev: search())
        e.focus_set()
        fill(da.MESSIER, True)
        self.run_bg(da.stellarium_running, lambda r: st_lbl.configure(
            text="Stellarium: connected" if r is True else "Stellarium: not running (built-in list only)",
            fg=C_GOOD if r is True else C_DIM) if d.winfo_exists() else None)

    # ------------------------------------------------------------------ schedule editor

    def open_schedule_editor(self, ip=None, existing=None, on_saved=None, plan=None):
        """Edit a schedule. With a telescope in Full Control it can be sent straight away; with plan= (or no
        telescope) it is a plan saved on this PC and sent automatically later (see dwarf_plans)."""
        plan_mode = plan is not None or ip is None
        connected = ip is not None and self.in_control(ip)
        if not plan_mode and not connected:
            self.info("Full Control needed", "Turn on Full Control to create or change schedules.", kind="warn")
            return
        loc = self.location()
        lat, lon, place, tz = loc
        model_v = tk.StringVar(value=dp.MODELS[(plan or {}).get("model") or
                                               (self.control.model if connected else self.default_plan_model())])
        model_of = lambda: next(k for k, v in dp.MODELS.items() if v == model_v.get())
        title = ("Edit plan" if plan and plan.get("tasks") else "Plan a night") if plan_mode else \
            ("Edit schedule" if existing else "New schedule")
        d = self.dialog(title, 1000, 660)
        tasks = [dict(t) for t in plan["tasks"]] if plan else []
        if existing:
            for t in existing["tasks"]:
                p = t.get("params", {})
                try:
                    if not p.get("startTime") or not p.get("endTime"):
                        continue
                    tasks.append({"name": p.get("name") or "Target", "common": p.get("wellknownName", ""),
                                  "ra": float(p["ra"]), "dec": float(p["dec"]),
                                  "start": ds.to_datetime(p.get("startTime")), "end": ds.to_datetime(p.get("endTime")),
                                  "exposure": str(p.get("shutterName") or "30"), "gain": int(p.get("gainName") or 80),
                                  "filter_index": int(p.get("filterModeIndex") or 1), "frames": int(p.get("count") or 50),
                                  "mosaic": (int(p.get("horizontalScale") or 100), int(p.get("verticalScale") or 100))
                                  if p.get("isMosaicMode") else None})
                except (KeyError, TypeError, ValueError):
                    continue
        head = tk.Frame(d, bg=C_PANEL)
        head.pack(fill="x", padx=16, pady=(14, 6))
        self.lbl(head, "Schedule name", 11, C_TEXT, True).pack(side="left")
        def auto_name():
            first = min((t["start"] for t in tasks if t.get("start")), default=None)
            return dp.auto_name(model_of(), first)
        initial = (plan or {}).get("name") or (existing["name"] if existing else None)
        default_name = initial or auto_name()
        # the name follows the night and the telescope until it's typed over
        auto = {"last": default_name if not initial or re.match(dp.AUTO_NAME_RE, initial) else None}
        name_e = self.entry(head, 24, default_name)

        def refresh_name():
            cur = name_e.get().strip()
            if not cur or (auto["last"] is not None and cur == auto["last"]):
                new = auto_name()
                name_e.delete(0, "end")
                name_e.insert(0, new)
                auto["last"] = new
        model_v.trace_add("write", lambda *a: refresh_name())
        name_e.pack(side="left", padx=8, ipady=2)
        if plan_mode:
            self.lbl(head, "For", 11, C_TEXT, True).pack(side="left", padx=(8, 4))
            self.option(head, model_v, list(dp.MODELS.values()), 11).pack(side="left")
        af = tk.BooleanVar(value=plan["autofocus"] if plan else
                           bool((existing or {}).get("params", {}).get("focusMode", 1)))
        tk.Checkbutton(head, text="Autofocus before each target", variable=af, font=(FONT, 10), bg=C_PANEL,
                       fg=C_TEXT, selectcolor=C_FIELD, activebackground=C_PANEL, activeforeground=C_TEXT).pack(side="left", padx=14)

        body = tk.Frame(d, bg=C_PANEL)
        body.pack(fill="both", expand=True, padx=16)
        left = tk.Frame(body, bg=C_PANEL)
        left.pack(side="left", fill="both", expand=True)
        self.lbl(left, "Targets in this schedule (in time order)", 11, C_DIM, True).pack(anchor="w")
        lb = tk.Listbox(left, font=(FONT, 11), bg=C_FIELD, fg=C_TEXT, selectbackground=C_BTN_HOVER, relief="flat",
                        highlightthickness=0, activestyle="none", exportselection=False)
        lb.pack(fill="both", expand=True, pady=6)
        brow = tk.Frame(left, bg=C_PANEL)
        brow.pack(fill="x")
        self.btn(brow, "+ Add target", lambda: add(), "accent").pack(side="left")
        self.btn(brow, "+ Stellarium selection", lambda: add_from_stellarium()).pack(side="left", padx=6)
        self.btn(brow, "Remove", lambda: remove()).pack(side="left")

        right = tk.Frame(body, bg=C_PANEL, width=400)
        right.pack(side="left", fill="y", padx=(16, 0))
        right.pack_propagate(False)
        t_name = self.lbl(right, "Add a target to begin", 14, C_ACCENT_HOVER, True, wraplength=380, justify="left")
        t_name.pack(anchor="w")
        t_vis = self.lbl(right, "", 9, C_DIM, wraplength=380, justify="left")
        t_vis.pack(anchor="w", pady=(0, 8))
        g = tk.Frame(right, bg=C_PANEL)
        g.pack(anchor="w")
        nights = ["Tonight", "Tomorrow night"] + [
            (dp.night_date(datetime.now()) + timedelta(days=k)).strftime("%a %b %d").replace(" 0", " ")
            for k in range(2, 7)] \
            if plan_mode else ["Tonight", "Tomorrow night"]
        day_v = tk.StringVar(value="Tonight")
        start_e, end_e = self.entry(g, 10), self.entry(g, 10)
        exp_v, gain_v = tk.StringVar(value="30"), tk.StringVar(value="80")
        filt_v, frames_v = tk.StringVar(value=dc.FILTERS[0][2]), tk.StringVar(value="100")
        scales = [f"{v / 100:.1f}x" for v in dc.MOSAIC_SCALES]
        mw_v, mh_v = tk.StringVar(value="1.0x"), tk.StringVar(value="1.0x")
        mos_box = tk.Frame(g, bg=C_PANEL)
        self.lbl(mos_box, "W", 9, C_DIM).pack(side="left")
        self.option(mos_box, mw_v, scales, 5).pack(side="left", padx=(2, 6))
        self.lbl(mos_box, "H", 9, C_DIM).pack(side="left")
        self.option(mos_box, mh_v, scales, 5).pack(side="left", padx=2)
        exp_holder, gain_holder = tk.Frame(g, bg=C_PANEL), tk.Frame(g, bg=C_PANEL)

        def mosaic_of():
            w, h = (int(round(float(v.get().rstrip("x")) * 100)) for v in (mw_v, mh_v))
            return None if (w, h) == (100, 100) else (w, h)
        tname_e = self.entry(g, 22)
        frames_sb = tk.Spinbox(g, from_=1, to=9999, textvariable=frames_v, width=8, font=(FONT, 11),
                               bg=C_FIELD, fg=C_TEXT, buttonbackground=C_BTN, relief="flat",
                               disabledbackground="#202024", disabledforeground=C_DIM)
        rows = (("Name", tname_e),
                ("Night", self.option(g, day_v, nights, 14)),
                ("Start", start_e), ("End", end_e),
                ("Exposure (s)", exp_holder),
                ("Gain", gain_holder),
                ("Filter", tk.Frame(g, bg=C_PANEL)),
                ("Mosaic", mos_box),
                ("Frames", frames_sb))
        row_labels = {}
        for r, (lab, w) in enumerate(rows):
            row_labels[lab] = self.lbl(g, lab, 10, C_TEXT)
            row_labels[lab].grid(row=r, column=0, sticky="w", pady=4)
            w.grid(row=r, column=1, sticky="w", padx=8, pady=4)
        self.lbl(g, "e.g. 9:30 PM", 9, C_DIM).grid(row=2, column=2, sticky="w")
        filt_holder = [w for lab, w in rows if lab == "Filter"][0]
        cur_model = lambda: model_of() if plan_mode else self.control.model

        def build_filter_menu(*_):
            for w in filt_holder.winfo_children():
                w.destroy()
            names = [x[2] for x in dc.filters_for(cur_model())]
            if filt_v.get() not in names:
                filt_v.set(names[0])
            self.option(filt_holder, filt_v, names, 14).pack()
            for holder, var, items, default in (
                    (exp_holder, exp_v, [n for n, _ in dc.exposures_for(cur_model())], "30"),
                    (gain_holder, gain_v, [str(x) for x in dc.gains_for(cur_model())], "80")):
                for w in holder.winfo_children():
                    w.destroy()
                if var.get() not in items:
                    var.set(default if default in items else items[0])
                self.option(holder, var, items, 8).pack()
        build_filter_menu()
        model_v.trace_add("write", build_filter_menu)
        frames_note = self.lbl(g, "", 9, C_DIM, wraplength=120, justify="left")
        frames_note.grid(row=len(rows) - 1, column=2, sticky="w")
        frames_lbl = row_labels.get("Frames")
        tr = tk.Frame(right, bg=C_PANEL)
        tr.pack(anchor="w", pady=8)
        self.btn(tr, "Apply changes", lambda: apply(), size=10).pack(side="left")
        self.btn(tr, "Best time tonight", lambda: suggest(), size=10).pack(side="left", padx=6)
        t_msg = self.lbl(right, "", 10, C_BAD, wraplength=380, justify="left")
        t_msg.pack(anchor="w")

        foot = tk.Frame(d, bg=C_PANEL)
        foot.pack(fill="x", padx=16, pady=12)
        status = self.lbl(foot, ("Saved on this PC. It's sent to the telescope by itself when Full Control "
                                 "connects, once it's within 12 hours of starting." if plan_mode else
                                 "The telescope accepts a schedule up to 12 hours before it starts. Keep it on and "
                                 "on Wi-Fi; it wakes up for each target."), 9, C_DIM, wraplength=520, justify="left")
        status.pack(side="left")
        self.btn(foot, "Cancel", d.destroy).pack(side="right")
        send_b = self.btn(foot, "Save Plan" if plan_mode else "Send to Telescope",
                          lambda: save_plan() if plan_mode else send(), "accent", 12)
        send_b.pack(side="right", padx=8)
        if not plan_mode:
            self.btn(foot, "Save as Plan", lambda: save_plan(), size=11).pack(side="right")
        sel = {"i": None}

        def night_base(label):
            k = nights.index(label) if label in nights else 0
            return dp.night_date(datetime.now()) + timedelta(days=k)

        def night_of(dt):
            """The label of the night a time belongs to (times before 7 AM belong to the night before)."""
            k = (dp.night_date(dt) - night_base("Tonight")).days
            return nights[k] if 0 <= k < len(nights) else nights[0]

        def to_dt(text, label):
            base = night_base(label)
            dt = parse_clock(text, base)
            if dt.hour < dp.NIGHT_ENDS_HOUR:     # after midnight belongs to the next calendar day
                dt += timedelta(days=1)
            return dt

        def redraw(select=None):
            tasks.sort(key=lambda t: t["start"] or datetime.max)
            lb.delete(0, "end")
            for i, t in enumerate(tasks, 1):
                day = f"{dp.night_date(t['start']):%a}  " if plan_mode and t["start"] else ""
                mos = t.get("mosaic")
                mtxt = (f"   mosaic {mos[0] / 100:.1f}x{mos[1] / 100:.1f} ({self.mosaic_panels(*mos)} panels)"
                        if mos else "")
                lb.insert("end", f"  {i}. {t['name']}   {day}{fmt_time(t['start'])} - {fmt_time(t['end'])}   "
                                 f"{t['frames']} x {t['exposure']} s{' per panel' if mos else ''}{mtxt}")
            if select is not None and select in tasks:
                i = tasks.index(select)
                lb.selection_set(i)
                load(i)
            refresh_name()

        def load(i):
            sel["i"] = i
            t = tasks[i]
            t_name.configure(text=t["name"] + (f"  ({t['common']})" if t.get("common") and t["common"] != t["name"] else ""))
            t_vis.configure(text=da.describe_visibility(t, lat, lon))
            tname_e.delete(0, "end")
            tname_e.insert(0, t["name"])
            day_v.set(night_of(t["start"]))
            for e_, v in ((start_e, fmt_time(t["start"])), (end_e, fmt_time(t["end"]))):
                e_.delete(0, "end")
                e_.insert(0, v)
            exp_v.set(t["exposure"])
            gain_v.set(str(t["gain"]))
            filt_v.set(self._flabel(cur_model(), t["filter_index"]))
            mos = t.get("mosaic") or (100, 100)
            mw_v.set(f"{mos[0] / 100:.1f}x")
            mh_v.set(f"{mos[1] / 100:.1f}x")
            frames_v.set(str(t["frames"]))
            t_msg.configure(text="")
            recalc()

        def on_select(_=None):
            s = lb.curselection()
            if s:
                load(s[0])

        def apply():
            i = sel["i"]
            if i is None or i >= len(tasks):
                return False
            t = tasks[i]
            try:
                start, end = to_dt(start_e.get(), day_v.get()), to_dt(end_e.get(), day_v.get())
                if end <= start:
                    end += timedelta(days=1)
                frames = int(frames_v.get())
                assert frames > 0
            except Exception:
                t_msg.configure(text="Check the times (like 9:30 PM) and frames (a whole number).", fg=C_BAD)
                return False
            t.update(name=tname_e.get().strip() or t["name"],
                     start=start, end=end, exposure=exp_v.get(), gain=int(gain_v.get()), frames=frames,
                     filter_index=self._fidx(cur_model(), filt_v.get()), mosaic=mosaic_of())
            redraw(t)
            t_msg.configure(text="Updated.", fg=C_GOOD)
            return True

        def suggest(t=None, others=None):
            t = t or (tasks[sel["i"]] if sel["i"] is not None else None)
            if not t:
                return
            night = night_base(day_v.get())
            evening = datetime.combine(night, datetime.min.time()).replace(hour=14)
            w = da.tonight(t, lat, lon, start=max(datetime.now(), evening).astimezone())
            now = round5(max(datetime.now(), evening) + timedelta(minutes=10))
            busy_until = max([o["end"] for o in tasks if o is not t] + [now])
            if w:
                start = max(round5(w["start"].replace(tzinfo=None)), round5(busy_until + timedelta(minutes=5)))
                end = w["end"].replace(tzinfo=None).replace(second=0, microsecond=0)
                if end - start > timedelta(hours=2):
                    end = start + timedelta(hours=2)
                if end <= start:
                    start, end = round5(busy_until + timedelta(minutes=5)), round5(busy_until + timedelta(minutes=65))
                    t_msg.configure(text="Its best window is already taken; placed it after the previous target.",
                                    fg=C_WARN)
            else:
                start, end = round5(busy_until + timedelta(minutes=5)), round5(busy_until + timedelta(minutes=65))
                t_msg.configure(text="This target isn't well placed that night; check the times.", fg=C_WARN)
            t["start"], t["end"] = start, end
            t["frames"] = frames_for(start, end, t["exposure"])
            redraw(t)

        def frames_for(start, end, exposure):
            """Frames that fit between start and end, leaving ~15% for focusing and the gaps between frames."""
            return max(1, int((end - start).total_seconds() * 0.85 / float(exposure)))

        def recalc(*_):
            """With valid times the frame count is worked out (and the box greyed out); otherwise typed in."""
            try:
                start, end = to_dt(start_e.get(), day_v.get()), to_dt(end_e.get(), day_v.get())
                if end <= start:
                    end += timedelta(days=1)
                mos = mosaic_of()
                n = max(1, frames_for(start, end, exp_v.get()) // (self.mosaic_panels(*mos) if mos else 1))
            except Exception:
                frames_sb.configure(state="normal")
                frames_note.configure(text="Enter the times and this fills in by itself")
                return
            frames_v.set(str(n))
            frames_sb.configure(state="disabled")
            mins = int((end - start).total_seconds() // 60)
            mos = mosaic_of()
            frames_note.configure(text=f"{mins // 60} h {mins % 60:02d} min \u00f7 {exp_v.get()} s" +
                                  (f" \u00f7 {self.mosaic_panels(*mos)} panels" if mos else ""))
            if frames_lbl is not None:
                frames_lbl.configure(text="Frames per panel" if mos else "Frames")

        for e_ in (start_e, end_e):
            e_.bind("<KeyRelease>", recalc)
            e_.bind("<FocusOut>", recalc)
        exp_v.trace_add("write", recalc)
        day_v.trace_add("write", recalc)
        mw_v.trace_add("write", recalc)
        mh_v.trace_add("write", recalc)

        def add():
            self.open_atlas(picked_target, parent=d, allow_planets=False, title="Add a target")

        def picked_target(o):
            t = {"name": o["name"], "common": o.get("common", ""), "ra": o["ra"], "dec": o["dec"],
                 "start": None, "end": None, "exposure": exp_v.get() if tasks else "30",
                 "gain": int(gain_v.get()) if tasks else 80,
                 "filter_index": 2 if "nebula" in (o.get("kind") or "").lower() or o["name"].lower().startswith("sh2")
                 else 1, "frames": 100, "mosaic": None}
            tasks.append(t)
            suggest(t)

        def save_plan():
            if sel["i"] is not None and not apply():
                return
            if not tasks:
                status.configure(text="Add at least one target.", fg=C_BAD)
                return
            if any(t["end"] <= datetime.now() for t in tasks):
                status.configure(text="A target's end time has already passed. Fix its times first.", fg=C_BAD)
                return
            mdl = model_of() if plan_mode else self.control.model
            try:                       # check it now, so it won't be refused later
                dc.build_schedule("check", [dict(t, start=t["start"].timestamp(), end=t["end"].timestamp())
                                            for t in tasks], lat, lon, place, mdl, af.get())
            except dc.ControlError as ex:
                status.configure(text=str(ex), fg=C_BAD)
                return
            p = dict(plan) if plan else dp.new_plan("", mdl, [])
            p.update(name=name_e.get().strip() or "My plan", model=mdl, autofocus=af.get(),
                     tasks=[dict(t) for t in tasks], status="waiting", sent_at=None, sent_to=None, last_error=None)
            try:
                dp.upsert(p)
            except OSError as ex:
                status.configure(text=f"Couldn't save the plan: {ex}", fg=C_BAD)
                return
            d.destroy()
            when = dp.sendable_from(p)
            self.info("Plan saved", f"\"{p['name']}\" is saved on this PC.\n\n" +
                      ("It's within 12 hours of starting, so it will be sent the next time Full Control connects "
                       f"to a {dp.MODELS[mdl]}." if dp.state(p) == "ready" else
                       f"The telescope accepts it from {when:%a %b %d at %I:%M %p}. Connect with Full Control any "
                       "time after that and it will be sent by itself."))
            if on_saved:
                on_saved()

        def add_from_stellarium():
            t_msg.configure(text="Checking Stellarium for the selected object...", fg=C_TEXT)

            def got(res):
                if not d.winfo_exists():
                    return
                obj, why = res if isinstance(res, tuple) else (None, str(res))
                if not obj:
                    t_msg.configure(text=why, fg=C_BAD)
                    return
                t_msg.configure(text=f"Added {obj['name']} from Stellarium.", fg=C_GOOD)
                picked_target(obj)
            self.run_bg(da.stellarium_selection, got)

        def remove():
            i = sel["i"]
            if i is not None and i < len(tasks):
                tasks.pop(i)
                sel["i"] = None
                redraw()
                t_name.configure(text="")

        def send():
            if sel["i"] is not None and not apply():
                return
            if not tasks:
                status.configure(text="Add at least one target.", fg=C_BAD)
                return
            now = datetime.now()
            first = min(t["start"] for t in tasks)
            if any(t["end"] <= now for t in tasks):
                status.configure(text="A target's end time has already passed. Fix its times first.", fg=C_BAD)
                return
            if first - now > timedelta(hours=12):
                status.configure(text=f"The telescope only accepts a schedule within 12 hours of its start "
                                      f"(after {fmt_time(first - timedelta(hours=12))}). Click Save as Plan and it "
                                      "will be sent by itself then.", fg=C_BAD)
                return
            try:
                sched = dc.build_schedule(name_e.get().strip() or "My schedule",
                                          [dict(t, start=t["start"].timestamp(), end=t["end"].timestamp())
                                           for t in tasks], lat, lon, place, self.control.model, af.get())
            except dc.ControlError as ex:
                status.configure(text=str(ex), fg=C_BAD)
                return
            send_b.configure(state="disabled")
            status.configure(text="Sending to the telescope...", fg=C_TEXT)

            def work():
                if existing:
                    self.control.delete_schedule(existing["id"])
                self.control.sync_schedule(sched)

            def done(res):
                if not d.winfo_exists():
                    return
                send_b.configure(state="normal")
                if isinstance(res, Exception):
                    extra = ("\nThe old version was removed; fix the problem and send again." if existing else "")
                    status.configure(text=self.err_text(res) + extra, fg=C_BAD)
                    return
                d.destroy()
                if on_saved:
                    on_saved()
            self.run_bg(work, done)

        lb.bind("<<ListboxSelect>>", on_select)
        if tasks:
            redraw(tasks[0])
        d.grab_set()

    def plan_actions(self, text, p, ip, refresh):
        """Edit / Send now / Delete buttons for a saved plan in the Schedules list."""
        row = tk.Frame(text, bg=C_PANEL)
        self.btn(row, "Edit", lambda: self.open_schedule_editor(None, plan=p, on_saved=refresh), size=9) \
            .pack(side="left", padx=2)
        if self.in_control(ip) and dp.state(p) == "ready" and self.control.model == p.get("model"):
            def send_now():
                self.push_ready_plans(ip, only=p["id"], then=refresh)
            self.btn(row, "Send now", send_now, "accent", 9).pack(side="left", padx=2)
        self.btn(row, "Delete", lambda: self.confirm(
            "Delete plan?", f"Delete the plan \"{p['name']}\" from this PC?", "Delete",
            lambda: (dp.delete(p["id"]), refresh())), size=9).pack(side="left", padx=2)
        text.window_create("end", window=row, padx=10)

    def schedule_actions(self, text, sch, ip, refresh):
        """Edit / Delete buttons inside the schedule list (Full Control only)."""
        if not self.in_control(ip) or sch["state"] == 2:
            return
        row = tk.Frame(text, bg=C_PANEL)
        if sch["state"] in (0, 1):
            self.btn(row, "Edit", lambda: self.open_schedule_editor(ip, sch, refresh), size=9).pack(side="left", padx=2)

        def delete():
            def go():
                self.run_bg(lambda: self.control.delete_schedule(sch["id"]),
                            lambda r: self.info("Couldn't delete", self.err_text(r), kind="error")
                            if isinstance(r, Exception) else refresh())
            self.confirm("Delete schedule?", f"Delete \"{sch['name'] or 'Untitled schedule'}\" from the telescope?",
                         "Delete", go)
        self.btn(row, "Delete", delete, size=9).pack(side="left", padx=2)
        text.window_create("end", window=row, padx=10)

    # ------------------------------------------------------------------ gallery

    def show_gallery(self, ip):
        self.clear_screen()
        name = self.cameras.get(ip, "DWARF Telescope")
        self.root.title(f"Deep Sky Dwarf  -  Gallery  -  {name} ({ip})")
        back_b, back_item = self.add_button("←  Back to Live View", lambda: self.show_viewer(ip), 12,
                                            padx=16, pady=6)
        title = self.add_text(f"Gallery   ·   {name}", 18, C_TEXT, bold=True)
        ref_b, ref_item = self.add_button("Refresh", lambda: load(), 12, kind="accent", padx=18, pady=6)
        fold_b, fold_item = self.add_button("Open Folder", lambda: self.open_pictures(), 12, padx=14, pady=6)
        dl_b, dl_item = self.add_button("Download All", lambda: self.download_all(ip), 12, padx=14, pady=6)
        pr_b, pr_item = self.add_button("Process", lambda: self.open_process(ip), 12, padx=14, pady=6)
        status = self.add_text("", 12, C_DIM)
        outer = tk.Frame(self.canvas, bg=C_PANEL, highlightthickness=1, highlightbackground=C_LINE)
        inner_cv = tk.Canvas(outer, bg=C_PANEL, highlightthickness=0)
        bar = tk.Scrollbar(outer, command=inner_cv.yview)
        inner_cv.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        inner_cv.pack(side="left", fill="both", expand=True)
        grid = tk.Frame(inner_cv, bg=C_PANEL)
        inner_cv.create_window(0, 0, window=grid, anchor="nw")
        grid.bind("<Configure>", lambda e: inner_cv.configure(scrollregion=inner_cv.bbox("all")))
        inner_cv.bind_all("<MouseWheel>", lambda e: inner_cv.yview_scroll(int(-e.delta / 120), "units")
                          if inner_cv.winfo_exists() else None)
        outer_item = self.canvas.create_window(0, 0, window=outer, anchor="nw")
        self.items.append(outer_item)
        self.widgets.append(outer)
        thumbs = {}
        sessions = []
        gen = time.time()
        self._gallery_gen = gen

        def layout():
            w, h = self.size()
            self.canvas.coords(back_item, 110, 32)
            self.canvas.coords(title, w / 2, 32)
            self.canvas.coords(ref_item, w - 70, 32)
            self.canvas.coords(fold_item, w - 190, 32)
            self.canvas.coords(dl_item, w - 320, 32)
            self.canvas.coords(pr_item, w - 440, 32)
            self.canvas.coords(status, w / 2, 70)
            self.canvas.coords(outer_item, 30, 92)
            self.canvas.itemconfigure(outer_item, width=max(w - 60, 100), height=max(h - 92 - 40, 100))
            relayout()

        def relayout():
            if not sessions:
                return
            w = max(self.size()[0] - 100, 300)
            cols = max(1, int(w // 250))
            for i, card in enumerate(grid.winfo_children()):
                r, c = divmod(i, cols)
                card.grid(row=r, column=c, padx=10, pady=10, sticky="n")

        def card(s):
            f = tk.Frame(grid, bg="#202024", highlightthickness=1, highlightbackground=C_LINE)
            pic = tk.Label(f, text="Loading...", bg="#121214", fg=C_DIM, width=28, height=9, font=(FONT, 9))
            pic.pack(padx=6, pady=6)
            self.lbl(f, s["target"], 12, C_TEXT, True, wraplength=220).pack(anchor="w", padx=8)
            when = datetime.fromtimestamp(s["time"]).strftime("%b %d, %Y  %I:%M %p") if s["time"] else ""
            bits = []
            if s.get("stacked"):
                bits.append(f"{s['stacked']} x {s.get('exp') or '?'} s stacked")
            if s.get("gain"):
                bits.append(f"gain {s['gain']}")
            if s.get("filter"):
                bits.append(ds.filter_text(s["filter"]))
            self.lbl(f, when, 9, C_DIM).pack(anchor="w", padx=8)
            self.lbl(f, "  ·  ".join(bits), 9, C_DIM, wraplength=220, justify="left").pack(anchor="w", padx=8)
            row = tk.Frame(f, bg="#202024")
            row.pack(anchor="w", padx=6, pady=8)
            self.btn(row, "View", lambda: self.view_image(ip, s, thumbs.get(s["thumb"])), size=9).pack(side="left", padx=2)
            self.btn(row, "Save to PC", lambda: save(s), size=9).pack(side="left", padx=2)
            f._pic = pic
            return f

        def save(s):
            dest = self.pictures_folder() / "".join(ch for ch in s["target"] if ch not in '\\/:*?"<>|').strip()

            def work():
                saved = [dal.download(ip, s["file"], dest)]
                if s.get("thumb"):
                    try:
                        saved.append(dal.download(ip, s["thumb"], dest))
                    except Exception:
                        pass
                return saved
            self.canvas.itemconfigure(status, text=f"Saving {s['target']}...")
            self.run_bg(work, lambda r: self.canvas.itemconfigure(
                status, text=(f"Couldn't save: {r}" if isinstance(r, Exception)
                              else f"Saved to Pictures > Deep Sky Dwarf > {dest.name}")))

        def load():
            for wdg in grid.winfo_children():
                wdg.destroy()
            sessions.clear()
            self.canvas.itemconfigure(status, text="Reading the photos stored on the telescope...")

            def done(res):
                if self._gallery_gen != gen:
                    return
                if isinstance(res, Exception):
                    self.canvas.itemconfigure(status, text="Couldn't read the gallery. Is the telescope on and on Wi-Fi?")
                    return
                sessions.extend(res)
                self.canvas.itemconfigure(status, text=f"{len(res)} astro sessions on the telescope" if res else
                                          "No astro photos on the telescope yet.")
                cards = [card(s) for s in res]
                relayout()
                for s, c in zip(res, cards):
                    if s.get("thumb"):
                        self.run_bg(lambda s=s: dal.fetch_bytes(ip, s["thumb"]),
                                    lambda r, s=s, c=c: show_thumb(r, s, c))
            self.run_bg(lambda: dal.list_sessions(ip), done)

        def show_thumb(data, s, c):
            if self._gallery_gen != gen or not c.winfo_exists():
                return
            if isinstance(data, Exception):
                c._pic.configure(text="No preview")
                return
            try:
                img = Image.open(io.BytesIO(data)).convert("RGB")
                thumbs[s["thumb"]] = img.copy()
                img.thumbnail((220, 150))
                ph = ImageTk.PhotoImage(img)
                c._pic.configure(image=ph, text="", width=220, height=150)
                c._pic.image = ph
            except Exception:
                c._pic.configure(text="No preview")

        self.layout = layout
        layout()
        load()

    def view_image(self, ip, s, thumb_img):
        d = self.dialog(s["target"], 1000, 760)
        holder = self.lbl(d, "Loading the full image...", 11, C_DIM)
        holder.pack(fill="both", expand=True, padx=10, pady=10)
        info = self.lbl(d, "", 10, C_DIM)
        info.pack(pady=(0, 10))

        def show(img, note=""):
            if not d.winfo_exists():
                return
            img = img.convert("RGB")
            img.thumbnail((960, 680))
            ph = ImageTk.PhotoImage(img)
            holder.configure(image=ph, text="")
            holder.image = ph
            info.configure(text=note or f"{s['target']}   {s.get('width') or ''} x {s.get('height') or ''}")

        def work():
            return Image.open(io.BytesIO(dal.fetch_bytes(ip, s["file"], timeout=120)))

        def done(res):
            if isinstance(res, Exception):
                if thumb_img is not None:
                    show(thumb_img, "Showing the preview (the full file couldn't be opened here; use Save to PC).")
                elif d.winfo_exists():
                    holder.configure(text="Couldn't open this image. Use Save to PC and open it in your editor.")
                return
            show(res)
        self.run_bg(work, done)

    def open_pictures(self):
        try:
            os.startfile(str(self.pictures_folder()))
        except Exception:
            pass
