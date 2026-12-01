"""Reading notifications: Windows' notification database, toast XML parsing, buttons."""
from .system import START_NAMES, activate
import asyncio
import ctypes
import logging
import os
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path
from xml.etree import ElementTree


# --- Opening what a notification points at ---------------------------------------------------
# The listener API hides a toast's launch data, but Windows keeps the full toast XML in this database.
WPN_DB = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Notifications" / "wpndatabase.db"



def toast_launch(nid):
    """(activationType, launch) Windows stored for this notification, or None when unknown."""
    try:
        con = sqlite3.connect(f"file:{WPN_DB}?mode=ro", uri=True, timeout=1)
        try:
            row = con.execute("select Payload from Notification where Id = ?", (nid,)).fetchone()
        finally:
            con.close()
        toast = ElementTree.fromstring(row[0]) if row else None
    except (sqlite3.Error, ElementTree.ParseError):
        return None
    if toast is None or toast.tag != "toast":
        return None
    return toast.get("activationType", "foreground"), toast.get("launch", "")



# --- Reading notifications --------------------------------------------------------------------
STICKY = {"incomingCall", "alarm", "reminder", "urgent"}  # toast scenarios Windows keeps on screen until handled



def note(app, texts, aumid="", **more):
    """A notification as it moves through the app (what watch() produces, and what banners and history show)."""
    return {"app": app, "texts": list(texts), "aumid": aumid, "nid": None, "launch": None, "subtitle": "",
            "image": "", "hero": "", "progress": None, "tag": "", "group": "", "scenario": "", "actions": [],
            "theme": {}, "count": 1, "media": False, "time": time.time(), **more}



def local_image(src):
    """A toast image Windows saved on this PC (sender avatars, site icons). Never fetches web addresses, and never
    touches network shares: just looking at \\\\server\\x.png would make Windows sign in to that server."""
    if src.lower().startswith("file:///"):
        src = urllib.parse.unquote(src[8:])
    src = src.replace("/", "\\")
    if len(src) < 4 or src[1:3] != ":\\" or not src[0].isalpha() or "\\\\" in src or "?" in src or "*" in src:
        return ""  # only C:\... style paths: no \\server, \\?\ devices, ms-appx: or web addresses
    if ctypes.windll.kernel32.GetDriveTypeW(src[:3]) not in (2, 3):  # removable or fixed disk, not a mapped share
        return ""
    try:
        path = Path(src)
        return str(path) if path.is_file() and path.stat().st_size < 20_000_000 else ""
    except (OSError, ValueError):
        return ""



def parse_toast(payload, data=None):
    """Banner contents from the toast XML Windows stored, or None if it isn't a toast.
    data: the toast's bound values ({progressValue} and the like), from Windows' NotificationData table."""
    try:
        toast = ElementTree.fromstring(payload)
    except (ElementTree.ParseError, TypeError, ValueError):
        return None
    if toast.tag != "toast":
        return None
    data = data or {}

    def bound(value):
        value = value or ""
        if value.startswith("{") and value.endswith("}"):
            return data.get(value[1:-1], "")
        return value
    texts, image, hero, progress = [], "", "", None
    binding = toast.find("visual/binding")  # any template: ToastGeneric and the old ToastText02 style alike
    generic = binding is not None and binding.get("template") == "ToastGeneric"
    for el in binding.iter() if binding is not None else []:
        if el.tag == "text" and bound(el.text).strip() and el.get("placement") != "attribution":
            texts.append(bound(el.text).strip())
        elif el.tag == "image":
            src, place = local_image(el.get("src", "")), el.get("placement")
            if generic and place in (None, "hero"):
                hero = hero or src  # a picture in the message: a photo, a screenshot, a site's preview
            elif place in (None, "appLogoOverride"):
                image = image or src
        elif el.tag == "progress" and progress is None:
            raw = bound(el.get("value"))
            try:
                value = None if raw == "indeterminate" else max(0.0, min(1.0, float(raw)))
            except ValueError:
                value = None
            progress = {"value": value, "title": bound(el.get("title")), "status": bound(el.get("status")),
                        "label": bound(el.get("valueStringOverride")) or ("" if value is None else f"{round(value * 100)}%")}
    header = toast.find("header")
    actions = []
    for a in toast.findall("actions/action"):
        kind, args = a.get("activationType", "foreground"), a.get("arguments", "")
        if (kind not in ("foreground", "background", "protocol", "system") or not a.get("content")
                or a.get("placement") == "contextMenu" or a.get("hint-inputId")
                or (kind == "system" and args != "dismiss")):  # skip menu items, typed replies and snooze pickers
            continue
        actions.append({"label": a.get("content"), "kind": kind, "args": args})
    return {"texts": texts, "subtitle": header.get("title", "") if header is not None else "", "image": image,
            "hero": hero, "progress": progress, "launch": (toast.get("activationType", "foreground"), toast.get("launch", "")),
            "scenario": toast.get("scenario", ""), "actions": actions[:3]}



def filetime(value):
    return value / 1e7 - 11644473600 if value else time.time()



def app_name(aumid, nid, listener, cache):
    if aumid not in cache:
        try:
            n = listener.get_notification(nid)
            name = n.app_info.display_info.display_name if n else ""
        except Exception:  # already dismissed
            name = ""
        if not name:
            return START_NAMES.get(aumid) or aumid.split("!")[-1].split("\\")[-1].removesuffix(".exe")
        cache[aumid] = name
    return cache[aumid]



def as_bytes(payload):
    if isinstance(payload, str):
        return payload.encode("utf-8")
    return bytes(payload or b"")


def access_status():
    """1 when the app may read notifications, 2 when the user said no, 0 when not asked yet."""
    from winrt.windows.ui.notifications.management import UserNotificationListener
    try:
        return int(UserNotificationListener.current.get_access_status())
    except Exception:
        logging.exception("can't read notification access")
        return 2


def request_access():
    """Ask Windows for access to notifications. Call on the UI thread: Windows only shows its prompt from there."""
    from winrt.windows.ui.notifications.management import UserNotificationListener
    status = access_status()
    if status == 0:
        async def ask():
            return await UserNotificationListener.current.request_access_async()
        try:
            status = int(asyncio.run(ask()))
        except Exception:
            logging.exception("asking for notification access failed")
            status = 2
    return status == 1


def watch(q, interval):
    """Background thread: push a note() for every new toast, read straight from Windows' notification database.
    Asking the listener API for the list instead takes ~300 ms with a full Action Center; this takes ~1 ms."""
    from winrt.windows.ui.notifications.management import UserNotificationListener
    listener = UserNotificationListener.current
    names, seen = {}, None
    while True:
        try:
            con = sqlite3.connect(f"file:{WPN_DB}?mode=ro", uri=True, timeout=2)
            try:
                # by id, not row order: Windows reuses row numbers once a notification is dismissed
                rows = con.execute("select n.Id, h.PrimaryId, n.Payload, n.ArrivalTime, n.Tag, n.\"Group\" "
                                   "from Notification n join NotificationHandler h on h.RecordId = n.HandlerId "
                                   "where n.Type = 'toast' order by n.\"Order\" desc limit 200").fetchall()
                rows = [(nid, aumid or "", as_bytes(payload), arrival, tag, group)
                        for nid, aumid, payload, arrival, tag, group in rows]
                fresh = [r[0] for r in rows if seen is not None and r[0] not in seen and b"{" in r[2]]
                data = {}
                for nid in fresh:  # bound values (progress bars) live in their own table
                    data[nid] = dict(con.execute("select Key, Value from NotificationData where NotificationId = ?",
                                                 (nid,)).fetchall())
            finally:
                con.close()
        except sqlite3.Error:
            logging.exception("reading the notification database failed, retrying")
            time.sleep(5)
            continue
        ids = {row[0] for row in rows}
        if seen is not None:
            for nid, aumid, payload, arrival, tag, group in reversed(rows):  # oldest first
                if nid in seen:
                    continue
                try:
                    info = parse_toast(payload, data.get(nid))
                    if info is not None and (info["texts"] or aumid or info["progress"]):
                        q.put({**note(app_name(aumid, nid, listener, names), [], aumid), **info,
                               "nid": nid, "time": filetime(arrival), "tag": str(tag or ""), "group": str(group or "")})
                except Exception:  # one odd notification: skip it, keep the rest coming (logged without its text)
                    logging.exception("skipped notification %s from %s", nid, aumid)
        seen = ids if seen is None or len(seen) > 5000 else seen | ids
        time.sleep(interval)



def can_run(item, action):
    """Buttons we can press for the app: Store apps' background buttons need their own background task."""
    return action["kind"] != "background" or "!" not in item["aumid"]



def run_action(item, action):
    """Press a button from the original notification, as Windows would."""
    if action["kind"] == "system":  # "dismiss": closing the banner is the whole job
        return
    activate(item["aumid"], ("foreground" if action["kind"] == "background" else action["kind"], action["args"]))
