"""Notification banners (Glass) and the stack that places them (Popups).

Banner windows are reused: creating one costs 130-770 ms (its GPU surface, which live glass needs), showing a
reused one costs ~10 ms. The heavy glass work (blur + refraction) runs on optics.WORKER, never on the UI thread
after a banner's first frame.
"""
import ctypes
import logging
import math
import time

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QFontMetrics, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QToolButton, QVBoxLayout, QWidget

from ..focus import pointer_state
from ..media import GLYPH
from ..optics import (LENS, WORKER, backdrop, capture, clip_text, make_glass, place, refract, rounded, scrim_for,
                      spring_curve, average)
from ..system import activate, busy_screen, in_background, mouse_down, play, reduced_motion, remove_original
from ..toasts import STICKY, can_run, run_action
from ..ui.common import Avatar, GpuDot, SHADOW, STYLE, icon_font, paint_flow, paint_layers, pick_screen

# Motion, tuned to feel like iOS banners but quicker: about a third of a second, a hint of overshoot.
ENTER = dict(stiffness=380, damping=28)  # ~0.36 s, ~4 % overshoot
RESTACK = dict(stiffness=520, damping=42)  # ~0.25 s, settles without wobble
ENTER_DROP, EXIT_DROP = 24, 16  # px a banner slides in from / out to
FADE_IN_MS, FADE_OUT_MS, SEE_THROUGH_MS = 120, 140, 100
REST_JITTER = 4  # px the mouse may drift while "resting" on a banner


class Glass(QWidget):
    def __init__(self, cfg, item=None, parent=None):
        flags = Qt.Widget if parent else Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus
        super().__init__(parent, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setCursor(Qt.PointingHandCursor)
        self.top_level = parent is None
        self.on_close = self.on_button = None  # set once by Popups
        self.timer = QTimer(self, singleShot=True)  # auto-dismiss, paused while hovered
        self.ticker = QTimer(self, interval=33, timeout=self.tick)  # mouse, light and live glass
        self.anims, self.done = {}, {}  # one reusable animation per property, and what to do when it finishes
        self.private = False  # left out of screen captures (Windows agreed)
        self.item, self.shield, self.closing, self.job = None, False, False, None  # empty until load()
        if self.top_level and cfg["live_glass"]:
            GpuDot(self)
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(SHADOW, SHADOW, SHADOW, SHADOW)
        self.body = None
        self.shadow = None  # cached drop shadow, per size
        if item is not None:
            self.load(cfg, item)

    # --- content (rebuilt for each notification; the window itself is kept) -------------------------------------
    def load(self, cfg, item):
        self.theme = item["theme"]  # media banners take their colours from the song's cover
        cfg = {**cfg, **self.theme}
        self.cfg, self.item, self.aumid = cfg, item, item["aumid"]
        self.bg = self.glass = self.job = self.fingerprint = self.screen_ = None
        self.target_corner = QPoint()
        self.scrim = (QColor("black"), 0)
        self.hovered = self.pressed = self.closing = self.see_through = self.live = False
        self.armed, self.rest_since, self.rest_at, self.frames, self.light = True, None, None, 0, 120.0
        self.action, self.menu_items = None, []
        self.nid, self.launch = item["nid"], item["launch"]  # the original toast, for clicking through to it
        self.sticky = item["scenario"] in STICKY
        self.shield = cfg["click_shield"] and self.top_level  # the settings preview always takes the mouse
        for a in self.anims.values():
            a.stop()
        self.done.clear()
        self.timer.stop()
        self.timer.setInterval(0)
        self.setWindowOpacity(1)
        texts = item["texts"] or [item["app"]]
        self.setAccessibleName(f"Notification from {item['app']}: " + ". ".join(texts))
        if self.body is not None:
            self.root.removeWidget(self.body)
            self.body.deleteLater()
        self.body = self.build(cfg, item, texts)
        self.root.addWidget(self.body)
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)  # a reused window: let it take the new content's height
        self.setFixedWidth(cfg["width"] + 2 * SHADOW)
        self.adjustSize()
        self.shadow = None

    def build(self, cfg, item, texts):
        body = QWidget(self)
        body.setAttribute(Qt.WA_TranslucentBackground)
        p = cfg["padding"]
        row = QHBoxLayout(body)
        row.setContentsMargins(p, p, p - 4, p)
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
        self.progress = None
        if item["progress"]:
            self.progress = ProgressLine(item["progress"], cfg)
            col.addWidget(self.progress)
        if item["hero"]:
            picture = Picture(item["hero"], cfg["width"] - 2 * p - round(cfg["title_size"] * 3.5) - 12)
            if picture.ok:
                col.addWidget(picture)
        buttons = [a for a in item["actions"] if can_run(item, a) and (a["kind"] != "media" or a["label"] in GLYPH)]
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
        return body

    def update_progress(self, item):
        """A newer value for the same progress notification: just move the bar."""
        self.item, self.nid, self.launch = item, item["nid"], item["launch"]
        if self.progress is not None:
            self.progress.progress = item["progress"]
            self.progress.update()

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

    # --- glass -----------------------------------------------------------------------------------------------
    def set_backdrop(self, pix):
        """Blurred background behind the card (QPixmap or QImage, with LENS px extra on every side): bend it now."""
        if pix is None:
            return
        self.bg = pix
        w, h = self.card_size()
        self.apply_glass(refract(pix, w, h, self.cfg), average(pix))

    def apply_glass(self, glass, mean):
        self.glass = QPixmap.fromImage(glass)
        if self.cfg["auto_contrast"]:
            self.scrim = scrim_for(mean, self.cfg)
        self.update()

    def refresh_live(self, force=False):
        """Live glass: grab what's behind the card now (cheap), blur and bend it on the worker thread."""
        if self.screen_ is None or (self.job is not None and not force):
            return
        corner = self.mapToGlobal(QPoint(SHADOW, SHADOW)) if self.isVisible() else self.target_corner
        w, h = self.card_size()
        raw, self.fingerprint = capture(self.screen_, corner.x(), corner.y(), w, h, self.cfg["blur"],
                                        None if force else self.fingerprint)
        if raw is not None:
            self.job = WORKER.submit(make_glass, raw, dict(self.cfg))

    def collect_glass(self):
        if self.job is not None and self.job.done():
            job, self.job = self.job, None
            try:
                glass, _, mean = job.result()
            except Exception:
                logging.exception("glass refresh failed")
                return
            self.apply_glass(glass, mean)

    def make_private(self):
        """Leave this banner out of screenshots and screen shares (WDA_EXCLUDEFROMCAPTURE). True if Windows agreed."""
        self.private = bool(ctypes.windll.user32.SetWindowDisplayAffinity(int(self.winId()), 0x11))
        return self.private

    def set_click_through(self, on):
        hwnd = int(self.winId())
        ex = ctypes.windll.user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        ctypes.windll.user32.SetWindowLongW(hwnd, -20, ex | 0x20 if on else ex & ~0x20)  # WS_EX_TRANSPARENT

    def showEvent(self, event):
        self.armed = not self.shield
        self.set_click_through(self.shield)  # set both ways: a reused window may carry the last banner's state
        if self.top_level and self.item is not None:
            self.ticker.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.ticker.stop()  # pooled windows sleep
        super().hideEvent(event)

    def card_size(self):
        return self.width() - 2 * SHADOW, self.height() - 2 * SHADOW

    # --- motion ----------------------------------------------------------------------------------------------
    def move_to(self, x, y, screen, blurred, enter=False):
        """Place the card's top-left at x, y (screen coordinates). blurred: monitor snapshot, unused with live glass."""
        g, s = screen.geometry(), SHADOW
        w, h = self.card_size()
        self.screen_, self.target_corner = screen, QPoint(x, y)
        if self.live:
            if enter or self.glass is None:  # grab now; the worker blurs and bends it while the banner fades in
                raw, self.fingerprint = capture(screen, x, y, w, h, self.cfg["blur"])
                if raw is not None:
                    if self.job is not None:
                        self.job.cancel()
                    self.job = WORKER.submit(make_glass, raw, dict(self.cfg))
                    QTimer.singleShot(20, self.collect_glass)  # sooner than the next tick
            else:
                self.fingerprint = None  # moving: look again once it settles
        elif blurred is not None:  # blurred is padded by LENS, so the padded crop starts right at the card's own offset
            k = blurred.width() / (g.width() + 2 * LENS)
            self.set_backdrop(blurred.copy(QRect(round((x - g.x()) * k), round((y - g.y()) * k),
                                                 round((w + 2 * LENS) * k), round((h + 2 * LENS) * k))))
        target = QPoint(x - s, y - s)
        running = self.moving()
        if reduced_motion() or (not self.isVisible() and not enter):  # e.g. a hidden reused window taking over
            if running:
                self.anims[b"pos"].stop()
            self.move(target)
            self.setWindowOpacity(1)
        elif enter:  # drops in on a damped spring, like an iOS banner
            self.move(target + QPoint(0, -ENTER_DROP if self.cfg["position"].startswith("top") else ENTER_DROP))
            self.setWindowOpacity(0)
            self.animate(b"windowOpacity", 1, FADE_IN_MS)
            self.animate(b"pos", target, spring=ENTER)
        elif (self.anims[b"pos"].endValue() != target) if running else (self.pos() != target):
            self.animate(b"pos", target, spring=RESTACK)

    def animate(self, prop, end, ms=200, curve=QEasingCurve.OutCubic, done=None, spring=None):
        """Run (or retarget) this property's one animation. spring: dict(stiffness=..., damping=...)."""
        a = self.anims.get(prop)
        if a is None:
            a = self.anims[prop] = QPropertyAnimation(self, prop, self)
            a.finished.connect(lambda prop=prop: self.finished(prop))
        a.stop()
        a.setKeyValues([])
        start = self.pos() if prop == b"pos" else self.windowOpacity()
        a.setStartValue(start)
        a.setEndValue(end)
        if spring:
            points, settle = spring_curve(**spring)
            a.setDuration(round(settle * 1000))
            a.setEasingCurve(QEasingCurve.Linear)
            for i, t in enumerate(points[1:-1], 1):
                a.setKeyValueAt(i / (len(points) - 1), QPoint(round(start.x() + (end.x() - start.x()) * t),
                                                               round(start.y() + (end.y() - start.y()) * t)))
        else:
            a.setDuration(ms)
            a.setEasingCurve(curve)
        self.done[prop] = done
        a.start()

    def finished(self, prop):
        callback = self.done.pop(prop, None)
        if callback:
            callback()

    def moving(self):
        a = self.anims.get(b"pos")
        return a is not None and a.state() == QPropertyAnimation.Running

    def fade_out(self, done):
        self.closing = True
        self.ticker.stop()
        if self.job is not None:
            self.job.cancel()
            self.job = None
        if reduced_motion():
            done()
            return
        away = QPoint(0, -EXIT_DROP if self.cfg["position"].startswith("top") else EXIT_DROP)
        self.animate(b"pos", self.pos() + away, FADE_OUT_MS, QEasingCurve.InCubic)
        self.animate(b"windowOpacity", 0, FADE_OUT_MS, QEasingCurve.InCubic, done)  # exits faster than it enters

    # --- mouse -----------------------------------------------------------------------------------------------
    def tick(self):
        if self.closing or not self.isVisible():
            return
        self.collect_glass()
        mouse = QCursor.pos()
        w, h = self.card_size()
        corner = self.mapToGlobal(QPoint(SHADOW, SHADOW))
        inside = QRect(corner.x(), corner.y(), w, h).contains(mouse)
        pressed = mouse_down()
        now = time.monotonic()
        held = pressed and self.armed and inside  # a press that started on the armed banner keeps it armed
        drifted = self.rest_at is not None and (abs(mouse.x() - self.rest_at.x()) > REST_JITTER
                                                or abs(mouse.y() - self.rest_at.y()) > REST_JITTER)
        if not inside or (pressed and not held):
            self.rest_since, self.rest_at = (now, mouse) if inside else (None, None)
        elif self.rest_since is None or (drifted and not self.armed):  # still moving across it: not resting yet
            self.rest_since, self.rest_at = now, mouse
        rested = (now - self.rest_since) * 1000 if self.rest_since is not None else 0
        armed, hovered, see_through = pointer_state(self.shield, inside, pressed and not held, rested, self.cfg["arm_ms"])
        if held:
            armed, hovered, see_through = True, True, False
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
                self.animate(b"windowOpacity", opacity, SEE_THROUGH_MS)
        if self.cfg["light_follow"] and not reduced_motion():
            self.follow_light(mouse)
        self.frames += 1
        if self.theme and not reduced_motion():
            self.update()  # the cover's colours drift inside the glass
        if self.live and self.frames % 6 == 0 and not self.moving():  # live glass, about 5 times a second
            self.refresh_live()

    def follow_light(self, mouse):
        center = self.mapToGlobal(self.rect().center())
        target = math.degrees(math.atan2(center.y() - mouse.y(), mouse.x() - center.x()))
        turn = (target - self.light + 180) % 360 - 180
        if abs(turn) > 0.5:
            self.light += turn * 0.2  # eased, so the highlight glides instead of snapping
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
        if event.button() != Qt.LeftButton or not self.pressed:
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
        menu.setAttribute(Qt.WA_DeleteOnClose)
        menu.setStyleSheet(STYLE.replace("#root *", "QMenu"))
        for text, fn in self.menu_items:
            menu.addAction(QAction(text, menu, triggered=fn))
        self.timer.stop()
        menu.exec(event.globalPos())

    # --- drawing ---------------------------------------------------------------------------------------------
    def shadow_pixmap(self, card, r):
        """The soft drop shadow, drawn once per size instead of nine rounded rectangles every frame."""
        key = (self.width(), self.height(), r)
        if self.shadow is None or self.shadow[0] != key:
            pix = QPixmap(self.size())
            pix.fill(Qt.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            for i in range(SHADOW, 0, -2):
                p.setBrush(QColor(0, 0, 0, 6))
                p.drawRoundedRect(card.adjusted(-i, -i + 8, i, i + 8), r + i, r + i)
            p.end()
            self.shadow = (key, pix)
        return self.shadow[1]

    def paintEvent(self, _):
        if self.item is None:
            return
        c, s = self.cfg, SHADOW
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        card = QRectF(self.rect()).adjusted(s, s, -s, -s)
        r = min(c["corner_radius"], card.height() / 2)
        p.drawPixmap(0, 0, self.shadow_pixmap(card, r))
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


class Popups:
    def __init__(self, cfg):
        self.cfg, self.items, self.alive, self.blurred, self.screen = cfg, [], set(), None, None
        self.live = None  # can banners be left out of captures on this PC? (None until the first window is made)
        self.pool = []  # hidden banner windows, ready to reuse
        self.waiting = []  # notifications held back while you're busy
        self.allowed = lambda item: True  # set by the app: still wanted when shown? (not muted or paused since)
        self.on_open = None  # called with the item when a banner is clicked through (removes it from history)
        self.menu_for = None  # item -> [(text, callback)] for a banner's right-click menu
        self.on_media = None  # called with "prev" / "toggle" / "next" from a song banner's buttons

    # --- the window pool -------------------------------------------------------------------------------------
    def new_window(self):
        win = Glass(self.cfg)
        win.made_live = bool(self.cfg["live_glass"])  # has the GPU surface live glass needs
        win.on_close, win.on_button = self.close, self.press
        win.timer.timeout.connect(lambda: self.close(win))
        if self.cfg["live_glass"]:
            win.setGeometry(-30000, -30000, 40, 40)  # shown once off-screen: creates its GPU surface now
            win.setWindowOpacity(0)
            win.show()
            private = win.make_private()
            win.hide()
            if self.live is None:
                self.live = private
                logging.info("live glass %s", "on" if private else "unavailable, using snapshots")
        return win

    def prewarm(self, count=None):
        """Make banner windows ahead of time, one per call (each costs up to ~0.8 s), so none is made on arrival."""
        if len(self.pool) + len(self.alive) < (count or self.cfg["max_visible"] + 1):
            self.pool.append(self.new_window())
            return True
        return False

    def take(self, item):
        self.pool = [w for w in self.pool if w.made_live == bool(self.cfg["live_glass"]) or w.deleteLater()]
        win = self.pool.pop() if self.pool else self.new_window()
        win.load(self.cfg, item)
        win.live = bool(self.cfg["live_glass"] and self.live and win.private)
        return win

    def release(self, win):
        self.alive.discard(win)
        win.hide()
        if len(self.pool) < self.cfg["max_visible"] + 1 and win.made_live == bool(self.cfg["live_glass"]):
            self.pool.append(win)
        else:
            win.deleteLater()
        if not self.alive:
            self.blurred = None  # the monitor snapshot isn't needed until the next banner

    # --- what to show ----------------------------------------------------------------------------------------
    def request(self, item):
        """Show a notification now, or as soon as you're not busy."""
        self.waiting.append(item)
        del self.waiting[:-50]  # a long full-screen session: keep the latest; all of them are in the history panel
        self.flush()

    def holding(self):
        return (self.cfg["hold_fullscreen"] and busy_screen()) or (self.cfg["click_shield"] and mouse_down())

    def flush(self):
        """Show held notifications once you're free, re-checking each (muted or paused since?)."""
        if self.waiting and not self.holding():
            items = [i for i in self.waiting if self.allowed(i)]
            self.waiting.clear()
            for item in items[-self.cfg["max_visible"]:]:
                self.show(item, action=lambda item=item: self.open(item))

    def open(self, item):
        if self.cfg["click_opens"]:
            in_background(lambda: (activate(item["aumid"], item["launch"]), remove_original(item["nid"])))
            if self.on_open:
                self.on_open(item)

    def press(self, win, action, button=None):
        if action["kind"] == "media":  # player controls: the banner stays
            if self.on_media:  # sent to the player this banner was about, even if another one is current now
                self.on_media(action["args"], win.item.get("player") or {})
            if action["args"] == "toggle" and button is not None:
                button.setText(GLYPH["play"] if button.text() == GLYPH["pause"] else GLYPH["pause"])
            if win.timer.interval() and not win.hovered:
                win.timer.start()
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
        screen = pick_screen(self.cfg)
        if self.screen is not None and screen is not self.screen:  # monitor changed in settings: start afresh there
            for gone in list(self.items):
                self.close(gone)
        replacing = self.same_thread(item)
        if replacing is not None and item["progress"] and replacing.item["progress"] and replacing.progress is not None:
            replacing.update_progress(item)  # same download: move its bar, nothing else
            replacing.action = action  # a click now opens the latest version
            if self.menu_for:
                replacing.menu_items = self.menu_for(item)
            if replacing.timer.interval() and not replacing.hovered:
                replacing.timer.start()
            return replacing
        if replacing is not None:  # one banner per chat: "3 new" instead of three banners
            if not item["progress"] and not item["media"]:
                item["count"] = replacing.item["count"] + 1
            sound = sound and not item["progress"]
        if sound:
            play(self.cfg["sound"])
        win = self.take(item)  # hidden until placed, so it never shows up in the snapshot below
        # Without live glass, screenshots would include our own banners: take one only while none are on screen.
        # ponytail: snapshot glass shows the desktop as it was when the first banner of a burst appeared
        if not win.live and (not self.alive or screen is not self.screen or self.blurred is None):
            self.blurred = backdrop(screen, self.cfg["blur"])
        self.screen = screen
        win.action = action
        if self.menu_for:
            win.menu_items = self.menu_for(item)
        if not win.sticky:  # calls, alarms and reminders stay until you deal with them, like in Windows
            win.timer.setInterval(self.cfg["duration_seconds"] * 1000)
        self.alive.add(win)
        is_new = replacing is None
        if replacing is not None:
            self.items[self.items.index(replacing)] = win
            replacing.timer.stop()
            replacing.fade_out(lambda w=replacing: self.release(w))
        else:
            self.items.insert(0, win)
        loose = [w for w in self.items if not w.sticky]
        for victim in loose[max(1, self.cfg["max_visible"] - (len(self.items) - len(loose))):]:
            self.close(victim)
        self.layout(new=win if is_new else None)
        if not is_new:
            win.setWindowOpacity(1)
        win.show()
        if win.timer.interval():
            win.timer.start()
        return win

    def close(self, win):
        if win in self.items:
            self.items.remove(win)
            win.timer.stop()
            win.fade_out(lambda w=win: self.release(w))
            self.layout()

    def screen_removed(self, screen):
        if screen is self.screen:  # its banners can't be moved or redrawn any more
            self.screen = self.blurred = None
            for win in list(self.items):
                self.items.remove(win)
                win.ticker.stop()
                self.release(win)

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
