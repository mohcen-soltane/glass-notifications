"""Windows plumbing: banner switches in the registry, startup entry, app catalog, activation, icons, input state."""
from .config import FROZEN, ROOT, save
import ctypes
import ctypes.wintypes as wt
import logging
import os
import subprocess
import sys
import threading
import uuid
import winreg
import winsound
from pathlib import Path
from PySide6.QtGui import QImage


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



MUTEX = None  # held while running, so the installer can tell (Inno Setup AppMutex)



def claim_instance_lock():
    global MUTEX
    MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, "GlassNotificationsRunning")



def release_instance_lock():
    """Before handing over to the installer, so setup doesn't wait for us."""
    if MUTEX:
        ctypes.windll.kernel32.CloseHandle(MUTEX)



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
            command = f'"{exe}" --tray' if FROZEN else f'"{quiet if quiet.exists() else exe}" "{ROOT / 'notify.py'}" --tray'
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, command)
        elif get_startup():
            winreg.DeleteValue(k, RUN_NAME)



ACTIVATORS = {}  # aumid -> toast activator CLSID, filled in the background by find_activators()



START_APPS = []  # every app id in the Start menu, also from find_activators()



START_NAMES = {}  # app id -> its Start-menu name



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



def reduced_motion():
    """True when "Show animations in Windows" is turned off."""
    on = ctypes.c_bool(True)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return not on.value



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
