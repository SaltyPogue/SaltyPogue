"""
Process: hand a night's captures to StackingWizard, and a finished stack to AstroWizard.
Works on the folders Download All made (Desktop\\<Telescope> Newest Images\\DSO, Sun, Moon, Planets,
Restacked), or any folder you browse to. Both programs are found by themselves (Desktop, Downloads,
Program Files ...) or picked once with Choose.

  StackingWizard doesn't take a folder when it starts, so the capture folder's path is copied for you to
  paste into its folder box (Ctrl+V), and the folder is shown in Explorer.
  AstroWizard opens a picture handed to it when it starts, so the stack opens straight away.
Mixed into the App.
"""
import glob
import os
import re
import subprocess
import sys
import tkinter as tk
from datetime import datetime

import dwarf_sync as dsy
from theme import FONT, C_TEXT, C_DIM, C_PANEL, C_FIELD, C_GOOD, C_WARN, C_BAD, C_BTN_HOVER

PROGRAMS = {"stackingwizard": "StackingWizard", "astrowizard": "AstroWizard"}
CAPTURE_DIRS = ("DSO", "Sun", "Moon", "Planets", "Restacked")


def _version_key(path):
    nums = re.findall(r"\d+", os.path.basename(path))
    return [int(n) for n in nums], os.path.getmtime(path)


def find_program(key, saved=None):
    """The newest StackingWizard / AstroWizard .exe, or None."""
    if saved and os.path.isfile(saved):
        return saved
    name = PROGRAMS[key]
    home = os.path.expanduser("~")
    places = [str(dsy.desktop()), os.path.join(home, "Desktop"), os.path.join(home, "Downloads"),
              os.path.join(home, "OneDrive", "Desktop"), os.path.join(home, "Documents")]
    for env in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        if os.environ.get(env):
            places += [os.path.join(os.environ[env], name), os.path.join(os.environ[env], "Programs", name)]
    found = []
    for p in places:
        for pat in (f"{name}*.exe", f"{name.lower()}*.exe", os.path.join(f"{name}*", f"{name}*.exe")):
            found += glob.glob(os.path.join(p, pat))
    found = [f for f in set(found) if os.path.isfile(f)]
    return max(found, key=_version_key) if found else None


def is_stack(name):
    n = name.lower()
    return n.endswith((".fits", ".fit", ".fts")) and "stack" in n


def capture_info(folder):
    """What's in one capture folder: target, when, number of frames, its stacks (newest first)."""
    base = os.path.basename(folder.rstrip("\\/"))
    m = re.match(r"DWARF_RAW_(TELE|WIDE)_(.+?)_EXP_([\d.]+)_GAIN_(\d+)_(\d{4})-(\d\d)-(\d\d)-(\d\d)-(\d\d)", base, re.I)
    target, when = base, None
    if m:
        target = f"{m.group(2)}  ({m.group(3)} s, gain {m.group(4)}{', wide' if m.group(1).upper() == 'WIDE' else ''})"
        try:
            when = datetime(*(int(m.group(i)) for i in range(5, 10)))
        except ValueError:
            when = None
    frames, stacks = 0, []
    try:
        for e in os.scandir(folder):
            if not e.is_file():
                continue
            if is_stack(e.name):
                stacks.append(e.path)
            elif e.name.lower().endswith((".fits", ".fit", ".fts")):
                frames += 1
    except OSError:
        pass
    stacks.sort(key=lambda p: (("wizardstack" in p.lower()), os.path.getmtime(p)), reverse=True)
    if when is None:
        try:
            when = datetime.fromtimestamp(os.path.getmtime(folder))
        except OSError:
            when = None
    return {"folder": folder, "target": target, "when": when, "frames": frames, "stacks": stacks}


def list_captures(root):
    out = []
    for sub in CAPTURE_DIRS:
        d = os.path.join(root, sub)
        if not os.path.isdir(d):
            continue
        for e in os.scandir(d):
            if e.is_dir():
                info = capture_info(e.path)
                info["kind"] = sub
                out.append(info)
    out.sort(key=lambda i: i["when"] or datetime.min, reverse=True)
    return out


def launch(exe, args=()):
    kw = {}
    if sys.platform.startswith("win"):
        kw["creationflags"] = 0x00000008 | 0x00000200          # detached, own process group
    subprocess.Popen([exe, *args], cwd=os.path.dirname(exe), close_fds=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)


def show_in_explorer(path):
    try:
        if sys.platform.startswith("win"):
            if os.path.isfile(path):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                os.startfile(path)
    except Exception:
        pass


class ProcessUI:
    def open_process(self, ip):
        name = self.cameras.get(ip, "DWARF 3")
        root = str(dsy.desktop() / dsy.folder_name(name))
        d = self.dialog(f"Process - {name}", 860, 600)
        self.lbl(d, f"Process  \u00b7  {name}", 15, C_TEXT, True).pack(pady=(16, 2))
        self.lbl(d, "Pick a night's capture, then stack it in StackingWizard or open its stack in AstroWizard.",
                 10, C_DIM, wraplength=780).pack(padx=20)

        progs = tk.Frame(d, bg=C_PANEL)
        progs.pack(fill="x", padx=24, pady=(10, 4))
        prog_lbl = {}
        for r, key in enumerate(PROGRAMS):
            self.lbl(progs, PROGRAMS[key] + ":", 10, C_DIM).grid(row=r, column=0, sticky="e", padx=(0, 6))
            prog_lbl[key] = self.lbl(progs, "", 10, C_TEXT)
            prog_lbl[key].grid(row=r, column=1, sticky="w")
            self.btn(progs, "Choose...", lambda k=key: choose(k), size=9).grid(row=r, column=2, padx=8, pady=2)
        progs.grid_columnconfigure(1, weight=1)

        S = {"root": root, "items": [], "sel": None}
        lb = tk.Listbox(d, font=(FONT, 11), bg=C_FIELD, fg=C_TEXT, selectbackground=C_BTN_HOVER, relief="flat",
                        highlightthickness=0, activestyle="none", height=12)
        lb.pack(fill="both", expand=True, padx=24, pady=6)
        info = self.lbl(d, "", 10, C_DIM, wraplength=780)
        info.pack(padx=20)
        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=12)
        b_stack = self.btn(row, "Stack in StackingWizard", lambda: run_stack(), "accent", 11)
        b_stack.pack(side="left", padx=5)
        b_astro = self.btn(row, "Open stack in AstroWizard", lambda: run_astro(), "accent", 11)
        b_astro.pack(side="left", padx=5)
        self.btn(row, "Show Folder", lambda: S["sel"] and show_in_explorer(S["sel"]["folder"]), size=11).pack(
            side="left", padx=5)
        self.btn(row, "Browse...", lambda: browse(), size=11).pack(side="left", padx=5)
        self.btn(row, "Close", d.destroy, size=11).pack(side="left", padx=5)
        note = self.lbl(d, "", 10, C_DIM, wraplength=780)
        note.pack(pady=(0, 12))

        def say(text, color=C_DIM):
            note.configure(text=text, fg=color)

        def exe(key):
            return find_program(key, self.settings.get(key + "_path"))

        def show_programs():
            for key, l in prog_lbl.items():
                p = exe(key)
                l.configure(text=p if p else "not found - click Choose... and pick it", fg=C_TEXT if p else C_WARN)

        def choose(key):
            from tkinter import filedialog
            p = filedialog.askopenfilename(parent=d, title=f"Where is {PROGRAMS[key]}?",
                                           filetypes=[(PROGRAMS[key], "*.exe"), ("Programs", "*.exe")])
            if p:
                self.settings[key + "_path"] = p
                self.save()
                show_programs()

        def fill(items):
            S["items"] = items
            lb.delete(0, "end")
            for i in items:
                when = i["when"].strftime("%b %d  %I:%M %p").replace(" 0", " ") if i["when"] else ""
                st = f"  \u00b7  stacked \u2714" if i["stacks"] else ""
                lb.insert("end", f"  {i['kind']:<9} {when:<17} {i['target']}  \u00b7  {i['frames']} frames{st}")
            if items:
                lb.selection_set(0)
                pick(0)
            else:
                S["sel"] = None
                info.configure(text=f"No captures in {root} yet. Click Download All first, or Browse... to a folder.")
                refresh_buttons()

        def pick(i):
            S["sel"] = S["items"][i]
            s = S["sel"]
            txt = s["folder"]
            if s["stacks"]:
                txt += "\nStack: " + os.path.basename(s["stacks"][0])
            info.configure(text=txt)
            refresh_buttons()

        def refresh_buttons():
            s = S["sel"]
            b_stack.configure(state="normal" if s and s["frames"] else "disabled")
            b_astro.configure(state="normal" if s and s["stacks"] else "disabled")

        def on_select(e=None):
            cur = lb.curselection()
            if cur:
                pick(cur[0])
        lb.bind("<<ListboxSelect>>", on_select)

        def browse():
            from tkinter import filedialog
            p = filedialog.askdirectory(parent=d, title="Pick a capture folder (DWARF_RAW_...)",
                                        initialdir=root if os.path.isdir(root) else str(dsy.desktop()))
            if not p:
                return
            i = capture_info(p)
            i["kind"] = "Picked"
            fill([i] + [x for x in S["items"] if x["folder"] != p])

        def run_stack():
            s, p = S["sel"], exe("stackingwizard")
            if not s:
                return
            if not p:
                say("StackingWizard wasn't found - click Choose... next to it.", C_WARN)
                return
            try:
                d.clipboard_clear()
                d.clipboard_append(os.path.normpath(s["folder"]))
                launch(p)
                show_in_explorer(s["folder"])
                say("StackingWizard is opening. The capture folder's path is copied: paste it into StackingWizard's "
                    "folder box (Ctrl+V), or drag the folder in from the Explorer window. Its stack is saved in "
                    "that same folder, so it shows up here for AstroWizard afterwards.", C_GOOD)
                self.toast("StackingWizard opening - folder path copied", kind="good")
            except Exception as e:
                say("Couldn't start StackingWizard: " + str(e), C_BAD)

        def run_astro():
            s, p = S["sel"], exe("astrowizard")
            if not s or not s["stacks"]:
                return
            if not p:
                say("AstroWizard wasn't found - click Choose... next to it.", C_WARN)
                return
            try:
                launch(p, [os.path.normpath(s["stacks"][0])])
                say("AstroWizard is opening " + os.path.basename(s["stacks"][0]) + ".", C_GOOD)
                self.toast("AstroWizard opening the stack", kind="good")
            except Exception as e:
                say("Couldn't start AstroWizard: " + str(e), C_BAD)

        S.update(fill=fill, pick=pick, run_stack=run_stack, run_astro=run_astro, browse=browse, lb=lb,
                 info=info, note=note, b_stack=b_stack, b_astro=b_astro, prog_lbl=prog_lbl)
        self._process_dialog = S
        show_programs()
        fill(list_captures(root))
