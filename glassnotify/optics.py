"""Glass optics and image math: blur, refraction (ported from quickLiquid), springs, contrast, captures."""
import hashlib
import math
import numpy as np
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene


def place(work, w, h, position, margin, offset):
    """Top-left x, y of a popup `offset` px away from the chosen corner, stacking inward."""
    left, top, right, bottom = work
    x = left + margin if "left" in position else right - margin - w
    y = top + margin + offset if position.startswith("top") else bottom - margin - offset - h
    return x, y



def luminance(c):
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + 0.0722 * channel(c.blue())



def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)



def mix(under, over, opacity):
    return QColor(*(round(u + (o - u) * opacity) for u, o in zip(under.getRgb()[:3], over.getRgb()[:3])))



def scrim_for(backdrop, cfg):
    """(colour, opacity) of the layer that keeps title and body text at 4.5:1 over this backdrop."""
    surface = mix(backdrop, QColor(cfg["tint"]), cfg["tint_opacity"] / 100)
    texts = [QColor(cfg["title_color"]), QColor(cfg["text_color"])]
    # ponytail: judges the average backdrop colour, a busy wallpaper can still dip below 4.5:1 in spots
    best = (QColor("black"), 0.9)
    for scrim in (QColor("black"), QColor("white")):
        for step in range(0, 91, 5):
            if all(contrast(t, mix(surface, scrim, step / 100)) >= 4.5 for t in texts):
                best = min(best, (scrim, step / 100), key=lambda b: b[1])
                break
    return best



def average(pix):
    return QColor(pix.toImage().scaled(1, 1, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).pixel(0, 0))



def blur(pix, radius):
    if not radius:
        return pix
    item = QGraphicsPixmapItem(pix)
    fx = QGraphicsBlurEffect()
    fx.setBlurRadius(radius)
    fx.setBlurHints(QGraphicsBlurEffect.QualityHint)
    item.setGraphicsEffect(fx)
    scene = QGraphicsScene()
    scene.addItem(item)
    out = pix.copy()  # sharp copy underneath fills the blur's see-through edges
    p = QPainter(out)
    scene.render(p, QRectF(out.rect()), QRectF(pix.rect()))
    p.end()
    return out



LENS = 18  # px band along the banner edge where the glass bends what's behind it (also the backdrop padding)



def rounded(rect, radius):
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path



# --- Optics, ported from quickLiquid (MIT, (c) 2026 Amarnath, github.com/amarnath3003/quickLiquid) --------
PROFILE_SAMPLES = 512



LENS_MAPS = {}



def refraction_profile(thickness, bezel, ior):
    """How far light bends crossing a convex circular bezel (vector Snell's law), from the rim (0) to where the
    glass turns flat (1). Normalised to a peak of 1."""
    lut = np.zeros(PROFILE_SAMPLES + 1)
    if ior <= 1 or thickness <= 0:
        return lut
    eta = 1 / ior
    s = np.arange(1, PROFILE_SAMPLES) / PROFILE_SAMPLES
    root = np.sqrt(s * (2 - s))
    slope = thickness / max(bezel, 0.001) * (1 - s) / root
    cos_i = 1 / np.sqrt(1 + slope * slope)
    sin_i = slope * cos_i
    k = eta * cos_i - np.sqrt(np.maximum(0, 1 - eta * eta * sin_i * sin_i))
    bend = root * np.abs(k * sin_i / (-eta + k * cos_i))
    lut[1:PROFILE_SAMPLES] = bend / bend.max() if bend.max() > 0 else bend
    return lut



def lens_map(w, h, radius, bezel, thickness=20.0, ior=1.5):
    """Per-pixel bend (dx, dy, pointing inward, peak 1) and rim weight for a rounded-rectangle lens of w x h px."""
    key = (w, h, round(radius, 1), round(bezel, 1))
    if key not in LENS_MAPS:
        radius = min(radius, w / 2, h / 2)
        bezel = max(0.5, min(bezel, w / 2, h / 2))
        profile = refraction_profile(thickness, bezel, ior)
        x, y = np.arange(w) + 0.5, np.arange(h) + 0.5
        ex = np.broadcast_to(np.minimum(x, w - x)[None, :], (h, w))  # distance to the nearest side / top-bottom edge
        ey = np.broadcast_to(np.minimum(y, h - y)[:, None], (h, w))
        qx, qy = radius - ex, radius - ey
        corner = (qx > 0) & (qy > 0)
        length = np.where(corner, np.hypot(qx, qy), 1.0)
        side = ex < ey
        dist = np.where(corner, radius - length, np.where(side, ex, ey))
        nx = np.where(corner, qx / length, side * 1.0)
        ny = np.where(corner, qy / length, (~side) * 1.0)
        f = np.clip(dist / bezel, 0, 1) * PROFILE_SAMPLES
        i = np.minimum(PROFILE_SAMPLES - 1, f.astype(int))
        bend = np.where((dist > 0) & (dist < bezel), profile[i] + (profile[i + 1] - profile[i]) * (f - i), 0.0)
        sx = np.where(x < w / 2, 1.0, -1.0)[None, :]  # mirror the top-left quadrant into the other three
        sy = np.where(y < h / 2, 1.0, -1.0)[:, None]
        rim = np.clip(1 - dist / bezel, 0, 1) ** 3
        if len(LENS_MAPS) > 16:
            LENS_MAPS.clear()
        LENS_MAPS[key] = ((nx * sx * bend).astype(np.float32), (ny * sy * bend).astype(np.float32), rim.astype(np.float32))
    return LENS_MAPS[key]



def refract(bg, w, h, cfg):
    """The glass itself: the blurred backdrop bent through the lens, split slightly by colour at the rim,
    saturated, and brightened where the rim catches light. bg covers the w x h card plus LENS px on every side."""
    k = bg.width() / (w + 2 * LENS)
    W, H, pad = max(1, round(w * k)), max(1, round(h * k)), round(LENS * k)
    img = bg.toImage().convertToFormat(QImage.Format_RGB32)
    src = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)[:, :img.width()]
    radius = min(cfg["corner_radius"], h / 2) * k
    dx, dy, rim = lens_map(W, H, radius, min(30, h / 2) * k)
    strength = cfg["refraction"] / 100 * 30 * k  # px of bend at the strongest point of the rim
    chroma = cfg["chroma"] / 100
    ys, xs = np.mgrid[0:H, 0:W]
    out = np.empty((H, W, 4), np.uint8)
    scales = ((2, 1 - 0.10 * chroma), (1, 1.0), (0, 1 + 0.14 * chroma)) if chroma > 0.01 else ((slice(0, 3), 1.0),)
    for channel, scale in scales:  # red bends least, blue most: the faint rainbow edge of real glass
        sx = np.clip(np.rint(xs + pad + dx * strength * scale), 0, src.shape[1] - 1).astype(np.intp)
        sy = np.clip(np.rint(ys + pad + dy * strength * scale), 0, src.shape[0] - 1).astype(np.intp)
        out[..., channel] = src[sy, sx, channel]
    rgb = out[..., :3].astype(np.float32)
    lum = rgb @ np.array([0.0722, 0.7152, 0.2126], np.float32)  # BGR order
    rgb = lum[..., None] + (rgb - lum[..., None]) * (cfg["saturation"] / 100)
    rgb += rim[..., None] * (26 * cfg["shine"] / 100)
    out[..., :3] = np.clip(rgb, 0, 255)
    out[..., 3] = 255
    return QImage(out.data, W, H, W * 4, QImage.Format_RGB32).copy()



def spring_curve(stiffness=250, damping=15, mass=1.0, steps=30):
    """Progress samples (overshooting past 1, then settling) of a damped spring, and how long it takes.
    quickLiquid's "bouncy" spring by default."""
    w0 = math.sqrt(stiffness / mass)
    zeta = damping / (2 * math.sqrt(stiffness * mass))
    wd = w0 * math.sqrt(max(1e-6, 1 - zeta * zeta))
    settle = 5 / (zeta * w0)
    points = [1 - math.exp(-zeta * w0 * t) * (math.cos(wd * t) + zeta * w0 / wd * math.sin(wd * t))
              for t in (settle * i / steps for i in range(steps + 1))]
    points[-1] = 1.0
    return points, settle



def clip_text(text, limit):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"



def backdrop(screen, radius):
    """Blurred screenshot of a whole monitor, padded by LENS so edge refraction can look past the screen edge."""
    pix = screen.grabWindow(0)
    pix.setDevicePixelRatio(1)
    k = pix.width() / screen.geometry().width()
    pad = round(LENS * k)
    out = QPixmap(pix.width() + 2 * pad, pix.height() + 2 * pad)
    p = QPainter(out)
    p.drawPixmap(out.rect(), pix)  # stretched copy fills the padding with roughly matching colours
    p.drawPixmap(pad, pad, pix)
    p.end()
    return blur(out, radius * k)



def region_backdrop(screen, x, y, w, h, radius, previous=None):
    """Live blurred capture around a card at x, y (w x h, screen coordinates), with LENS px extra on every side.
    Returns (pixmap, fingerprint); pixmap is None when the area looks the same as `previous` (skips the blur)."""
    m = LENS + round(radius) * 2  # the blur needs room around the card or it fades at the edges
    g = screen.geometry()
    want = QRect(x - m, y - m, w + 2 * m, h + 2 * m)
    got = want.intersected(g)
    if got.isEmpty():
        return None, previous
    pix = screen.grabWindow(0, got.x() - g.x(), got.y() - g.y(), got.width(), got.height())
    pix.setDevicePixelRatio(1)
    tiny = pix.toImage().scaled(32, 12, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    fingerprint = hashlib.md5(bytes(tiny.constBits())).digest()
    if fingerprint == previous:
        return None, previous
    k = pix.width() / got.width()
    full = QPixmap(round(want.width() * k), round(want.height() * k))
    p = QPainter(full)
    p.drawPixmap(full.rect(), pix)  # stretched copy stands in for anything past the screen edge
    p.drawPixmap(round((got.x() - want.x()) * k), round((got.y() - want.y()) * k), pix)
    p.end()
    c = round((m - LENS) * k)
    return blur(full, radius * k).copy(c, c, round((w + 2 * LENS) * k), round((h + 2 * LENS) * k)), fingerprint
