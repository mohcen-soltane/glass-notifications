"""Notification banners (Glass) and the stack that places them (Popups)."""
from ..focus import pointer_state
from ..media import GLYPH
from ..optics import (
    LENS, average, backdrop, clip_text, place, refract, region_backdrop, rounded, scrim_for, spring_curve,
)
from ..system import activate, busy_screen, in_background, mouse_down, play, reduced_motion, remove_original
from ..toasts import STICKY, can_run, run_action
from ..ui.common import Avatar, GpuDot, SHADOW, STYLE, icon_font, paint_flow, paint_layers, pick_screen
import ctypes
import logging
import math
import time
from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QFontMetrics, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QToolButton, QVBoxLayout, QWidget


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
