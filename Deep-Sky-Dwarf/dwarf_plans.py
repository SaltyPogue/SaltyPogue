"""Deep Sky Dwarf - schedules planned on this PC while no telescope is connected.

A plan is kept in planned_schedules.json (next to settings.json) and sent to the telescope the next
time Full Control connects to a telescope of the same model - as soon as the plan is within the
12 hours before its first target (the telescope refuses a schedule earlier than that).
"""

import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

SETTINGS_FOLDER = "DWARF Live Viewer"
NIGHT_ENDS_HOUR = 7        # times from midnight until 7 AM belong to the night before; after that it's a new day
SEND_WINDOW = timedelta(hours=12)          # the telescope accepts a schedule this long before it starts
MODELS = {"mini": "DWARF mini", "dwarf3": "DWARF 3", "draco": "Draco"}
SHORT_NAMES = {"dwarf3": "Dwarf3", "mini": "Mini", "draco": "Draco"}
AUTO_NAME_RE = r"^[A-Z][a-z]{2} \d{1,2} (Dwarf3|Mini|Draco|DWARF)$"


def night_date(dt):
    """The date of the night a time belongs to (before 7 AM = the night before)."""
    return (dt - timedelta(hours=NIGHT_ENDS_HOUR)).date()


def auto_name(model, first_start=None):
    """Default schedule name: month, day of the night, and the telescope - e.g. "Dec 11 Dwarf3".
    A start between midnight and 7 AM still belongs to the night before; anything later is that day."""
    from datetime import timedelta
    night = first_start or datetime.now()
    if first_start and night.hour < NIGHT_ENDS_HOUR:
        night -= timedelta(days=1)
    return f"{night:%b} {night.day} {SHORT_NAMES.get(model, 'DWARF')}"


def plans_path():
    base = os.environ.get("APPDATA") or str(Path.home())
    folder = Path(base) / SETTINGS_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "planned_schedules.json"


def _task_out(t):
    return dict(t, start=t["start"].isoformat(timespec="minutes"), end=t["end"].isoformat(timespec="minutes"))


def _task_in(t):
    return dict(t, start=datetime.fromisoformat(t["start"]), end=datetime.fromisoformat(t["end"]))


def load():
    try:
        with open(plans_path(), "r", encoding="utf-8") as f:
            raw = json.load(f)
        plans = []
        for p in raw if isinstance(raw, list) else []:
            try:
                p["tasks"] = [_task_in(t) for t in p.get("tasks", [])]
                plans.append(p)
            except (KeyError, TypeError, ValueError):
                continue
        return plans
    except Exception:
        return []


def save_all(plans):
    out = [dict(p, tasks=[_task_out(t) for t in p["tasks"]]) for p in plans]
    tmp = plans_path().with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    os.replace(tmp, plans_path())


def new_plan(name, model, tasks, autofocus=True):
    return {"id": uuid.uuid4().hex[:12], "name": name, "model": model, "autofocus": bool(autofocus),
            "tasks": tasks, "created": datetime.now().isoformat(timespec="seconds"),
            "status": "waiting", "sent_at": None, "sent_to": None, "last_error": None}


def upsert(plan):
    plans = [p for p in load() if p["id"] != plan["id"]]
    plans.append(plan)
    save_all(plans)


def delete(plan_id):
    save_all([p for p in load() if p["id"] != plan_id])


def mark(plan_id, **changes):
    plans = load()
    for p in plans:
        if p["id"] == plan_id:
            p.update(changes)
    save_all(plans)


def first_start(plan):
    return min(t["start"] for t in plan["tasks"]) if plan["tasks"] else None


def last_end(plan):
    return max(t["end"] for t in plan["tasks"]) if plan["tasks"] else None


def state(plan, now=None):
    """'sent', 'missed' (ended before it was sent), 'ready' (can be sent now) or 'waiting' (too early)."""
    now = now or datetime.now()
    if plan.get("status") == "sent":
        return "sent"
    if not plan["tasks"] or any(t["end"] <= now for t in plan["tasks"]):
        return "missed"
    return "ready" if first_start(plan) - now <= SEND_WINDOW else "waiting"


def sendable_from(plan):
    s = first_start(plan)
    return s - SEND_WINDOW if s else None


def ready_for(model, now=None):
    return sorted((p for p in load() if p.get("model") == model and state(p, now) == "ready"),
                  key=first_start)


def describe(plan, now=None):
    """One line for the plan list."""
    st = state(plan, now)
    when = first_start(plan)
    n = len(plan["tasks"])
    head = (f"{plan['name']}  -  {MODELS.get(plan.get('model'), 'DWARF')}  -  {n} target{'s' if n != 1 else ''}"
            + (f", starts {when:%a %b %d} at {when:%I:%M %p}".replace(" 0", " ") if when else ""))
    if st == "sent":
        return head, f"Sent to the telescope {plan.get('sent_at') or ''}".strip()
    if st == "missed":
        return head, "Missed: it ended before it was sent. Edit the times to use it again."
    if st == "ready":
        return head, ("Ready: it will be sent when Full Control connects to a "
                      f"{MODELS.get(plan.get('model'), 'DWARF')}." + (f"  Last try: {plan['last_error']}"
                                                                       if plan.get("last_error") else ""))
    s = sendable_from(plan)
    return head, f"Waiting: can be sent from {s:%a %b %d} at {s:%I:%M %p}".replace(" 0", " ") + \
        " (12 hours before it starts). Connect with Full Control any time after that."
