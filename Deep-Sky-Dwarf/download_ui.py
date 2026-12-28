"""
"Download All": one click copies everything on the telescope to
Desktop\\<Telescope> Newest Images (one folder per telescope), only what's new or changed.
Mixed into the App. Runs in the background; the window can be closed while it works.
"""
import os
import threading
import time
import tkinter as tk

import dwarf_sync as dsy
from theme import FONT, C_TEXT, C_DIM, C_ACCENT, C_PANEL, C_FIELD, C_GOOD, C_WARN, C_BAD


def model_of(name):
    n = (name or "").lower()
    return "mini" if "mini" in n else "draco" if "draco" in n else "dwarf3"


class DownloadUI:
    def download_all(self, ip):
        """One push: start (or show) the download for this telescope."""
        if not hasattr(self, "_downloads"):
            self._downloads = {}
        jobs = self._downloads
        job = jobs.get(ip)
        if job and job["running"]:
            self._download_window(job)
            return
        name = self.cameras.get(ip, "DWARF 3")
        dest = dsy.desktop() / dsy.folder_name(name)
        job = {"ip": ip, "name": name, "dest": dest, "running": True, "stop": False, "rep": {}, "error": None,
               "source": "", "win": None}
        jobs[ip] = job
        self._download_window(job)

        def work():
            src = None
            try:
                job["source"] = "Connecting to the telescope's files..."
                dest.mkdir(parents=True, exist_ok=True)
                dsy.set_folder_icon(dest, model_of(name))
                src = dsy.open_source(ip, model_of(name))
                job["source"] = ("USB cable (" + src.label + ")") if src.kind == "USB" else "Wi-Fi"
                job["rep"] = dsy.sync(src, dest, on_progress=lambda r: job.__setitem__("rep", r),
                                      stop=lambda: job["stop"])
            except dsy.SyncStopped:
                job["error"] = "stopped"
            except Exception as e:
                job["error"] = self.err_text(e) if hasattr(self, "err_text") else str(e)
            finally:
                if src:
                    src.close()
                job["running"] = False
                self.events.put(("download_done", ip))
        threading.Thread(target=work, daemon=True).start()

    def _download_finished(self, ip):
        job = getattr(self, "_downloads", {}).get(ip)
        if not job:
            return
        r = job["rep"] or {}
        if job["error"] == "stopped":
            self.toast("Download stopped", kind="warn")
        elif job["error"]:
            self.toast("Download didn't work", 5, kind="bad")
        else:
            n = r.get("done_files", 0)
            self.toast(f"Download done - {n} new file{'s' if n != 1 else ''}" if n else
                       "Download done - nothing new", kind="good")

    def _download_window(self, job):
        if job.get("win") is not None:
            try:
                if job["win"].winfo_exists():
                    job["win"].lift()
                    return
            except tk.TclError:
                pass
        d = self.dialog(f"Download All - {job['name']}", 620, 360)
        job["win"] = d
        self.lbl(d, f"Download All  \u00b7  {job['name']}", 15, C_TEXT, True).pack(pady=(18, 2))
        self.lbl(d, f"To: {job['dest']}", 10, C_DIM, wraplength=560).pack(padx=20)
        src_l = self.lbl(d, "", 10, C_DIM)
        src_l.pack(pady=(2, 10))
        bar = tk.Canvas(d, width=540, height=16, bg=C_PANEL, highlightthickness=0)
        bar.pack(pady=4)
        bar.create_rectangle(0, 0, 540, 16, fill=C_FIELD, outline="")
        fill = bar.create_rectangle(0, 0, 0, 16, fill=C_ACCENT, outline="")
        main = self.lbl(d, "", 12, C_TEXT, True, wraplength=560)
        main.pack(pady=(10, 2))
        sub = self.lbl(d, "", 10, C_DIM, wraplength=560)
        sub.pack()
        row = tk.Frame(d, bg=C_PANEL)
        row.pack(pady=16)
        stop_b = self.btn(row, "Stop", lambda: job.__setitem__("stop", True), size=11)
        stop_b.pack(side="left", padx=6)
        self.btn(row, "Open Folder", lambda: _open(job["dest"]), "accent", 11).pack(side="left", padx=6)
        self.btn(row, "Process...", lambda: self.open_process(job["ip"]), size=11).pack(side="left", padx=6)
        self.btn(row, "Close", d.destroy, size=11).pack(side="left", padx=6)
        self.lbl(d, "Closing this window doesn't stop the download. Only new or changed files are copied, "
                    "and nothing is deleted from the telescope.", 9, C_DIM, wraplength=560,
                 justify="center").pack(padx=20)
        job["ui"] = {"bar": bar, "fill": fill, "main": main, "sub": sub, "src": src_l, "stop": stop_b}

        def tick():
            try:
                if not d.winfo_exists():
                    return
            except tk.TclError:
                return
            r = job["rep"] or {}
            src_l.configure(text=("From: " + job["source"]) if job["source"] else "")
            phase = r.get("phase")
            if job["running"] and phase in (None, "listing"):
                main.configure(text=f"Checking what's on the telescope...  {r.get('files', 0):,} files found",
                               fg=C_TEXT)
                sub.configure(text=f"{r.get('todo_files', 0):,} new so far  \u00b7  {r.get('current', '')}"[:110])
                bar.coords(fill, 0, 0, 0, 16)
            elif job["running"]:
                tb, db = r.get("todo_bytes", 0) or 1, r.get("done_bytes", 0)
                frac = min(1.0, db / tb)
                bar.coords(fill, 0, 0, 540 * frac, 16)
                secs = max(1e-3, time.time() - r.get("started", time.time()))
                rate = db / secs
                left = (tb - db) / rate if rate > 0 else None
                txt = (f"Copying {r.get('done_files', 0) + 1:,} of {r.get('todo_files', 0):,} new files  \u00b7  "
                       f"{dsy.human(db)} of {dsy.human(tb)}")
                main.configure(text=txt, fg=C_TEXT)
                eta = ""
                if left is not None and db > 0:
                    m, s_ = divmod(int(left), 60)
                    h, m = divmod(m, 60)
                    eta = f"  \u00b7  about {h} h {m} min left" if h else f"  \u00b7  about {m}:{s_:02d} left"
                sub.configure(text=(f"{dsy.human(rate)}/s{eta}  \u00b7  {r.get('current', '')}")[:120])
            else:
                stop_b.pack_forget()
                if job["error"] == "stopped":
                    main.configure(text="Stopped. Click Download All again to carry on where it left off.",
                                   fg=C_WARN)
                elif job["error"]:
                    main.configure(text="The download didn't work: " + job["error"], fg=C_BAD)
                    sub.configure(text="Is the telescope on, on your Wi-Fi (or plugged in by USB)?")
                else:
                    bar.coords(fill, 0, 0, 540, 16)
                    n, f = r.get("done_files", 0), r.get("failed") or []
                    main.configure(text=(f"Done - {n:,} new file{'s' if n != 1 else ''} copied ({dsy.human(r.get('done_bytes'))})."
                                         if n else "Done - everything was already on your Desktop."),
                                   fg=C_GOOD if not f else C_WARN)
                    sub.configure(text=(f"{r.get('files', 0):,} files on the telescope, {r.get('skipped', 0):,} "
                                        "already copied before." +
                                        (f"  {len(f)} couldn't be copied: {f[0][0]}" if f else "")))
                return
            d.after(400, tick)
        tick()


def _open(path):
    try:
        os.makedirs(path, exist_ok=True)
        os.startfile(str(path))
    except Exception:
        pass
