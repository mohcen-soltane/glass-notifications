"""Shared UI pieces: colour tokens, stylesheet, icons, glass layers, switches."""
from ..optics import luminance, rounded
from ..system import icon_for
import math
from string import Template
from PySide6.QtCore import QRectF, Qt
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtGui import (
    QBrush, QColor, QConicalGradient, QFont, QFontDatabase, QGuiApplication, QIcon, QImage, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import QCheckBox, QWidget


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



def pick_screen(cfg, key="monitor"):
    """The chosen monitor, found by name first: Windows renumbers monitors after sleep or replugging."""
    screens = QGuiApplication.screens()
    for screen in screens:
        if cfg.get(key + "_name") and screen.name() == cfg[key + "_name"]:
            return screen
    return screens[cfg[key]] if cfg[key] < len(screens) else QGuiApplication.primaryScreen()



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



def icon_font():
    families = QFontDatabase.families()
    return next((f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if f in families), "Segoe UI Symbol")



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
