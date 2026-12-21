"""
Dark frames (mixed into the App), laid out like the DWARFLAB app's Dark Frame screen:
Tele / Wide tabs, "Total dark sets", a tile per saved set (exposure / gain / resolution, temperature),
an "Add Dark" tile to take new ones by hand, and Select to delete.
Opened from the DK button on the live view (Full Control needed).
"""
import tkinter as tk

from widgets import RoundButton

from theme import (FONT, C_TEXT, C_DIM, C_ACCENT, C_ON_ACCENT, C_PANEL, C_FIELD, C_GOOD, C_WARN, C_BAD,
                   C_BTN)

COLS = 4
DARK_COUNTS = [10, 20, 30, 40, 50, 60]


class DarksUI:
    def open_darks(self):
        ip = self.current_ip
        if not (self.control and self.in_control(ip)):
            self.info("Full Control needed", "Turn on Full Control to see and take dark frames.", kind="warn")
            return
        old = getattr(self, "_darks_dialog", None)
        if old and old.get("win") is not None:
            try:
                if old["win"].winfo_exists():
                    old["win"].lift()
                    return
            except tk.TclError:
                pass
        ctl = self.control
        d = self.dialog("Dark frames", 760, 620)
        S = {"win": d, "camera": "tele", "sets": [], "select": False, "picked": set(), "busy": False}
        self._darks_dialog = S

        self.lbl(d, "Dark Frame", 16, C_TEXT, True).pack(pady=(16, 2))
        self.lbl(d, "Darks are pictures with no light coming in. The telescope subtracts them from your shoots "
                    "to remove hot pixels and sensor noise. They have to match the shoot's exposure, gain and "
                    "resolution, at about the same temperature.", 9, C_DIM, wraplength=700,
                 justify="center").pack(padx=20)

        tabs = tk.Frame(d, bg=C_PANEL)
        tabs.pack(pady=(12, 4))
        S["tab_btns"] = {}
        for cam, text in (("tele", "Tele"), ("wide", "Wide")):
            b = RoundButton(tabs, text=text, font=(FONT, 12, "bold"), padx=26, pady=5,
                            command=lambda c=cam: pick_tab(c))
            b.pack(side="left", padx=2)
            S["tab_btns"][cam] = b

        top = tk.Frame(d, bg=C_PANEL)
        top.pack(fill="x", padx=24, pady=(6, 2))
        S["total"] = self.lbl(top, "Total dark sets: --", 11, C_TEXT, True)
        S["total"].pack(side="left")
        S["sel_btn"] = self.btn(top, "Select", lambda: toggle_select(), size=10)
        S["sel_btn"].pack(side="right")
        S["del_btn"] = self.btn(top, "Delete", lambda: delete(), size=10)
        S["refresh_btn"] = self.btn(top, "Refresh", lambda: refresh(), size=10)
        S["refresh_btn"].pack(side="right", padx=6)

        S["grid"] = tk.Frame(d, bg=C_PANEL)
        S["grid"].pack(fill="both", expand=True, padx=24, pady=6)
        S["status"] = self.lbl(d, "", 10, C_DIM, wraplength=700)
        S["status"].pack(pady=(2, 2))
        bottom = tk.Frame(d, bg=C_PANEL)
        bottom.pack(pady=(4, 14))
        S["stop_btn"] = self.btn(bottom, "Stop", lambda: stop(), size=11)
        self.btn(bottom, "Close", lambda: close(), size=11).pack(side="left", padx=6)

        def status(text, color=C_DIM):
            try:
                S["status"].configure(text=text, fg=color)
            except tk.TclError:
                pass

        def alive():
            try:
                return bool(d.winfo_exists())
            except tk.TclError:
                return False

        def pick_tab(cam):
            if S["busy"]:
                return
            S["camera"] = cam
            S["select"], S["picked"] = False, set()
            refresh()

        def draw():
            for cam, b in S["tab_btns"].items():
                on = cam == S["camera"]
                b.configure(bg=C_ACCENT if on else C_BTN, fg=C_ON_ACCENT if on else C_DIM,
                            activebackground=C_ACCENT if on else C_BTN)
            for w in S["grid"].winfo_children():
                w.destroy()
            S["total"].configure(text=f"Total dark sets: {len(S['sets'])}")
            S["sel_btn"].configure(text="Done" if S["select"] else "Select")
            if S["select"]:
                S["del_btn"].pack(side="right", padx=6)
                S["del_btn"].configure(text=f"Delete ({len(S['picked'])})")
            else:
                S["del_btn"].pack_forget()
            tiles = [None] + list(range(len(S["sets"])))          # None = the "Add Dark" tile
            for n, i in enumerate(tiles):
                r, c = divmod(n, COLS)
                S["grid"].grid_columnconfigure(c, weight=1, uniform="tile")
                picked = i in S["picked"]
                tile = tk.Frame(S["grid"], bg=C_FIELD, highlightthickness=2,
                                highlightbackground=C_ACCENT if picked else C_FIELD, cursor="hand2")
                tile.grid(row=r, column=c, padx=6, pady=6, sticky="nsew")
                if i is None:
                    a = tk.Label(tile, text="+", font=(FONT, 26, "bold"), bg=C_FIELD, fg=C_ACCENT)
                    a.pack(pady=(14, 0))
                    b = tk.Label(tile, text="Add Dark", font=(FONT, 11, "bold"), bg=C_FIELD, fg=C_TEXT)
                    b.pack(pady=(0, 16))
                    parts, cmd = (tile, a, b), add_dark
                else:
                    s = S["sets"][i]
                    a = tk.Label(tile, text=f"{s['exp']}/{s['gain']}/{s['res']}", font=(FONT, 12, "bold"),
                                 bg=C_FIELD, fg=C_TEXT)
                    a.pack(pady=(20, 2))
                    temp = f"{s['temp']}\u00b0C" if s.get("temp") is not None else ""
                    b = tk.Label(tile, text=("\u2714 " if picked else "") + temp, font=(FONT, 10), bg=C_FIELD,
                                 fg=C_ACCENT if picked else C_DIM)
                    b.pack(pady=(0, 20))
                    parts, cmd = (tile, a, b), (lambda i=i: tile_click(i))
                for w in parts:
                    w.bind("<Button-1>", lambda e, cmd=cmd: cmd())

        def refresh(msg=None, color=C_DIM):
            if S["busy"]:
                return
            status("Reading the dark frames on the telescope...")
            cam = S["camera"]

            def done(r):
                if not alive() or cam != S["camera"]:
                    return
                if isinstance(r, Exception):
                    S["sets"] = []
                    draw()
                    status("Couldn't read the dark frames: " + self.err_text(r), C_BAD)
                    return
                S["sets"] = r
                S["picked"] = set()
                draw()
                status(msg if msg else "" if r else "No dark frames for this camera yet. Click Add Dark to take "
                       "some.", color)
            draw()
            self.run_bg(lambda: ctl.dark_frames(cam), done)

        def toggle_select():
            if S["busy"]:
                return
            S["select"] = not S["select"]
            S["picked"] = set()
            draw()

        def tile_click(i):
            if not S["select"]:
                s = S["sets"][i]
                status(f"{s['exp']} exposure, gain {s['gain']}, {s['res']}"
                       + (f", taken at {s['temp']}\u00b0C" if s.get("temp") is not None else "")
                       + ". Click Select to delete sets.")
                return
            S["picked"] ^= {i}
            draw()

        armed = {"at": 0.0}

        def delete():
            if not S["picked"] or S["busy"]:
                return
            import time
            if time.time() - armed["at"] > 4:          # click Delete twice to confirm
                armed["at"] = time.time()
                status(f"Delete {len(S['picked'])} dark set(s) from the telescope? Click Delete again to "
                       "confirm - this can't be undone.", C_WARN)
                return
            armed["at"] = 0.0
            sets = [S["sets"][i] for i in sorted(S["picked"])]
            S["busy"] = True
            status("Deleting...", C_TEXT)

            def done(r):
                S["busy"] = False
                if not alive():
                    return
                if isinstance(r, Exception):
                    status("Delete didn't work: " + self.err_text(r), C_BAD)
                    return
                S["select"] = False
                refresh()
            self.run_bg(lambda: ctl.delete_darks(S["camera"], sets), done)

        def add_dark():
            if S["select"] or S["busy"]:
                return
            self._darks_add_dialog(S, start_capture)

        def start_capture(exp, gain, res_name, res_code, count):
            cam = S["camera"]
            S["busy"] = True
            S["stop_btn"].pack(side="left", padx=6)
            prog = {"p": None, "left": None}
            status(f"Taking {count} dark frames ({exp}s, gain {gain}, {res_name})... keep the lens covered.",
                   C_TEXT)

            def on_progress(p, left):
                prog["p"], prog["left"] = p, left

            def tick():
                if not S["busy"] or not alive():
                    return
                p, left = prog["p"], prog["left"]
                txt = f"Taking {count} dark frames ({exp}s, gain {gain}, {res_name})"
                if p is not None and 0 <= p <= 100:
                    txt += f" - {p}%"
                if left is not None:
                    m, sec = divmod(int(left), 60)
                    txt += f" - about {m}:{sec:02d} left"
                status(txt + ". Keep the lens covered.", C_TEXT)
                d.after(1000, tick)

            def done(r):
                S["busy"] = False
                try:
                    S["stop_btn"].pack_forget()
                except tk.TclError:
                    pass
                if not alive():
                    return
                if isinstance(r, Exception):
                    msg = self.err_text(r)
                    stopped = "stopped" in msg.lower()
                    self.toast("Dark frames stopped" if stopped else "Dark frames didn't work",
                               kind="warn" if stopped else "bad")
                    refresh(msg if stopped else "Dark frames didn't work: " + msg, C_WARN if stopped else C_BAD)
                else:
                    self.toast("Dark frames done", kind="good")
                    refresh("Dark frames done. The telescope uses them for shoots with the same settings.",
                            C_GOOD)
            d.after(1000, tick)
            self.run_bg(lambda: ctl.capture_darks(cam, exp, gain, res_code, count, on_progress), done)

        def stop():
            if S["busy"]:
                status("Stopping...", C_TEXT)
                self.run_bg(lambda: ctl.stop_darks(S["camera"]))

        def close():
            if S["busy"]:
                status("Dark frames are still being taken - click Stop first, or they keep going on the "
                       "telescope.", C_WARN)
                S["close_armed"] = not S.get("close_armed")
                if S["close_armed"]:
                    return
            S["win"] = None
            d.destroy()

        S.update(refresh=refresh, draw=draw, delete=delete, toggle_select=toggle_select, tile_click=tile_click,
                 add_dark=add_dark, start_capture=start_capture, stop=stop, close=close, pick_tab=pick_tab)
        draw()
        refresh()

    def _darks_add_dialog(self, S, start):
        """Pick exposure, gain, resolution and how many, then start."""
        import dwarf_control as dc
        ctl = self.control
        cam = S["camera"]
        d = self.dialog("Add dark frames", 520, 470, parent=S["win"])
        S["add_win"] = d
        self.lbl(d, f"Add dark frames - {'Tele' if cam == 'tele' else 'Wide'}", 14, C_TEXT, True).pack(pady=(16, 4))
        mini = ctl.model == "mini"
        how = ("The DWARF mini closes its own dark filter - you don't need to cover it." if mini else
               "Cover the lens first (lens cap, or a dark cloth held on with a band) so no light gets in.")
        self.lbl(d, how, 10, C_WARN, wraplength=460, justify="center").pack(padx=20, pady=(0, 8))

        shoot = ctl.state.get("shoot") or {}
        exps = [n for n, _ in dc.exposures_for(ctl.model)]
        gains = [str(g) for g in dc.gains_for(ctl.model)]
        resl = ctl.dark_resolutions(cam)
        vars_ = {
            "exp": tk.StringVar(value=str(shoot.get("exposure")) if str(shoot.get("exposure")) in exps else
                                ("10" if "10" in exps else exps[0])),
            "gain": tk.StringVar(value=str(shoot.get("gain")) if str(shoot.get("gain")) in gains else
                                 ("80" if "80" in gains else gains[0])),
            "res": tk.StringVar(value=resl[0][0]),
            "count": tk.StringVar(value="40"),
        }
        form = tk.Frame(d, bg=C_PANEL)
        form.pack(pady=6)
        rows = (("Exposure (s)", "exp", exps), ("Gain", "gain", gains),
                ("Resolution", "res", [n for n, _ in resl]), ("How many", "count", [str(c) for c in DARK_COUNTS]))
        for r, (title, key, values) in enumerate(rows):
            self.lbl(form, title, 11, C_DIM).grid(row=r, column=0, sticky="e", padx=8, pady=5)
            om = tk.OptionMenu(form, vars_[key], *values)
            om.configure(font=(FONT, 11), bg=C_FIELD, fg=C_TEXT, activebackground=C_BTN, highlightthickness=0,
                         relief="flat", width=10)
            om.grid(row=r, column=1, sticky="w", padx=8, pady=5)
        est = self.lbl(d, "", 10, C_DIM)
        est.pack(pady=(6, 0))

        def update_est(*_):
            try:
                secs = int(vars_["count"].get()) * (float(vars_["exp"].get()) + 3)
            except ValueError:
                return
            m = int(secs // 60 + 1)
            est.configure(text=f"Takes about {m} minute{'s' if m != 1 else ''}. Use the same exposure, gain and "
                               "resolution as the shoots you'll use them for.")
        for v in vars_.values():
            v.trace_add("write", update_est)
        update_est()
        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=14)

        def go():
            res_name = vars_["res"].get()
            res_code = dict(resl).get(res_name, resl[0][1])
            d.destroy()
            S["add_win"] = None
            start(vars_["exp"].get(), int(vars_["gain"].get()), res_name, res_code, int(vars_["count"].get()))
        S["add_go"] = go
        S["add_vars"] = vars_
        self.btn(row, "Start", go, "accent", 12).pack(side="left", padx=6)
        self.btn(row, "Cancel", d.destroy, size=11).pack(side="left", padx=6)
