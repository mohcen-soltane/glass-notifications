"""Behaviour checks that need real windows: python check_gui.py   (python notify.py --test covers the logic)

Briefly moves the mouse pointer and puts it back. Never touches your config or registry for good:
anything it changes is put back.
"""
import hashlib
import json
import sys
import tempfile
import time
import winreg
from pathlib import Path

import notify
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QCursor, QMouseEvent
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

app = QApplication([])
notify.CONFIG = Path(tempfile.mkdtemp()) / "config.json"  # never the real settings
failures = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        failures.append(name)


def wait(seconds, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not (until and until()):
        app.processEvents()
        time.sleep(0.01)


def click(widget, pos):
    for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
        app.sendEvent(widget, QMouseEvent(kind, pos, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))


def cfg(**more):
    return {**notify.DEFAULTS, "banner_backup": {}, "presets": {}, "muted_apps": {}, "seen_apps": {}, "sound": "", **more}


# --- clicking a banner opens the original, buttons press the original's buttons, off the main thread
real_activate, real_remove = notify.activate, notify.remove_original
calls = []
notify.activate = lambda aumid, launch: calls.append(("open", aumid, launch))
notify.remove_original = lambda nid: calls.append(("remove", nid))
pop = notify.Popups(cfg(click_shield=False, position="top-left"))
item = notify.note("Slack", ["Maya", "hi"], "A.Slack!Slack", nid=7, launch=("protocol", "slack://channel?id=C1"),
                   actions=[{"label": "Mark read", "kind": "foreground", "args": "read"}])
win = pop.show(item, action=lambda: pop.open(item))
wait(0.8)
centre = QPointF(win.width() / 2, win.height() / 2)
t = time.monotonic()
click(win, centre)
check("click returns at once (launch runs in the background)", time.monotonic() - t < 0.2)
wait(1, lambda: len(calls) >= 2)
check("click opens the exact target and clears it from Action Center",
      calls[:2] == [("open", "A.Slack!Slack", ("protocol", "slack://channel?id=C1")), ("remove", 7)])
calls.clear()
win = pop.show(item, action=lambda: pop.open(item))
wait(0.8)
button = [b for b in win.findChildren(notify.QPushButton) if b.text() == "Mark read"]
check("action button shown", len(button) == 1)
button[0].click()
wait(1, lambda: len(calls) >= 2)
check("button runs the toast's own action", calls[:2] == [("open", "A.Slack!Slack", ("foreground", "read")), ("remove", 7)])
check("banner closes after a button", win not in pop.items)
notify.activate, notify.remove_original = real_activate, real_remove

# --- calls stay, ordinary banners time out
pop = notify.Popups(cfg(duration_seconds=1, position="top-left"))
call = pop.show(notify.note("Teams", ["Incoming call"], scenario="incomingCall"))
plain = pop.show(notify.note("Chrome", ["Hello"]))
wait(1.6)
check("ordinary banner times out", plain not in pop.items)
check("call banner stays until handled", call in pop.items)
pop.close(call)

# --- stay out of the way: held while busy, clicks pass through until the mouse rests
pop = notify.Popups(cfg(position="top-left"))
busy = [True]
real_busy = notify.busy_screen
notify.busy_screen = lambda: busy[0]
pop.request(notify.note("Slack", ["Held"]))
check("held while a full-screen app is up", not pop.items and len(pop.waiting) == 1)
busy[0] = False
pop.flush()
notify.busy_screen = real_busy
win = pop.items[0] if pop.items else None
check("shown once free", win is not None)
wait(1.2)
home = QCursor.pos()
w, h = win.card_size()
QCursor.setPos(win.mapToGlobal(QPoint(notify.SHADOW + w // 2, notify.SHADOW + h // 2)))
wait(0.15)
check("passing over: see-through, clicks pass", win.see_through and not win.armed)
wait(0.6)
check("resting on it: usable", win.armed and not win.see_through)
QCursor.setPos(home)
wait(0.2)
check("mouse left: click-through again", not win.armed)
check("live glass", pop.live is True and win.glass is not None)

# --- v4: one banner per chat, progress updates in place, song banners keep their controls
sounds = []
real_play = notify.play
notify.play = sounds.append
pop = notify.Popups(cfg(position="top-left", sound="ding.wav"))
for text in ("one", "two", "three"):
    pop.show(notify.note("Slack", ["Maya", text], "A.Slack!Slack"))
wait(0.3)
check("same chat shares one banner with a count", len(pop.items) == 1 and pop.items[0].item["count"] == 3)
check("every new message still makes a sound", len(sounds) == 3)
dl = dict(tag="dl", group="dl", progress={"value": 0.2, "title": "a.zip", "status": "", "label": "20%"})
pop.show(notify.note("Files", ["Downloading"], "Files!App", **dl))
pop.show(notify.note("Files", ["Downloading"], "Files!App", **{**dl, "progress": {**dl["progress"], "value": 0.8}}))
wait(0.3)
files = [w for w in pop.items if w.item["app"] == "Files"]
check("progress updates the same banner, silently", len(files) == 1 and files[0].item["progress"]["value"] == 0.8
      and len(sounds) == 4)
notify.play = real_play
sent = []
pop.on_media = sent.append
song = pop.show(notify.note("Spotify", ["Song"], "", media=True,
                            actions=[{"label": "pause", "kind": "media", "args": "toggle"}]), sound=False)
wait(0.3)
toggle = [b for b in song.findChildren(notify.QPushButton)][0]
toggle.click()
check("song banner buttons control the player and keep the banner", sent == ["toggle"] and song in pop.items
      and toggle.text() == notify.GLYPH["play"])

# --- v4: Dynamic Island follows the player, rests before it reacts, and steps aside when off
class FakeMedia:
    state = {"title": "All Again", "artist": "Rose Gray", "album": "Album", "app": "Spotify", "aumid": "", "key": ("x",),
             "cover": b"", "playing": True, "paused": False, "position": 30.0, "stamp": time.time(), "duration": 200.0,
             "shuffle": False, "repeat": 0, "can": {"toggle": True, "next": True, "prev": True, "seek": True,
                                                   "shuffle": True, "repeat": True}}
    sent = []

    def send(self, *command):
        self.sent.append(command)


fake = FakeMedia()
ic = cfg()
island = notify.Island(ic, fake)
wait(2.0, lambda: island.isVisible() and island.alpha > 0.9 and abs(island.vh) < 1)
check("island shows while something plays", island.isVisible() and island.alpha > 0.9)
check("island is compact until you rest on it", abs(island.h - notify.Island.COMPACT[1]) < 2 and not island.armed)
home = QCursor.pos()
QCursor.setPos(island.mapToGlobal(island.pill().center().toPoint()))
wait(1.2)
check("resting on the island expands it", island.armed and island.h > notify.Island.EXPANDED[1] - 4)
toggle = island.rects.get("toggle")
if toggle:
    click(island, toggle.center())
check("island play/pause reaches the player", ("toggle",) in fake.sent)
QCursor.setPos(home)
ic["island"] = False
wait(1.0)
check("island off: it goes away", not island.isVisible())
fake.state = None

# --- settings: every page renders, presets and resets work, materials apply
notify.save = lambda c: None
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
c = cfg()
settings = notify.Settings(c, notify.Popups(c))
settings.show()
for row in range(settings.nav.count()):
    settings.nav.setCurrentRow(row)
    wait(0.05)
check("all settings pages render", settings.pages.count() == settings.nav.count())
settings.apply(notify.MATERIALS["Clear"])
check("material applies", c["blur"] == 3 and c["refraction"] == 87)
c.update(tint="#ff0000", width=500)
QInputDialog.getText = staticmethod(lambda *a, **k: ("My red", True))
settings.save_preset()
settings.reset(notify.COLOR_KEYS, "colours")
check("reset colours keeps other settings", c["tint"] == notify.DEFAULTS["tint"] and c["width"] == 500)
settings.presets.setCurrentText("My red")
settings.load_preset(0)
check("own preset restores", c["tint"] == "#ff0000")
settings.presets.setCurrentText("Dark glass")
settings.load_preset(0)
check("built-in look applies", c["tint"] == "#0b0d14")
c["muted_apps"]["A.Slack!Slack"] = "Slack"
settings.unmute("A.Slack!Slack")
check("unmute", not c["muted_apps"])

# --- history panel
history = notify.History()
opened = []
for age, name, texts in [(4000, "Discord", ["#general", "Sam: game tonight?"]), (20, "Chrome", ["Gmail", "Your flight is confirmed"])]:
    history.add(notify.note(name, texts, time=time.time() - age))
panel = notify.HistoryPanel(c, history, opened.append)
panel.open()
check("opening the panel marks all read", history.unread == 0)
panel.search.setText("flight")
wait(0.1)
rows = [panel.rows.itemAt(i).widget() for i in range(panel.rows.count()) if isinstance(panel.rows.itemAt(i).widget(), notify.Row)]
check("search finds one", len(rows) == 1 and rows[0].item["app"] == "Chrome")
rows[0].on_open(rows[0].item)
check("clicking a row opens it", opened and opened[0]["app"] == "Chrome")

# --- updater: finds, verifies and installs; rejects tampered files
folder = Path(tempfile.mkdtemp())
payload = b"pretend installer"
(folder / "Setup-9.9.9.exe").write_bytes(payload)
info = {"version": "9.9.9", "installer": "Setup-9.9.9.exe", "sha256": hashlib.sha256(payload).hexdigest()}
(folder / "latest.json").write_text(json.dumps(info))
check("update found", notify.check_update(str(folder))["version"] == "9.9.9")
try:
    notify.download_update(str(folder), {**info, "sha256": "0" * 64})
    check("tampered update rejected", False)
except ValueError:
    check("tampered update rejected", True)

# --- start with Windows: write, read back, put the exact original back
original = notify.startup_command()
try:
    notify.set_startup(True)
    check("startup entry written", "--tray" in (notify.startup_command() or ""))
finally:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, notify.RUN) as k:
        if original is None:
            winreg.DeleteValue(k, notify.RUN_NAME)
        else:
            winreg.SetValueEx(k, notify.RUN_NAME, 0, winreg.REG_SZ, original)
check("startup entry restored", notify.startup_command() == original)

print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
