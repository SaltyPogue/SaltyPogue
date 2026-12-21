"""
Controls drawn on the live view, laid out like the DWARFLAB app (mixed into the App):

  left edge      picture-in-picture toggle (dwarf_viewer); EQ / DK box, centred top to bottom
                 (EQ = EQ mode setup, DK = dark frames)
  bottom-left    joystick (drag the knob; the further out, the faster)
  right edge     Focus button: opens the focus strip (+, focus position, -, AF);
                 T / W lens switch below it

The joystick, focus and EQ / DK need Full Control; T / W (which picture you watch) works in both modes.
"""
import math
import time

from theme import FONT, C_TEXT, C_DIM, C_ACCENT, C_ACCENT_HOVER, C_ON_ACCENT, C_WARN

PANEL_BG = "#1b1b1f"       # the dark rounded strips
JOY_R = 66                 # joystick ring radius


def _round(x0, y0, x1, y1, r):
    """Points for a smooth rounded rectangle (create_polygon(..., smooth=True))."""
    r = min(r, (x1 - x0) / 2, (y1 - y0) / 2)
    return [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1, x0, y1,
            x0, y1 - r, x0, y0 + r, x0, y0]


class LiveControlsUI:
    def _build_live_controls(self):
        cv = self.canvas
        L = {"focus_open": False, "drag": False, "af": False}
        mk = lambda item: (self.items.append(item), item)[1]

        # EQ / DK box on the left edge (same look as T / W)
        L["ed_bg"] = mk(cv.create_polygon(0, 0, 0, 0, smooth=True, fill=PANEL_BG, outline=""))
        L["eq_c"] = mk(cv.create_oval(0, 0, 0, 0, fill="#000000", outline=""))
        L["eq"] = mk(cv.create_text(0, 0, text="EQ", fill=C_TEXT, font=(FONT, 11, "bold")))
        L["dk_c"] = mk(cv.create_oval(0, 0, 0, 0, fill="#000000", outline=""))
        L["dk"] = mk(cv.create_text(0, 0, text="DK", fill=C_TEXT, font=(FONT, 11, "bold")))
        for k in ("eq_c", "eq"):
            cv.tag_bind(L[k], "<Button-1>", lambda e: self._press_eq())
        for k in ("dk_c", "dk"):
            cv.tag_bind(L[k], "<Button-1>", lambda e: self._press_dk())

        # Focus button: rounded corner brackets around a +, "Focus" under it
        L["focus_corners"] = [mk(cv.create_line(0, 0, 0, 0, fill=C_ACCENT, width=2, smooth=True,
                                                capstyle="round", joinstyle="round")) for _ in range(4)]
        L["focus_cross"] = [mk(cv.create_line(0, 0, 0, 0, fill=C_ACCENT, width=2, capstyle="round"))
                            for _ in range(2)]
        L["focus_hit"] = mk(cv.create_polygon(0, 0, 0, 0, smooth=True, fill=PANEL_BG, outline=""))
        L["focus_lbl"] = mk(cv.create_text(0, 0, text="Focus", fill=C_ACCENT, font=(FONT, 10, "bold")))
        for item in [L["focus_hit"], L["focus_lbl"]] + L["focus_corners"] + L["focus_cross"]:
            cv.tag_bind(item, "<Button-1>", lambda e: self._toggle_focus())
        L["strip"] = mk(cv.create_polygon(0, 0, 0, 0, smooth=True, fill=PANEL_BG, outline="", state="hidden"))
        L["f_plus_c"] = mk(cv.create_oval(0, 0, 0, 0, outline=C_TEXT, width=2, state="hidden"))
        L["f_plus"] = mk(cv.create_text(0, 0, text="+", fill=C_TEXT, font=(FONT, 15, "bold"), state="hidden"))
        L["f_pos"] = mk(cv.create_text(0, 0, text="--", fill=C_TEXT, font=(FONT, 13, "bold"), state="hidden"))
        L["f_minus_c"] = mk(cv.create_oval(0, 0, 0, 0, outline=C_TEXT, width=2, state="hidden"))
        L["f_minus"] = mk(cv.create_text(0, 0, text="\u2212", fill=C_TEXT, font=(FONT, 15, "bold"), state="hidden"))
        L["f_af_c"] = mk(cv.create_oval(0, 0, 0, 0, fill=C_ACCENT, outline="", state="hidden"))
        L["f_af"] = mk(cv.create_text(0, 0, text="AF", fill=C_ON_ACCENT, font=(FONT, 10, "bold"), state="hidden"))
        # +: farther (direction 0); -: nearer (direction 1) - tap for a step, hold to keep going
        for keys, d in ((("f_plus_c", "f_plus"), 0), (("f_minus_c", "f_minus"), 1)):
            for k in keys:
                cv.tag_bind(L[k], "<ButtonPress-1>", lambda e, d=d: self.focus_press(d))
                cv.tag_bind(L[k], "<ButtonRelease-1>", lambda e: self.focus_release())
        for k in ("f_af_c", "f_af"):
            cv.tag_bind(L[k], "<Button-1>", lambda e: self._live_af())

        # T / W lens switch
        L["tw_bg"] = mk(cv.create_polygon(0, 0, 0, 0, smooth=True, fill=PANEL_BG, outline=""))
        L["t_c"] = mk(cv.create_oval(0, 0, 0, 0, fill="#000000", outline=""))
        L["t"] = mk(cv.create_text(0, 0, text="T", fill=C_TEXT, font=(FONT, 13, "bold")))
        L["w_c"] = mk(cv.create_oval(0, 0, 0, 0, fill="#000000", outline=""))
        L["w"] = mk(cv.create_text(0, 0, text="W", fill=C_TEXT, font=(FONT, 13, "bold")))
        for k, lens in (("t_c", "tele"), ("t", "tele"), ("w_c", "wide"), ("w", "wide")):
            cv.tag_bind(L[k], "<Button-1>", lambda e, lens=lens: self.switch_lens(lens))

        # joystick
        L["joy_ring"] = mk(cv.create_oval(0, 0, 0, 0, outline="#c8c8d0", width=2))
        L["joy_arrows"] = [mk(cv.create_polygon(0, 0, 0, 0, fill="#e8e8ee", outline="")) for _ in range(4)]
        L["joy_diag"] = [mk(cv.create_line(0, 0, 0, 0, fill="#55555c")) for _ in range(4)]
        L["joy_knob"] = mk(cv.create_oval(0, 0, 0, 0, fill="#e8e8ee", outline=""))
        for k in ["joy_ring", "joy_knob"] + L["joy_arrows"]:
            item = L[k] if isinstance(k, str) else k
            cv.tag_bind(item, "<ButtonPress-1>", self._joy_press)
            cv.tag_bind(item, "<B1-Motion>", self._joy_drag)
            cv.tag_bind(item, "<ButtonRelease-1>", self._joy_release)
        L["af_note"] = mk(cv.create_text(0, 0, text="", fill=C_WARN, font=(FONT, 10, "bold"), anchor="e"))
        self._lc = L

    # ---------------------------------------------------------------- placing and showing

    def _layout_live_controls(self):
        L = getattr(self, "_lc", None)
        if not L or not getattr(self, "_video_area", None):
            return
        cv = self.canvas
        x0, y0, x1, y1 = self._video_area
        # EQ / DK on the left edge, centred top to bottom
        ex, ey = x0 + 28, (y0 + y1) / 2
        cv.coords(L["ed_bg"], *_round(ex - 22, ey - 46, ex + 22, ey + 46, 22))
        for key, cy in (("eq", ey - 22), ("dk", ey + 22)):
            cv.coords(L[key + "_c"], ex - 17, cy - 17, ex + 17, cy + 17)
            cv.coords(L[key], ex, cy)
        # Focus button on the right edge, about a third of the way down
        fx, fy = x1 - 52, y0 + (y1 - y0) * 0.30
        bx0, by0, bx1, by1, k, rr = fx - 15, fy - 29, fx + 15, fy - 1, 8, 4
        for item, (cx, cy, sx_, sy_) in zip(L["focus_corners"], ((bx0, by0, 1, 1), (bx1, by0, -1, 1),
                                                                 (bx1, by1, -1, -1), (bx0, by1, 1, -1))):
            # an L with a small rounded corner: down the side, round the corner, along the edge
            cv.coords(item, cx, cy + sy_ * k, cx, cy + sy_ * rr, cx, cy, cx + sx_ * rr, cy, cx + sx_ * k, cy)
        cx, cy = fx, (by0 + by1) / 2
        cv.coords(L["focus_cross"][0], cx - 5, cy, cx + 5, cy)
        cv.coords(L["focus_cross"][1], cx, cy - 5, cx, cy + 5)
        cv.coords(L["focus_hit"], *_round(fx - 27, by0 - 9, fx + 27, fy + 22, 14))
        cv.coords(L["focus_lbl"], fx, fy + 11)
        # the strip opens to its left
        sx = fx - 100
        cv.coords(L["strip"], *_round(sx - 32, fy - 78, sx + 32, fy + 100, 18))
        for key, cy, r in (("f_plus", fy - 52, 15), ("f_minus", fy + 30, 15)):
            cv.coords(L[key + "_c"], sx - r, cy - r, sx + r, cy + r)
            cv.coords(L[key], sx, cy - 1)
        cv.coords(L["f_pos"], sx, fy - 11)
        cv.coords(L["f_af_c"], sx - 14, fy + 60, sx + 14, fy + 88)
        cv.coords(L["f_af"], sx, fy + 74)
        cv.coords(L["af_note"], sx - 40, fy + 74)
        # T / W under the Focus button
        tx, ty = fx, fy + 80
        cv.coords(L["tw_bg"], *_round(tx - 22, ty - 4, tx + 22, ty + 88, 22))
        for key, cy in (("t", ty + 20), ("w", ty + 64)):
            cv.coords(L[key + "_c"], tx - 17, cy - 17, tx + 17, cy + 17)
            cv.coords(L[key], tx, cy)
        # joystick, bottom-left
        jx, jy = x0 + JOY_R + 30, y1 - JOY_R - 24
        L["joy_c"] = (jx, jy)
        cv.coords(L["joy_ring"], jx - JOY_R, jy - JOY_R, jx + JOY_R, jy + JOY_R)
        a = 9
        for item, (dx, dy) in zip(L["joy_arrows"], ((0, -1), (1, 0), (0, 1), (-1, 0))):
            cx, cy = jx + dx * (JOY_R - 18), jy + dy * (JOY_R - 18)
            px, py = -dy, dx                      # perpendicular
            cv.coords(item, cx + dx * a, cy + dy * a, cx - dx * a + px * a, cy - dy * a + py * a,
                      cx - dx * a - px * a, cy - dy * a - py * a)
        r1, r2 = 26, JOY_R - 4
        for item, ang in zip(L["joy_diag"], (45, 135, 225, 315)):
            c, s = math.cos(math.radians(ang)), math.sin(math.radians(ang))
            cv.coords(item, jx + c * r1, jy + s * r1, jx + c * r2, jy + s * r2)
        self._joy_knob_at(0, 0)
        self._update_live_controls(force=True)

    def _joy_knob_at(self, dx, dy):
        L = self._lc
        jx, jy = L["joy_c"]
        self.canvas.coords(L["joy_knob"], jx + dx - 24, jy + dy - 24, jx + dx + 24, jy + dy + 24)

    def _update_live_controls(self, force=False):
        L = getattr(self, "_lc", None)
        if not L or not getattr(self, "_video_area", None):
            return
        cv = self.canvas
        full = bool(self.current_ip and self.in_control(self.current_ip))
        st = self.control.state if (full and self.control) else {}
        key = (full, L["focus_open"], self.lens, st.get("focus_pos"), L["af"])
        if key == L.get("shown") and not force:
            return
        L["shown"] = key
        show = lambda items, on: [cv.itemconfigure(i, state="normal" if on else "hidden") for i in items]
        show([L["ed_bg"], L["eq_c"], L["eq"], L["dk_c"], L["dk"], L["focus_hit"], L["focus_lbl"], L["joy_ring"],
              L["joy_knob"]] + L["focus_corners"] + L["focus_cross"] + L["joy_arrows"] + L["joy_diag"], full)
        show([L["strip"], L["f_plus_c"], L["f_plus"], L["f_pos"], L["f_minus_c"], L["f_minus"], L["f_af_c"],
              L["f_af"]], full and L["focus_open"])
        show([L["af_note"]], full and L["focus_open"] and L["af"])
        cv.itemconfigure(L["af_note"], text="Focusing..." if L["af"] else "")
        pos = st.get("focus_pos")
        cv.itemconfigure(L["f_pos"], text=str(pos) if pos is not None else "--")
        on = C_ACCENT if L["focus_open"] else C_TEXT
        for i in L["focus_corners"] + L["focus_cross"] + [L["focus_lbl"]]:
            cv.itemconfigure(i, fill=on)
        for k, lens in (("t", "tele"), ("w", "wide")):
            active = self.lens == lens
            cv.itemconfigure(L[k + "_c"], fill="#0e0e10" if active else "#000000")
            cv.itemconfigure(L[k], fill=C_ACCENT_HOVER if active else C_DIM)
        items = ([L["ed_bg"], L["eq_c"], L["eq"], L["dk_c"], L["dk"], L["focus_hit"]] + L["focus_corners"] +
                 L["focus_cross"] + [L["focus_lbl"], L["strip"], L["f_plus_c"], L["f_plus"], L["f_pos"], L["f_minus_c"], L["f_minus"],
                  L["f_af_c"], L["f_af"], L["af_note"], L["tw_bg"], L["t_c"], L["t"], L["w_c"], L["w"],
                  L["joy_ring"]] + L["joy_diag"] + L["joy_arrows"] + [L["joy_knob"]])
        for i in items:
            cv.tag_raise(i)

    # ---------------------------------------------------------------- actions

    def _toggle_focus(self):
        L = self._lc
        L["focus_open"] = not L["focus_open"]
        self._update_live_controls()

    def _press_eq(self):
        if self.control and self.in_control(self.current_ip):
            self.open_eq_wizard()

    def _press_dk(self):
        if self.control and self.in_control(self.current_ip):
            self.open_darks()

    def _live_af(self):
        """AF: star autofocus in astro mode (point at stars), ordinary autofocus otherwise."""
        L = self._lc
        if L["af"] or not self.control or not self.in_control(self.current_ip):
            return
        astro = self.control.state.get("shooting_mode", "astro") == "astro"
        L["af"] = True
        self._update_live_controls()
        self.set_panel_note("Autofocusing on stars... (point at a star field)" if astro else "Autofocusing...")

        def done(res):
            L["af"] = False
            self._update_live_controls()
            self.set_panel_note(("Autofocus failed: " + self.err_text(res)[:60]) if isinstance(res, Exception)
                                else "Focus set.")
        self.run_bg(self.control.autofocus if astro else self.control.normal_autofocus, done)

    def _joy_vector(self, e):
        jx, jy = self._lc["joy_c"]
        dx, dy = e.x - jx, e.y - jy
        d = math.hypot(dx, dy)
        if d > JOY_R - 10:
            dx, dy = dx * (JOY_R - 10) / d, dy * (JOY_R - 10) / d
            d = JOY_R - 10
        return dx, dy, d

    def _joy_press(self, e):
        if not self.control or not self.in_control(self.current_ip):
            return
        self._lc["drag"] = True
        self._lc["speed_before"] = getattr(self, "_drive_speed", 0.45)
        self._joy_drag(e)

    def _joy_drag(self, e):
        L = self._lc
        if not L.get("drag"):
            return
        dx, dy, d = self._joy_vector(e)
        self._joy_knob_at(dx, dy)
        if d < 8:                                 # dead zone in the middle
            if self._drive_angle is not None:
                self.drive_stop()
            return
        # the further from the centre, the faster (same speeds as the Drive tab)
        self._drive_speed = max(0.1, min(1.0, d / (JOY_R - 10)))
        angle = math.degrees(math.atan2(dx, -dy)) % 360
        if self._drive_angle is None:
            self.drive_start(angle)
        else:
            self._drive_angle = angle

    def _joy_release(self, e):
        L = self._lc
        if not L.get("drag"):
            return
        L["drag"] = False
        self._joy_knob_at(0, 0)
        self.drive_stop()
        self._drive_speed = L.get("speed_before", 0.45)
