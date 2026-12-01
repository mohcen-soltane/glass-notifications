"""Behaviour checks that need real windows: python tests/check_gui.py   (python notify.py --test covers the logic)

Uses a simulated mouse pointer, so it never moves yours and your own mouse use can't upset it. Never touches
your config or registry for good: anything it changes is put back.
"""
import hashlib
import json
import sys
import tempfile
import time
import winreg
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from glassnotify.testing import G, patch  # noqa: E402
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QCursor, QMouseEvent
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

app = QApplication([])
pointer = [QPoint(-9999, -9999)]  # the simulated mouse: far away until a check moves it
QCursor.pos = staticmethod(lambda: QPoint(pointer[0]))
patch("mouse_down", lambda: False)
patch("CONFIG", Path(tempfile.mkdtemp()) / "config.json")  # never the real settings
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
    return {**G.DEFAULTS, "banner_backup": {}, "presets": {}, "muted_apps": {}, "seen_apps": {}, "sound": "", **more}


# --- clicking a banner opens the original, buttons press the original's buttons, off the main thread
real_activate, real_remove = G.activate, G.remove_original
calls = []
patch("activate", lambda aumid, launch: calls.append(("open", aumid, launch)))
patch("remove_original", lambda nid: calls.append(("remove", nid)))
pop = G.Popups(cfg(click_shield=False, position="top-left"))
item = G.note("Slack", ["Maya", "hi"], "A.Slack!Slack", nid=7, launch=("protocol", "slack://channel?id=C1"),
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
button = [b for b in win.findChildren(G.QPushButton) if b.text() == "Mark read"]
check("action button shown", len(button) == 1)
button[0].click()
wait(1, lambda: len(calls) >= 2)
check("button runs the toast's own action", calls[:2] == [("open", "A.Slack!Slack", ("foreground", "read")), ("remove", 7)])
check("banner closes after a button", win not in pop.items)
patch("activate", real_activate)
patch("remove_original", real_remove)

# --- calls stay, ordinary banners time out
pop = G.Popups(cfg(duration_seconds=1, position="top-left"))
call = pop.show(G.note("Teams", ["Incoming call"], scenario="incomingCall"))
plain = pop.show(G.note("Chrome", ["Hello"]))
wait(1.6)
check("ordinary banner times out", plain not in pop.items)
check("call banner stays until handled", call in pop.items)
pop.close(call)

# --- stay out of the way: held while busy, clicks pass through until the mouse rests
pop = G.Popups(cfg(position="top-left"))
busy = [True]
real_busy = G.busy_screen
patch("busy_screen", lambda: busy[0])
pop.request(G.note("Slack", ["Held"]))
check("held while a full-screen app is up", not pop.items and len(pop.waiting) == 1)
busy[0] = False
pop.flush()
patch("busy_screen", real_busy)
win = pop.items[0] if pop.items else None
check("shown once free", win is not None)
wait(1.2)
home = QPoint(-9999, -9999)
w, h = win.card_size()
pointer.__setitem__(0, win.mapToGlobal(QPoint(G.SHADOW + w // 2, G.SHADOW + h // 2)))
wait(0.15)
check("passing over: see-through, clicks pass", win.see_through and not win.armed)
wait(0.6)
check("resting on it: usable", win.armed and not win.see_through)
pointer.__setitem__(0, home)
wait(0.2)
check("mouse left: click-through again", not win.armed)
start = win.mapToGlobal(QPoint(G.SHADOW + 20, G.SHADOW + h // 2))
for i in range(30):  # a real hand never holds still: drift 3 px every 30 ms while on the banner
    pointer.__setitem__(0, start + QPoint(3 * i, (i % 3) - 1))
    wait(0.03)
check("a moving hand on it still makes it usable (and shows the close button)", win.armed and win.close.isVisible())
pointer.__setitem__(0, home)
wait(0.2)
check("live glass", pop.live is True and win.glass is not None)

# --- v4: one banner per chat, progress updates in place, song banners keep their controls
sounds = []
real_play = G.play
patch("play", sounds.append)
pop = G.Popups(cfg(position="top-left", sound="ding.wav", duration_seconds=60))  # no time-outs mid-check
for text in ("one", "two", "three"):
    pop.show(G.note("Slack", ["Maya", text], "A.Slack!Slack"))
wait(0.3)
check("same chat shares one banner with a count", len(pop.items) == 1 and pop.items[0].item["count"] == 3)
check("every new message still makes a sound", len(sounds) == 3)
dl = dict(tag="dl", group="dl", progress={"value": 0.2, "title": "a.zip", "status": "", "label": "20%"})
pop.show(G.note("Files", ["Downloading"], "Files!App", **dl))
pop.show(G.note("Files", ["Downloading"], "Files!App", **{**dl, "progress": {**dl["progress"], "value": 0.8}}))
wait(0.3)
files = [w for w in pop.items if w.item["app"] == "Files"]
check("progress updates the same banner, silently", len(files) == 1 and files[0].item["progress"]["value"] == 0.8
      and len(sounds) == 4)
patch("play", real_play)
sent = []
pop.on_media = lambda command, player=None: sent.append(command)
song = pop.show(G.note("Spotify", ["Song"], "", media=True,
                            actions=[{"label": "pause", "kind": "media", "args": "toggle"}]), sound=False)
wait(0.3)
toggle = [b for b in song.findChildren(G.QPushButton)][0]
toggle.click()
check("song banner buttons control the player and keep the banner", sent == ["toggle"] and song in pop.items
      and toggle.text() == G.GLYPH["play"])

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
island = G.Island(ic, fake)
wait(2.0, lambda: island.isVisible() and island.alpha > 0.9 and abs(island.vh) < 1)
check("island shows while something plays", island.isVisible() and island.alpha > 0.9)
check("island is compact until you rest on it", abs(island.h - G.Island.COMPACT[1]) < 2 and not island.armed)
home = QPoint(-9999, -9999)
pointer.__setitem__(0, island.mapToGlobal(island.pill().center().toPoint()))
wait(1.2)
check("resting on the island expands it", island.armed and island.h > G.Island.EXPANDED[1] - 4)
toggle = island.rects.get("toggle")
if toggle:
    click(island, toggle.center())
check("island play/pause reaches the player", ("toggle",) in fake.sent)
pointer.__setitem__(0, home)
ic["island"] = False
wait(1.0)
check("island off: it goes away", not island.isVisible())
fake.state = None

# --- settings: every page renders, presets and resets work, materials apply
patch("save", lambda c: None)
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
c = cfg()
settings = G.Settings(c, G.Popups(c))
settings.show()
for row in range(settings.nav.count()):
    settings.nav.setCurrentRow(row)
    wait(0.05)
check("all settings pages render", settings.pages.count() == settings.nav.count())
settings.apply(G.MATERIALS["Clear"])
check("material applies", c["blur"] == 3 and c["refraction"] == 87)
c.update(tint="#ff0000", width=500)
QInputDialog.getText = staticmethod(lambda *a, **k: ("My red", True))
settings.save_preset()
settings.reset(G.COLOR_KEYS, "colours")
check("reset colours keeps other settings", c["tint"] == G.DEFAULTS["tint"] and c["width"] == 500)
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
history = G.History()
opened = []
for age, name, texts in [(4000, "Discord", ["#general", "Sam: game tonight?"]), (20, "Chrome", ["Gmail", "Your flight is confirmed"])]:
    history.add(G.note(name, texts, time=time.time() - age))
panel = G.HistoryPanel(c, history, opened.append)
panel.open()
check("opening the panel marks all read", history.unread == 0)
panel.search.setText("flight")
wait(0.1)
rows = [panel.rows.itemAt(i).widget() for i in range(panel.rows.count()) if isinstance(panel.rows.itemAt(i).widget(), G.Row)]
check("search finds one", len(rows) == 1 and rows[0].item["app"] == "Chrome")
rows[0].on_open(rows[0].item)
check("clicking a row opens it", opened and opened[0]["app"] == "Chrome")

# --- updater: finds, verifies and installs; rejects tampered files
folder = Path(tempfile.mkdtemp())
payload = b"pretend installer"
(folder / "GlassNotifications-Setup-9.9.9.exe").write_bytes(payload)
info = {"version": "9.9.9", "installer": "GlassNotifications-Setup-9.9.9.exe", "sha256": hashlib.sha256(payload).hexdigest()}
(folder / "latest.json").write_text(json.dumps(info))
check("update found", G.check_update(str(folder))["version"] == "9.9.9")
try:
    G.download_update(str(folder), {**info, "sha256": "0" * 64})
    check("tampered update rejected", False)
except ValueError:
    check("tampered update rejected", True)

# --- start with Windows: write, read back, put the exact original back
original = G.startup_command()
try:
    G.set_startup(True)
    check("startup entry written", "--tray" in (G.startup_command() or ""))
finally:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, G.RUN) as k:
        if original is None:
            winreg.DeleteValue(k, G.RUN_NAME)
        else:
            winreg.SetValueEx(k, G.RUN_NAME, 0, winreg.REG_SZ, original)
check("startup entry restored", G.startup_command() == original)

print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
