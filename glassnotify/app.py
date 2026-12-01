"""Entry point: wires the watcher, banners, island, history, tray, updater and settings together."""
from .config import DATA, FROZEN, LOG, VERSION, load, save
from .focus import Duplicates, is_quiet, tomorrow_morning
from .media import Media, cover_and_theme
from .system import (
    RUN_NAME, START_APPS, activate, claim_instance_lock, find_activators, hide_banners, in_background, known_apps, open_app, remove_original, restore_banners, set_startup, startup_is_mine,
)
from .toasts import note, request_access, watch
from .ui.banner import Popups
from .ui.common import STYLE, app_icon, tray_icon
from .ui.history import History, HistoryPanel
from .ui.island import Island
from .ui.settings import Settings
from .updates import Updater
import ctypes
import ctypes.wintypes as wt
import faulthandler
import logging
import queue
import sys
import threading
import time
from pathlib import Path
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtCore import QAbstractNativeEventFilter, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget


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



def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    if not claim_instance_lock():  # already running: ask that copy to show its window, then step aside
        for _ in range(20):  # it may still be starting up
            hello = QLocalSocket()
            hello.connectToServer(RUN_NAME)
            if hello.waitForConnected(250):
                return
            time.sleep(0.25)
        return
    start_log()
    app.setWindowIcon(app_icon())
    cfg = load()
    can_read = request_access()
    if cfg["enabled"] and can_read:
        hide_banners(cfg, known_apps())
    else:
        restore_banners(cfg)  # no access, or turned off: Windows shows its own banners (also undoes a crash)
        if not can_read:
            logging.warning("no access to notifications: Windows keeps showing its own banners")
    if startup_is_mine():
        set_startup(True)  # keep the saved path current if this folder moved (never take over the other copy's entry)
    history = History()
    popups = Popups(cfg)
    popups.on_open = history.remove
    popups.allowed = lambda item: cfg["enabled"] and not is_quiet(cfg, item)  # rules may change while one is held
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
    history.watching = panel.isVisible  # arrivals while you're reading the panel aren't "new"
    app.island = Island(cfg, media, open_settings=lambda: open_settings())  # kept on the app so it lives as long
    native = Hotkey(panel.toggle, on_sign_out=lambda: restore_banners(cfg))
    app.installNativeEventFilter(native)

    def open_settings():
        settings.show()
        settings.raise_()
        settings.activateWindow()

    app.aboutToQuit.connect(lambda: (restore_banners(cfg), logging.info("quit")))  # never leave banners hidden (saves too)
    app.screenRemoved.connect(popups.screen_removed)
    app.screenRemoved.connect(app.island.screen_removed)

    def prewarm():  # banner windows made ahead of time, one per step, so no notification waits for one
        if popups.prewarm():
            QTimer.singleShot(300, prewarm)
    QTimer.singleShot(2500, prewarm)
    server = QLocalServer(app)
    QLocalServer.removeServer(RUN_NAME)
    if not server.listen(RUN_NAME):
        logging.warning("can't listen for other copies: %s", server.errorString())

    def wake():
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.disconnected.connect(conn.deleteLater)
            conn.disconnectFromServer()
        open_settings()
    server.newConnection.connect(wake)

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
    if can_read:
        threading.Thread(target=watch, args=(q, 0.25), daemon=True).start()
    else:  # say so where it's noticed, and how to fix it
        QTimer.singleShot(1500, lambda: popups.show(note("Glass Notifications", [
            "Can't read notifications", "Allow it in Windows Settings > Privacy > Notifications, then restart the app."])))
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
                    media=True, actions=controls, player={"source": state["source"]})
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
        state = media.state or {}
        player = (state.get("aumid") or "").lower(), Path(state.get("source") or "x").stem.lower()
        sender = item["aumid"].lower()
        from_player = bool(sender) and (sender == player[0] or player[1] in sender)
        return from_player and any(song["title"] in t.lower() for t in item["texts"])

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
            if not cfg["enabled"] or media_echo(item) or (not item["tag"] and not item["progress"] and duplicates.seen(item)):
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


def run():
    import sys
    if "--test" in sys.argv:
        from .selfcheck import test
        test()
    elif "--restore" in sys.argv:
        restore()
    else:
        main()
