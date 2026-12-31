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

from PIL import ImageTk

import sprites
from theme import FONT, C_TEXT, C_WARN

JOY_R = 66                 # joystick ring radius
BTN_R = 13                 # EQ / DK / T / W button radius
PILL = (33, 69)            # their rounded box (width, height)
FADE = 0.4                 # how visible the buttons stay when the mouse is still
IDLE_FADE_S = 4            # ... after this many seconds


class LiveControlsUI:
    def _build_live_controls(self):
        cv = self.canvas
        L = {"focus_open": False, "drag": False, "af": False}
        mk = lambda item: (self.items.append(item), item)[1]
        # smooth (anti-aliased) pictures for every button - see sprites.py
        P = {}
        try:
            src = {"pill": sprites.pill(*PILL), "strip": sprites.pill(64, 178),
                   "EQ": sprites.round_button(BTN_R, "EQ"), "DK": sprites.round_button(BTN_R, "DK"),
                   "focus0": sprites.focus_button(False), "focus1": sprites.focus_button(True),
                   "plus": sprites.round_button(15, glyph="+"), "minus": sprites.round_button(15, glyph="-"),
                   "af": sprites.round_button(14, "AF", filled=True),
                   "af_busy": sprites.round_button(14, "AF", active=True),
                   "joy": sprites.joystick_ring(JOY_R), "knob": sprites.joystick_knob(24)}
            for lab in ("T", "W"):
                src[lab + "1"] = sprites.round_button(BTN_R, lab, active=True)
                src[lab + "0"] = sprites.round_button(BTN_R, lab, active=False)
            for k, im in src.items():
                P[k] = ImageTk.PhotoImage(im)
                # a faded copy for when the mouse has been still for a while
                P[k + "_f"] = ImageTk.PhotoImage(sprites.faded(im, FADE))
        except Exception as e:                       # never stop the app over a picture
            print(f"live-view buttons: couldn't draw ({e})")
        L["img"] = P
        img = lambda name, **kw: mk(cv.create_image(0, 0, image=P.get(name, ""), anchor="center", **kw))

        # EQ / DK box on the left edge
        L["ed_bg"] = img("pill")
        L["eq"] = img("EQ")
        L["dk"] = img("DK")
        cv.tag_bind(L["eq"], "<Button-1>", lambda e: self._press_eq())
        cv.tag_bind(L["dk"], "<Button-1>", lambda e: self._press_dk())

        # Focus button and the focus strip that opens to its left
        L["focus"] = img("focus0")
        cv.tag_bind(L["focus"], "<Button-1>", lambda e: self._toggle_focus())
        L["strip"] = img("strip", state="hidden")
        L["f_plus"] = img("plus", state="hidden")
        L["f_pos"] = mk(cv.create_text(0, 0, text="--", fill=C_TEXT, font=(FONT, 13, "bold"), state="hidden"))
        L["f_minus"] = img("minus", state="hidden")
        L["f_af"] = img("af", state="hidden")
        # +: farther (direction 0); -: nearer (direction 1) - tap for a step, hold to keep going
        for k, d in (("f_plus", 0), ("f_minus", 1)):
            cv.tag_bind(L[k], "<ButtonPress-1>", lambda e, d=d: self.focus_press(d))
            cv.tag_bind(L[k], "<ButtonRelease-1>", lambda e: self.focus_release())
        cv.tag_bind(L["f_af"], "<Button-1>", lambda e: self._live_af())

        # T / W lens switch
        L["tw_bg"] = img("pill")
        L["t"] = img("T0")
        L["w"] = img("W0")
        for k, lens in (("t", "tele"), ("w", "wide")):
            cv.tag_bind(L[k], "<Button-1>", lambda e, lens=lens: self.switch_lens(lens))

        # joystick
        L["joy_ring"] = img("joy")
        L["joy_knob"] = img("knob")
        for k in ("joy_ring", "joy_knob"):
            cv.tag_bind(L[k], "<ButtonPress-1>", self._joy_press)
            cv.tag_bind(L[k], "<B1-Motion>", self._joy_drag)
            cv.tag_bind(L[k], "<ButtonRelease-1>", self._joy_release)
        L["af_note"] = mk(cv.create_text(0, 0, text="", fill=C_WARN, font=(FONT, 10, "bold"), anchor="e"))
        L["moved"] = time.time()
        cv.bind("<Motion>", lambda e: self._live_wake(), add="+")
        cv.bind("<ButtonPress>", lambda e: self._live_wake(), add="+")
        self._lc = L

    def _live_wake(self):
        L = getattr(self, "_lc", None)
        if not L:
            return
        L["moved"] = time.time()
        if L.get("faded"):
            self._update_live_controls()

    # ---------------------------------------------------------------- placing and showing

    def _layout_live_controls(self):
        L = getattr(self, "_lc", None)
        if not L or not getattr(self, "_video_area", None):
            return
        cv = self.canvas
        x0, y0, x1, y1 = self._video_area
        gap = PILL[1] / 2 - PILL[0] / 2             # button centres sit this far above / below the middle
        # EQ / DK on the left edge, centred top to bottom
        ex, ey = x0 + 26, (y0 + y1) / 2
        cv.coords(L["ed_bg"], ex, ey)
        cv.coords(L["eq"], ex, ey - gap)
        cv.coords(L["dk"], ex, ey + gap)
        # Focus button on the right edge, about a third of the way down
        fx, fy = x1 - 52, y0 + (y1 - y0) * 0.30
        cv.coords(L["focus"], fx, fy - 4)
        # the strip opens to its left
        sx = fx - 100
        cv.coords(L["strip"], sx, fy + 11)
        cv.coords(L["f_plus"], sx, fy - 52)
        cv.coords(L["f_pos"], sx, fy - 11)
        cv.coords(L["f_minus"], sx, fy + 30)
        cv.coords(L["f_af"], sx, fy + 74)
        cv.coords(L["af_note"], sx - 40, fy + 74)
        # T / W under the Focus button
        tx, ty = fx, fy + 76
        cv.coords(L["tw_bg"], tx, ty)
        cv.coords(L["t"], tx, ty - gap)
        cv.coords(L["w"], tx, ty + gap)
        # joystick, bottom-left
        jx, jy = x0 + JOY_R + 30, y1 - JOY_R - 24
        L["joy_c"] = (jx, jy)
        cv.coords(L["joy_ring"], jx, jy)
        self._joy_knob_at(0, 0)
        self._update_live_controls(force=True)

    def _joy_knob_at(self, dx, dy):
        L = self._lc
        jx, jy = L["joy_c"]
        self.canvas.coords(L["joy_knob"], jx + dx, jy + dy)

    def _update_live_controls(self, force=False):
        L = getattr(self, "_lc", None)
        if self._cam_full or not L or not getattr(self, "_video_area", None):
            return
        cv = self.canvas
        full = bool(self.current_ip and self.in_control(self.current_ip))
        st = self.control.state if (full and self.control) else {}
        faded = (time.time() - L.get("moved", 0) > IDLE_FADE_S and not L.get("drag") and not L["af"]
                 and not L["focus_open"])
        L["faded"] = faded
        key = (full, L["focus_open"], self.lens, st.get("focus_pos"), L["af"], faded)
        if key == L.get("shown") and not force:
            return
        L["shown"] = key
        show = lambda items, on: [cv.itemconfigure(i, state="normal" if on else "hidden") for i in items]
        show([L["ed_bg"], L["eq"], L["dk"], L["focus"], L["joy_ring"], L["joy_knob"]], full)
        show([L["strip"], L["f_plus"], L["f_pos"], L["f_minus"], L["f_af"]], full and L["focus_open"])
        show([L["af_note"]], full and L["focus_open"] and L["af"])
        cv.itemconfigure(L["af_note"], text="Focusing..." if L["af"] else "")
        pos = st.get("focus_pos")
        cv.itemconfigure(L["f_pos"], text=str(pos) if pos is not None else "--")
        P = L["img"]
        if P:
            f = "_f" if faded else ""
            for item, name in (("ed_bg", "pill"), ("tw_bg", "pill"), ("eq", "EQ"), ("dk", "DK"),
                               ("focus", "focus1" if L["focus_open"] else "focus0"), ("strip", "strip"),
                               ("f_plus", "plus"), ("f_minus", "minus"), ("f_af", "af_busy" if L["af"] else "af"),
                               ("t", "T1" if self.lens == "tele" else "T0"),
                               ("w", "W1" if self.lens == "wide" else "W0"), ("joy_ring", "joy"), ("joy_knob", "knob")):
                cv.itemconfigure(L[item], image=P[name + f])
        for k in ("ed_bg", "eq", "dk", "focus", "strip", "f_plus", "f_pos", "f_minus", "f_af", "af_note", "tw_bg",
                  "t", "w", "joy_ring", "joy_knob"):
            cv.tag_raise(L[k])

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
            self.toast("Autofocus failed" if isinstance(res, Exception) else "Focus set",
                       kind="bad" if isinstance(res, Exception) else "good")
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
