"""Glass Notifications: mirror Windows notifications as liquid-glass popups on any monitor.

python notify.py          open settings (closing it keeps running in the tray)
python notify.py --tray   start hidden in the tray (use pythonw to hide the console)
python notify.py --test   run self-check
python notify.py --restore  put Windows banners back and remove the startup entry (used by the uninstaller)

Ctrl+Alt+N opens the notification history panel.
"""
import asyncio
import colorsys
import ctypes
import ctypes.wintypes as wt
import faulthandler
import hashlib
import json
import logging
import math
import os
import queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
import winreg
import winsound
from pathlib import Path
from string import Template
from xml.etree import ElementTree

import numpy as np
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtCore import QAbstractNativeEventFilter, QEasingCurve, QEvent, QPoint, QPointF, QPropertyAnimation, QRect, QRectF, Qt, QTimer
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from shiboken6 import isValid
from PySide6.QtGui import (
    QAction, QBrush, QColor, QConicalGradient, QCursor, QFont, QFontDatabase, QFontMetrics, QGuiApplication, QIcon, QImage, QLinearGradient, QPainter,
    QPainterPath, QPen, QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QColorDialog, QComboBox, QFileDialog, QFontComboBox, QFrame, QGraphicsBlurEffect,
    QGraphicsPixmapItem, QGraphicsScene, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSlider, QSpinBox, QStackedWidget, QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget,
)

VERSION = "4.0.0"
REPO = "mohcen-soltane/glass-notifications"
GITHUB_UPDATES = f"https://github.com/{REPO}/releases/latest/download"  # latest.json + installer of the newest release
FROZEN = getattr(sys, "frozen", False)  # running as the installed .exe
# installed: per-user settings folder; from source: next to this file
DATA = Path(os.environ["APPDATA"]) / "Glass Notifications" if FROZEN else Path(__file__).parent
CONFIG = DATA / "config.json"
LOG = DATA / "glass-notifications.log"
MEDIA = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Media"
POSITIONS = ["top-left", "top-right", "bottom-left", "bottom-right"]
DEFAULTS = {
    "enabled": True,
    "monitor": 0,
    "monitor_name": "",
    "position": "bottom-right",
    "width": 360,
    "margin": 16,
    "gap": 10,
    "padding": 14,
    "max_visible": 4,
    "duration_seconds": 5,
    "sound": str(MEDIA / "Windows Notify System Generic.wav"),  # "" = silent
    "blur": 22,
    "tint": "#ffffff",
    "tint_opacity": 12,
    "shine": 40,
    "corner_radius": 24,
    "border_color": "#ffffff",
    "border_opacity": 75,
    "border_width": 1,
    "auto_contrast": True,
    "refraction": 60,
    "saturation": 160,
    "chroma": 18,
    "light_follow": True,
    "click_opens": True,
    "click_shield": True,
    "arm_ms": 350,
    "hold_fullscreen": True,
    "focus_assist": True,
    "live_glass": True,
    "update_source": "",
    "auto_update": True,
    "pause_until": 0,
    "island": True,
    "island_monitor": 0,
    "island_monitor_name": "",
    "island_position": "top",
    "island_paused": True,
    "island_peek": True,
    "media_banner": False,
    "media_theme": True,
    "look_version": 2,
    "accent": "#3b82f6",
    "font": "Segoe UI",
    "show_app_name": False,
    "app_color": "#d8d8e2",
    "app_size": 9,
    "title_color": "#ffffff",
    "title_size": 11,
    "text_color": "#f2f2f7",
    "text_size": 10,
}


def load():
    try:
        saved = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    except (OSError, ValueError):
        logging.exception("config.json unreadable, starting from defaults")
        try:
            CONFIG.replace(CONFIG.with_name("config.broken.json"))  # kept: it may hold the banner backup
        except OSError:
            pass
        saved = {}
    extra = {"banner_backup": {}, "presets": {}, "muted_apps": {}, "seen_apps": {}}
    cfg = {**DEFAULTS, **extra, **{k: v for k, v in saved.items() if k in DEFAULTS or k in extra}}
    if saved and saved.get("look_version", 1) < DEFAULTS["look_version"]:
        # first start after the Liquid Glass redesign: keep the old look as a preset, switch to the new one
        cfg["presets"]["My previous look"] = {k: cfg[k] for k in FORM_KEYS}
        cfg.update({k: DEFAULTS[k] for k in LOOK_KEYS + ["look_version"]})
        save(cfg)
    return cfg


def save(cfg):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    os.replace(tmp, CONFIG)  # atomic: a crash mid-save can't leave half a file behind


# --- Windows banners: per-app "Show notification banners" switch ----------------------------
REG = r"Software\Microsoft\Windows\CurrentVersion\Notifications\Settings"


def get_banner(aumid):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{REG}\\{aumid}") as k:
            return winreg.QueryValueEx(k, "ShowBanner")[0]
    except FileNotFoundError:
        return None


def set_banner(aumid, value):
    """value None removes our override (back to the Windows default)."""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{REG}\\{aumid}") as k:
        if value is not None:
            winreg.SetValueEx(k, "ShowBanner", 0, winreg.REG_DWORD, value)
            return
        try:
            winreg.DeleteValue(k, "ShowBanner")
        except FileNotFoundError:
            pass


def known_apps():
    out = []
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG) as k:
        while True:
            try:
                out.append(winreg.EnumKey(k, len(out)))
            except OSError:
                return out


def hide_banners(cfg, apps):
    new = [a for a in apps if a and a not in cfg["banner_backup"]]
    for a in new:
        cfg["banner_backup"][a] = get_banner(a)  # remember the user's own setting for restore
        set_banner(a, 0)
    if new:
        save(cfg)


def restore_banners(cfg):
    for a, value in cfg["banner_backup"].items():
        set_banner(a, value)
    cfg["banner_backup"] = {}
    save(cfg)


# --- Start with Windows -------------------------------------------------------------------------
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "GlassNotifications"


def startup_command():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as k:
            return winreg.QueryValueEx(k, RUN_NAME)[0]
    except FileNotFoundError:
        return None


def get_startup():
    return startup_command() is not None


def startup_is_mine():
    """The entry starts this kind of copy (installed .exe vs. notify.py from source), so it's ours to refresh."""
    command = startup_command() or ""
    return ("GlassNotifications.exe" in command) if FROZEN else ("notify.py" in command)


def set_startup(on):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as k:
        if on:
            exe = Path(sys.executable)
            quiet = exe.with_name("pythonw.exe")  # no console window at sign-in
            command = f'"{exe}" --tray' if FROZEN else f'"{quiet if quiet.exists() else exe}" "{Path(__file__).resolve()}" --tray'
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, command)
        elif get_startup():
            winreg.DeleteValue(k, RUN_NAME)


# --- Opening what a notification points at ---------------------------------------------------
# The listener API hides a toast's launch data, but Windows keeps the full toast XML in this database.
WPN_DB = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Notifications" / "wpndatabase.db"
ACTIVATORS = {}  # aumid -> toast activator CLSID, filled in the background by find_activators()
START_APPS = []  # every app id in the Start menu, also from find_activators()
START_NAMES = {}  # app id -> its Start-menu name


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


def find_activators():
    """Desktop apps register the COM object that handles their toast clicks on their Start-menu shortcut."""
    found = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\AppUserModelId") as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                aumid = winreg.EnumKey(root, i)
                try:
                    with winreg.OpenKey(root, aumid) as k:
                        found[aumid] = winreg.QueryValueEx(k, "CustomActivator")[0]
                except FileNotFoundError:
                    pass
    except FileNotFoundError:
        pass
    script = r"""
$sh = New-Object -ComObject Shell.Application
foreach ($dir in @("$env:ProgramData\Microsoft\Windows\Start Menu\Programs", "$env:APPDATA\Microsoft\Windows\Start Menu\Programs")) {
  Get-ChildItem $dir -Recurse -Filter *.lnk -ErrorAction SilentlyContinue | ForEach-Object {
    $it = $sh.Namespace($_.DirectoryName).ParseName($_.Name)
    $id = $it.ExtendedProperty("System.AppUserModel.ID"); $clsid = $it.ExtendedProperty("System.AppUserModel.ToastActivatorCLSID")
    if ($id -and $clsid) { "$id`t$clsid" } } }
Get-StartApps | ForEach-Object { "app`t$($_.AppID)`t$($_.Name)" }"""
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                             timeout=60, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    apps = []
    for line in out.splitlines():
        first, _, second = line.partition("\t")
        if first == "app":
            aumid, _, name = second.partition("	")
            if "://" not in aumid:  # skip website shortcuts
                apps.append(aumid.strip())
                START_NAMES[aumid.strip()] = name.strip()
        else:
            found.setdefault(first.strip(), second.strip())
    ACTIVATORS.update(found)
    START_APPS[:] = apps


def all_apps():
    """Apps whose Windows banners "Replace Windows notifications" hides: ones that notified before, plus the
    Start menu, so a brand-new app's first notification doesn't slip through as a normal banner."""
    return known_apps() + START_APPS


def guid(text):
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def com_call(clsid, iid, method, argtypes, *args):
    """Create an out-of-process COM object and call one method on it. True on success."""
    obj = ctypes.c_void_p()
    if ctypes.windll.ole32.CoCreateInstance(guid(clsid), None, 0x4, guid(iid), ctypes.byref(obj)):  # CLSCTX_LOCAL_SERVER
        return False
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[method])(obj, *args)
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(obj)  # Release
    return hr >= 0


def registered_scheme(uri):
    scheme = uri.partition(":")[0]
    try:
        winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme).Close()
        return bool(scheme)
    except OSError:
        return False


def activate(aumid, launch):
    """Do what Windows does when the original notification is clicked; fall back to opening the app."""
    ctypes.windll.user32.AllowSetForegroundWindow(-1)  # let the app we start come to the front
    kind, args = launch or ("", "")
    if kind == "protocol" and registered_scheme(args):  # e.g. slack://channel?id=...
        os.startfile(args)
        return
    if kind == "foreground" and aumid in ACTIVATORS:  # desktop apps: INotificationActivationCallback::Activate
        if com_call(ACTIVATORS[aumid], "53E31837-6600-4A81-9395-75CFFE746F94", 3,
                    [wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p, ctypes.c_ulong], aumid, args, None, 0):
            return
    if kind == "foreground" and "!" in aumid:  # Store apps: launch with the toast's arguments
        pid = wt.DWORD()
        if com_call("45BA127D-10A8-46EA-8AB7-56EA9078943C", "2E941141-7F97-4756-BA1D-9DECDE894A3D", 3,
                    [wt.LPCWSTR, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.DWORD)], aumid, args, 0, ctypes.byref(pid)):
            return
    open_app(aumid)


# --- Reading notifications --------------------------------------------------------------------
STICKY = {"incomingCall", "alarm", "reminder", "urgent"}  # toast scenarios Windows keeps on screen until handled


def note(app, texts, aumid="", **more):
    """A notification as it moves through the app (what watch() produces, and what banners and history show)."""
    return {"app": app, "texts": list(texts), "aumid": aumid, "nid": None, "launch": None, "subtitle": "",
            "image": "", "hero": "", "progress": None, "tag": "", "group": "", "scenario": "", "actions": [],
            "theme": {}, "count": 1, "media": False, "time": time.time(), **more}


def local_image(src):
    """A toast image Windows saved on this PC (sender avatars, site icons). Never fetches web addresses."""
    if src.lower().startswith("file:///"):
        src = urllib.parse.unquote(src[8:])
    try:
        path = Path(src)
        return str(path) if path.is_absolute() and path.is_file() else ""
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
        if (not a.get("content") or a.get("placement") == "contextMenu" or a.get("hint-inputId")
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


def watch(q, interval):
    """Background thread: push a note() for every new toast, read straight from Windows' notification database.
    Asking the listener API for the list instead takes ~300 ms with a full Action Center; this takes ~1 ms."""
    from winrt.windows.ui.notifications.management import UserNotificationListener
    listener = UserNotificationListener.current

    async def access():
        return await listener.request_access_async()
    if asyncio.run(access()) != 1:
        q.put(note("Glass Notifications", ["Access denied", "Enable it in Settings > Privacy > Notifications."]))
        return
    names, seen = {}, None
    while True:
        try:
            con = sqlite3.connect(f"file:{WPN_DB}?mode=ro", uri=True, timeout=2)
            try:
                # by id, not row order: Windows reuses row numbers once a notification is dismissed
                rows = con.execute("select n.Id, h.PrimaryId, n.Payload, n.ArrivalTime, n.Tag, n.\"Group\" "
                                   "from Notification n join NotificationHandler h on h.RecordId = n.HandlerId "
                                   "where n.Type = 'toast' order by n.\"Order\" desc limit 50").fetchall()
                fresh = [r[0] for r in rows if seen is not None and r[0] not in seen and b"{" in (r[2] or b"")]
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
                info = parse_toast(payload, data.get(nid))
                if info is not None and (info["texts"] or aumid or info["progress"]):
                    q.put({**note(app_name(aumid, nid, listener, names), [], aumid), **info,
                           "nid": nid, "time": filetime(arrival), "tag": tag or "", "group": group or ""})
        seen = ids if seen is None or len(seen) > 5000 else seen | ids
        time.sleep(interval)


def in_background(fn):
    """Run fn on its own thread with COM ready: starting Chrome's click handler alone takes ~0.7 s,
    which used to freeze every banner."""
    ctypes.windll.user32.AllowSetForegroundWindow(-1)  # we just got the click, so we may pass focus on

    def run():
        ctypes.windll.ole32.CoInitializeEx(None, 0)
        try:
            fn()
        except Exception:
            logging.exception("click-through failed")
        finally:
            ctypes.windll.ole32.CoUninitialize()
    threading.Thread(target=run, daemon=True).start()


def can_run(item, action):
    """Buttons we can press for the app: Store apps' background buttons need their own background task."""
    return action["kind"] != "background" or "!" not in item["aumid"]


def run_action(item, action):
    """Press a button from the original notification, as Windows would."""
    if action["kind"] == "system":  # "dismiss": closing the banner is the whole job
        return
    activate(item["aumid"], ("foreground" if action["kind"] == "background" else action["kind"], action["args"]))


def play(path):
    try:
        if path:
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except RuntimeError:
        pass  # missing or unreadable file: stay silent rather than break notifications


# --- Staying out of the way ----------------------------------------------------------------------
class WNF_STATE_NAME(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


FOCUS_ASSIST = WNF_STATE_NAME(0xA3BF1C75, 0x0D83063E)  # WNF_SHEL_QUIETHOURS_ACTIVE_PROFILE_CHANGED


def focus_assist_on():
    """Focus Assist is set to "priority only" or "alarms only"."""
    # ponytail: undocumented Windows state; treats "priority only" as quiet for every app (we don't read the list)
    stamp, value, size = ctypes.c_uint32(), ctypes.c_uint32(), ctypes.c_uint32(4)
    status = ctypes.windll.ntdll.NtQueryWnfStateData(ctypes.byref(FOCUS_ASSIST), None, None, ctypes.byref(stamp),
                                                      ctypes.byref(value), ctypes.byref(size))
    return status == 0 and value.value in (1, 2)


def busy_screen():
    """The PC is locked, or a full-screen app, game or presentation is up: Windows' own "don't disturb" signals."""
    state = ctypes.c_int(5)
    ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    return state.value in (1, 2, 3, 4)  # not present, busy, full-screen Direct3D, presentation mode


def mouse_down():
    return any(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x01, 0x02, 0x04))


def pointer_state(shield, inside, pressed, rested_ms, arm_ms):
    """(armed, hovered, see_through) for a banner. Armed banners take clicks; unarmed ones let them through."""
    if not shield:
        return True, inside, False
    armed = inside and not pressed and rested_ms >= arm_ms
    return armed, armed, inside and not armed


def ago(t, now=None):
    s = (now or time.time()) - t
    if s < 60:
        return "now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return time.strftime("%d %b %H:%M", time.localtime(t))


# --- Updates ------------------------------------------------------------------------------------
def version_tuple(v):
    return tuple(int(part) for part in v.split(".") if part.isdigit())


def bundled_update_source():
    """Update source baked into the installer by build.py --update-source."""
    path = Path(sys.executable).with_name("update_source.txt") if FROZEN else None
    try:
        return path.read_text().strip() if path else ""
    except OSError:
        return ""


def read_source(source, name):
    """Bytes of file `name` from an update source: a web folder (http/https) or a local or network folder."""
    if Path(name).name != name:
        raise ValueError(f"bad file name in update info: {name!r}")
    if source.startswith(("http://", "https://")):
        with urllib.request.urlopen(source.rstrip("/") + "/" + urllib.parse.quote(name), timeout=30) as r:
            return r.read()
    return (Path(source) / name).read_bytes()


def check_update(source):
    """The source's latest.json as a dict when it offers a newer version, else None."""
    info = json.loads(read_source(source, "latest.json"))
    return info if version_tuple(info["version"]) > version_tuple(VERSION) else None


def download_update(source, info):
    data = read_source(source, info["installer"])
    if hashlib.sha256(data).hexdigest().lower() != info["sha256"].lower():
        raise ValueError("the update file is damaged or was changed (checksum mismatch)")
    path = Path(tempfile.gettempdir()) / info["installer"]
    path.write_bytes(data)
    return path


def place(work, w, h, position, margin, offset):
    """Top-left x, y of a popup `offset` px away from the chosen corner, stacking inward."""
    left, top, right, bottom = work
    x = left + margin if "left" in position else right - margin - w
    y = top + margin + offset if position.startswith("top") else bottom - margin - offset - h
    return x, y


def test():
    from winrt.windows.ui.notifications.management import UserNotificationListener  # noqa: F401  (catches a broken .exe build)
    from winrt.windows.media import MediaPlaybackAutoRepeatMode  # noqa: F401
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager  # noqa: F401
    from winrt.windows.storage.streams import Buffer  # noqa: F401

    work = (1920, 0, 3840, 1040)  # second monitor, taskbar at bottom
    assert place(work, 300, 100, "bottom-right", 10, 0) == (3530, 930)
    assert place(work, 300, 100, "bottom-right", 10, 110) == (3530, 820)
    assert place(work, 300, 100, "top-left", 10, 0) == (1930, 10)
    assert place(work, 300, 100, "top-right", 10, 110) == (3530, 120)
    assert place(work, 300, 100, "bottom-left", 10, 0) == (1930, 930)

    for behind in ("#ffffff", "#000000", "#808080", "#ffcc00", "#3b82f6"):  # glass text stays readable
        cfg = dict(DEFAULTS)
        scrim, amount = scrim_for(QColor(behind), cfg)
        surface = mix(mix(QColor(behind), QColor(cfg["tint"]), cfg["tint_opacity"] / 100), scrim, amount)
        for key in ("title_color", "text_color"):
            assert contrast(QColor(cfg[key]), surface) >= 4.5, (behind, key)

    for fg, bg, need in [("text", "card", 4.5), ("muted", "card", 4.5), ("muted", "card_hover", 4.5), ("muted", "bg", 4.5),
                         ("text_strong", "primary", 4.5), ("danger", "input", 4.5), ("text", "input", 4.5),
                         ("focus", "card", 3), ("primary_hover", "track", 1.5)]:
        assert contrast(QColor(T[fg]), QColor(T[bg])) >= need, (fg, bg, contrast(QColor(T[fg]), QColor(T[bg])))

    assert pointer_state(True, False, False, 0, 350) == (False, False, False)     # mouse elsewhere
    assert pointer_state(True, True, False, 100, 350) == (False, False, True)     # passing over: clicks go through
    assert pointer_state(True, True, True, 900, 350) == (False, False, True)      # dragging over it: still through
    assert pointer_state(True, True, False, 400, 350) == (True, True, False)      # rested on it: usable
    assert pointer_state(False, True, False, 0, 350) == (True, True, False)       # shield off: like v1
    assert version_tuple("2.0.10") > version_tuple("2.0.9") > version_tuple("1.9")
    assert ago(1000, 1030) == "now" and ago(1000, 1000 + 600) == "10 min ago" and ago(0, 7200) == "2 h ago"

    global CONFIG  # config survives a crash mid-save and a corrupt file doesn't stop the app
    real, CONFIG = CONFIG, Path(tempfile.mkdtemp()) / "config.json"
    try:
        save({"width": 500, "banner_backup": {"Slack": None}, "presets": {}})
        assert load()["width"] == 500 and load()["banner_backup"] == {"Slack": None}
        CONFIG.write_text('{"width": 5')
        assert load()["width"] == DEFAULTS["width"] and CONFIG.with_name("config.broken.json").exists()
    finally:
        CONFIG = real

    slack = parse_toast(b'<toast activationType="protocol" launch="slack://channel?id=C1"><header id="T" title="Design Team" '
                        b'arguments="x"/><visual><binding template="ToastGeneric"><text>Maya</text><text>  hi  </text>'
                        b'<text placement="attribution">via web</text></binding></visual><actions>'
                        b'<action content="Reply" arguments="r" hint-inputId="box"/><action content="Mark read" arguments="m" '
                        b'activationType="background"/><action content="Settings" arguments="s" placement="contextMenu"/>'
                        b'<action content="Snooze" arguments="snooze" activationType="system"/></actions></toast>')
    assert slack["texts"] == ["Maya", "hi"] and slack["subtitle"] == "Design Team"
    assert slack["launch"] == ("protocol", "slack://channel?id=C1")
    assert [a["label"] for a in slack["actions"]] == ["Mark read"], slack["actions"]
    legacy = parse_toast('<toast scenario="incomingCall"><visual><binding template="ToastImageAndText02">'
                         '<image id="1" src="https://evil.example/x.png"/><text id="1">Call</text></binding></visual></toast>')
    assert legacy["texts"] == ["Call"] and legacy["image"] == "" and legacy["scenario"] in STICKY
    assert parse_toast(b"<tile/>") is None and parse_toast(b"not xml") is None
    assert can_run(note("Slack", [], "A.Slack!Slack"), {"kind": "background"}) is False
    assert can_run(note("Chrome", [], "Chrome"), {"kind": "background"}) is True

    lut = refraction_profile(20, 30, 1.5)
    assert lut[0] == 0 and lut[-1] == 0 and abs(lut.max() - 1) < 1e-9
    dx, dy, rim = lens_map(160, 100, 20, 30)  # banner-like: the 30 px bezel leaves a flat middle
    assert np.allclose(dx, -dx[:, ::-1]) and np.allclose(dy, -dy[::-1, :]), "lens is mirror-symmetric"
    assert dx[50, 2] > 0 and dx[50, -3] < 0 and abs(dx[50, 80]) < 1e-6, "rim bends inward, flat middle"
    assert rim[50, 0] > rim[50, 20] and rim[50, 80] == 0
    points, settle = spring_curve()
    assert max(points) > 1.02 and points[-1] == 1 and 0.3 < settle < 1.5, "springs overshoot, then settle"
    assert clip_text("a  b\nc", 10) == "a b c" and clip_text("x" * 30, 10) == "x" * 9 + "…"

    dupes = Duplicates()
    first = note("Chrome", ["Same"], "Chrome")
    assert not dupes.seen(first, 100) and dupes.seen(dict(first), 101) and not dupes.seen(dict(first), 110)
    quiet_cfg = {**DEFAULTS, "focus_assist": False, "muted_apps": {"Muted": "x"}}
    assert is_quiet(quiet_cfg, note("x", [], "Muted")) and not is_quiet(quiet_cfg, note("y", [], "Other"))
    assert is_quiet({**quiet_cfg, "pause_until": time.time() + 60}, note("y", [], "Other"))

    app = QApplication.instance() or QApplication([])  # a real banner: catches a broken GPU / Qt bundle in the .exe

    prog = parse_toast(b'<toast><visual><binding template="ToastGeneric"><text>Copying</text>'
                       b'<progress title="report.pdf" value="{v}" status="{st}"/><image placement="hero" src="https://x/y.png"/>'
                       b'</binding></visual></toast>', {"v": "0.25", "st": "Downloading"})
    assert prog["progress"] == {"value": 0.25, "title": "report.pdf", "status": "Downloading", "label": "25%"}
    assert prog["hero"] == "" and prog["texts"] == ["Copying"], "web pictures are never fetched"
    busy = parse_toast('<toast><visual><binding template="ToastGeneric"><text>Installing</text>'
                       '<progress value="indeterminate" status="Wait"/></binding></visual></toast>')
    assert busy["progress"]["value"] is None and busy["progress"]["label"] == ""
    cover = QImage(60, 60, QImage.Format_ARGB32)
    cover.fill(QColor(0, 0, 0, 0))
    painter = QPainter(cover)
    painter.fillRect(8, 8, 44, 30, QColor("#e11d48"))
    painter.fillRect(8, 38, 44, 14, QColor("#1d4ed8"))
    painter.end()
    trimmed = trim_frame(cover)
    assert (trimmed.width(), trimmed.height()) == (44, 44), "the transparent frame around Spotify covers is cut"
    pal = palette(trimmed)
    assert QColor(pal["dominant"]).hue() in range(330, 360) and QColor(pal["second"]).hue() in range(200, 240), pal
    theme = media_theme(pal)
    assert contrast(QColor(theme["title_color"]), QColor(theme["tint"])) >= 4.5 and theme["glow"]
    assert palette(None) is None and media_theme(None) == {}
    playing = {"duration": 200.0, "position": 50.0, "stamp": 1000.0, "playing": True}
    assert Media.position(playing, 1010) == 60 and Media.position({**playing, "playing": False}, 1010) == 50
    assert Media.position(playing, 9999) == 200 and Media.position({**playing, "duration": 0}, 1010) == 0
    assert fmt_time(75) == "1:15" and fmt_time(3725) == "1:02:05"
    START_NAMES.update({"Chrome": "Google Chrome", "Spotify": "Spotify"})
    assert media_app("chrome.exe")[0] == "Chrome" and media_app("Spotify.exe") == ("Spotify", "Spotify")
    assert media_app("A.B_123!App")[0] == "A.B_123!App"
    for k in ("Chrome", "Spotify"):
        START_NAMES.pop(k, None)
    pop = Popups({**DEFAULTS, "banner_backup": {}, "presets": {}, "sound": ""})
    win = pop.show(note("Glass Notifications", ["Self-check", "This banner closes by itself."]))
    end = time.monotonic() + 1.2
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)
    assert win.isVisible() and win.bg is not None
    print("live glass:", "on" if pop.live else "unavailable on this PC, using snapshot glass")
    pop.close(win)
    print("ok")


# --- UI ---------------------------------------------------------------------------------------
SHADOW = 18  # soft shadow around each banner; the banner window is this much bigger on every side

# Semantic colour tokens for the settings window (dark theme, all text pairs >= 4.5:1).
T = {
    "bg": "#0f1115", "sidebar": "#13161c", "card": "#1a1d24", "card_hover": "#1f232b",
    "border": "#272c36", "input": "#12151b", "input_border": "#343a46", "track": "#2f3542",
    "text": "#e6e8ee", "text_strong": "#ffffff", "muted": "#a0a7b4", "disabled": "#5b6170",
    "primary": "#2563eb", "primary_hover": "#3b82f6", "focus": "#93c5fd",
    "selected": "#1e2633", "pressed": "#0b0d12", "danger": "#f87171",
}


def luminance(c):
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + 0.0722 * channel(c.blue())


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def mix(under, over, opacity):
    return QColor(*(round(u + (o - u) * opacity) for u, o in zip(under.getRgb()[:3], over.getRgb()[:3])))


def scrim_for(backdrop, cfg):
    """(colour, opacity) of the layer that keeps title and body text at 4.5:1 over this backdrop."""
    surface = mix(backdrop, QColor(cfg["tint"]), cfg["tint_opacity"] / 100)
    texts = [QColor(cfg["title_color"]), QColor(cfg["text_color"])]
    # ponytail: judges the average backdrop colour, a busy wallpaper can still dip below 4.5:1 in spots
    best = (QColor("black"), 0.9)
    for scrim in (QColor("black"), QColor("white")):
        for step in range(0, 91, 5):
            if all(contrast(t, mix(surface, scrim, step / 100)) >= 4.5 for t in texts):
                best = min(best, (scrim, step / 100), key=lambda b: b[1])
                break
    return best


def average(pix):
    return QColor(pix.toImage().scaled(1, 1, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).pixel(0, 0))


def reduced_motion():
    """True when "Show animations in Windows" is turned off."""
    on = ctypes.c_bool(True)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return not on.value


def blur(pix, radius):
    if not radius:
        return pix
    item = QGraphicsPixmapItem(pix)
    fx = QGraphicsBlurEffect()
    fx.setBlurRadius(radius)
    fx.setBlurHints(QGraphicsBlurEffect.QualityHint)
    item.setGraphicsEffect(fx)
    scene = QGraphicsScene()
    scene.addItem(item)
    out = pix.copy()  # sharp copy underneath fills the blur's see-through edges
    p = QPainter(out)
    scene.render(p, QRectF(out.rect()), QRectF(pix.rect()))
    p.end()
    return out


LENS = 18  # px band along the banner edge where the glass bends what's behind it (also the backdrop padding)


def rounded(rect, radius):
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


# --- Optics, ported from quickLiquid (MIT, (c) 2026 Amarnath, github.com/amarnath3003/quickLiquid) --------
PROFILE_SAMPLES = 512
LENS_MAPS = {}
MATERIALS = {  # quickLiquid's material presets, mapped to this app's settings
    "Clear": {"blur": 3, "tint_opacity": 3, "refraction": 87, "saturation": 155, "chroma": 30},
    "Thin": {"blur": 10, "tint_opacity": 5, "refraction": 60, "saturation": 150, "chroma": 22},
    "Regular": {"blur": 22, "tint_opacity": 9, "refraction": 53, "saturation": 170, "chroma": 18},
    "Thick": {"blur": 35, "tint_opacity": 13, "refraction": 40, "saturation": 180, "chroma": 12},
    "Ultra": {"blur": 48, "tint_opacity": 17, "refraction": 33, "saturation": 185, "chroma": 8},
}


def refraction_profile(thickness, bezel, ior):
    """How far light bends crossing a convex circular bezel (vector Snell's law), from the rim (0) to where the
    glass turns flat (1). Normalised to a peak of 1."""
    lut = np.zeros(PROFILE_SAMPLES + 1)
    if ior <= 1 or thickness <= 0:
        return lut
    eta = 1 / ior
    s = np.arange(1, PROFILE_SAMPLES) / PROFILE_SAMPLES
    root = np.sqrt(s * (2 - s))
    slope = thickness / max(bezel, 0.001) * (1 - s) / root
    cos_i = 1 / np.sqrt(1 + slope * slope)
    sin_i = slope * cos_i
    k = eta * cos_i - np.sqrt(np.maximum(0, 1 - eta * eta * sin_i * sin_i))
    bend = root * np.abs(k * sin_i / (-eta + k * cos_i))
    lut[1:PROFILE_SAMPLES] = bend / bend.max() if bend.max() > 0 else bend
    return lut


def lens_map(w, h, radius, bezel, thickness=20.0, ior=1.5):
    """Per-pixel bend (dx, dy, pointing inward, peak 1) and rim weight for a rounded-rectangle lens of w x h px."""
    key = (w, h, round(radius, 1), round(bezel, 1))
    if key not in LENS_MAPS:
        radius = min(radius, w / 2, h / 2)
        bezel = max(0.5, min(bezel, w / 2, h / 2))
        profile = refraction_profile(thickness, bezel, ior)
        x, y = np.arange(w) + 0.5, np.arange(h) + 0.5
        ex = np.broadcast_to(np.minimum(x, w - x)[None, :], (h, w))  # distance to the nearest side / top-bottom edge
        ey = np.broadcast_to(np.minimum(y, h - y)[:, None], (h, w))
        qx, qy = radius - ex, radius - ey
        corner = (qx > 0) & (qy > 0)
        length = np.where(corner, np.hypot(qx, qy), 1.0)
        side = ex < ey
        dist = np.where(corner, radius - length, np.where(side, ex, ey))
        nx = np.where(corner, qx / length, side * 1.0)
        ny = np.where(corner, qy / length, (~side) * 1.0)
        f = np.clip(dist / bezel, 0, 1) * PROFILE_SAMPLES
        i = np.minimum(PROFILE_SAMPLES - 1, f.astype(int))
        bend = np.where((dist > 0) & (dist < bezel), profile[i] + (profile[i + 1] - profile[i]) * (f - i), 0.0)
        sx = np.where(x < w / 2, 1.0, -1.0)[None, :]  # mirror the top-left quadrant into the other three
        sy = np.where(y < h / 2, 1.0, -1.0)[:, None]
        rim = np.clip(1 - dist / bezel, 0, 1) ** 3
        if len(LENS_MAPS) > 16:
            LENS_MAPS.clear()
        LENS_MAPS[key] = ((nx * sx * bend).astype(np.float32), (ny * sy * bend).astype(np.float32), rim.astype(np.float32))
    return LENS_MAPS[key]


def refract(bg, w, h, cfg):
    """The glass itself: the blurred backdrop bent through the lens, split slightly by colour at the rim,
    saturated, and brightened where the rim catches light. bg covers the w x h card plus LENS px on every side."""
    k = bg.width() / (w + 2 * LENS)
    W, H, pad = max(1, round(w * k)), max(1, round(h * k)), round(LENS * k)
    img = bg.toImage().convertToFormat(QImage.Format_RGB32)
    src = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)[:, :img.width()]
    radius = min(cfg["corner_radius"], h / 2) * k
    dx, dy, rim = lens_map(W, H, radius, min(30, h / 2) * k)
    strength = cfg["refraction"] / 100 * 30 * k  # px of bend at the strongest point of the rim
    chroma = cfg["chroma"] / 100
    ys, xs = np.mgrid[0:H, 0:W]
    out = np.empty((H, W, 4), np.uint8)
    scales = ((2, 1 - 0.10 * chroma), (1, 1.0), (0, 1 + 0.14 * chroma)) if chroma > 0.01 else ((slice(0, 3), 1.0),)
    for channel, scale in scales:  # red bends least, blue most: the faint rainbow edge of real glass
        sx = np.clip(np.rint(xs + pad + dx * strength * scale), 0, src.shape[1] - 1).astype(np.intp)
        sy = np.clip(np.rint(ys + pad + dy * strength * scale), 0, src.shape[0] - 1).astype(np.intp)
        out[..., channel] = src[sy, sx, channel]
    rgb = out[..., :3].astype(np.float32)
    lum = rgb @ np.array([0.0722, 0.7152, 0.2126], np.float32)  # BGR order
    rgb = lum[..., None] + (rgb - lum[..., None]) * (cfg["saturation"] / 100)
    rgb += rim[..., None] * (26 * cfg["shine"] / 100)
    out[..., :3] = np.clip(rgb, 0, 255)
    out[..., 3] = 255
    return QImage(out.data, W, H, W * 4, QImage.Format_RGB32).copy()


def spring_curve(stiffness=250, damping=15, mass=1.0, steps=30):
    """Progress samples (overshooting past 1, then settling) of a damped spring, and how long it takes.
    quickLiquid's "bouncy" spring by default."""
    w0 = math.sqrt(stiffness / mass)
    zeta = damping / (2 * math.sqrt(stiffness * mass))
    wd = w0 * math.sqrt(max(1e-6, 1 - zeta * zeta))
    settle = 5 / (zeta * w0)
    points = [1 - math.exp(-zeta * w0 * t) * (math.cos(wd * t) + zeta * w0 / wd * math.sin(wd * t))
              for t in (settle * i / steps for i in range(steps + 1))]
    points[-1] = 1.0
    return points, settle


def clip_text(text, limit):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def pick_screen(cfg, key="monitor"):
    """The chosen monitor, found by name first: Windows renumbers monitors after sleep or replugging."""
    screens = QGuiApplication.screens()
    for screen in screens:
        if cfg.get(key + "_name") and screen.name() == cfg[key + "_name"]:
            return screen
    return screens[cfg[key]] if cfg[key] < len(screens) else QGuiApplication.primaryScreen()


def backdrop(screen, radius):
    """Blurred screenshot of a whole monitor, padded by LENS so edge refraction can look past the screen edge."""
    pix = screen.grabWindow(0)
    pix.setDevicePixelRatio(1)
    k = pix.width() / screen.geometry().width()
    pad = round(LENS * k)
    out = QPixmap(pix.width() + 2 * pad, pix.height() + 2 * pad)
    p = QPainter(out)
    p.drawPixmap(out.rect(), pix)  # stretched copy fills the padding with roughly matching colours
    p.drawPixmap(pad, pad, pix)
    p.end()
    return blur(out, radius * k)


def region_backdrop(screen, x, y, w, h, radius, previous=None):
    """Live blurred capture around a card at x, y (w x h, screen coordinates), with LENS px extra on every side.
    Returns (pixmap, fingerprint); pixmap is None when the area looks the same as `previous` (skips the blur)."""
    m = LENS + round(radius) * 2  # the blur needs room around the card or it fades at the edges
    g = screen.geometry()
    want = QRect(x - m, y - m, w + 2 * m, h + 2 * m)
    got = want.intersected(g)
    if got.isEmpty():
        return None, previous
    pix = screen.grabWindow(0, got.x() - g.x(), got.y() - g.y(), got.width(), got.height())
    pix.setDevicePixelRatio(1)
    tiny = pix.toImage().scaled(32, 12, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    fingerprint = hashlib.md5(bytes(tiny.constBits())).digest()
    if fingerprint == previous:
        return None, previous
    k = pix.width() / got.width()
    full = QPixmap(round(want.width() * k), round(want.height() * k))
    p = QPainter(full)
    p.drawPixmap(full.rect(), pix)  # stretched copy stands in for anything past the screen edge
    p.drawPixmap(round((got.x() - want.x()) * k), round((got.y() - want.y()) * k), pix)
    p.end()
    c = round((m - LENS) * k)
    return blur(full, radius * k).copy(c, c, round((w + 2 * LENS) * k), round((h + 2 * LENS) * k)), fingerprint


class GpuDot(QOpenGLWidget):
    """A 1 px, fully transparent GPU-drawn child. With it Qt presents the banner through the GPU, which is what
    lets Windows leave the banner out of screen captures: live glass, and private during screen sharing."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_AlwaysStackOnTop)
        self.setFixedSize(1, 1)

    def paintGL(self):
        f = self.context().functions()
        f.glClearColor(0, 0, 0, 0)
        f.glClear(0x4000)  # GL_COLOR_BUFFER_BIT


def app_icon(size=64):
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 64, size / 64)
    g = QLinearGradient(0, 0, 64, 64)
    g.setColorAt(0, QColor("#3b82f6"))
    g.setColorAt(1, QColor("#8b5cf6"))
    p.setPen(Qt.NoPen)
    p.setBrush(g)
    p.drawRoundedRect(4, 4, 56, 56, 16, 16)
    p.setBrush(QColor(255, 255, 255, 90))
    p.setPen(QPen(QColor(255, 255, 255, 220), 2))
    p.drawRoundedRect(14, 20, 36, 24, 7, 7)  # a little glass banner
    p.end()
    return QIcon(pix)


class BITMAP(ctypes.Structure):
    _fields_ = [("type", ctypes.c_long), ("w", ctypes.c_long), ("h", ctypes.c_long), ("width_bytes", ctypes.c_long),
                ("planes", ctypes.c_ushort), ("bpp", ctypes.c_ushort), ("bits", ctypes.c_void_p)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("w", ctypes.c_long), ("h", ctypes.c_long), ("planes", ctypes.c_ushort),
                ("bpp", ctypes.c_ushort), ("compression", ctypes.c_uint32), ("image_size", ctypes.c_uint32),
                ("x_ppm", ctypes.c_long), ("y_ppm", ctypes.c_long), ("used", ctypes.c_uint32), ("important", ctypes.c_uint32)]


def shell_icon(aumid, size=96):
    """The app's Start-menu icon (works for Store and desktop apps), or None if Windows doesn't know the app."""
    factory = ctypes.c_void_p()
    iid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("bcc18b79-ba16-442f-80c4-8a59c30c463b").bytes_le)  # IShellItemImageFactory
    if ctypes.windll.shell32.SHCreateItemFromParsingName("shell:AppsFolder\\" + aumid, None, iid, ctypes.byref(factory)):
        return None
    vtbl = ctypes.cast(factory, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    get_image = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wt.SIZE, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(vtbl[3])
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
    hbm = ctypes.c_void_p()
    failed = get_image(factory, wt.SIZE(size, size), 0x1, ctypes.byref(hbm))  # SIIGBF_BIGGERSIZEOK
    release(factory)
    if failed:
        return None
    gdi = ctypes.windll.gdi32
    info = BITMAP()
    gdi.GetObjectW(hbm, ctypes.sizeof(info), ctypes.byref(info))
    w, h = info.w, info.h
    header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0)  # top-down BGRA keeps transparency
    pixels = ctypes.create_string_buffer(w * h * 4)
    dc = ctypes.windll.user32.GetDC(None)
    gdi.GetDIBits(dc, hbm, 0, h, pixels, ctypes.byref(header), 0)
    ctypes.windll.user32.ReleaseDC(None, dc)
    gdi.DeleteObject(hbm)
    return QImage(pixels.raw, w, h, w * 4, QImage.Format_ARGB32).copy()  # shell icons use straight alpha


ICONS = {}


def icon_for(aumid):
    if aumid not in ICONS:
        ICONS[aumid] = shell_icon(aumid) if aumid else None
    return ICONS[aumid]


def remove_original(nid):
    """Windows clears a toast from Action Center once it's clicked; do the same."""
    if nid is not None:
        from winrt.windows.ui.notifications.management import UserNotificationListener
        try:
            UserNotificationListener.current.remove_notification(nid)
        except OSError:
            pass  # already gone


def open_app(aumid):
    """Launch or bring up the app a notification came from."""
    # Only ids Windows can resolve (icon_for found them), so ShellExecute never shows a "can't find" dialog.
    if aumid and icon_for(aumid) is not None:
        os.startfile("shell:AppsFolder\\" + aumid)


# --- Now playing --------------------------------------------------------------------------------
# Any player that shows up in Windows' volume flyout: Spotify, browsers (YouTube, Kick...), Apple Music, VLC...
GLYPH = {"prev": "", "play": "", "pause": "", "next": "", "shuffle": "",
         "repeat": "", "repeat_one": ""}


def icon_font():
    families = QFontDatabase.families()
    return next((f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if f in families), "Segoe UI Symbol")


def trim_frame(img):
    """Cut the transparent frame some players (Spotify) put around cover art."""
    img = img.convertToFormat(QImage.Format_ARGB32)
    a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)[:, :img.width()]
    solid = a[..., 3] > 200
    rows, cols = np.where(solid.mean(1) > 0.5)[0], np.where(solid.mean(0) > 0.5)[0]
    if len(rows) < 8 or len(cols) < 8:
        return img
    return img.copy(QRect(cols[0], rows[0], cols[-1] - cols[0] + 1, rows[-1] - rows[0] + 1))


def palette(img):
    """Colours of a cover (or app icon): dominant, a second hue for gradients, the most vibrant, a dark one."""
    if img is None or img.isNull():
        return None
    small = img.scaled(40, 40, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_ARGB32)
    raw = np.frombuffer(small.constBits(), np.uint8).reshape(40, small.bytesPerLine() // 4, 4)[:, :40].reshape(-1, 4)
    raw = raw[raw[:, 3] > 128]  # ignore transparent corners of icons
    if len(raw) < 20:
        return None
    rgb = raw[:, 2::-1] / 255.0
    hi, lo = rgb.max(1), rgb.min(1)
    val, sat = hi, np.where(hi > 0, (hi - lo) / np.maximum(hi, 1e-6), 0)
    hue = np.array([colorsys.rgb_to_hsv(*p)[0] for p in rgb])
    key = (hue * 12).astype(int) % 12 * 9 + np.minimum(2, (sat * 3).astype(int)) * 3 + np.minimum(2, (val * 3).astype(int))
    buckets = []
    for k in np.unique(key):
        members = rgb[key == k]
        mean = members.mean(0)
        buckets.append((len(members) / len(rgb), mean, colorsys.rgb_to_hsv(*mean)))

    def best(score, among=buckets):
        return max(among, key=lambda b: score(b[0], b[2]))
    dominant = best(lambda share, hsv: share)
    vibrant = best(lambda share, hsv: share ** 0.5 * hsv[1] ** 1.5 * (1 - abs(hsv[2] - 0.75)))
    dark = best(lambda share, hsv: share ** 0.5 * (1 - hsv[2]) * (0.3 + hsv[1]))

    def hue_gap(a, b):
        d = abs(a[2][0] - b[2][0]) % 1
        return min(d, 1 - d)
    others = [b for b in buckets if hue_gap(b, dominant) > 0.1 and b[2][1] > 0.2 and b[0] > 0.03]
    second = best(lambda share, hsv: share * hsv[1], others) if others else vibrant
    as_hex = lambda b: QColor.fromRgbF(*b[1]).name()  # noqa: E731
    return {"dominant": as_hex(dominant), "second": as_hex(second), "vibrant": as_hex(vibrant), "dark": as_hex(dark)}


def media_theme(pal):
    """Banner/island colours that follow the song: tinted with the cover, rim and glow in its brightest colour."""
    if not pal:
        return {}
    dark = mix(QColor(pal["dominant"]), QColor(pal["dark"]), 0.6)
    vibrant = QColor(pal["vibrant"])
    if QColor(pal["vibrant"]).hsvSaturation() < 40:  # a grey cover: borrow a little life from the dominant colour
        vibrant = QColor(pal["dominant"]).lighter(130)
    light = mix(QColor("white"), vibrant, 0.18)
    return {"tint": mix(dark, QColor("black"), 0.25).name(), "tint_opacity": 58, "border_color": vibrant.lighter(140).name(),
            "border_opacity": 85, "accent": vibrant.name(), "title_color": "#ffffff", "text_color": light.name(),
            "app_color": mix(QColor("white"), vibrant, 0.35).name(), "glow": vibrant.name(), "glow2": pal["second"]}


def choose_session(sessions, current):
    """Which player to follow: one that's playing (Spotify first), else whatever Windows calls current."""
    playing = [s for s in sessions if s.get_playback_info().playback_status == 4]
    spotify = [s for s in playing if "spotify" in s.source_app_user_model_id.lower()]
    ids = lambda s: s.source_app_user_model_id  # noqa: E731
    if spotify:
        return spotify[0]
    if current and any(ids(s) == ids(current) for s in playing):
        return current
    return playing[0] if playing else current or (sessions[0] if sessions else None)


def media_app(source):
    """Best guess at the Start-menu app behind a media source ("Spotify.exe", "chrome.exe" or a Store app id)."""
    if "!" in source:
        return source, START_NAMES.get(source, source.split("!")[-1])
    stem = Path(source).stem.lower()
    exact = [a for a in START_NAMES if a.lower() == stem or Path(a).stem.lower() == stem]
    loose = [a for a, n in START_NAMES.items() if stem in a.lower() or stem in n.lower().replace(" ", "")]
    aumid = (exact or loose or [""])[0]
    return aumid, START_NAMES.get(aumid) or stem.capitalize()


class Media:
    """Background watcher for what's playing. The main thread reads .state (a fresh dict on every change)
    and sends commands with .send("toggle" | "next" | "prev" | "shuffle" | "repeat" | ("seek", seconds))."""

    def __init__(self):
        self.state, self.commands, self.running = None, queue.Queue(), False

    def start(self):
        if not self.running:
            self.running = True
            threading.Thread(target=lambda: asyncio.run(self.loop()), daemon=True).start()

    def send(self, *command):
        self.commands.put(command)

    @staticmethod
    def position(state, now=None):
        """Seconds into the track: players only report now and then, so count on from their last report."""
        if not state or not state["duration"]:
            return 0.0
        pos = state["position"] + ((now or time.time()) - state["stamp"] if state["playing"] else 0)
        return max(0.0, min(state["duration"], pos))

    async def loop(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
        try:
            manager = await Manager.request_async()
        except Exception:
            logging.exception("now playing unavailable")
            return
        meta, key, cover, retries, tick = {}, None, b"", 0, 0
        previous, album_changed = b"", False
        while True:
            try:
                while not self.commands.empty():
                    await self.run(manager, self.commands.get_nowait())
                session = choose_session(list(manager.get_sessions()), manager.get_current_session())
                if session is None:
                    self.state = None
                else:
                    source = session.source_app_user_model_id
                    if tick % 2 == 0 or meta.get("source") != source:
                        props = await session.try_get_media_properties_async()
                        meta = {"source": source, "title": props.title or "", "artist": props.artist or "",
                                "album": props.album_title or ""}
                        new_key = (source, meta["title"], meta["artist"], meta["album"])
                        if new_key != key:
                            album_changed = key is None or new_key[0] != key[0] or new_key[3] != key[3]
                            previous, retries = cover, 0
                            key, cover = new_key, await read_stream(props.thumbnail)
                        elif retries < 10 and (not cover or (album_changed and cover == previous)):
                            retries += 1  # Spotify can send the new title a moment before the new cover
                            cover = await read_stream(props.thumbnail)
                    info, timeline = session.get_playback_info(), session.get_timeline_properties()
                    c = info.controls
                    duration = timeline.end_time.total_seconds() - timeline.start_time.total_seconds()
                    aumid, app = media_app(source)
                    self.state = {**meta, "aumid": aumid, "app": app, "key": key, "cover": cover,
                                  "playing": info.playback_status == 4, "paused": info.playback_status == 5,
                                  "position": timeline.position.total_seconds(),
                                  "stamp": timeline.last_updated_time.timestamp(),
                                  "duration": duration if duration > 0 else 0.0,  # live streams report none
                                  "shuffle": info.is_shuffle_active,
                                  "repeat": None if info.auto_repeat_mode is None else int(info.auto_repeat_mode),
                                  "can": {"toggle": c.is_play_pause_toggle_enabled or c.is_play_enabled or c.is_pause_enabled,
                                          "next": c.is_next_enabled, "prev": c.is_previous_enabled,
                                          "seek": c.is_playback_position_enabled and duration > 0,
                                          "shuffle": c.is_shuffle_enabled, "repeat": c.is_repeat_enabled}}
            except Exception:  # a player closing mid-read; never stop watching
                logging.exception("now playing: read failed")
                await asyncio.sleep(2)
            tick += 1
            await asyncio.sleep(0.5)

    async def run(self, manager, command):
        state = self.state
        if not state:
            return
        session = next((s for s in manager.get_sessions() if s.source_app_user_model_id == state["source"]), None)
        if session is None:
            return
        name, *args = command
        if name == "toggle":
            await session.try_toggle_play_pause_async()
        elif name == "next":
            await session.try_skip_next_async()
        elif name == "prev":
            await session.try_skip_previous_async()
        elif name == "seek":
            await session.try_change_playback_position_async(int(args[0] * 10_000_000))
        elif name == "shuffle":
            await session.try_change_shuffle_active_async(not session.get_playback_info().is_shuffle_active)
        elif name == "repeat":
            from winrt.windows.media import MediaPlaybackAutoRepeatMode
            now = session.get_playback_info().auto_repeat_mode
            following = {0: 2, 2: 1, 1: 0}[int(now) if now is not None else 0]  # off, all, one
            await session.try_change_auto_repeat_mode_async(MediaPlaybackAutoRepeatMode(following))


async def read_stream(reference):
    if reference is None:
        return b""
    from winrt.windows.storage.streams import Buffer, InputStreamOptions
    try:
        stream = await reference.open_read_async()
        buffer = Buffer(stream.size)
        await stream.read_async(buffer, stream.size, InputStreamOptions.READ_AHEAD)
        return bytes(buffer)
    except Exception:
        return b""


COVERS = {}


def cover_and_theme(state):
    """(cover QImage or None, theme dict) for a media state, cached per track. No cover (a live stream):
    the theme comes from the app's icon instead, so it still matches what's playing."""
    key = (state["key"], len(state["cover"]))  # the cover can arrive after the title
    if key not in COVERS:
        img = QImage.fromData(state["cover"]) if state["cover"] else QImage()
        img = trim_frame(img) if not img.isNull() else None
        pal = palette(img) or palette(icon_for(state["aumid"]) if state["aumid"] else None)
        if len(COVERS) > 30:
            COVERS.clear()
        COVERS[key] = (img, media_theme(pal))
    return COVERS[key]


def fmt_time(seconds):
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"


class AppIcon(QWidget):
    """The app's real icon, or its initial on a rounded square when Windows has none."""

    def __init__(self, aumid, app, accent, size):
        super().__init__()
        image = icon_for(aumid)
        self.pix = QPixmap.fromImage(image) if image is not None else None
        self.letter = next((ch for ch in app if ch.isalnum()), "?").upper()
        self.accent = QColor(accent)
        self.setFixedSize(size, size)

    def paint_icon(self, p, r):
        if self.pix:
            p.drawPixmap(r.toRect(), self.pix)
            return
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, self.accent.lighter(125))
        g.setColorAt(1, self.accent)
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawPath(rounded(r, r.width() * 0.225))  # iOS icon corner ratio
        p.setPen(QColor("black" if luminance(self.accent) > 0.45 else "white"))
        font = QFont("Segoe UI", 10, QFont.DemiBold)
        font.setPixelSize(max(1, round(r.width() * 0.5)))
        p.setFont(font)
        p.drawText(r, Qt.AlignCenter, self.letter)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.paint_icon(p, QRectF(self.rect()))


class Avatar(AppIcon):
    """iOS communication style: the sender's picture or site icon, with the app's icon as a small badge."""

    def __init__(self, item, accent, size):
        super().__init__(item["aumid"], item["app"], accent, size)
        picture = QImage(item["image"]) if item["image"] else QImage()
        self.picture = QPixmap.fromImage(picture) if not picture.isNull() else None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r = QRectF(self.rect())
        if not self.picture:
            self.paint_icon(p, r)
            return
        p.save()
        p.setClipPath(rounded(r, r.width() * 0.225))
        p.drawPixmap(r, self.picture, QRectF(self.picture.rect()))
        p.restore()
        badge = QRectF(r.right() - r.width() * 0.45, r.bottom() - r.height() * 0.45, r.width() * 0.45, r.height() * 0.45)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 230))
        p.drawPath(rounded(badge.adjusted(-1.5, -1.5, 1.5, 1.5), badge.width() * 0.3))
        self.paint_icon(p, badge)


class Glass(QWidget):
    def __init__(self, cfg, item, parent=None):
        flags = Qt.Widget if parent else Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus
        super().__init__(parent, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.theme = item["theme"]  # media banners take their colours from the song's cover
        cfg = {**cfg, **self.theme}
        self.cfg, self.item, self.aumid = cfg, item, item["aumid"]
        self.bg = self.glass = None
        self.scrim, self.anims = (QColor("black"), 0), {}
        self.hovered = self.pressed = self.closing = self.see_through = False
        self.armed = True
        self.rest_since = None  # when the mouse settled on the card
        self.light = 120.0  # direction the light comes from, degrees counter-clockwise from 3 o'clock
        self.on_close = self.action = self.on_button = None  # action: what a click does (None: open the original)
        self.menu_items = []  # (text, callback) for the right-click menu
        self.nid, self.launch = item["nid"], item["launch"]  # the original toast, for clicking through to it
        self.sticky = item["scenario"] in STICKY
        self.screen_, self.live, self.frames, self.fingerprint = None, False, 0, None
        self.shield = cfg["click_shield"] and parent is None  # the settings preview always takes the mouse
        self.timer = QTimer(self, singleShot=True)  # auto-dismiss, paused while hovered
        self.ticker = QTimer(self, interval=33, timeout=self.tick)  # mouse, light and live glass, ~30 times a second
        if parent is None and cfg["live_glass"]:
            GpuDot(self)
        texts = item["texts"] or [item["app"]]
        self.setAccessibleName(f"Notification from {item['app']}: " + ". ".join(texts))
        self.setCursor(Qt.PointingHandCursor)

        p, s = cfg["padding"], SHADOW
        row = QHBoxLayout(self)
        row.setContentsMargins(s + p, s + p, s + p - 4, s + p)
        row.setSpacing(12)
        row.addWidget(Avatar(item, cfg["accent"], round(cfg["title_size"] * 3.5)), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        top = " · ".join(part for part in (item["app"] if cfg["show_app_name"] else "", item["subtitle"]) if part)
        head = QHBoxLayout()
        head.setSpacing(8)
        if top:  # "now" and the close button sit on the first line, like iOS
            head.addWidget(self.label(clip_text(top, 60), "app"), 1)
            col.addLayout(head)
            col.addWidget(self.label(clip_text(texts[0], 90), "title"))
        else:
            head.addWidget(self.label(clip_text(texts[0], 90), "title"), 1)
        if item["count"] > 1:  # several messages from the same chat share one banner
            more = self.label(f"{item['count']} new", "app")
            more.setStyleSheet(more.styleSheet() + " background: rgba(255,255,255,40); border-radius: 8px; padding: 0 6px;")
            head.addWidget(more, 0, Qt.AlignTop)
        self.time = self.label("now", "app")
        self.close = QToolButton(text="✕", cursor=Qt.PointingHandCursor, clicked=self.dismiss_now)
        self.close.setAccessibleName("Dismiss notification")
        self.close.setStyleSheet(f"QToolButton {{ color: {cfg['app_color']}; background: rgba(255,255,255,30); border: none;"
                                 " border-radius: 10px; font-size: 8pt; min-width: 20px; max-width: 20px;"
                                 " min-height: 20px; max-height: 20px; } QToolButton:hover { background: rgba(255,255,255,70); }")
        self.close.hide()  # swaps in for "now" while hovered
        head.addWidget(self.time, 0, Qt.AlignTop)
        head.addWidget(self.close, 0, Qt.AlignTop)
        if not top:
            col.addLayout(head)
        for text in texts[1:4]:  # long messages are cut, like iOS: the full text is in the history panel
            col.addWidget(self.label(clip_text(text, 220), "text"))
        if item["progress"]:
            self.progress = ProgressLine(item["progress"], cfg)
            col.addWidget(self.progress)
        if item["hero"]:
            picture = Picture(item["hero"], cfg["width"] - 2 * p - round(cfg["title_size"] * 3.5) - 12)
            if picture.ok:
                col.addWidget(picture)
        buttons = [a for a in item["actions"] if can_run(item, a)]
        if buttons:
            line = QHBoxLayout()
            line.setContentsMargins(0, 6, 0, 0)
            line.setSpacing(6)
            for action in buttons:
                media = action["kind"] == "media"
                b = QPushButton(GLYPH[action["label"]] if media else clip_text(action["label"], 24), cursor=Qt.PointingHandCursor)
                b.setAccessibleName(action["args"] if media else action["label"])
                font = f"'{icon_font()}'; font-size: 12pt" if media else f"'{cfg['font']}'; font-size: {cfg['text_size']}pt"
                b.setStyleSheet(f"QPushButton {{ color: {cfg['title_color']}; background: rgba(255,255,255,38);"
                                " border: 1px solid rgba(255,255,255,70); border-radius: 12px;"
                                f" padding: {'4px 10px' if media else '4px 12px'}; font-family: {font}; }}"
                                " QPushButton:hover { background: rgba(255,255,255,75); }"
                                " QPushButton:pressed { background: rgba(255,255,255,20); }")
                b.clicked.connect(lambda _=False, a=action, b=b: self.on_button and self.on_button(self, a, b))
                line.addWidget(b)
            line.addStretch()
            col.addLayout(line)
        row.addLayout(col, 1)
        self.setFixedWidth(cfg["width"] + 2 * s)
        self.adjustSize()

    def label(self, text, kind):
        c = self.cfg
        label = QLabel(text)
        label.setWordWrap(kind != "app")
        label.setTextFormat(Qt.PlainText)  # notification text is never interpreted as HTML
        weight = 600 if kind == "title" else 400
        # font in the label's own stylesheet so the settings window theme can't override it
        label.setStyleSheet(f"color: {c[kind + '_color']}; background: transparent; font-family: '{c['font']}';"
                            f" font-size: {c[kind + '_size']}pt; font-weight: {weight};")
        return label

    def set_backdrop(self, pix):
        """pix: blurred background behind the card, with LENS px extra on every side."""
        if pix is None:
            return
        self.bg = pix
        w, h = self.card_size()
        self.glass = QPixmap.fromImage(refract(pix, w, h, self.cfg))
        if self.cfg["auto_contrast"]:
            self.scrim = scrim_for(average(pix), self.cfg)
        self.update()

    def make_private(self):
        """Leave this banner out of screenshots and screen shares (WDA_EXCLUDEFROMCAPTURE). True if Windows agreed."""
        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(int(self.winId()), 0x11))

    def set_click_through(self, on):
        hwnd = int(self.winId())
        ex = ctypes.windll.user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        ctypes.windll.user32.SetWindowLongW(hwnd, -20, ex | 0x20 if on else ex & ~0x20)  # WS_EX_TRANSPARENT

    def showEvent(self, event):
        if self.shield:
            self.armed = False
            self.set_click_through(True)
        self.ticker.start()
        super().showEvent(event)

    def card_size(self):
        return self.width() - 2 * SHADOW, self.height() - 2 * SHADOW

    def move_to(self, x, y, screen, blurred, enter=False):
        """Place the card's top-left at x, y (screen coordinates). blurred: monitor snapshot, unused with live glass."""
        g, s = screen.geometry(), SHADOW
        w, h = self.card_size()
        self.screen_ = screen
        if self.live:
            self.set_backdrop(region_backdrop(screen, x, y, w, h, self.cfg["blur"])[0])
        elif blurred is not None:  # blurred is padded by LENS, so the padded crop starts right at the card's own offset
            k = blurred.width() / (g.width() + 2 * LENS)
            self.set_backdrop(blurred.copy(QRect(round((x - g.x()) * k), round((y - g.y()) * k),
                                                 round((w + 2 * LENS) * k), round((h + 2 * LENS) * k))))
        target = QPoint(x - s, y - s)
        if reduced_motion():
            self.move(target)
            self.setWindowOpacity(1)
        elif enter:  # drops in on a real damped spring, like an iOS banner
            self.move(target + QPoint(0, -40 if self.cfg["position"].startswith("top") else 40))
            self.setWindowOpacity(0)
            self.animate(b"windowOpacity", 1, 180)
            self.animate(b"pos", target, spring=True)
        elif self.pos() != target:
            self.animate(b"pos", target, spring=True, stiffness=400, damping=30)  # quickLiquid's "snappy"

    def animate(self, prop, end, ms=200, curve=QEasingCurve.OutCubic, done=None, spring=False, stiffness=250, damping=15):
        if prop in self.anims:
            self.anims[prop].stop()
        a = QPropertyAnimation(self, prop, self)
        a.setEndValue(end)
        if spring:
            start = self.pos()
            points, settle = spring_curve(stiffness, damping)
            a.setDuration(round(settle * 1000))
            for i, t in enumerate(points):
                a.setKeyValueAt(i / (len(points) - 1), QPoint(round(start.x() + (end.x() - start.x()) * t),
                                                               round(start.y() + (end.y() - start.y()) * t)))
        else:
            a.setDuration(ms)
            a.setEasingCurve(curve)
        if done:
            a.finished.connect(done)
        self.anims[prop] = a
        a.start()

    def fade_out(self, done):
        self.closing = True
        self.ticker.stop()
        if reduced_motion():
            done()
            return
        away = QPoint(0, -24 if self.cfg["position"].startswith("top") else 24)
        self.animate(b"pos", self.pos() + away, 200, QEasingCurve.InCubic)
        self.animate(b"windowOpacity", 0, 200, QEasingCurve.InCubic, done)  # exits faster than it enters

    def tick(self):
        if self.closing or not self.isVisible():
            return
        mouse = QCursor.pos()
        w, h = self.card_size()
        corner = self.mapToGlobal(QPoint(SHADOW, SHADOW))
        inside = QRect(corner.x(), corner.y(), w, h).contains(mouse)
        pressed = mouse_down()
        now = time.monotonic()
        if not inside or pressed:
            self.rest_since = now if inside else None  # a drag that ends here starts the rest timer at release
        elif self.rest_since is None:
            self.rest_since = now
        rested = (now - self.rest_since) * 1000 if self.rest_since is not None else 0
        armed, hovered, see_through = pointer_state(self.shield, inside, pressed, rested, self.cfg["arm_ms"])
        if armed != self.armed and self.shield:
            self.armed = armed
            self.set_click_through(not armed)
        if hovered != self.hovered:
            self.set_hover(hovered)
        if see_through != self.see_through:
            self.see_through = see_through  # fade back while you work under it, so it never hides what you're doing
            opacity = 0.4 if see_through else 1.0
            if reduced_motion():
                self.setWindowOpacity(opacity)
            else:
                self.animate(b"windowOpacity", opacity, 140)
        if self.cfg["light_follow"] and not reduced_motion():
            self.follow_light(mouse)
        self.frames += 1
        if self.theme and not reduced_motion():
            self.update()  # the cover's colours drift inside the glass
        if self.live and self.screen_ and self.frames % 6 == 0 and not self.moving():  # live glass, ~5 times a second
            fresh, self.fingerprint = region_backdrop(self.screen_, corner.x(), corner.y(), w, h, self.cfg["blur"],
                                                      self.fingerprint)
            if fresh is not None:
                self.set_backdrop(fresh)

    def moving(self):
        a = self.anims.get(b"pos")
        return a is not None and a.state() == QPropertyAnimation.Running

    def follow_light(self, mouse):
        center = self.mapToGlobal(self.rect().center())
        target = math.degrees(math.atan2(center.y() - mouse.y(), mouse.x() - center.x()))
        turn = (target - self.light + 180) % 360 - 180
        if abs(turn) > 0.5:
            self.light += turn * 0.15  # eased, so the highlight glides instead of snapping
            self.update()

    def set_hover(self, on):
        self.hovered = on
        if on:
            self.timer.stop()  # stays while you're looking at it
        else:
            self.pressed = False
            if self.timer.interval() and not self.sticky:
                self.timer.start()
        self.time.setVisible(not on)
        self.close.setVisible(on)
        self.update()

    def dismiss_now(self):
        if self.on_close:
            self.on_close(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.pressed = True
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        self.pressed = False
        self.update()
        if self.on_close and self.rect().contains(event.position().toPoint()):
            if self.action:
                self.action()
            elif self.cfg["click_opens"]:
                item = self.item
                in_background(lambda: (activate(item["aumid"], item["launch"]), remove_original(item["nid"])))
            self.on_close(self)

    def contextMenuEvent(self, event):
        if not self.menu_items:
            return
        menu = QMenu(self)
        menu.setStyleSheet(STYLE.replace("#root *", "QMenu"))
        for text, fn in self.menu_items:
            menu.addAction(QAction(text, menu, triggered=fn))
        self.timer.stop()
        menu.exec(event.globalPos())

    def paintEvent(self, _):
        c, s = self.cfg, SHADOW
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        card = QRectF(self.rect()).adjusted(s, s, -s, -s)
        r = min(c["corner_radius"], card.height() / 2)
        p.setPen(Qt.NoPen)  # wide, soft shadow: the glass floats above the desktop
        for i in range(s, 0, -2):
            p.setBrush(QColor(0, 0, 0, 6))
            p.drawRoundedRect(card.adjusted(-i, -i + 8, i, i + 8), r + i, r + i)
        if self.glass:
            p.save()
            p.setClipPath(rounded(card, r))
            p.drawPixmap(card, self.glass, QRectF(self.glass.rect()))
            p.restore()
        paint_flow(p, card, r, self.theme, self.frames * 0.033)
        paint_layers(p, card, r, c, self.light, self.scrim, 0.06 if self.pressed else 0.03 if self.hovered else 0)


class ProgressLine(QWidget):
    """A toast's progress bar: downloads, copies, installs."""

    def __init__(self, progress, cfg):
        super().__init__()
        self.progress, self.cfg, self.phase = progress, cfg, 0.0
        self.setFixedHeight(30 if progress["title"] or progress["status"] or progress["label"] else 12)
        if progress["value"] is None:  # no value: a sliding stripe, like Windows
            QTimer(self, interval=33, timeout=self.step).start()

    def step(self):
        self.phase = (self.phase + 0.02) % 1.3
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c, pr = self.cfg, self.progress
        bar = QRectF(0, 4, self.width(), 5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 60))
        p.drawRoundedRect(bar, 2.5, 2.5)
        p.setBrush(QColor(c.get("glow", c["accent"])).lighter(120))
        if pr["value"] is None:
            x = (self.phase - 0.3) * bar.width()
            p.drawRoundedRect(QRectF(max(0, x), bar.top(), min(bar.width() * 0.3, bar.right() - max(0, x)), bar.height()), 2.5, 2.5)
        else:
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), bar.width() * pr["value"], bar.height()), 2.5, 2.5)
        if self.height() > 12:
            font = QFont(c["font"])
            font.setPointSizeF(max(7.0, c["text_size"] - 1))
            p.setFont(font)
            p.setPen(QColor(c["app_color"]))
            left = " · ".join(v for v in (pr["title"], pr["status"]) if v)
            p.drawText(QRectF(0, 12, self.width() * 0.7, 18), Qt.AlignLeft | Qt.AlignVCenter,
                       QFontMetrics(font).elidedText(left, Qt.ElideRight, round(self.width() * 0.7)))
            p.drawText(QRectF(self.width() * 0.7, 12, self.width() * 0.3, 18), Qt.AlignRight | Qt.AlignVCenter, pr["label"])


class Picture(QWidget):
    """A picture inside a message (Windows "hero" or inline image), rounded, at most 160 px tall."""

    def __init__(self, path, width):
        super().__init__()
        img = QImage(path)
        self.ok = not img.isNull() and width > 40
        if self.ok:
            self.pix = QPixmap.fromImage(img.scaledToWidth(width, Qt.SmoothTransformation))
            self.setFixedSize(width, min(160, self.pix.height()))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r = QRectF(self.rect())
        p.setClipPath(rounded(r, 12))
        p.drawPixmap(r, self.pix, QRectF(0, (self.pix.height() - r.height()) / 2, r.width(), r.height()))


def paint_layers(p, card, r, c, light, scrim=(QColor("black"), 0), boost=0.0):
    """Everything on top of the bent backdrop: tint, readability scrim, sheen, light-catching rim, bevel."""
    shine = c["shine"] / 100
    path = rounded(card, r)
    p.save()
    p.setClipPath(path)
    tint = QColor(c["tint"])
    tint.setAlphaF(min(1, c["tint_opacity"] / 100 + boost))
    p.fillPath(path, tint)
    color, amount = scrim
    if amount:
        color = QColor(color)
        color.setAlphaF(amount)
        p.fillPath(path, color)
    angle = math.radians(light)  # soft sheen where the light enters the glass
    lx = card.center().x() + math.cos(angle) * card.width() / 2
    ly = card.center().y() - math.sin(angle) * card.height() / 2
    sheen = QRadialGradient(lx, ly, card.width() * 0.55)
    sheen.setColorAt(0, QColor(255, 255, 255, round(110 * shine)))
    sheen.setColorAt(1, QColor(255, 255, 255, 0))
    p.fillPath(path, sheen)
    p.restore()
    if c["border_width"]:  # rim catches the light on the lit side and, weaker, on the far side
        bright, far, dim = QColor(c["border_color"]), QColor(c["border_color"]), QColor(c["border_color"])
        bright.setAlphaF(c["border_opacity"] / 100)
        far.setAlphaF(c["border_opacity"] / 160)
        dim.setAlphaF(c["border_opacity"] / 700)
        rim = QConicalGradient(card.center(), light)
        for at, color in [(0, bright), (0.13, dim), (0.37, dim), (0.5, far), (0.63, dim), (0.87, dim), (1, bright)]:
            rim.setColorAt(at, color)
        p.setPen(QPen(QBrush(rim), c["border_width"]))
        p.setBrush(Qt.NoBrush)
        p.drawPath(rounded(card.adjusted(0.5, 0.5, -0.5, -0.5), r))
    bevel = QLinearGradient(0, card.top(), 0, card.bottom())  # light inner top edge, faint dark bottom: thickness
    bevel.setColorAt(0, QColor(255, 255, 255, round(170 * shine)))
    bevel.setColorAt(0.3, QColor(255, 255, 255, 0))
    bevel.setColorAt(0.75, QColor(0, 0, 0, 0))
    bevel.setColorAt(1, QColor(0, 0, 0, 45))
    p.setPen(QPen(QBrush(bevel), 1.2))
    p.setBrush(Qt.NoBrush)
    p.drawPath(rounded(card.adjusted(1.6, 1.6, -1.6, -1.6), max(0.0, r - 1.6)))


def paint_flow(p, card, r, theme, phase, strength=1.0):
    """Two slow, drifting blobs of the cover's colours inside the glass: the "alive" look of a Live Activity."""
    if not theme.get("glow"):
        return
    p.save()
    p.setClipPath(rounded(card, r))
    for color, speed, offset in ((theme["glow"], 0.35, 0.0), (theme.get("glow2") or theme["glow"], 0.27, 2.1)):
        c = QColor(color)
        x = card.center().x() + math.cos(phase * speed + offset) * card.width() * 0.32
        y = card.center().y() + math.sin(phase * speed * 1.3 + offset) * card.height() * 0.35
        g = QRadialGradient(x, y, max(card.width(), card.height()) * 0.55)
        c.setAlphaF(0.42 * strength)
        g.setColorAt(0, c)
        c.setAlphaF(0)
        g.setColorAt(1, c)
        p.fillRect(card, g)
    p.restore()


def paint_glow(p, card, r, color, alpha):
    """Coloured halo around a playing island."""
    if not color or alpha <= 0:
        return
    c = QColor(color)
    p.save()
    p.setPen(Qt.NoPen)
    for i in range(20, 0, -2):
        c.setAlphaF(alpha * 0.06 * (1 - i / 22))
        p.setBrush(c)
        p.drawRoundedRect(card.adjusted(-i, -i + 4, i, i + 4), r + i, r + i)
    p.restore()


class Island(QWidget):
    """Dynamic Island: a glass pill at the top (or bottom) of a monitor that follows whatever is playing.
    Small while you work, expands when you rest the mouse on it or the song changes."""
    COMPACT, EXPANDED, PAD = (250.0, 40.0), (440.0, 168.0), 34

    def __init__(self, cfg, media, open_settings=None):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.cfg, self.media, self.open_settings = cfg, media, open_settings
        self.setFixedSize(round(self.EXPANDED[0]) + 2 * self.PAD, round(self.EXPANDED[1]) + 2 * self.PAD)
        self.w, self.h, self.vw, self.vh, self.alpha = self.COMPACT[0] * 0.4, self.COMPACT[1] * 0.7, 0.0, 0.0, 0.0
        self.state, self.key, self.cover, self.theme, self.last_playing = None, None, None, {}, 0.0
        self.armed, self.hovered, self.rest_since, self.peek_until, self.phase = False, False, None, 0.0, 0.0
        self.bg, self.fingerprint, self.glass, self.private, self.frames = None, None, None, False, 0
        self.seeking, self.rects, self.screen_, self.icons = None, {}, None, {}
        self.font_icons = icon_font()
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Now playing")
        if cfg["live_glass"]:
            GpuDot(self)
        self.timer = QTimer(self, interval=33, timeout=self.tick)
        self.timer.start()

    # --- placement and state
    def pill(self):
        top = self.cfg["island_position"] == "top"
        x = (self.width() - self.w) / 2
        y = self.PAD if top else self.height() - self.PAD - self.h
        return QRectF(x, y, self.w, self.h)

    def place(self):
        screen = pick_screen(self.cfg, "island_monitor")
        g = screen.availableGeometry()
        y = g.top() + 8 - self.PAD if self.cfg["island_position"] == "top" else g.bottom() + 1 - 8 - self.height() + self.PAD
        self.move(g.center().x() - self.width() // 2, y)
        if screen is not self.screen_:
            self.screen_, self.bg, self.fingerprint = screen, None, None

    def wanted(self, state, now):
        if not (self.cfg["island"] and state and (state["title"] or state["artist"])):
            return False
        if self.cfg["hold_fullscreen"] and busy_screen():
            return False
        if state["playing"]:
            self.last_playing = now
            return True
        return self.cfg["island_paused"] and now - self.last_playing < 300  # paused: stay a while, then step aside

    def tick(self):
        now, dt = time.time(), 0.033
        state = self.media.state
        visible = self.wanted(state, now)
        if state and state["key"] != self.key:  # new song
            peek = self.key is not None and self.cfg["island_peek"] and visible
            self.key = state["key"]
            if peek:
                self.peek_until = now + 3.5
        if state:
            self.cover, theme = cover_and_theme(state)
            self.theme = theme if self.cfg["media_theme"] else {}
        self.state = state or self.state
        if visible and not self.isVisible():
            self.place()
            self.show()
            if self.cfg["live_glass"]:
                self.private = bool(ctypes.windll.user32.SetWindowDisplayAffinity(int(self.winId()), 0x11))
            self.set_click_through(True)
        if not self.isVisible():
            return
        if self.frames % 30 == 0:
            self.place()  # follows monitor changes from the settings

        # mouse: same rules as banners (rest on it before it reacts), then expand
        mouse = QCursor.pos()
        pill = self.pill().translated(self.pos())
        inside = pill.contains(QPointF(mouse))
        pressed = mouse_down() and self.seeking is None
        mono = time.monotonic()
        if not inside or pressed:
            self.rest_since = mono if inside else None
        elif self.rest_since is None:
            self.rest_since = mono
        rested = (mono - self.rest_since) * 1000 if self.rest_since is not None else 0
        armed, hovered, _ = pointer_state(True, inside, pressed, rested, self.cfg["arm_ms"])
        armed = armed or self.seeking is not None
        if armed != self.armed:
            self.armed = armed
            self.set_click_through(not armed)
        self.hovered = hovered or self.seeking is not None

        expanded = visible and (self.hovered or now < self.peek_until)
        target = self.EXPANDED if expanded else self.COMPACT if visible else (self.COMPACT[0] * 0.4, self.COMPACT[1] * 0.7)
        if reduced_motion():
            self.w, self.h = target
        else:  # quickLiquid's spring: overshoots a little, then settles, like the island on an iPhone
            for attr, vel, goal in (("w", "vw", target[0]), ("h", "vh", target[1])):
                x, v = getattr(self, attr), getattr(self, vel)
                for _ in range(2):  # two half-steps per frame keep the spring stable
                    a = -300 * (x - goal) - 22 * v
                    v += a * dt / 2
                    x += v * dt / 2
                setattr(self, attr, x)
                setattr(self, vel, v)
        self.alpha += ((1.0 if visible else 0.0) - self.alpha) * (1 if reduced_motion() else 0.22)
        if not visible and self.alpha < 0.02:
            self.hide()
            self.bg = self.glass = None
            return
        self.phase += dt
        self.frames += 1
        settled = abs(self.vw) + abs(self.vh) < 4
        if self.bg is None or (self.private and settled and self.frames % 8 == 0):
            self.refresh_backdrop()
        if settled and self.bg is not None and (self.glass is None or self.glass[0] != (round(self.w), round(self.h))):
            self.glass = ((round(self.w), round(self.h)), self.bent())
        self.update()

    def set_click_through(self, on):
        hwnd = int(self.winId())
        ex = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
        ctypes.windll.user32.SetWindowLongW(hwnd, -20, ex | 0x20 if on else ex & ~0x20)

    def refresh_backdrop(self):
        if self.screen_ is None:
            return
        if not self.private and self.bg is not None:
            return  # captures would include the island itself: keep the first one
        area = QRect(self.x() + self.PAD, self.y() + self.PAD, round(self.EXPANDED[0]), round(self.EXPANDED[1]))
        fresh, self.fingerprint = region_backdrop(self.screen_, area.x(), area.y(), area.width(), area.height(),
                                                  self.cfg["blur"], self.fingerprint)
        if fresh is not None:
            self.bg, self.glass = fresh, None

    def crop(self, pill):
        """Blurred backdrop behind the pill (plus LENS px around it), from the backdrop of the whole island area."""
        k = self.bg.width() / (self.EXPANDED[0] + 2 * LENS)
        return self.bg.copy(QRect(round((pill.x() - self.PAD) * k), round((pill.y() - self.PAD) * k),
                                  round((pill.width() + 2 * LENS) * k), round((pill.height() + 2 * LENS) * k)))

    def bent(self):
        pill = self.pill()
        look = {**self.cfg, **self.theme, "corner_radius": min(pill.height() / 2, 38)}
        return QPixmap.fromImage(refract(self.crop(pill), pill.width(), pill.height(), look))

    # --- drawing
    def paintEvent(self, _):
        if self.state is None:
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        p.setOpacity(max(0.0, min(1.0, self.alpha)))
        pill = self.pill()
        r = min(pill.height() / 2, 38)
        look = {**self.cfg, **self.theme}
        playing = self.state["playing"]
        paint_glow(p, pill, r, self.theme.get("glow") if playing else None, 0.9 + 0.1 * math.sin(self.phase * 2))
        p.save()
        p.setClipPath(rounded(pill, r))
        if self.glass and self.glass[0] == (round(pill.width()), round(pill.height())):
            p.drawPixmap(pill, self.glass[1], QRectF(self.glass[1].rect()))
        elif self.bg is not None:  # moving: plain frosted glass, bent again once it settles
            crop = self.crop(pill)
            k = crop.width() / (pill.width() + 2 * LENS)
            p.drawPixmap(pill, crop, QRectF(LENS * k, LENS * k, pill.width() * k, pill.height() * k))
        p.restore()
        paint_flow(p, pill, r, self.theme, self.phase, 0.8 if playing else 0.4)
        paint_layers(p, pill, r, {**look, "tint_opacity": max(look["tint_opacity"], 45)}, 115, boost=0.03 if self.hovered else 0)
        t = max(0.0, min(1.0, (self.h - self.COMPACT[1]) / (self.EXPANDED[1] - self.COMPACT[1])))
        self.rects = {}
        p.save()
        p.setClipPath(rounded(pill, r))
        if t < 0.98:
            p.setOpacity(p.opacity() * (1 - t) ** 2)
            self.paint_compact(p, pill, look)
            p.setOpacity(max(0.0, min(1.0, self.alpha)))
        if t > 0.02:
            p.setOpacity(p.opacity() * t ** 2)
            self.paint_expanded(p, pill, look)
        p.restore()

    def app_icon(self):
        s = self.state
        if s["aumid"] not in self.icons:  # one per app, not one per frame
            self.icons[s["aumid"]] = AppIcon(s["aumid"], s["app"], T["primary_hover"], 10)
        return self.icons[s["aumid"]]

    def paint_cover(self, p, rect, radius):
        p.save()
        p.setClipPath(rounded(rect, radius))
        if self.cover is not None:
            p.drawImage(rect, self.cover)
        else:
            self.app_icon().paint_icon(p, rect)
        p.restore()

    def text(self, p, rect, text, size, color, weight=QFont.Normal, align=Qt.AlignLeft | Qt.AlignVCenter):
        font = QFont(self.cfg["font"], 10, weight)
        font.setPixelSize(round(size))
        p.setFont(font)
        p.setPen(QColor(color))
        p.drawText(rect, align, QFontMetrics(font).elidedText(text, Qt.ElideRight, round(rect.width())))

    def glyph(self, p, rect, name, size, color, key=None, enabled=True):
        font = QFont(self.font_icons)
        font.setPixelSize(round(size))
        p.setFont(font)
        c = QColor(color)
        c.setAlphaF(c.alphaF() * (1 if enabled else 0.35))
        p.setPen(c)
        p.drawText(rect, Qt.AlignCenter, GLYPH[name])
        if key and enabled:
            self.rects[key] = rect

    def paint_compact(self, p, pill, look):
        s = self.state
        art = QRectF(pill.left() + 7, pill.top() + 6, pill.height() - 12, pill.height() - 12)
        self.paint_cover(p, art, 7)
        bars = QRectF(pill.right() - 34, pill.top() + 11, 20, pill.height() - 22)
        self.text(p, QRectF(art.right() + 10, pill.top(), bars.left() - art.right() - 16, pill.height()),
                  s["title"] or s["app"], 13, look["title_color"], QFont.DemiBold)
        color = QColor(self.theme.get("glow", look["accent"]))
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        for i in range(4):  # a little equalizer while it plays (Windows doesn't share audio levels, so it dances)
            level = 0.25 + 0.75 * abs(math.sin(self.phase * (5.1 + i * 1.3) + i * 1.7)) if s["playing"] else 0.2
            h = bars.height() * level
            p.drawRoundedRect(QRectF(bars.left() + i * 5.5, bars.bottom() - h, 3.2, h), 1.6, 1.6)

    def paint_expanded(self, p, pill, look):
        s = self.state
        art = QRectF(pill.left() + 18, pill.top() + 18, 104, 104)
        self.paint_cover(p, art, 16)
        if self.cover is not None and s["aumid"] and icon_for(s["aumid"]) is not None:  # which app is playing
            badge = QRectF(art.right() - 28, art.bottom() - 28, 24, 24)
            self.app_icon().paint_icon(p, badge)
        self.rects["open"] = art
        x = art.right() + 16
        right = pill.right() - 18
        self.text(p, QRectF(x, pill.top() + 18, right - x, 22), s["title"] or s["app"], 16, look["title_color"], QFont.DemiBold)
        self.text(p, QRectF(x, pill.top() + 42, right - x, 18), s["artist"], 13, look["text_color"])
        self.text(p, QRectF(x, pill.top() + 61, right - x, 16), " · ".join(v for v in (s["album"], s["app"]) if v), 11,
                  look["app_color"])
        # progress, with the time counted on between the player's reports
        bar = QRectF(x, pill.top() + 88, right - x, 4)
        duration = s["duration"]
        pos = self.seeking * duration if self.seeking is not None else Media.position(s)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 60))
        p.drawRoundedRect(bar, 2, 2)
        if duration:
            done = QRectF(bar.left(), bar.top(), bar.width() * pos / duration, bar.height())
            p.setBrush(QColor(self.theme.get("glow", "#ffffff")).lighter(115))
            p.drawRoundedRect(done, 2, 2)
            p.setBrush(QColor("white"))
            p.drawEllipse(QPointF(done.right(), bar.center().y()), 5 if self.hovered else 0, 5 if self.hovered else 0)
            if s["can"]["seek"]:
                self.rects["seek"] = bar.adjusted(0, -8, 0, 8)
            self.text(p, QRectF(x, pill.top() + 95, 60, 16), fmt_time(pos), 10.5, look["app_color"])
            self.text(p, QRectF(right - 60, pill.top() + 95, 60, 16), "-" + fmt_time(duration - pos), 10.5, look["app_color"],
                      align=Qt.AlignRight | Qt.AlignVCenter)
        else:
            self.text(p, QRectF(x, pill.top() + 95, 120, 16), "LIVE" if s["playing"] else "", 10.5, look["app_color"], QFont.Bold)
        # controls
        cy, ink = pill.top() + 136, look["title_color"]
        mid = (x + right) / 2
        self.glyph(p, QRectF(mid - 22, cy - 22, 44, 44), "pause" if s["playing"] else "play", 24, ink, "toggle", s["can"]["toggle"])
        self.glyph(p, QRectF(mid - 74, cy - 18, 36, 36), "prev", 18, ink, "prev", s["can"]["prev"])
        self.glyph(p, QRectF(mid + 38, cy - 18, 36, 36), "next", 18, ink, "next", s["can"]["next"])
        if s["can"]["shuffle"] and s["shuffle"] is not None:
            self.glyph(p, QRectF(x - 6, cy - 16, 32, 32), "shuffle", 14,
                       self.theme.get("glow", "#ffffff") if s["shuffle"] else look["app_color"], "shuffle")
        if s["can"]["repeat"] and s["repeat"] is not None:
            self.glyph(p, QRectF(right - 26, cy - 16, 32, 32), "repeat_one" if s["repeat"] == 1 else "repeat", 14,
                       self.theme.get("glow", "#ffffff") if s["repeat"] else look["app_color"], "repeat")

    # --- mouse
    def hit(self, pos):
        return next((k for k, r in self.rects.items() if r.contains(pos)), None)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        if self.hit(event.position()) == "seek":
            self.seek_to(event.position())

    def mouseMoveEvent(self, event):
        if self.seeking is not None:
            self.seek_to(event.position())

    def seek_to(self, pos):
        bar = self.rects["seek"]
        self.seeking = max(0.0, min(1.0, (pos.x() - bar.left()) / bar.width()))
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or self.state is None:
            return
        if self.seeking is not None:
            self.media.send("seek", self.seeking * self.state["duration"])
            self.seeking = None
            return
        key = self.hit(event.position())
        if key in ("toggle", "next", "prev", "shuffle", "repeat"):
            self.media.send(key)
        elif self.pill().contains(event.position()) and self.state["aumid"]:
            open_app(self.state["aumid"])  # the cover, or anywhere else: bring the player up

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.setStyleSheet(STYLE.replace("#root *", "QMenu"))
        menu.addAction(QAction("Hide Dynamic Island", menu, triggered=self.turn_off))
        if self.open_settings:
            menu.addAction(QAction("Settings", menu, triggered=self.open_settings))
        menu.exec(event.globalPos())

    def turn_off(self):
        self.cfg["island"] = False
        save(self.cfg)


class Popups:
    def __init__(self, cfg):
        self.cfg, self.items, self.alive, self.blurred, self.screen = cfg, [], set(), None, None
        self.live = None  # can banners be left out of captures on this PC? (None until the first one is shown)
        self.waiting = []  # notifications held back while you're busy
        self.on_open = None  # called with the item when a banner is clicked through (removes it from history)
        self.menu_for = None  # item -> [(text, callback)] for a banner's right-click menu
        self.on_media = None  # called with "prev" / "toggle" / "next" from a song banner's buttons

    def request(self, item):
        """Show a notification now, or as soon as you're not busy."""
        self.waiting.append(item)
        self.flush()

    def holding(self):
        return (self.cfg["hold_fullscreen"] and busy_screen()) or (self.cfg["click_shield"] and mouse_down())

    def flush(self):
        if self.waiting and not self.holding():
            for item in self.waiting[-self.cfg["max_visible"]:]:
                self.show(item, action=lambda item=item: self.open(item))
            self.waiting.clear()

    def open(self, item):
        if self.cfg["click_opens"]:
            in_background(lambda: (activate(item["aumid"], item["launch"]), remove_original(item["nid"])))
            if self.on_open:
                self.on_open(item)

    def press(self, win, action, button=None):
        if action["kind"] == "media":  # player controls: the banner stays
            if self.on_media:
                self.on_media(action["args"])
            if action["args"] == "toggle" and button is not None:
                button.setText(GLYPH["play"] if button.text() == GLYPH["pause"] else GLYPH["pause"])
            win.timer.start() if win.timer.interval() and not win.hovered else None
            return
        item = win.item
        in_background(lambda: (run_action(item, action), remove_original(item["nid"])))
        if self.on_open:
            self.on_open(item)
        self.close(win)

    def same_thread(self, item):
        """A banner already showing this chat (same app and title), this tag, or the song banner."""
        for win in self.items:
            old = win.item
            if win.sticky or not item["aumid"] and not item["media"]:
                continue
            if (item["media"] and old["media"]) or (old["aumid"] == item["aumid"] and (
                    (item["tag"] and (old["tag"], old["group"]) == (item["tag"], item["group"]))
                    or (old["texts"][:1] == item["texts"][:1] and old["subtitle"] == item["subtitle"]))):
                return win
        return None

    def show(self, item, sound=True, action=None):
        old = self.same_thread(item)
        if old is not None:  # one banner per chat: "3 new" instead of three banners; progress updates in place
            if not item["progress"] and not item["media"]:
                item["count"] = old.item["count"] + 1
            sound = sound and not item["progress"]
        if sound:
            play(self.cfg["sound"])
        screen = pick_screen(self.cfg)
        live = self.cfg["live_glass"] and self.live is True
        # Without live glass, screenshots would include our own banners: take one only while none are on screen.
        # ponytail: snapshot glass shows the desktop as it was when the first banner of a burst appeared
        if not live and (not self.alive or screen is not self.screen or self.blurred is None):
            self.blurred = backdrop(screen, self.cfg["blur"])
        if screen is not self.screen and self.screen is not None:
            for old in list(self.items):  # monitor changed in settings: start the stack afresh there
                self.close(old)
        self.screen = screen
        win = Glass(self.cfg, item)
        win.action, win.live = action, live
        win.on_close, win.on_button = self.close, self.press
        if self.menu_for:
            win.menu_items = self.menu_for(item)
        if not win.sticky:  # calls, alarms and reminders stay until you deal with them, like in Windows
            win.timer.setInterval(self.cfg["duration_seconds"] * 1000)
        win.timer.timeout.connect(lambda: self.close(win))
        self.alive.add(win)
        if old is not None:
            self.items[self.items.index(old)] = win
            old.timer.stop()
            old.fade_out(lambda: (self.alive.discard(old), old.deleteLater()))
        else:
            self.items.insert(0, win)
        loose = [w for w in self.items if not w.sticky]
        for old in loose[max(1, self.cfg["max_visible"] - (len(self.items) - len(loose))):]:
            self.close(old)
        self.layout(new=None if old is not None else win)
        if old is not None:
            win.setWindowOpacity(1)
        win.show()
        if self.cfg["live_glass"]:
            private = win.make_private()
            if self.live is None:
                self.live = private
                logging.info("live glass %s", "on" if private else "unavailable, using snapshots")
            win.live = private and self.live
        if win.timer.interval():
            win.timer.start()
        return win

    def close(self, win):
        if win in self.items:
            self.items.remove(win)
            win.timer.stop()
            win.fade_out(lambda: (self.alive.discard(win), win.deleteLater()))
            self.layout()

    def screen_removed(self, screen):
        if screen is self.screen:  # its banners can't be moved or redrawn any more
            self.screen = self.blurred = None
            for win in list(self.items):
                self.items.remove(win)
                self.alive.discard(win)
                win.deleteLater()

    def layout(self, new=None):
        if self.screen is None:
            return
        g = self.screen.availableGeometry()
        work = (g.left(), g.top(), g.right() + 1, g.bottom() + 1)
        offset = 0
        for win in self.items:
            w, h = win.card_size()
            x, y = place(work, w, h, self.cfg["position"], self.cfg["margin"], offset)
            win.move_to(x, y, self.screen, self.blurred, enter=win is new)
            offset += h + self.cfg["gap"]


class Preview(QFrame):
    """Sample banner over a colourful wallpaper, so the glass has something to show through."""

    def __init__(self, cfg):
        super().__init__(objectName="preview")
        self.cfg, self.card, self.cache = cfg, None, {}
        self.sample_app = next((a for a in known_apps() if "slack" in a.lower()), "")  # real icon if Slack is installed
        self.setFixedHeight(230)
        self.setAccessibleName("Live preview of the notification banner. Move the mouse to see the light follow.")

    def wallpaper(self):
        key = (self.width(), self.height())
        if key not in self.cache:
            pix = QPixmap(self.size())
            p = QPainter(pix)
            p.setRenderHint(QPainter.Antialiasing)
            base = QLinearGradient(0, 0, self.width(), self.height())
            base.setColorAt(0, QColor("#1e1b4b"))
            base.setColorAt(1, QColor("#0c4a6e"))
            p.fillRect(pix.rect(), base)
            for fx, fy, fr, color in [(0.2, 0.3, 0.35, "#f472b6"), (0.55, 0.75, 0.3, "#22d3ee"),
                                      (0.8, 0.2, 0.28, "#a78bfa"), (0.4, 0.05, 0.2, "#fbbf24")]:
                cx, cy, rad = fx * self.width(), fy * self.height(), fr * self.width()
                blob = QRadialGradient(cx, cy, rad)
                blob.setColorAt(0, QColor(color))
                blob.setColorAt(1, QColor(0, 0, 0, 0))
                p.setPen(Qt.NoPen)
                p.setBrush(blob)
                p.drawEllipse(QPointF(cx, cy), rad, rad)
            p.setPen(QPen(QColor(255, 255, 255, 60), 3))  # stripes make the edge refraction visible
            for i in range(-self.height(), self.width(), 46):
                p.drawLine(i, self.height(), i + self.height(), 0)
            p.end()
            self.cache = {key: pix}
        return self.cache[key]

    def refresh(self):
        if self.card:
            self.card.deleteLater()
        self.card = Glass(self.cfg, note("Slack", ["Maya Chen", "Are we still on for the design review at 3?"],
                                         self.sample_app, subtitle="Design Team"), parent=self)
        x = max(SHADOW, (self.width() - self.card.width()) // 2)
        y = max(0, (self.height() - self.card.height()) // 2)
        self.card.move(x, y)
        s = SHADOW
        blurred = blur(self.wallpaper(), self.cfg["blur"])
        self.card.set_backdrop(blurred.copy(x + s - LENS, y + s - LENS,
                                            self.card.width() - 2 * s + 2 * LENS, self.card.height() - 2 * s + 2 * LENS))
        self.card.show()
        self.update()

    def resizeEvent(self, _):
        self.refresh()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setClipPath(rounded(QRectF(self.rect()), 10))
        p.drawPixmap(0, 0, self.wallpaper())
        p.setPen(QColor(255, 255, 255, 200))
        p.drawText(self.rect().adjusted(14, 10, -14, -10), Qt.AlignLeft | Qt.AlignTop, "Preview")


class Switch(QCheckBox):
    def __init__(self, name=""):
        super().__init__()
        self.setFixedSize(52, 30)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(name)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        track = QRectF(self.rect()).adjusted(3, 4, -3, -4)
        if self.hasFocus():
            p.setPen(QPen(QColor(T["focus"]), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 14, 14)
        on = self.isChecked()
        p.setPen(Qt.NoPen if on else QPen(QColor(T["muted"]), 1.5))
        p.setBrush(QColor(T["primary"] if on else T["input"]))
        p.drawRoundedRect(track, track.height() / 2, track.height() / 2)
        knob = track.height() - 8
        x = track.right() - knob - 4 if on else track.left() + 4
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("white" if on else T["muted"]))
        p.drawEllipse(QRectF(x, track.top() + 4, knob, knob))


SECTIONS = [
    ("Placement", [
        ("monitor", "Monitor", "monitor", "Where your notifications appear"),
        ("position", "Corner", ("combo", POSITIONS), "Which corner of that monitor"),
        ("width", "Banner width", ("spin", 200, 900), "In pixels"),
        ("margin", "Distance from edge", ("spin", 0, 300), "Space between the banner and the screen edge"),
        ("gap", "Gap between banners", ("spin", 0, 80), "Space between stacked banners"),
    ]),
    ("Focus", [
        ("click_shield", "Clicks pass through banners", "check",
         "A banner can't catch a click until you rest the mouse on it. Passing over it just fades it back"),
        ("arm_ms", "Rest time before a banner reacts", ("spin", 100, 2000), "In milliseconds"),
        ("hold_fullscreen", "Wait during full screen", "check",
         "Holds banners while a full-screen app, game or presentation is open, or the PC is locked"),
        ("focus_assist", "Follow Focus Assist", "check",
         "While Focus Assist is on, notifications go quietly to the history panel (Ctrl+Alt+N)"),
    ]),
    ("Glass", [
        ("material", "Material", "material", "Starting points from quickLiquid, from clear lensing to soft frost"),
        ("blur", "Blur", ("slider", 0, 80), "How frosted the glass looks"),
        ("tint", "Tint colour", "color", "Colour mixed into the glass"),
        ("tint_opacity", "Tint strength", ("slider", 0, 100), "How strongly the tint colours the glass"),
        ("shine", "Shine", ("slider", 0, 100), "Glossy light along the top edge"),
        ("corner_radius", "Corner roundness", ("slider", 0, 60), ""),
        ("border_color", "Rim colour", "color", "The light-catching edge"),
        ("border_opacity", "Rim strength", ("slider", 0, 100), ""),
        ("border_width", "Rim width", ("spin", 0, 8), ""),
        ("refraction", "Edge refraction", ("slider", 0, 100), "How much the edges bend what's behind, like thick glass"),
        ("chroma", "Rainbow edges", ("slider", 0, 100), "Colours split slightly where the glass bends, like a prism"),
        ("saturation", "Colour boost", ("slider", 100, 200), "How vivid the colours behind the glass look"),
        ("light_follow", "Light follows the mouse", "check", "The rim highlight turns toward your cursor"),
        ("auto_contrast", "Keep text readable", "check", "Darkens or lightens the glass when text would be hard to read"),
        ("live_glass", "Live glass", "check",
         "The glass updates as things move behind it. Banners are then also hidden from screenshots and screen sharing"),
    ]),
    ("Text", [
        ("font", "Font", "font", ""),
        ("padding", "Inner padding", ("spin", 0, 60), "Space between the edge and the text"),
        ("show_app_name", "Show app name", "check", "Badge and name of the app at the top"),
        ("accent", "Badge colour", "color", "Circle behind the app's initial"),
        ("app_color", "App name colour", "color", ""),
        ("app_size", "App name size", ("spin", 6, 40), ""),
        ("title_color", "Title colour", "color", ""),
        ("title_size", "Title size", ("spin", 6, 40), ""),
        ("text_color", "Message colour", "color", ""),
        ("text_size", "Message size", ("spin", 6, 40), ""),
    ]),
    ("Now playing", [
        ("island", "Dynamic Island", "check",
         "A glass pill that follows whatever is playing: Spotify, YouTube, any player in Windows' media controls"),
        ("island_monitor", "Island monitor", "monitor", ""),
        ("island_position", "Island position", ("combo", ["top", "bottom"]), "Centre of the top or bottom edge"),
        ("island_peek", "Expand on song change", "check", "Opens for a few seconds to show the new song"),
        ("island_paused", "Stay while paused", "check", "Keeps the island for 5 minutes after you pause"),
        ("media_banner", "Song-change banner", "check", "A banner with controls when the song changes"),
        ("media_theme", "Colours from the cover", "check", "The island and song banners take the colours of the album art"),
    ]),
    ("Behaviour", [
        ("duration_seconds", "Seconds on screen", ("spin", 1, 120), "Banners stay while your mouse is over them"),
        ("max_visible", "Banners at once", ("spin", 1, 10), "The oldest closes when a new one arrives"),
        ("sound", "Sound", "sound", "Plays when a notification arrives (.wav files)"),
        ("click_opens", "Open app on click", "check", "Clicking a banner opens the chat, email or page it came from"),
        ("muted_apps", "Muted apps", "muted", "Their notifications only go to the history panel. Right-click a banner to mute an app"),
        ("startup", "Start with Windows", "startup", "Runs quietly in the tray when you sign in"),
    ]),
]
FORM_KEYS = [key for _, rows in SECTIONS for key, *_ in rows if key in DEFAULTS]  # "startup" lives in the registry
COLOR_KEYS = [key for _, rows in SECTIONS for key, _, kind, _ in rows if kind == "color"]
LOOK_KEYS = [key for title, rows in SECTIONS if title in ("Glass", "Text") for key, *_ in rows if key in DEFAULTS]
THEMES = {  # built-in looks: changes on top of the default look, placement and sound stay as they are
    "Liquid Glass": {},
    "Liquid Glass (light)": {"tint_opacity": 45, "title_color": "#000000", "text_color": "#1c1c1e",
                             "app_color": "#3c3c43", "border_opacity": 90, "shine": 55},
    "Dark glass": {"tint": "#0b0d14", "tint_opacity": 55, "shine": 12, "border_opacity": 35},
    "Frosted blue": {"tint": "#4c8dff", "tint_opacity": 30, "border_color": "#bcd4ff", "shine": 35},
    "Crystal clear": {"blur": 8, "tint_opacity": 4, "shine": 20, "border_opacity": 85},
    "Sunset": {"tint": "#ff7a59", "tint_opacity": 35, "border_color": "#ffd2a8", "accent": "#fb923c", "shine": 25},
}
CONTROL_WIDTH = 260

STYLE = Template("""
#root { background: $bg; }
#root * { color: $text; font-family: 'Segoe UI'; font-size: 10.5pt; }
QFrame#sidebar { background: $sidebar; border-right: 1px solid $border; }
QLabel#brand { font-size: 12pt; font-weight: 600; color: $text_strong; }
QLabel#pageTitle { font-size: 17pt; font-weight: 600; color: $text_strong; padding: 2px 0 6px 0; }
QFrame#card, QFrame#hero { background: $card; border: 1px solid $border; border-radius: 8px; }
QFrame#card:hover { background: $card_hover; }
QLabel#rowTitle { color: $text_strong; }
QLabel#heroTitle { font-size: 12pt; font-weight: 600; color: $text_strong; }
QLabel#help, QLabel#status { color: $muted; font-size: 9.5pt; }
QFrame#preview { border-radius: 10px; }
QListWidget#nav { background: transparent; border: none; outline: none; }
QListWidget#nav::item { padding: 9px 12px; margin: 1px 0; border-radius: 6px; border-left: 3px solid transparent; }
QListWidget#nav::item:hover { background: $card_hover; }
QListWidget#nav::item:selected { background: $selected; color: $text_strong; border-left: 3px solid $primary_hover; }
QListWidget#nav::item:selected:focus { border: 2px solid $focus; border-left: 3px solid $primary_hover; }
QComboBox, QSpinBox, QFontComboBox, QPushButton, QLineEdit {
    background: $input; border: 1px solid $input_border; border-radius: 6px; padding: 5px 10px; min-height: 22px; }
QComboBox:hover, QSpinBox:hover, QFontComboBox:hover, QPushButton:hover { border-color: $primary_hover; }
QComboBox:focus, QSpinBox:focus, QFontComboBox:focus, QPushButton:focus, QLineEdit:focus { border: 2px solid $focus; }
QComboBox QAbstractItemView { background: $card; border: 1px solid $border; selection-background-color: $selected; }
QPushButton { padding: 6px 16px; }
QPushButton:pressed { background: $pressed; }
#root QPushButton:disabled { color: $disabled; border-color: $border; }
QPushButton#primary { background: $primary; border: 2px solid $primary; color: #ffffff; font-weight: 600; padding: 8px 20px; }
QPushButton#primary:hover { background: $primary_hover; border-color: $primary_hover; }
QPushButton#primary:focus { border-color: $focus; }
QPushButton#primary:disabled { background: $card; border-color: $border; color: $disabled; }
QPushButton#danger { color: $danger; }
QPushButton#danger:disabled { color: $disabled; }
QSlider { min-height: 26px; border: 2px solid transparent; border-radius: 6px; }
QSlider:focus { border-color: $focus; }
QSlider::groove:horizontal { height: 4px; background: $track; border-radius: 2px; }
QSlider::sub-page:horizontal { background: $primary_hover; border-radius: 2px; }
QSlider::handle:horizontal { background: #ffffff; border: 4px solid $primary_hover; width: 10px; height: 10px; margin: -7px 0; border-radius: 9px; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: $track; border-radius: 4px; min-height: 30px; margin: 2px; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { height: 0; background: none; }
QMenu { background: $card; border: 1px solid $border; padding: 4px; }
QMenu::item { padding: 6px 22px; border-radius: 4px; color: $text; }
QMenu::item:selected { background: $selected; }
""").substitute(T)


def swatch(button, color):
    ink = "#000000" if luminance(QColor(color)) > 0.35 else "#ffffff"
    button.setText(color)
    button.setStyleSheet(f"QPushButton {{ background: {color}; color: {ink}; }}")


class Settings(QWidget):
    def __init__(self, cfg, popups, updater=None):
        super().__init__(objectName="root")
        self.cfg, self.popups, self.updater = cfg, popups, updater
        self.preview_timer = QTimer(self, singleShot=True, interval=60)  # sliders: redraw once you pause
        self.setAttribute(Qt.WA_StyledBackground)
        self.setWindowTitle("Glass Notifications")
        self.setWindowIcon(app_icon())
        self.resize(960, 780)
        self.setMinimumSize(860, 640)
        self.setStyleSheet(STYLE)

        sidebar = QFrame(objectName="sidebar")
        sidebar.setFixedWidth(220)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 18, 14, 14)
        brand = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(app_icon().pixmap(28, 28))
        brand.addWidget(icon)
        brand.addWidget(QLabel("Glass Notifications", objectName="brand"), 1)
        side.addLayout(brand)
        side.addSpacing(16)
        self.nav = QListWidget(objectName="nav", cursor=Qt.PointingHandCursor)
        self.nav.addItems([title for title, _ in SECTIONS] + ["Apps", "Presets & reset", "Updates"])
        self.nav.setAccessibleName("Settings sections")
        side.addWidget(self.nav, 1)

        hero = QFrame(objectName="hero")
        hero_row = QHBoxLayout(hero)
        hero_row.setContentsMargins(18, 14, 18, 14)
        hero_text = QVBoxLayout()
        hero_text.addWidget(QLabel("Replace Windows notifications", objectName="heroTitle"))
        hero_text.addWidget(QLabel("Hide the normal banners and show glass ones instead", objectName="help"))
        self.status = QLabel(objectName="status")
        self.switch = Switch("Replace Windows notifications")
        self.switch.setChecked(cfg["enabled"])
        self.switch.toggled.connect(self.toggle)
        hero_row.addLayout(hero_text, 1)
        hero_row.addWidget(self.status)
        hero_row.addWidget(self.switch)
        self.show_status()

        self.preview = Preview(cfg)
        self.preview_timer.timeout.connect(self.preview.refresh)
        self.pages = QStackedWidget()
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.build_pages()
        self.nav.setCurrentRow(0)

        footer = QHBoxLayout()
        footer.addWidget(QLabel(f"Version {VERSION}  ·  Changes save automatically", objectName="help"), 1)
        footer.addWidget(QPushButton("Send test notification", objectName="primary", cursor=Qt.PointingHandCursor,
                                     clicked=lambda: self.send_test()))

        content = QVBoxLayout()
        content.setContentsMargins(24, 18, 24, 18)
        content.setSpacing(14)
        content.addWidget(hero)
        content.addWidget(self.preview)
        content.addWidget(self.pages, 1)
        content.addLayout(footer)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(sidebar)
        root.addLayout(content, 1)

    # --- pages
    def build_pages(self):
        while self.pages.count():
            old = self.pages.widget(0)
            self.pages.removeWidget(old)
            old.deleteLater()
        for title, rows in SECTIONS:
            self.pages.addWidget(self.page(title, [self.row(text, help, self.editor(key, kind))
                                                   for key, text, kind, help in rows]))
        self.pages.addWidget(self.apps_page())
        self.pages.addWidget(self.presets_page())
        self.pages.addWidget(self.updates_page())
        self.pages.setCurrentIndex(max(0, self.nav.currentRow()))

    def page(self, title, rows):
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 10, 0)
        col.setSpacing(6)
        col.addWidget(QLabel(title, objectName="pageTitle"))
        for row in rows:
            col.addWidget(row)
        col.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        return scroll

    def row(self, title, help, control):
        card = QFrame(objectName="card")
        card.setMinimumHeight(60)
        line = QHBoxLayout(card)
        line.setContentsMargins(16, 10, 16, 10)
        line.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(1)
        name = QLabel(title, objectName="rowTitle")
        name.setBuddy(control)
        text.addWidget(name)
        if help:
            hint = QLabel(help, objectName="help")
            hint.setWordWrap(True)
            text.addWidget(hint)
        line.addLayout(text, 1)
        control.setAccessibleName(title)
        line.addWidget(control, 0, Qt.AlignRight | Qt.AlignVCenter)
        return card

    def presets_page(self):
        presets_box = QWidget()
        box = QHBoxLayout(presets_box)
        box.setContentsMargins(0, 0, 0, 0)
        self.delete_button = QPushButton("Delete", objectName="danger", clicked=self.delete_preset)
        self.presets = QComboBox(placeholderText="Choose a preset")
        self.presets.setMinimumWidth(200)
        self.presets.currentTextChanged.connect(lambda name: self.delete_button.setEnabled(name in self.cfg["presets"]))
        self.presets.activated.connect(self.load_preset)  # user picks only, not our own refills
        box.addWidget(self.presets, 1)
        box.addWidget(QPushButton("Save as…", clicked=self.save_preset))
        box.addWidget(self.delete_button)
        self.fill_presets()
        rows = [
            self.row("Preset", "Built-in looks change only the glass and text. Your own presets keep every setting.", presets_box),
            self.row("Reset colours", "Tint, rim, badge and text colours back to default",
                     QPushButton("Reset colours", clicked=lambda: self.reset(COLOR_KEYS, "all colours"))),
            self.row("Reset everything", "Every setting on these pages back to default. Your presets are kept.",
                     QPushButton("Reset all", objectName="danger", clicked=lambda: self.reset(FORM_KEYS, "every setting"))),
        ]
        presets_box.setMinimumWidth(420)
        return self.page("Presets & reset", rows)

    def apps_page(self):
        """Every app seen sending notifications, with a mute switch, and help for apps that never show up."""
        rows = [self.row("Don't see an app?",
                         "Some apps draw their own pop-ups instead of using Windows notifications, so nothing can catch "
                         "them. Look in the app's notification settings for an option like \"Windows notifications\", "
                         "\"native notifications\" or \"system notifications\", turn it on, and the app appears here.",
                         QLabel(""))]
        seen = sorted(self.cfg["seen_apps"].items(), key=lambda kv: -kv[1].get("last", 0))
        for aumid, info in seen:
            switch = Switch(f"Show {info.get('name') or aumid}")
            switch.setChecked(aumid not in self.cfg["muted_apps"])
            switch.toggled.connect(lambda on, a=aumid, n=info.get("name", ""): self.set_muted(a, n, not on))
            plural = "s" if info.get("count", 0) != 1 else ""
            rows.append(self.row(info.get("name") or aumid,
                                 f"Working · {info.get('count', 0)} notification{plural} · last {ago(info.get('last', 0))}",
                                 switch))
        if not seen:
            rows.append(self.row("No apps yet", "Apps show up here after their first notification.", QLabel("")))
        return self.page("Apps", rows)

    def set_muted(self, aumid, name, muted):
        if muted:
            self.cfg["muted_apps"][aumid] = name
        else:
            self.cfg["muted_apps"].pop(aumid, None)
        save(self.cfg)

    def updates_page(self):
        status = QLabel(objectName="help")
        status.setWordWrap(True)
        status.setMinimumWidth(CONTROL_WIDTH)
        check = QPushButton("Check now", clicked=lambda: self.updater and self.updater.check(manual=True))
        install = QPushButton("Install update", objectName="primary", clicked=lambda: self.updater and self.updater.install())
        source = QLineEdit(self.cfg["update_source"], placeholderText=bundled_update_source() or f"github.com/{REPO}")
        source.setFixedWidth(CONTROL_WIDTH + 60)
        source.editingFinished.connect(lambda: self.set("update_source", source.text().strip()))
        auto = Switch()
        auto.setChecked(self.cfg["auto_update"])
        auto.toggled.connect(lambda v: self.set("auto_update", v))
        buttons = QWidget()
        line = QHBoxLayout(buttons)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(check)
        line.addWidget(install)

        def show_status():
            text = self.updater.status if self.updater else "Not available"
            status.setText(text)
            install.setEnabled(bool(self.updater and self.updater.found and FROZEN))
        show_status()
        if self.updater:
            self.updater.listeners.append(lambda: isValid(status) and show_status())  # skip pages rebuilt since
        where = (f"Empty: new releases from github.com/{REPO}. Or a folder or web address with latest.json and the installer"
                 if FROZEN else "Checking works from source too; installing needs the installed app.")
        rows = [
            self.row(f"Version {VERSION}", "", status),
            self.row("Update folder", where, source),
            self.row("Check automatically", "When the app starts and every 6 hours", auto),
            self.row("", "", buttons),
        ]
        return self.page("Updates", rows)

    def editor(self, key, kind):
        value = self.cfg.get(key)
        if kind == "material":
            w = QComboBox(placeholderText="Choose a material")
            w.addItems(list(MATERIALS))
            w.activated.connect(lambda i: self.apply(MATERIALS[w.itemText(i)]))
            w.setFixedWidth(CONTROL_WIDTH)
            return w
        if kind == "muted":
            w = QWidget()
            line = QHBoxLayout(w)
            line.setContentsMargins(0, 0, 0, 0)
            if not value:
                line.addWidget(QLabel("None", objectName="help"))
                return w
            box = QComboBox()
            for aumid, name in sorted(value.items(), key=lambda kv: kv[1].lower()):
                box.addItem(name or aumid, aumid)
            line.addWidget(box, 1)
            line.addWidget(QPushButton("Unmute", clicked=lambda: self.unmute(box.currentData())))
            w.setFixedWidth(CONTROL_WIDTH + 60)
            return w
        if kind == "startup":
            w = Switch()
            w.setChecked(get_startup())
            w.toggled.connect(set_startup)
            return w
        if kind == "monitor":
            w = QComboBox()
            w.addItems([f"{i + 1}: {s.name()}  {s.size().width()}×{s.size().height()}"
                        for i, s in enumerate(QGuiApplication.screens())])
            current = QGuiApplication.screens().index(pick_screen(self.cfg, key)) if QGuiApplication.screens() else 0
            w.setCurrentIndex(current)
            w.currentIndexChanged.connect(lambda v: (self.cfg.__setitem__(key + "_name", QGuiApplication.screens()[v].name()),
                                                     self.set(key, v)))
        elif kind == "color":
            w = QPushButton(cursor=Qt.PointingHandCursor)
            swatch(w, value)
            w.clicked.connect(lambda: self.pick_color(key, w))
        elif kind == "sound":
            w = QWidget()
            row = QHBoxLayout(w)
            row.setContentsMargins(0, 0, 0, 0)
            box = QComboBox()
            box.addItem("Off", "")
            for f in sorted(MEDIA.glob("*.wav")):
                box.addItem(f.stem, str(f))
            if box.findData(value) < 0:
                box.addItem(Path(value).stem, value)
            box.setCurrentIndex(box.findData(value))
            box.currentIndexChanged.connect(lambda i: (self.set(key, box.itemData(i)), play(box.itemData(i))))
            browse = QPushButton("Browse…", clicked=lambda: self.pick_sound(box))
            browse.setAccessibleName("Choose your own sound file")
            row.addWidget(box, 1)
            row.addWidget(browse)
            w.setFixedWidth(CONTROL_WIDTH + 60)
            return w
        elif kind == "font":
            w = QFontComboBox()
            w.setCurrentFont(QFont(value))
            w.currentFontChanged.connect(lambda f: self.set(key, f.family()))
        elif kind == "check":
            w = Switch()
            w.setChecked(value)
            w.toggled.connect(lambda v: self.set(key, v))
            return w
        elif kind[0] == "combo":
            w = QComboBox()
            w.addItems(kind[1])
            w.setCurrentText(value)
            w.currentTextChanged.connect(lambda v: self.set(key, v))
        elif kind[0] == "spin":
            w = QSpinBox()
            w.setRange(*kind[1:])
            w.setValue(value)
            w.valueChanged.connect(lambda v: self.set(key, v))
        else:  # slider with live number
            w = QWidget()
            row = QHBoxLayout(w)
            row.setContentsMargins(0, 0, 0, 0)
            slider = QSlider(Qt.Horizontal, cursor=Qt.PointingHandCursor)
            slider.setRange(*kind[1:])
            slider.setValue(value)
            number = QLabel(str(value))
            number.setFixedWidth(30)
            number.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            slider.valueChanged.connect(lambda v: (number.setText(str(v)), self.set(key, v)))
            row.addWidget(slider)
            row.addWidget(number)
        w.setFixedWidth(CONTROL_WIDTH)
        return w

    # --- actions
    def pick_color(self, key, button):
        color = QColorDialog.getColor(QColor(self.cfg[key]), self)
        if color.isValid():
            swatch(button, color.name())
            self.set(key, color.name())

    def pick_sound(self, box):
        path, _ = QFileDialog.getOpenFileName(self, "Choose a sound", str(MEDIA), "Sounds (*.wav)")
        if path:
            path = str(Path(path))
            if box.findData(path) < 0:
                box.addItem(Path(path).stem, path)
            box.setCurrentIndex(box.findData(path))

    def unmute(self, aumid):
        self.cfg["muted_apps"].pop(aumid, None)
        save(self.cfg)
        self.build_pages()

    def set(self, key, value):
        self.cfg[key] = value
        save(self.cfg)
        self.preview_timer.start()

    def apply(self, values):
        self.cfg.update(values)
        save(self.cfg)
        self.build_pages()
        self.preview.refresh()

    def reset(self, keys, what):
        if QMessageBox.question(self, "Reset", f"Reset {what} to default?") == QMessageBox.Yes:
            self.apply({k: DEFAULTS[k] for k in keys})

    def fill_presets(self, current=None):
        self.presets.clear()
        self.presets.addItems(list(THEMES))
        if self.cfg["presets"]:
            self.presets.insertSeparator(len(THEMES))
            self.presets.addItems(sorted(self.cfg["presets"]))
        self.presets.setCurrentIndex(self.presets.findText(current) if current else -1)
        self.delete_button.setEnabled(current in self.cfg["presets"])

    def load_preset(self, _index):
        name = self.presets.currentText()
        if name in self.cfg["presets"]:
            self.apply(self.cfg["presets"][name])
        elif name in THEMES:
            self.apply({k: DEFAULTS[k] for k in LOOK_KEYS} | THEMES[name])
        self.fill_presets(name)  # build_pages made a fresh combo; keep the choice visible

    def save_preset(self):
        current = self.presets.currentText()
        name, ok = QInputDialog.getText(self, "Save preset", "Name for your current settings:",
                                        text=current if current in self.cfg["presets"] else "")
        name = name.strip()
        if not ok or not name:
            return
        if name in THEMES:
            name += " (mine)"  # built-in looks stay untouched
        self.cfg["presets"][name] = {k: self.cfg[k] for k in FORM_KEYS}
        save(self.cfg)
        self.fill_presets(name)

    def delete_preset(self):
        name = self.presets.currentText()
        if name in self.cfg["presets"] and QMessageBox.question(self, "Delete", f"Delete preset “{name}”?") == QMessageBox.Yes:
            del self.cfg["presets"][name]
            save(self.cfg)
            self.fill_presets()

    def toggle(self, on):
        self.cfg["enabled"] = on
        hide_banners(self.cfg, all_apps()) if on else restore_banners(self.cfg)
        self.show_status()

    def show_status(self):
        self.status.setText("On" if self.cfg["enabled"] else "Off")  # state in words, not colour alone

    def send_test(self, sound=True):
        self.popups.show(note("Glass Notifications", ["Test notification", "This is how notifications will look on your screen."],
                              actions=[{"label": "Got it", "kind": "system", "args": "dismiss"}]), sound)

    def closeEvent(self, event):
        event.ignore()
        self.hide()


class History:
    """Recent notifications for the history panel (kept while the app runs)."""
    LIMIT = 200

    def __init__(self):
        self.items, self.unread, self.listeners = [], 0, []

    def changed(self):
        for fn in self.listeners:
            fn()

    def add(self, item, unread=True):
        item.setdefault("time", time.time())
        self.items.insert(0, item)
        del self.items[self.LIMIT:]
        self.unread = min(len(self.items), self.unread + unread)
        self.changed()

    def replace(self, old, item):
        """A newer version of the same notification (same tag): Windows keeps only the latest, so do we."""
        if old in self.items:
            self.items[self.items.index(old)] = item
            self.changed()
        else:
            self.add(item)

    def remove(self, item):
        if item in self.items:
            self.items.remove(item)
            self.unread = min(self.unread, len(self.items))
            self.changed()

    def clear(self):
        self.items.clear()
        self.unread = 0
        self.changed()

    def mark_read(self):
        if self.unread:
            self.unread = 0
            self.changed()


class Row(QFrame):
    """One notification in the history panel: click or press Enter to open it."""

    def __init__(self, item, on_open, on_remove):
        super().__init__(objectName="card")
        self.item, self.on_open = item, on_open
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        texts = item["texts"] or [item["app"]]
        self.setAccessibleName(f"{item['app']}, {ago(item['time'])}: " + ". ".join(texts))
        line = QHBoxLayout(self)
        line.setContentsMargins(12, 10, 8, 10)
        line.setSpacing(12)
        line.addWidget(Avatar(item, T["primary_hover"], 32), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(QLabel(f"{item['app'] or 'Notification'}  ·  {ago(item['time'])}", objectName="help"))
        title = QLabel(texts[0], objectName="rowTitle")
        title.setWordWrap(True)
        col.addWidget(title)
        for text in texts[1:]:
            body = QLabel(text)
            body.setWordWrap(True)
            col.addWidget(body)
        line.addLayout(col, 1)
        remove = QToolButton(text="✕", cursor=Qt.PointingHandCursor, clicked=lambda: on_remove(item))
        remove.setAccessibleName("Remove from history")
        remove.setObjectName("rowRemove")
        line.addWidget(remove, 0, Qt.AlignTop)

    def mouseReleaseEvent(self, event):
        if self.rect().contains(event.position().toPoint()):
            self.on_open(self.item)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.on_open(self.item)
        else:
            super().keyPressEvent(event)


PANEL_STYLE = Template("""
#root { border: 1px solid $border; }
QToolButton#rowRemove, QToolButton#panelClose { background: transparent; border: none; border-radius: 6px;
    min-width: 28px; min-height: 28px; color: $muted; }
QToolButton#rowRemove:hover, QToolButton#panelClose:hover { background: $card_hover; color: $text_strong; }
QToolButton#rowRemove:focus, QToolButton#panelClose:focus { border: 2px solid $focus; }
QFrame#card:focus { border: 2px solid $focus; }
QLabel#empty { color: $muted; font-size: 11pt; padding: 40px 0; }
""").substitute(T)


class HistoryPanel(QWidget):
    """Side panel with recent notifications, like Action Center: tray icon or Ctrl+Alt+N."""
    WIDTH = 400

    def __init__(self, cfg, history, open_item):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setObjectName("root")
        self.cfg, self.history, self.open_item = cfg, history, open_item
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(STYLE + PANEL_STYLE)
        self.setWindowTitle("Notifications")
        self.hidden_at = 0.0

        head = QHBoxLayout()
        head.addWidget(QLabel("Notifications", objectName="pageTitle"), 1)
        self.clear_button = QPushButton("Clear all", clicked=history.clear)
        head.addWidget(self.clear_button)
        close = QToolButton(text="✕", objectName="panelClose", cursor=Qt.PointingHandCursor, clicked=self.hide)
        close.setAccessibleName("Close notifications panel")
        head.addWidget(close)
        self.search = QLineEdit(placeholderText="Search notifications", clearButtonEnabled=True)
        self.search.setAccessibleName("Search notifications")
        self.search.textChanged.connect(self.refresh)
        self.list = QWidget()
        self.rows = QVBoxLayout(self.list)
        self.rows.setContentsMargins(0, 0, 6, 0)
        self.rows.setSpacing(6)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.list)
        col = QVBoxLayout(self)
        col.setContentsMargins(16, 12, 12, 14)
        col.setSpacing(10)
        col.addLayout(head)
        col.addWidget(self.search)
        col.addWidget(scroll, 1)
        col.addWidget(QLabel("Ctrl+Alt+N opens this panel  ·  Esc closes it", objectName="help"))
        history.listeners.append(lambda: self.isVisible() and self.refresh())

    def toggle(self):
        # the tray click that closes the panel would reopen it right away (focus leaves first, then the click arrives)
        if self.isVisible() or time.monotonic() - self.hidden_at < 0.3:
            self.hide()
        else:
            self.open()

    def open(self):
        g, m = pick_screen(self.cfg).availableGeometry(), 12
        x = g.left() + m if "left" in self.cfg["position"] else g.right() + 1 - m - self.WIDTH
        self.setGeometry(x, g.top() + m, self.WIDTH, g.height() - 2 * m)
        self.history.mark_read()
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()

    def refresh(self):
        while self.rows.count():
            old = self.rows.takeAt(0).widget()
            if old:
                old.deleteLater()
        words = self.search.text().lower().split()
        shown = [i for i in self.history.items
                 if all(w in " ".join([i["app"], *i["texts"]]).lower() for w in words)]
        for item in shown:
            self.rows.addWidget(Row(item, self.opened, self.history.remove))
        if not shown:
            empty = "No matches" if words else "You're all caught up"
            self.rows.addWidget(QLabel(empty, objectName="empty", alignment=Qt.AlignCenter))
        self.rows.addStretch()
        self.clear_button.setEnabled(bool(self.history.items))

    def opened(self, item):
        self.hide()
        self.open_item(item)

    def hideEvent(self, event):
        self.hidden_at = time.monotonic()
        super().hideEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.ActivationChange and not self.isActiveWindow() and self.isVisible():
            self.hide()  # a flyout: clicking anywhere else closes it
        super().changeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)


def tray_icon(unread, paused=False):
    pix = app_icon(64).pixmap(64)
    if paused:  # a moon: banners are paused
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#fbbf24"))
        p.drawEllipse(QRectF(2, 30, 32, 32))
        p.setBrush(QColor("#1e1b4b"))
        p.drawEllipse(QRectF(12, 26, 28, 28))
        p.end()
    if unread:
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("white"), 3))
        p.setBrush(QColor("#ef4444"))
        p.drawEllipse(QRectF(30, 0, 34, 34))
        font = QFont("Segoe UI", 10, QFont.Bold)
        font.setPixelSize(22)
        p.setFont(font)
        p.drawText(QRectF(30, 0, 34, 34), Qt.AlignCenter, str(unread) if unread < 10 else "9+")
        p.end()
    return QIcon(pix)


class Hotkey(QAbstractNativeEventFilter):
    """System-wide Ctrl+Alt+N, and Windows signing out (Qt doesn't quit cleanly then, so banners would stay hidden)."""

    def __init__(self, callback, on_sign_out=None):
        super().__init__()
        self.callback, self.on_sign_out = callback, on_sign_out
        self.window = QWidget()  # RegisterHotKey needs a window to send WM_HOTKEY to
        self.hwnd = int(self.window.winId())
        self.ok = bool(ctypes.windll.user32.RegisterHotKey(self.hwnd, 1, 0x4003, 0x4E))  # NOREPEAT|CTRL|ALT, N
        if not self.ok:
            logging.warning("Ctrl+Alt+N is taken by another app; use the tray icon instead")

    def nativeEventFilter(self, kind, message):
        msg = wt.MSG.from_address(int(message))
        if msg.message == 0x0312 and msg.hWnd == self.hwnd:  # WM_HOTKEY
            self.callback()
            return True, 0
        if msg.message == 0x0016 and msg.wParam and self.on_sign_out and msg.hWnd == self.hwnd:  # WM_ENDSESSION
            self.on_sign_out()
        return False, 0


class Updater:
    """Looks for a newer installer in the update folder and installs it on request."""

    def __init__(self, cfg, popups):
        self.cfg, self.popups = cfg, popups
        self.found, self.result, self.busy, self.announced = None, None, False, set()
        self.status, self.listeners = "Not checked yet", []

    def source(self):
        return self.cfg["update_source"].strip() or bundled_update_source() or GITHUB_UPDATES

    def set_status(self, text):
        self.status = text
        for fn in self.listeners:
            fn()

    def run(self, job, manual):
        self.busy = True

        def work():
            try:
                self.result = ("ok", job(), manual, job)
            except Exception as error:  # network down, folder missing, bad file: report, never crash
                logging.exception("update step failed")
                self.result = ("error", error, manual, job)
        threading.Thread(target=work, daemon=True).start()

    def check(self, manual=False):
        if self.busy:
            return
        if not self.source():
            self.set_status("No update folder set")
            return
        self.set_status("Checking…")
        source = self.source()
        self.run(lambda: check_update(source), manual)

    def install(self):
        if self.busy or not self.found:
            return
        if not FROZEN:
            self.set_status("Updates install into the installed app; this copy runs from source")
            return
        self.set_status(f"Downloading {self.found['version']}…")
        source, info = self.source(), self.found
        self.run(lambda: download_update(source, info), True)

    def poll(self):
        """Main thread: act on a finished check or download."""
        if not self.result:
            return
        kind, value, manual, job = self.result
        self.result, self.busy = None, False
        if kind == "error":
            self.set_status(f"Couldn't update: {value}")
            if manual:
                self.popups.show(note("Glass Notifications", ["Couldn't check for updates", str(value)]), sound=False)
        elif isinstance(value, Path):  # download finished: hand over to the installer and get out of its way
            ctypes.windll.kernel32.CloseHandle(MUTEX)  # so setup doesn't wait for us
            subprocess.Popen([str(value), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"])
            QApplication.quit()
        elif value is None:
            self.set_status(f"You're up to date ({VERSION})")
            if manual:
                self.popups.show(note("Glass Notifications", ["You're up to date", f"Version {VERSION} is the latest."]), sound=False)
        else:
            self.found = value
            self.set_status(f"Version {value['version']} is available")
            if manual or value["version"] not in self.announced:
                self.announced.add(value["version"])
                notes = value.get("notes") or "Click to install. It takes a few seconds."
                self.popups.show(note("Glass Notifications", [f"Update {value['version']} is ready", notes]),
                                 action=self.install)


def start_log():
    """Errors go to a log file, since the installed app has no console. Send it along with bug reports."""
    global CRASH_LOG
    DATA.mkdir(parents=True, exist_ok=True)
    if LOG.exists() and LOG.stat().st_size > 1_000_000:
        LOG.replace(LOG.with_suffix(".old.log"))
    logging.basicConfig(filename=LOG, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    sys.excepthook = lambda kind, error, tb: logging.critical("crash", exc_info=(kind, error, tb))
    CRASH_LOG = open(LOG, "a", encoding="utf-8")  # native crashes (Qt, graphics driver) too, which Python can't catch
    faulthandler.enable(CRASH_LOG)
    logging.info("Glass Notifications %s starting", VERSION)


def is_quiet(cfg, item):
    """Goes to the history panel only: Focus Assist, banners paused, or the app is muted."""
    return ((cfg["focus_assist"] and focus_assist_on()) or time.time() < cfg["pause_until"]
            or item["aumid"] in cfg["muted_apps"])


def tomorrow_morning():
    t = time.localtime(time.time() + 86400)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 8, 0, 0, 0, 0, -1))


class Duplicates:
    """Some apps (Chrome, Teams) post the same notification twice in a row."""

    def __init__(self, window=4.0):
        self.window, self.recent = window, {}

    def seen(self, item, now=None):
        now = now or time.monotonic()
        key = (item["aumid"], tuple(item["texts"]))
        self.recent = {k: t for k, t in self.recent.items() if now - t < self.window}
        if key in self.recent:
            return True
        self.recent[key] = now
        return False


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    hello = QLocalSocket()
    hello.connectToServer(RUN_NAME)
    if hello.waitForConnected(300):  # already running: ask that copy to show its window instead
        return
    start_log()
    global MUTEX  # lets the installer see the app is running (AppMutex)
    MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, "GlassNotificationsRunning")
    app.setWindowIcon(app_icon())
    cfg = load()
    if cfg["enabled"]:
        hide_banners(cfg, known_apps())
    else:
        restore_banners(cfg)  # undo leftovers if we crashed while enabled
    if startup_is_mine():
        set_startup(True)  # keep the saved path current if this folder moved (never take over the other copy's entry)
    history = History()
    popups = Popups(cfg)
    popups.on_open = history.remove
    updater = Updater(cfg, popups)
    settings = Settings(cfg, popups, updater)
    duplicates = Duplicates()
    media = Media()
    media.start()
    popups.on_media = media.send

    def open_item(item):  # from the history panel: always open it, like clicking it in Action Center
        in_background(lambda: (activate(item["aumid"], item["launch"]), remove_original(item["nid"])))
        history.remove(item)

    def mute(item):
        cfg["muted_apps"][item["aumid"]] = item["app"]
        save(cfg)
        settings.build_pages()  # the Behaviour page lists muted apps

    def pause(until):
        cfg["pause_until"] = until
        save(cfg)
        show_state()

    popups.menu_for = lambda item: [
        (f"Mute {item['app'] or 'this app'}", lambda: mute(item)),
        ("Pause banners for 1 hour", lambda: pause(time.time() + 3600)),
        ("Settings", open_settings),
    ] if item["aumid"] else []

    panel = HistoryPanel(cfg, history, open_item)
    app.island = Island(cfg, media, open_settings=lambda: open_settings())  # kept on the app so it lives as long
    native = Hotkey(panel.toggle, on_sign_out=lambda: restore_banners(cfg))
    app.installNativeEventFilter(native)

    def open_settings():
        settings.show()
        settings.raise_()
        settings.activateWindow()

    app.aboutToQuit.connect(lambda: (restore_banners(cfg), logging.info("quit")))  # never leave banners hidden (saves too)
    app.screenRemoved.connect(popups.screen_removed)
    server = QLocalServer(app)
    QLocalServer.removeServer(RUN_NAME)
    server.listen(RUN_NAME)
    server.newConnection.connect(lambda: (server.nextPendingConnection(), open_settings()))

    tray = QSystemTrayIcon(tray_icon(0), app)
    menu = QMenu()
    menu.setStyleSheet(STYLE.replace("#root *", "QMenu"))
    menu.addAction(QAction("Notifications\tCtrl+Alt+N", menu, triggered=panel.toggle))
    pause_hour = QAction("Pause banners for 1 hour", menu, triggered=lambda: pause(time.time() + 3600))
    pause_day = QAction("Pause until tomorrow morning", menu, triggered=lambda: pause(tomorrow_morning()))
    resume = QAction("Resume banners", menu, triggered=lambda: pause(0))
    for action in (pause_hour, pause_day, resume):
        menu.addAction(action)
    menu.addSeparator()
    for text, fn in [("Settings", open_settings), ("Send test", lambda: settings.send_test()),
                     ("Check for updates", lambda: updater.check(manual=True)), ("Quit", app.quit)]:
        menu.addAction(QAction(text, menu, triggered=fn))
    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: reason == QSystemTrayIcon.Trigger and panel.toggle())

    def show_state():
        paused = time.time() < cfg["pause_until"]
        resume.setVisible(paused)
        pause_hour.setVisible(not paused)
        pause_day.setVisible(not paused)
        tray.setIcon(tray_icon(history.unread, paused))
        tip = "Glass Notifications"
        if paused:
            tip += " (paused until " + time.strftime("%H:%M", time.localtime(cfg["pause_until"])) + ")"
        if history.unread:
            tip += f": {history.unread} new"
        tray.setToolTip(tip)
    history.listeners.append(show_state)
    show_state()
    tray.show()

    threading.Thread(target=find_activators, daemon=True).start()
    q = queue.Queue()
    threading.Thread(target=watch, args=(q, 0.25), daemon=True).start()
    hidden_start_apps = False
    tagged = {}  # (app, tag, group) -> latest item, to treat re-sent notifications as updates
    song = {"key": None, "since": 0.0}
    seen_dirty = [0.0]

    def song_banner(state):
        cover, theme = cover_and_theme(state)
        controls = [{"label": name, "kind": "media", "args": arg} for name, arg, ok in
                    (("prev", "prev", state["can"]["prev"]), ("pause" if state["playing"] else "play", "toggle",
                     state["can"]["toggle"]), ("next", "next", state["can"]["next"])) if ok]
        item = note(state["app"], [state["title"], " · ".join(v for v in (state["artist"], state["album"]) if v)],
                    state["aumid"], image=cover if cover is not None else "", theme=theme if cfg["media_theme"] else {},
                    media=True, actions=controls)
        popups.show(item, sound=False, action=lambda: state["aumid"] and open_app(state["aumid"]))

    def follow_media():
        state = media.state
        if not state or not state["title"] or state["key"] == song["key"]:
            return
        first = song["key"] is None
        song.update(key=state["key"], since=time.time(), title=state["title"].lower())
        if not first and state["playing"] and cfg["media_banner"] and not is_quiet(cfg, note("", [], state["aumid"])):
            song_banner(state)

    def media_echo(item):
        """The player's own "now playing" notification, which the island or song banner already shows."""
        if not (cfg["island"] or cfg["media_banner"]) or not song["key"] or time.time() - song["since"] > 15:
            return False
        return any(song["title"] in t.lower() for t in item["texts"])

    def count_app(item):
        info = cfg["seen_apps"].setdefault(item["aumid"], {"name": item["app"], "count": 0, "last": 0})
        info.update(name=item["app"] or info["name"], count=info["count"] + 1, last=time.time())
        seen_dirty[0] = seen_dirty[0] or time.time()
    was_paused = time.time() < cfg["pause_until"]

    def pump():
        nonlocal hidden_start_apps, was_paused
        if START_APPS and not hidden_start_apps:  # the Start-menu scan finished in the background
            hidden_start_apps = True
            if cfg["enabled"]:
                hide_banners(cfg, START_APPS)
        if was_paused and time.time() >= cfg["pause_until"]:  # pause ran out
            show_state()
        was_paused = time.time() < cfg["pause_until"]
        follow_media()
        while not q.empty():
            item = q.get()
            if not cfg["enabled"] or duplicates.seen(item) or media_echo(item):
                continue
            hide_banners(cfg, [item["aumid"]])  # catch apps that never notified before
            if item["aumid"]:
                count_app(item)
            key = (item["aumid"], item["tag"], item["group"]) if item["tag"] else None
            old = tagged.get(key) if key else None
            if key:
                tagged[key] = item
                if len(tagged) > 500:
                    tagged.pop(next(iter(tagged)))
            if old is not None:  # same tag: a newer version of a notification already shown
                history.replace(old, item)
                if item["progress"]:  # progress: update quietly, and only if its banner is still up
                    if any(w.item is old for w in popups.items):
                        popups.show(item, sound=False, action=lambda item=item: popups.open(item))
                    continue
            else:
                history.add(item)
            if not is_quiet(cfg, item):
                popups.request(item)
        popups.flush()
        if seen_dirty[0] and time.time() - seen_dirty[0] > 30:  # app list for the Apps page, saved now and then
            seen_dirty[0] = 0
            save(cfg)
        updater.poll()

    QTimer(app, interval=200, timeout=pump).start()
    if FROZEN:
        def auto_check():
            if cfg["auto_update"]:
                updater.check()
        QTimer.singleShot(20_000, auto_check)
        QTimer(app, interval=6 * 3600 * 1000, timeout=auto_check).start()
    if "--tray" not in sys.argv:
        open_settings()
    sys.exit(app.exec())


def restore():
    cfg = load()
    restore_banners(cfg)
    set_startup(False)


if __name__ == "__main__":
    test() if "--test" in sys.argv else restore() if "--restore" in sys.argv else main()
