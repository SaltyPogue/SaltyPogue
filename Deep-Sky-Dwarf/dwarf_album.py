"""
Gallery: the astro photos stored on the telescope.

  POST http://<ip>:8082/album/list/mediaInfos  {"mediaType": 6, "pageIndex": 0, "pageSize": 0}
       -> {"code": 0, "data": [ {fileName, filePath, thumbnailPath, modificationTime, astroImageDetails{...}} ]}
  Files (thumbnails, stacked JPG/PNG/FITS) are served from the storage root on port 80.
Read-only over HTTP, so it works in Watch Only and Full Control alike. Standard library only.
"""

import json
import posixpath
import urllib.parse
import urllib.request
from pathlib import Path

ALBUM_PORT = 8082
ASTRO_SESSIONS = 6


def list_sessions(ip, timeout=15):
    body = json.dumps({"mediaType": ASTRO_SESSIONS, "pageIndex": 0, "pageSize": 0}).encode()
    req = urllib.request.Request(f"http://{ip}:{ALBUM_PORT}/album/list/mediaInfos", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    items = data.get("data") or []
    if isinstance(items, dict):
        items = items.get("list") or []
    out = []
    for it in items:
        d = it.get("astroImageDetails") or it.get("astroMosaicImageDetails") or it.get("astroMultiImageDetails") or {}
        p = d.get("params") or {}
        out.append({
            "target": d.get("target") or it.get("astroTargetName") or it.get("fileName") or "Unknown",
            "file": it.get("filePath") or "",
            "thumb": it.get("thumbnailPath") or "",
            "time": it.get("modificationTime") or 0,
            "taken": d.get("shotsTaken"), "stacked": d.get("shotsStacked"), "planned": d.get("shotsToTake"),
            "total_exp": d.get("totalExp"), "exp": p.get("exp"), "gain": p.get("gain"),
            "filter": p.get("filter"), "width": p.get("width"), "height": p.get("height"),
            "folder": d.get("srcDir") or posixpath.dirname(it.get("filePath") or ""),
            "size": it.get("fileSize"),
        })
    out.sort(key=lambda s: s["time"] or 0, reverse=True)
    return out


def file_url(ip, path):
    p = path if path.startswith("/") else "/" + path
    return f"http://{ip}{urllib.parse.quote(p)}"


def fetch_bytes(ip, path, timeout=20):
    with urllib.request.urlopen(file_url(ip, path), timeout=timeout) as r:
        return r.read()


def download(ip, path, dest_folder):
    dest_folder = Path(dest_folder)
    dest_folder.mkdir(parents=True, exist_ok=True)
    name = posixpath.basename(path) or "image.jpg"
    target = dest_folder / name
    data = fetch_bytes(ip, path, timeout=120)
    target.write_bytes(data)
    return target
