"""
Download everything stored on a telescope to the Desktop, one folder per telescope, sorted into:
    Desktop\\Dwarf 3 Newest Images\\
        Darks\\         CALI_FRAME, DWARF_DARK
        DSO\\           the deep-sky captures (DWARF_RAW_...)
        Sun\\  Moon\\  Planets\\   captures of those
        Restacked\\     Solving Failed\\   Star Trails\\
        Photos\\        Burst\\   Panoramas\\   Videos\\   Focus\\   Other\\

Only files that are new or have changed are copied, so pressing it again later just picks up the new
pictures (and new or re-taken darks). Nothing is ever deleted - not on the telescope, not on the PC.

Where the files come from:
  * the telescope plugged in by USB (it shows up as a drive such as "Dwarflab 3 (E:)") - fastest;
  * otherwise over Wi-Fi from the telescope's own file server (FTP, guest access - the same one the
    DWARFLAB help pages describe), at the telescope's address on your home network.
Standard library only.
"""
import ftplib
import os
import posixpath
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

SKIP_NAMES = {"desktop.ini", "folder.ico", ".log", "System Volume Information", "$RECYCLE.BIN", "lost+found"}
CHUNK = 256 * 1024


class SyncStopped(Exception):
    pass


# where things go on the PC (telescope folder -> folder under "<Telescope> Newest Images")
ASTRO_MAP = {"cali_frame": "Darks/CALI_FRAME", "dwarf_dark": "Darks/DWARF_DARK", "restacked": "Restacked",
             "solving_failed": "Solving Failed", "startrails": "Star Trails"}
TOP_MAP = {"normal_photos": "Photos", "burst": "Burst", "panoramas": "Panoramas", "videos": "Videos",
           "star_focus": "Focus"}


PLANETS = ("mercury", "venus", "mars", "jupiter", "saturn", "uranus", "neptune", "pluto")


def solar_folder(capture):
    """'DWARF_RAW_TELE_Moon_EXP_0.005_...' -> 'Moon'; Sun -> 'Sun'; Jupiter, Saturn ... -> 'Planets'; else None."""
    import re
    m = re.match(r"DWARF_RAW_(?:TELE|WIDE)_(.+?)_EXP_", capture, re.I)
    words = [w.lower() for w in re.split(r"[\s_\-]+", m.group(1) if m else capture) if w]
    # only when the whole target is the Sun / Moon / a planet (not "Sunflower Galaxy" or "Mars Nebula")
    extra = {"the", "full", "new", "half", "crescent", "gibbous", "eclipse", "partial", "total", "and"}
    if not m or not words or any(w not in extra | {"sun", "solar", "moon", "lunar"} | set(PLANETS) for w in words):
        return None
    if "sun" in words or "solar" in words:
        return "Sun"
    if "moon" in words or "lunar" in words:
        return "Moon"
    if any(w in PLANETS for w in words):
        return "Planets"
    return None


def _old_paths(rel, new):
    """Where an earlier version put this file: the telescope's own layout (2.39), or DSO (2.40 / 2.41)."""
    out = [rel]
    parts = rel.split("/")
    if len(parts) > 2 and parts[0].lower() == "astronomy" and parts[1].upper().startswith("DWARF_RAW"):
        out.append("/".join(["DSO"] + parts[1:]))
    return [o for o in out if o != new]


def pc_path(rel):
    """Telescope path (posix, from the storage root) -> path inside the telescope's Desktop folder."""
    parts = rel.split("/")
    top = parts[0].lower()
    if top == "astronomy" and len(parts) > 2:
        sub = parts[1]
        if sub.lower() in ASTRO_MAP:
            return "/".join([ASTRO_MAP[sub.lower()]] + parts[2:])
        if sub.upper().startswith("DWARF_RAW"):
            return "/".join([solar_folder(sub) or "DSO"] + parts[1:])
        return "/".join(["Other", "Astronomy"] + parts[1:])
    if top == "astronomy":
        return "/".join(["Other", "Astronomy"] + parts[1:])
    if top in TOP_MAP and len(parts) > 1:
        return "/".join([TOP_MAP[top]] + parts[1:])
    return "/".join(["Other"] + parts)


def folder_name(camera_name):
    """'DWARF 3' -> 'Dwarf 3 Newest Images', 'DWARF mini' -> 'Dwarf mini Newest Images'."""
    n = (camera_name or "DWARF").strip()
    if n.upper().startswith("DWARF"):
        n = "Dwarf" + n[5:]
    n = "".join(c for c in n if c not in '<>:"/\\|?*').strip() or "Dwarf"
    return f"{n} Newest Images"


def desktop():
    """The real Desktop folder (also when Windows has moved it into OneDrive)."""
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD),
                            ("d", ctypes.c_ubyte * 8)]
            fid = GUID(0xB4BFCC3A, 0xDB2C, 0x424C, (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41))
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(p)) == 0:
                path = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
                if path and os.path.isdir(path):
                    return Path(path)
        except Exception:
            pass
    for cand in (Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"):
        if cand.is_dir():
            return cand
    return Path.home()


def _skip(name):
    return name in SKIP_NAMES or name.startswith(".") or name.lower().endswith((".lock", ".part"))


# ---------------------------------------------------------------- sources

class DriveSource:
    """The telescope plugged in by USB (a drive letter on Windows)."""
    kind = "USB"

    def __init__(self, root):
        self.root = Path(root)
        self.label = str(root)

    def walk(self, stop):
        for dirpath, dirnames, filenames in os.walk(self.root):
            if stop():
                raise SyncStopped()
            dirnames[:] = sorted(d for d in dirnames if not _skip(d))
            rel = Path(dirpath).relative_to(self.root)
            for f in sorted(filenames):
                if _skip(f):
                    continue
                try:
                    st = os.stat(os.path.join(dirpath, f))
                except OSError:
                    continue
                yield (rel / f).as_posix(), st.st_size, st.st_mtime

    def open(self, rel):
        return open(self.root / rel, "rb")

    def read_into(self, rel, out, on_bytes, stop):
        with self.open(rel) as src:
            while True:
                if stop():
                    raise SyncStopped()
                b = src.read(CHUNK)
                if not b:
                    return
                out.write(b)
                on_bytes(len(b))

    def close(self):
        pass


class FtpSource:
    """The telescope's own file server over Wi-Fi (guest / anonymous FTP)."""
    kind = "Wi-Fi"

    def __init__(self, ip, port=21, timeout=20):
        self.ip, self.port, self.timeout = ip, port, timeout
        self.label = f"ftp://{ip}"
        self.ftp = None
        self.root = None
        self._mlsd = True
        self._connect()
        self.root = self._find_root()

    def _connect(self):
        if self.ftp:
            try:
                self.ftp.close()
            except Exception:
                pass
        f = ftplib.FTP()
        f.connect(self.ip, self.port, timeout=self.timeout)
        f.login()                                   # guest
        f.set_pasv(True)
        try:
            f.sendcmd("TYPE I")
        except ftplib.all_errors:
            pass
        self.ftp = f

    def _list(self, path):
        """[(name, is_dir, size, mtime)]"""
        out = []
        if self._mlsd:
            try:
                for name, facts in self.ftp.mlsd(path, facts=["type", "size", "modify"]):
                    t = (facts.get("type") or "").lower()
                    if t in ("cdir", "pdir") or name in (".", ".."):
                        continue
                    mt = _mlsd_time(facts.get("modify"))
                    out.append((name, t == "dir", int(facts.get("size") or 0), mt))
                return out
            except ftplib.error_perm:
                self._mlsd = False                  # server doesn't do MLSD: use LIST
        lines = []
        self.ftp.retrlines(f"LIST {path}" if path else "LIST", lines.append)
        for ln in lines:
            e = _parse_list_line(ln)
            if e and e[0] not in (".", ".."):
                out.append(e)
        return out

    def _find_root(self):
        """The folder that holds Astronomy / Normal_Photos ... (may be '/', or one level down)."""
        start = self.ftp.pwd() or "/"
        todo = [(start, 0)]
        seen = set()
        while todo:
            path, depth = todo.pop(0)
            if path in seen:
                continue
            seen.add(path)
            try:
                entries = self._list(path)
            except ftplib.all_errors:
                continue
            names = {n.lower() for n, d, _, _ in entries if d}
            if "astronomy" in names or "normal_photos" in names:
                return path
            if depth < 3:
                todo += [(posixpath.join(path, n), depth + 1) for n, d, _, _ in entries if d and not _skip(n)]
        raise OSError("Couldn't find the telescope's picture folders on its file server.")

    def walk(self, stop):
        todo = [""]
        while todo:
            if stop():
                raise SyncStopped()
            rel = todo.pop(0)
            for name, is_dir, size, mt in sorted(self._retry(lambda: self._list(posixpath.join(self.root, rel)))):
                if _skip(name):
                    continue
                r = posixpath.join(rel, name) if rel else name
                if is_dir:
                    todo.append(r)
                else:
                    yield r, size, mt

    def _retry(self, fn):
        try:
            return fn()
        except (ftplib.error_temp, OSError, EOFError, socket.timeout):
            time.sleep(1)
            self._connect()
            return fn()

    def read_into(self, rel, out, on_bytes, stop):
        def cb(b):
            if stop():
                raise SyncStopped()
            out.write(b)
            on_bytes(len(b))
        try:
            self.ftp.retrbinary(f"RETR {posixpath.join(self.root, rel)}", cb, blocksize=CHUNK)
        except SyncStopped:
            self._connect()                         # the transfer was cut mid-file
            raise

    def close(self):
        try:
            self.ftp.quit()
        except Exception:
            try:
                self.ftp.close()
            except Exception:
                pass


def _mlsd_time(s):
    if not s:
        return None
    try:
        return datetime.strptime(s[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                       "nov", "dec"), 1)}


def _parse_list_line(ln):
    """Unix-style 'drwxr-xr-x 2 user group 4096 Dec 23 22:00 name with spaces'."""
    parts = ln.split(None, 8)
    if len(parts) < 9 or len(parts[0]) < 10:
        return None
    is_dir = parts[0][0] == "d"
    try:
        size = int(parts[4])
    except ValueError:
        size = 0
    mt = None
    try:
        mon = _MONTHS[parts[5][:3].lower()]
        day = int(parts[6])
        if ":" in parts[7]:
            hh, mm = (int(x) for x in parts[7].split(":"))
            now = datetime.now(timezone.utc)
            year = now.year if (mon, day) <= (now.month, now.day + 1) else now.year - 1
        else:
            year, hh, mm = int(parts[7]), 0, 0
        mt = datetime(year, mon, day, hh, mm, tzinfo=timezone.utc).timestamp()
    except (KeyError, ValueError):
        pass
    return parts[8], is_dir, size, mt


# ---------------------------------------------------------------- USB drive

def find_usb_drive(model):
    """The telescope's drive if it's plugged in by USB, e.g. 'E:\\' labelled 'Dwarflab 3'."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i in range(26):
            if not mask & (1 << i):
                continue
            root = f"{chr(65 + i)}:\\"
            buf = ctypes.create_unicode_buffer(261)
            if not ctypes.windll.kernel32.GetVolumeInformationW(root, buf, 261, None, None, None, None, 0):
                continue
            label = buf.value.lower()
            if "dwarf" not in label and "draco" not in label:
                continue
            want = {"dwarf3": ("3",), "mini": ("mini",), "draco": ("draco",)}.get(model, ("3",))
            if any(w in label for w in want) and os.path.isdir(os.path.join(root, "Astronomy")):
                return root
    except Exception:
        pass
    return None


# ---------------------------------------------------------------- the sync

def sync(source, dest, on_progress=None, stop=lambda: False):
    """Copy new / changed files from source into dest. Returns a summary dict."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    rep = {"phase": "listing", "files": 0, "bytes": 0, "todo_files": 0, "todo_bytes": 0, "done_files": 0,
           "done_bytes": 0, "skipped": 0, "failed": [], "current": "", "started": time.time()}
    say = (lambda: on_progress(dict(rep))) if on_progress else (lambda: None)
    todo = []
    last = 0
    for rel, size, mt in source.walk(stop):
        rep["files"] += 1
        rep["bytes"] += size
        new = pc_path(rel)
        tgt = dest / new
        if not tgt.exists():                # copied before by an earlier version, somewhere else: move it
            for o in _old_paths(rel, new):
                old = dest / o
                if old.is_file():
                    try:
                        tgt.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(old, tgt)
                        rep["moved"] = rep.get("moved", 0) + 1
                    except OSError:
                        pass
                    break
        try:
            st = tgt.stat()
            same = st.st_size == size and (mt is None or mt <= st.st_mtime + 120)
        except OSError:
            same = False
        if same:
            rep["skipped"] += 1
        else:
            todo.append((rel, size, mt))
            rep["todo_files"] += 1
            rep["todo_bytes"] += size
        if time.time() - last > 0.3:
            rep["current"] = rel
            say()
            last = time.time()
    rep["phase"] = "copying"
    say()

    def on_bytes(n):
        nonlocal last
        rep["done_bytes"] += n
        if time.time() - last > 0.25:
            say()
            last = time.time()

    for rel, size, mt in todo:
        if stop():
            raise SyncStopped()
        rep["current"] = rel
        tgt = dest / pc_path(rel)
        tgt.parent.mkdir(parents=True, exist_ok=True)
        part = tgt.with_name(tgt.name + ".part")
        before = rep["done_bytes"]
        try:
            with open(part, "wb") as out:
                source.read_into(rel, out, on_bytes, stop)
            os.replace(part, tgt)
            if mt:
                os.utime(tgt, (mt, mt))
            rep["done_files"] += 1
        except SyncStopped:
            _rm(part)
            raise
        except Exception as e:
            _rm(part)
            rep["done_bytes"] = before + size
            rep["failed"].append((rel, str(e)))
        say()
    if rep.get("moved"):
        _prune_empty(dest / "Astronomy")
        _prune_empty(dest / "DSO", keep_top=True)
        for name in ("Normal_Photos", "Burst", "Panoramas", "Videos", "star_focus"):
            _prune_empty(dest / name)
    rep["phase"] = "done"
    rep["seconds"] = time.time() - rep["started"]
    say()
    return rep


def _prune_empty(folder, keep_top=False):
    """Remove empty folders left from the old layout (never a folder with anything in it)."""
    if not folder.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(folder, topdown=False):
        if keep_top and os.path.samefile(dirpath, folder):
            continue
        try:
            if not os.listdir(dirpath):
                os.rmdir(dirpath)
        except OSError:
            pass


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def open_source(ip, model):
    """USB if the telescope is plugged in, otherwise Wi-Fi."""
    drive = find_usb_drive(model)
    if drive:
        return DriveSource(drive)
    return FtpSource(ip)


def human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


# ---------------------------------------------------------------- folder icon (Windows)

FOLDER_ICONS = {"dwarf3": "folder_dwarf3.ico", "mini": "folder_mini.ico", "draco": "folder_draco.ico"}


def _camera_pictures_dirs():
    d = [os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else None,
         os.path.dirname(os.path.abspath(__file__)), getattr(sys, "_MEIPASS", None)]
    return [os.path.join(x, "camera_pictures") for x in d if x]


def set_folder_icon(folder, model):
    """Give the Desktop folder the telescope's picture as its icon (desktop.ini + a hidden folder.ico)."""
    if not sys.platform.startswith("win"):
        return False
    name = FOLDER_ICONS.get(model, FOLDER_ICONS["dwarf3"])
    src = next((os.path.join(d, name) for d in _camera_pictures_dirs() if os.path.exists(os.path.join(d, name))),
               None)
    if not src:
        return False
    try:
        import ctypes
        import shutil
        k32 = ctypes.windll.kernel32
        folder = str(folder)
        ico = os.path.join(folder, "folder.ico")
        ini = os.path.join(folder, "desktop.ini")
        for p in (ico, ini):                         # make them writable again before replacing
            if os.path.exists(p):
                k32.SetFileAttributesW(p, 0x80)
        shutil.copyfile(src, ico)
        with open(ini, "w", encoding="utf-8") as f:
            f.write("[.ShellClassInfo]\r\nIconResource=folder.ico,0\r\n[ViewState]\r\nMode=\r\nVid=\r\n"
                    "FolderType=Pictures\r\n")
        k32.SetFileAttributesW(ico, 0x2 | 0x4)                     # hidden + system
        k32.SetFileAttributesW(ini, 0x2 | 0x4)
        attrs = k32.GetFileAttributesW(folder)
        k32.SetFileAttributesW(folder, (attrs if attrs != 0xFFFFFFFF else 0x10) | 0x1)   # read-only flag: read desktop.ini
        ctypes.windll.shell32.SHChangeNotify(0x00002000, 0x0005, ctypes.c_wchar_p(folder), None)  # refresh icon
        return True
    except Exception:
        return False
