"""Render the intro video with the app's own drawing code, a voice-over and a synthesized soundtrack.

python make_video.py               -> dist/GlassNotifications-intro.mp4 (1080p, 30 fps, ~54 s)
python make_video.py --stills 5 14 -> PNG frames at those video seconds, for checking a scene

Needs: pip install imageio-ffmpeg edge-tts numpy (edge-tts sends the voice-over text to Microsoft's speech service).
"""
import asyncio
import hashlib
import math
import subprocess
import sys
import time
import wave
from pathlib import Path

import edge_tts
import imageio_ffmpeg
import numpy as np
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPen, QPixmap, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QApplication, QWidget

import notify

W, H, FPS = 1920, 1080, 30
LENGTH = 43.5  # in scene time; every scene time below is in these units
SPEED = 0.8  # scene time runs at 80% so the voice-over has room: the video is LENGTH / SPEED seconds
PAD = 160  # the wallpaper is drawn bigger than the frame so glass near the edges still has something to blur
OUT = Path(__file__).parent / "dist" / "GlassNotifications-intro.mp4"
BUILD = Path(__file__).parent / "build" / "video"
VOICE, VOICE_RATE = "en-US-AndrewMultilingualNeural", "+8%"
LINES = [  # (scene time, text)
    (0.3, "Meet Glass Notifications."),
    (2.0, "Because your notifications deserve better than a grey box."),
    (5.0, "Slack, Chrome, Discord... every ping now lands as gorgeous liquid glass. Real app icons. A little bounce. Very fancy."),
    (12.3, "Move your mouse, and the light follows. Like a tiny, polite sun."),
    (16.0, "Real refraction. Your old notifications could never."),
    (19.2, "Three monitors? Pick any screen, any corner. Finally, that side monitor has a real job."),
    (25.3, "Make it yours: blur, tint, shine, fonts, sounds, presets. Or just pick Sunset, and look busy."),
    (32.4, "Click it, and boom: you're in the exact chat, channel, or email."),
    (37.1, "Glass Notifications. Starts with Windows, works on any monitor, and makes your desktop look expensive. Get it now!"),
]
POPS, CLICKS = [5.0, 6.3, 7.6, 32.2], [33.9]  # scene times of banner arrivals and the click
notify.save = lambda cfg: None  # the settings window must not touch the real config
CFG = {**notify.DEFAULTS, "banner_backup": {}, "presets": {}, "muted_apps": {}, "light_follow": False, "sound": "",
       "live_glass": False, "click_shield": False,
       "width": 440, "padding": 16, "title_size": 13, "text_size": 12, "app_size": 10}
SLACK = next((a for a in notify.known_apps() if "slack" in a.lower()), "")


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def ease(t):
    return 1 - (1 - clamp(t)) ** 3


def spring(t):
    t, c = clamp(t), 1.70158 * 1.3
    return 1 + (c + 1) * (t - 1) ** 3 + c * (t - 1) ** 2


def shown(t, start, end, edge=0.45):
    """0 -> 1 -> 0 visibility for something on screen from start to end."""
    return min(ease((t - start) / edge), 1 - ease((t - end + edge) / edge))


def font(px, weight=QFont.Normal):
    f = QFont("Segoe UI", 10, weight)
    f.setPixelSize(px)
    return f


def wallpaper(t, stripes=False):
    pix = QPixmap(W + 2 * PAD, H + 2 * PAD)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    base = QLinearGradient(0, 0, pix.width(), pix.height())
    base.setColorAt(0, QColor("#1e1b4b"))
    base.setColorAt(1, QColor("#082f49"))
    p.fillRect(pix.rect(), base)
    p.setPen(Qt.NoPen)
    for i, (fx, fy, fr, color) in enumerate([(0.18, 0.3, 0.34, "#ec4899"), (0.6, 0.78, 0.32, "#06b6d4"),
                                             (0.82, 0.22, 0.3, "#8b5cf6"), (0.42, 0.08, 0.2, "#f59e0b"),
                                             (0.9, 0.85, 0.22, "#3b82f6")]):
        cx = (fx + 0.05 * math.sin(t * 0.35 + i * 1.7)) * pix.width()
        cy = (fy + 0.06 * math.cos(t * 0.3 + i * 2.1)) * pix.height()
        rad = fr * pix.width()
        blob = QRadialGradient(cx, cy, rad)
        blob.setColorAt(0, QColor(color))
        blob.setColorAt(1, QColor(0, 0, 0, 0))
        p.setBrush(blob)
        p.drawEllipse(QPointF(cx, cy), rad, rad)
    if stripes:  # makes the edge refraction easy to see
        p.setPen(QPen(QColor(255, 255, 255, 70), 5))
        for i in range(-pix.height(), pix.width(), 70):
            p.drawLine(i, pix.height(), i + pix.height(), 0)
    p.end()
    return pix


def banner(app, texts, aumid="", cfg=CFG, **more):
    g = notify.Glass(cfg, notify.note(app, texts, aumid, **more))
    g.setAttribute(Qt.WA_DontShowOnScreen)
    g.show()
    g.ticker.stop()  # the video drives the light and position itself
    return g


def draw_banner(p, g, wall, x, y, opacity=1.0, light=120.0, scale=1.0):
    """Paint banner g with its card's top-left at frame position x, y."""
    s, lens, margin = notify.SHADOW, notify.LENS, 50
    w, h = g.width() - 2 * s, g.height() - 2 * s
    crop = wall.copy(round(x) + PAD - lens - margin, round(y) + PAD - lens - margin, w + 2 * (lens + margin), h + 2 * (lens + margin))
    g.set_backdrop(notify.blur(crop, g.cfg["blur"]).copy(margin, margin, w + 2 * lens, h + 2 * lens))
    g.light = light
    p.save()
    p.setOpacity(opacity)
    p.translate(x + w / 2, y + h / 2)
    p.scale(scale, scale)
    p.translate(-w / 2 - s, -h / 2 - s)
    g.render(p, QPoint(0, 0), renderFlags=QWidget.RenderFlag.DrawChildren)
    p.restore()


def caption(p, t, start, end, text, sub=""):
    a = shown(t, start, end)
    if a <= 0:
        return
    p.save()
    p.setOpacity(a)
    y = H - 170 + 20 * (1 - a)
    for dx, color in [(3, QColor(0, 0, 0, 120)), (0, QColor("white"))]:
        p.setPen(color)
        p.setFont(font(54, QFont.DemiBold))
        p.drawText(QPointF(120 + dx, y + dx), text)
        if sub:
            p.setFont(font(30))
            p.setPen(QColor(0, 0, 0, 120) if dx else QColor(255, 255, 255, 210))
            p.drawText(QPointF(122 + dx, y + 52 + dx), sub)
    p.restore()


def cursor(p, x, y, pressed=False):
    arrow = QPolygonF([QPointF(0, 0), QPointF(0, 34), QPointF(9, 26), QPointF(15, 40), QPointF(21, 37), QPointF(15, 24), QPointF(26, 24)])
    p.save()
    p.translate(x, y)
    if pressed:
        p.scale(0.88, 0.88)
    p.setPen(QPen(QColor("black"), 2))
    p.setBrush(QColor("white"))
    p.drawPolygon(arrow)
    p.restore()


class Video:
    def __init__(self):
        self.slack = banner("Slack", ["Maya Chen", "Are we still on for the design review at 3?"], SLACK)
        clear = {**CFG, "blur": 5, "refraction": 100, "tint_opacity": 8}  # near-clear glass shows the refraction best
        self.lens = banner("Slack", ["Maya Chen", "Are we still on for the design review at 3?"], SLACK, clear)
        self.stack = [banner("Slack", ["Maya Chen", "Are we still on for the design review at 3?"], SLACK),
                      banner("Google Chrome", ["Gmail · Alex Rivera", "Your flight to Lisbon is confirmed. Booking LX-2041"], "Chrome"),
                      banner("Discord", ["#general", "Sam: who's up for a game tonight?"], "com.squirrel.Discord.Discord")]
        self.icon = notify.app_icon(256).pixmap(256)
        self.settings = self.settings_shots()

    def settings_shots(self):
        cfg = {**notify.DEFAULTS, "banner_backup": {}, "presets": {}, "muted_apps": {}, "light_follow": False, "sound": ""}
        win = notify.Settings(cfg, notify.Popups(cfg))
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.resize(1180, 820)
        win.show()
        win.nav.setCurrentRow(1)
        shots = []
        for name in ["Liquid Glass", "Frosted blue", "Sunset", "Liquid Glass (light)"]:
            win.apply({k: notify.DEFAULTS[k] for k in notify.LOOK_KEYS} | notify.THEMES[name])
            win.preview.card.light = 135
            QApplication.processEvents()
            shots.append(win.grab())
        return shots

    def frame(self, t):
        img = QImage(W, H, QImage.Format_RGB32)
        p = QPainter(img)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        stripes = 12 <= t < 19
        wall = wallpaper(t, stripes)
        p.drawPixmap(-PAD, -PAD, wall)
        if t < 4.6:
            self.title(p, t)
        elif t < 12:
            self.arrivals(p, t, wall)
        elif t < 19:
            self.light(p, t, wall)
        elif t < 25:
            self.monitors(p, t)
        elif t < 32:
            self.customise(p, t)
        elif t < 37:
            self.click(p, t, wall)
        else:
            self.ending(p, t)
        p.end()
        return img

    def title(self, p, t):
        a = shown(t, 0.2, 4.6)
        p.setOpacity(a)
        size = 220 * spring((t - 0.2) / 0.9)
        p.drawPixmap(QRectF(W / 2 - size / 2, 300 - size / 2 + 110, size, size), self.icon, QRectF(self.icon.rect()))
        p.setOpacity(a * ease((t - 0.7) / 0.6))
        p.setPen(QColor("white"))
        p.setFont(font(104, QFont.DemiBold))
        p.drawText(QRectF(0, 560, W, 130), Qt.AlignCenter, "Glass Notifications")
        p.setOpacity(a * ease((t - 1.2) / 0.6))
        p.setPen(QColor(255, 255, 255, 215))
        p.setFont(font(40))
        p.drawText(QRectF(0, 690, W, 60), Qt.AlignCenter, "Liquid Glass notifications for Windows")
        p.setOpacity(1)

    def arrivals(self, p, t, wall):
        starts, gap, top, right = [5.0, 6.3, 7.6], 14, 48, W - 48
        out = 1 - ease((t - 11.4) / 0.5)
        for k, g in enumerate(self.stack):
            if t < starts[k]:
                continue
            w, h = g.width() - 2 * notify.SHADOW, g.height() - 2 * notify.SHADOW
            pushed = sum((self.stack[j].height() - 2 * notify.SHADOW + gap) * ease((t - starts[j]) / 0.45)
                         for j in range(k + 1, len(starts)) if t >= starts[j])
            drop = -50 * (1 - spring((t - starts[k]) / 0.6))
            draw_banner(p, g, wall, right - w, top + pushed + drop, clamp((t - starts[k]) / 0.2) * out, 120 + 25 * math.sin(t))
        caption(p, t, 5.0, 11.9, "Every notification, as Liquid Glass", "Real app icons, frosted depth, a springy entrance")

    def light(self, p, t, wall):
        g = self.lens
        w, h = g.width() - 2 * notify.SHADOW, g.height() - 2 * notify.SHADOW
        x, y = W / 2 - w / 2, H / 2 - h / 2 - 60
        zoom = 1 + 1.3 * ease((t - 15.8) / 0.9) - 1.3 * ease((t - 18.2) / 0.6)
        angle = (t - 12.4) * 1.6
        cx, cy = W / 2 + math.cos(angle) * 430, y + h / 2 - math.sin(angle) * 220
        light = math.degrees(math.atan2((y + h / 2) - cy, cx - W / 2))
        p.save()
        p.translate(W / 2, y + h / 2)  # zoom in on the banner
        p.scale(zoom, zoom)
        p.translate(-W / 2, -(y + h / 2))
        draw_banner(p, g, wall, x, y, shown(t, 12.1, 19.0), light)
        p.restore()
        if t < 15.9:
            p.setOpacity(shown(t, 12.4, 15.9, 0.3))
            cursor(p, cx, cy)
            p.setOpacity(1)
        caption(p, t, 12.4, 15.8, "Light that follows your cursor", "The rim catches the light like real glass")
        caption(p, t, 16.0, 18.9, "Edges that bend the world behind", "Real refraction, not just a blur")

    def monitors(self, p, t):
        a = shown(t, 19.0, 25.0)
        p.setOpacity(a)
        scale = 0.27
        ox, oy = (W - (1920 * 2 + 1080) * scale) / 2, 450 - 1920 * scale / 2  # centre the whole desk
        screens = [QRectF(-1920, 0, 1920, 1080), QRectF(0, 0, 1920, 1080), QRectF(1920, -418, 1080, 1920)]
        rects = [QRectF(ox + (r.x() + 1920) * scale, oy + (r.y() + 418) * scale, r.width() * scale, r.height() * scale) for r in screens]
        stops = [(1, "bottom-right", 19.4), (0, "top-left", 20.9), (2, "top-right", 22.3), (1, "top-right", 23.7)]
        current = max((s for s in stops if t >= s[2]), key=lambda s: s[2], default=stops[0])
        previous = stops[max(0, stops.index(current) - 1)]

        def spot(stop):
            r, (bw, bh) = rects[stop[0]], (440 * scale, 110 * scale)
            bx = r.left() + 14 if "left" in stop[1] else r.right() - 14 - bw
            by = r.top() + 14 if stop[1].startswith("top") else r.bottom() - 14 - bh
            return QRectF(bx, by, bw, bh)

        for i, r in enumerate(rects):
            p.setPen(QPen(QColor("#93c5fd") if i == current[0] else QColor(255, 255, 255, 120), 4))
            p.setBrush(QColor(255, 255, 255, 18))
            p.drawRoundedRect(r, 14, 14)
            p.setPen(QColor(255, 255, 255, 170))
            p.setFont(font(26, QFont.DemiBold))
            p.drawText(r, Qt.AlignCenter, str(i + 1))
        k = ease((t - current[2]) / 0.6)
        a_, b_ = spot(previous), spot(current)
        box = QRectF(a_.x() + (b_.x() - a_.x()) * k, a_.y() + (b_.y() - a_.y()) * k, b_.width(), b_.height())
        p.setPen(QPen(QColor(255, 255, 255, 230), 2))
        p.setBrush(QColor(255, 255, 255, 90))
        p.drawRoundedRect(box, 9, 9)
        p.setOpacity(1)
        caption(p, t, 19.2, 24.9, "Any monitor. Any corner.", "Pick the screen and the corner, banners stack neatly")

    def customise(self, p, t):
        a = shown(t, 25.0, 32.0)
        rise = 60 * (1 - ease((t - 25.0) / 0.6))
        shot_w, shot_h = 1180 * 0.78, 820 * 0.78
        x, y = W / 2 - shot_w / 2 + 330, 70 + rise
        p.setOpacity(a)
        p.setPen(Qt.NoPen)
        for i in range(30, 0, -3):  # window shadow
            p.setBrush(QColor(0, 0, 0, 8))
            p.drawRoundedRect(QRectF(x - i, y - i + 14, shot_w + 2 * i, shot_h + 38 + 2 * i), 14 + i, 14 + i)
        p.setBrush(QColor("#1b1d23"))
        p.drawRoundedRect(QRectF(x, y, shot_w, shot_h + 38), 12, 12)
        p.setPen(QColor("#e6e8ee"))
        p.setFont(font(15))
        p.drawText(QRectF(x + 16, y, 400, 38), Qt.AlignVCenter, "Glass Notifications")
        for i, glyph in enumerate(["—", "□", "✕"]):
            p.drawText(QRectF(x + shot_w - 46 * (3 - i), y, 46, 38), Qt.AlignCenter, glyph)
        index = min(len(self.settings) - 1, max(0, int((t - 26.0) / 1.4)))
        blend = clamp((t - 26.0 - index * 1.4) / 0.35) if index else 1
        body = QRectF(x, y + 38, shot_w, shot_h)
        if index:
            p.drawPixmap(body, self.settings[index - 1], QRectF(self.settings[index - 1].rect()))
            p.setOpacity(a * blend)
        p.drawPixmap(body, self.settings[index], QRectF(self.settings[index].rect()))
        p.setOpacity(1)
        p.save()
        p.setOpacity(shown(t, 25.3, 31.9))
        p.setPen(QColor("white"))
        p.setFont(font(56, QFont.DemiBold))
        p.drawText(QRectF(120, 330, 560, 200), Qt.TextWordWrap, "Make it yours")
        p.setFont(font(30))
        p.setPen(QColor(255, 255, 255, 215))
        p.drawText(QRectF(120, 420, 520, 300), Qt.TextWordWrap,
                   "Blur, tint, shine, rim, fonts, sounds and presets, with a live preview.")
        p.restore()

    def click(self, p, t, wall):
        g = self.slack
        w, h = g.width() - 2 * notify.SHADOW, g.height() - 2 * notify.SHADOW
        bx, by = W - 48 - w, 48
        pressed = 33.9 <= t < 34.1
        gone = ease((t - 34.1) / 0.3)
        if t < 34.4:
            drop = -50 * (1 - spring((t - 32.2) / 0.6))
            draw_banner(p, g, wall, bx, by + drop - 30 * gone, clamp((t - 32.2) / 0.2) * (1 - gone), 150,
                        0.97 if pressed else 1)
        k = ease((t - 32.9) / 0.9)
        cx, cy = W * 0.55 + (bx + w * 0.55 - W * 0.55) * k, H * 0.7 + (by + h * 0.6 - H * 0.7) * k
        if t < 34.6:
            cursor(p, cx, cy, pressed)
        self.chat_window(p, t, ease((t - 34.2) / 0.6))
        caption(p, t, 32.4, 36.9, "Click to jump straight to the message",
                "Opens the exact chat, channel or email, just like Windows")

    def chat_window(self, p, t, k):
        if k <= 0:
            return
        x, y, w, h = 300, 90 + 80 * (1 - k), 1320, 620
        p.save()
        p.setOpacity(k * shown(t, 34.2, 36.95))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1a1d21"))
        p.drawRoundedRect(QRectF(x, y, w, h), 14, 14)
        p.setBrush(QColor("#2b1a33"))
        p.drawRoundedRect(QRectF(x, y, 270, h), 14, 14)
        p.drawRect(QRectF(x + 250, y, 20, h))
        p.setFont(font(22, QFont.DemiBold))
        p.setPen(QColor("white"))
        p.drawText(QPointF(x + 28, y + 52), "Design Team")
        p.setFont(font(20))
        for i, channel in enumerate(["# general", "# design-review", "# random", "Maya Chen"]):
            if channel == "# design-review":
                p.setBrush(QColor("#1164a3"))
                p.setPen(Qt.NoPen)
                p.drawRoundedRect(QRectF(x + 12, y + 92 + i * 46, 246, 38), 6, 6)
            p.setPen(QColor("white") if channel == "# design-review" else QColor(255, 255, 255, 170))
            p.drawText(QPointF(x + 28, y + 118 + i * 46), channel)
        p.setPen(QColor("white"))
        p.setFont(font(26, QFont.DemiBold))
        p.drawText(QPointF(x + 300, y + 54), "# design-review")
        p.setPen(QColor(255, 255, 255, 40))
        p.drawLine(QPointF(x + 270, y + 80), QPointF(x + w, y + 80))
        messages = [("Jordan", "Uploaded the new onboarding screens", False),
                    ("Priya", "Looks great! Left a few comments.", False),
                    ("Maya Chen", "Are we still on for the design review at 3?", True)]
        for i, (who, text, focus) in enumerate(messages):
            top = y + 110 + i * 120
            if focus:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(242, 199, 68, round(55 * (0.6 + 0.4 * math.sin(t * 5)))))
                p.drawRoundedRect(QRectF(x + 285, top - 10, w - 305, 100), 8, 8)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(["#4f46e5", "#0d9488", "#db2777"][i]))
            p.drawRoundedRect(QRectF(x + 300, top, 56, 56), 10, 10)
            p.setPen(QColor("white"))
            p.setFont(font(22, QFont.DemiBold))
            p.drawText(QPointF(x + 376, top + 22), who)
            p.setFont(font(22))
            p.setPen(QColor(255, 255, 255, 215))
            p.drawText(QPointF(x + 376, top + 56), text)
        p.restore()

    def ending(self, p, t):
        a = shown(t, 37.0, LENGTH + 1)
        p.setOpacity(a)
        size = 170 * spring((t - 37.0) / 0.8)
        p.drawPixmap(QRectF(W / 2 - size / 2, 300 - size / 2, size, size), self.icon, QRectF(self.icon.rect()))
        p.setPen(QColor("white"))
        p.setFont(font(88, QFont.DemiBold))
        p.drawText(QRectF(0, 420, W, 120), Qt.AlignCenter, "Glass Notifications")
        p.setOpacity(a * ease((t - 37.6) / 0.6))
        p.setFont(font(34))
        p.setPen(QColor(255, 255, 255, 220))
        p.drawText(QRectF(0, 545, W, 60), Qt.AlignCenter, "Any monitor  ·  Liquid Glass  ·  Click-through  ·  Starts with Windows")
        p.setOpacity(a * ease((t - 38.2) / 0.6))
        pill = QRectF(W / 2 - 330, 660, 660, 76)
        p.setPen(QPen(QColor(255, 255, 255, 160), 1.5))
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(pill, 38, 38)
        p.setPen(QColor("white"))
        p.setFont(font(28, QFont.DemiBold))
        p.drawText(pill, Qt.AlignCenter, f"GlassNotifications-Setup-{notify.VERSION}.exe")
        p.setOpacity(1)


# --- Sound ------------------------------------------------------------------------------------
RATE, BPM = 44100, 112


def voice_lines():
    """One mp3 per line, cached by its text so re-renders don't ask the speech service again."""
    BUILD.mkdir(parents=True, exist_ok=True)
    files = []
    for _, text in LINES:
        path = BUILD / (hashlib.sha1(f"{VOICE}|{VOICE_RATE}|{text}".encode()).hexdigest()[:12] + ".mp3")
        for attempt in range(4):  # the free speech service drops requests now and then
            if path.exists() and path.stat().st_size:  # an interrupted download leaves an empty file
                break
            try:
                asyncio.run(edge_tts.Communicate(text, VOICE, rate=VOICE_RATE).save(str(path)))
            except edge_tts.exceptions.EdgeTTSException:
                path.unlink(missing_ok=True)
                if attempt == 3:
                    raise
                time.sleep(3 * (attempt + 1))
        files.append(path)
    return files


def midi(n):
    return 440 * 2 ** ((n - 69) / 12)


def tone(freq, length, decay=None, attack=0.005, detune=0.0):
    t = np.arange(int(length * RATE)) / RATE
    f = freq * (1 + detune)
    sig = np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t) + 0.12 * np.sin(6 * np.pi * f * t)
    env = np.minimum(1, t / attack)
    env *= np.exp(-t / decay) if decay else np.clip((length - t) / 0.4, 0, 1)
    return sig * env


def noise_hit(length, decay, rng, sharpen=1):
    sig = np.diff(rng.standard_normal(int(length * RATE) + sharpen), sharpen)  # differencing tilts noise bright
    return sig * np.exp(-np.arange(len(sig)) / RATE / decay)


def music(seconds):
    """Original upbeat pop loop (C - G - Am - F), plus pops and a click synced to the picture."""
    rng = np.random.default_rng(7)
    n = int(seconds * RATE)
    out = np.zeros((2, n))

    def add(sig, at, gain=1.0, pan=0.0):
        i = int(at * RATE)
        sig = sig[:max(0, n - i)] * gain
        out[0, i:i + len(sig)] += sig * min(1, 1 - pan)
        out[1, i:i + len(sig)] += sig * min(1, 1 + pan)

    beat = 60 / BPM
    bar = 4 * beat
    chords = [(48, (60, 64, 67)), (43, (59, 62, 67)), (45, (57, 60, 64)), (41, (57, 60, 65))]
    bars = math.ceil(seconds / bar)
    kick_t = np.arange(int(0.35 * RATE)) / RATE
    kick = np.sin(2 * np.pi * np.cumsum(45 + 75 * np.exp(-kick_t / 0.03)) / RATE) * np.exp(-kick_t / 0.18)
    for b in range(bars):
        start = b * bar
        root, notes = chords[b % 4]
        for note in notes:  # pad, slightly detuned left/right for width
            add(tone(midi(note), bar + 0.3, attack=0.25, detune=-0.003), start, 0.05, -0.6)
            add(tone(midi(note), bar + 0.3, attack=0.25, detune=0.003), start, 0.05, 0.6)
        for e, on in enumerate([1, 0, 0, 1, 1, 0, 1, 0]):  # bouncy bass
            if on:
                add(tone(midi(root), 0.4, decay=0.22), start + e * beat / 2, 0.35)
        for e in range(8):  # sparkly arpeggio
            note = (notes + (notes[0] + 12,))[[0, 1, 2, 3, 2, 1, 2, 3][e]] + 12
            add(tone(midi(note), 0.3, decay=0.12), start + e * beat / 2, 0.09, 0.4 if e % 2 else -0.4)
        if 3 <= b < bars - 2:  # quiet intro under the title; drums drop in with the first banner
            for q in range(4):
                add(kick, start + q * beat, 0.7)
                add(noise_hit(0.05, 0.015, rng, 2), start + q * beat + beat / 2, 0.035, 0.3)
            for q in (1, 3):
                add(noise_hit(0.2, 0.05, rng), start + q * beat, 0.09)
    pop_t = np.arange(int(0.12 * RATE)) / RATE
    pop = np.sin(2 * np.pi * np.cumsum(500 + 900 * pop_t / 0.12) / RATE) * np.exp(-pop_t / 0.04)
    for at in POPS:
        add(pop, at / SPEED, 0.45)
    tick = np.sin(2 * np.pi * 1800 * pop_t[:800]) * np.exp(-pop_t[:800] / 0.006)
    for at in CLICKS:
        add(tick, at / SPEED, 0.5)
    out *= np.clip((seconds - np.arange(n) / RATE) / 3.0, 0, 1)  # fade out over the last 3 s
    return out / np.abs(out).max() * 0.6


def soundtrack(seconds):
    """Music ducked under the voice-over, loudness-normalised, as one wav."""
    BUILD.mkdir(parents=True, exist_ok=True)
    music_path, mix_path = BUILD / "music.wav", BUILD / "soundtrack.wav"
    with wave.open(str(music_path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes((music(seconds).T * 32767).astype("<i2").tobytes())
    voices = voice_lines()
    graph = [f"[{i + 1}:a]aformat=sample_rates={RATE}:channel_layouts=stereo,adelay=delays={round(at / SPEED * 1000)}:all=1[v{i}]"
             for i, (at, _) in enumerate(LINES)]
    graph += ["".join(f"[v{i}]" for i in range(len(LINES))) + f"amix=inputs={len(LINES)}:normalize=0,volume=1.6[vo]",
              "[vo]asplit=2[key][voice]",
              "[0:a][key]sidechaincompress=threshold=0.02:ratio=12:attack=15:release=400[ducked]",  # music dips under the voice
              "[ducked][voice]amix=inputs=2:normalize=0,loudnorm=I=-15:TP=-1.5:LRA=9[out]"]
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(music_path),
                    *[arg for v in voices for arg in ("-i", str(v))], "-filter_complex", ";".join(graph),
                    "-map", "[out]", "-ar", str(RATE), "-t", f"{seconds:.2f}", str(mix_path)], check=True)
    return mix_path


def main():
    app = QApplication(sys.argv)  # noqa: F841
    video = Video()
    if "--stills" in sys.argv:
        for sec in sys.argv[sys.argv.index("--stills") + 1:]:
            video.frame(float(sec) * SPEED).save(str(OUT.with_name(f"still_{sec}.png")))
        return
    seconds = LENGTH / SPEED
    sound = soundtrack(seconds)
    OUT.parent.mkdir(exist_ok=True)
    ffmpeg = subprocess.Popen([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgra",
                               "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", str(sound), "-map", "0:v", "-map", "1:a",
                               "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                               "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(OUT)], stdin=subprocess.PIPE)
    frames = round(seconds * FPS)
    for i in range(frames):
        img = video.frame(i / FPS * SPEED)  # keep the image alive while its pixels are written
        ffmpeg.stdin.write(bytes(img.constBits()))
        if i % FPS == 0:
            print(f"\r{i // FPS}/{round(seconds)} s", end="", flush=True)
    ffmpeg.stdin.close()
    ffmpeg.wait()
    print("\nVideo:", OUT)


if __name__ == "__main__":
    main()
