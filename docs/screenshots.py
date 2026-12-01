"""Make the README pictures from made-up data over a generated wallpaper: python docs/screenshots.py

Nothing personal ends up in them: no real desktop, notifications or album covers.
"""
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import notify  # noqa: E402
from PySide6.QtCore import QBuffer, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPixmap, QRadialGradient  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
notify.save = lambda cfg: None
CFG = {**notify.DEFAULTS, "banner_backup": {}, "presets": {}, "muted_apps": {}, "seen_apps": {}, "sound": "",
       "live_glass": False, "click_shield": False, "light_follow": False}


def wait(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def wallpaper(w, h):
    pix = QPixmap(w, h)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    base = QLinearGradient(0, 0, w, h)
    base.setColorAt(0, QColor("#1e1b4b"))
    base.setColorAt(1, QColor("#082f49"))
    p.fillRect(pix.rect(), base)
    p.setPen(Qt.NoPen)
    for fx, fy, fr, color in [(0.15, 0.3, 0.35, "#ec4899"), (0.6, 0.8, 0.3, "#06b6d4"), (0.85, 0.2, 0.3, "#8b5cf6"),
                              (0.45, 0.05, 0.22, "#f59e0b")]:
        g = QRadialGradient(fx * w, fy * h, fr * w)
        g.setColorAt(0, QColor(color))
        g.setColorAt(1, QColor(0, 0, 0, 0))
        p.setBrush(g)
        p.drawEllipse(QPointF(fx * w, fy * h), fr * w, fr * w)
    p.end()
    return pix


def album_art():
    """A made-up cover: sunset gradient with a sun."""
    img = QImage(300, 300, QImage.Format_ARGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, 0, 300)
    for at, c in ((0, "#312e81"), (0.55, "#db2777"), (1, "#f59e0b")):
        g.setColorAt(at, QColor(c))
    p.fillRect(img.rect(), g)
    p.setBrush(QColor("#fde68a"))
    p.setPen(Qt.NoPen)
    p.drawEllipse(QPointF(150, 190), 70, 70)
    p.fillRect(0, 230, 300, 70, QColor("#1e1b4b"))
    p.end()
    return img


def backdrop_for(widget_rect, wall):
    """What a banner or island would see behind it: the wallpaper, blurred, with the glass margin."""
    L = notify.LENS
    return notify.blur(wall.copy(widget_rect.adjusted(-L, -L, L, L)), CFG["blur"])


def banners(path):
    wall = wallpaper(520, 560)
    cover = album_art()
    theme = notify.media_theme(notify.palette(cover))
    items = [
        notify.note("Music", ["Golden Hour", "Nova Lane · Midnight Drive"], image=cover, theme=theme, media=True,
                    actions=[{"label": n, "kind": "media", "args": a} for n, a in (("prev", "prev"), ("pause", "toggle"), ("next", "next"))]),
        notify.note("Chat", ["Maya Chen", "Are we still on for the design review at 3?"], subtitle="Design Team", count=3),
        notify.note("Files", ["Downloading"], progress={"value": 0.42, "title": "design-review.pdf", "status": "Downloading", "label": "42%"}),
        notify.note("Mail", ["Alex Rivera", "Your flight to Lisbon is confirmed."],
                    actions=[{"label": "Archive", "kind": "foreground", "args": ""}, {"label": "Mark as read", "kind": "foreground", "args": ""}]),
    ]
    out = QPixmap(wall)
    p = QPainter(out)
    y = 10
    for item in items:
        g = notify.Glass(CFG, item)
        g.setAttribute(Qt.WA_DontShowOnScreen)
        g.show()
        g.ticker.stop()
        w, h = g.card_size()
        card = QRect(80, y + notify.SHADOW, w, h)
        g.set_backdrop(backdrop_for(card, wall))
        p.drawPixmap(80 - notify.SHADOW, y, g.grab())
        y += h + 14
    p.end()
    out.save(str(path))


def island(path):
    wall = wallpaper(560, 260)
    buf = QBuffer()
    buf.open(QBuffer.WriteOnly)
    album_art().save(buf, "PNG")

    class FakeMedia:
        state = {"title": "Golden Hour", "artist": "Nova Lane", "album": "Midnight Drive", "app": "Music", "aumid": "",
                 "key": ("docs",), "cover": bytes(buf.data()), "playing": True, "paused": False, "position": 74.0,
                 "stamp": time.time(), "duration": 212.0, "shuffle": True, "repeat": 2,
                 "can": dict.fromkeys(("toggle", "next", "prev", "seek", "shuffle", "repeat"), True)}

        def send(self, *_):
            pass

    out = QPixmap(wall)
    for name, expanded in (("compact", False), ("expanded", True)):
        isl = notify.Island({**CFG, "island": True}, FakeMedia())
        isl.place = lambda: None  # stay off-screen positioning: we only render it
        isl.setAttribute(Qt.WA_DontShowOnScreen)
        if expanded:
            isl.peek_until = time.time() + 60
        wait(1.6)
        x = (wall.width() - isl.width()) // 2
        isl.bg = backdrop_for(QRect(x + isl.PAD, 10 + isl.PAD, round(isl.EXPANDED[0]), round(isl.EXPANDED[1])), wall)
        isl.glass = None
        wait(0.4)
        shot = isl.grab()
        isl.timer.stop()
        p = QPainter(out)
        if expanded:
            p.drawPixmap(x, 10, shot)
        else:
            p.drawPixmap(x, -30, shot.copy(0, 0, shot.width(), 140))
        p.end()
        if not expanded:
            out.save(str(path).replace(".png", "-compact.png"))
            out = QPixmap(wall)
    out.save(str(path))


def settings(path):
    w = notify.Settings(CFG, notify.Popups(CFG))
    w.resize(960, 780)
    w.show()
    w.nav.setCurrentRow(2)
    wait(0.6)
    w.grab().save(str(path))


banners(HERE / "banners.png")
island(HERE / "island.png")
settings(HERE / "settings.png")
print("saved to", HERE)
