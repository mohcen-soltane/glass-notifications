"""The Dynamic Island for whatever is playing."""
from ..config import save
from ..focus import pointer_state
from ..media import GLYPH, Media, cover_and_theme, fmt_time
from ..optics import LENS, refract, region_backdrop, rounded
from ..system import busy_screen, icon_for, mouse_down, open_app, reduced_motion
from ..ui.common import AppIcon, GpuDot, STYLE, T, icon_font, paint_flow, paint_glow, paint_layers, pick_screen
import ctypes
import math
import time
from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QWidget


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
