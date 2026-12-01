"""Self-check run by `--test` (also by the built .exe during the build)."""
from .config import DEFAULTS, load, save
from .focus import Duplicates, ago, is_quiet, pointer_state
from .media import Media, fmt_time, media_app, media_theme, palette, trim_frame
from .optics import clip_text, contrast, lens_map, mix, place, refraction_profile, scrim_for, spring_curve
from .system import START_NAMES
from .toasts import STICKY, can_run, note, parse_toast
from .ui.banner import Popups
from .ui.common import T
from .updates import version_tuple
import tempfile
import time
from pathlib import Path
import numpy as np
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication


def test():
    from winrt.windows.ui.notifications.management import UserNotificationListener  # noqa: F401  (catches a broken .exe build)
    from winrt.windows.media import MediaPlaybackAutoRepeatMode  # noqa: F401
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager  # noqa: F401
    from winrt.windows.storage.streams import Buffer  # noqa: F401

    work = (1920, 0, 3840, 1040)  # second monitor, taskbar at bottom
    assert place(work, 300, 100, "bottom-right", 10, 0) == (3530, 930)
    assert place(work, 300, 100, "bottom-right", 10, 110) == (3530, 820)
    assert place(work, 300, 100, "top-left", 10, 0) == (1930, 10)
    assert place(work, 300, 100, "top-right", 10, 110) == (3530, 120)
    assert place(work, 300, 100, "bottom-left", 10, 0) == (1930, 930)

    for behind in ("#ffffff", "#000000", "#808080", "#ffcc00", "#3b82f6"):  # glass text stays readable
        cfg = dict(DEFAULTS)
        scrim, amount = scrim_for(QColor(behind), cfg)
        surface = mix(mix(QColor(behind), QColor(cfg["tint"]), cfg["tint_opacity"] / 100), scrim, amount)
        for key in ("title_color", "text_color"):
            assert contrast(QColor(cfg[key]), surface) >= 4.5, (behind, key)

    for fg, bg, need in [("text", "card", 4.5), ("muted", "card", 4.5), ("muted", "card_hover", 4.5), ("muted", "bg", 4.5),
                         ("text_strong", "primary", 4.5), ("danger", "input", 4.5), ("text", "input", 4.5),
                         ("focus", "card", 3), ("primary_hover", "track", 1.5)]:
        assert contrast(QColor(T[fg]), QColor(T[bg])) >= need, (fg, bg, contrast(QColor(T[fg]), QColor(T[bg])))

    assert pointer_state(True, False, False, 0, 350) == (False, False, False)     # mouse elsewhere
    assert pointer_state(True, True, False, 100, 350) == (False, False, True)     # passing over: clicks go through
    assert pointer_state(True, True, True, 900, 350) == (False, False, True)      # dragging over it: still through
    assert pointer_state(True, True, False, 400, 350) == (True, True, False)      # rested on it: usable
    assert pointer_state(False, True, False, 0, 350) == (True, True, False)       # shield off: like v1
    assert version_tuple("2.0.10") > version_tuple("2.0.9") > version_tuple("1.9")
    assert ago(1000, 1030) == "now" and ago(1000, 1000 + 600) == "10 min ago" and ago(0, 7200) == "2 h ago"

    from . import config  # config survives a crash mid-save and a corrupt file doesn't stop the app
    real, config.CONFIG = config.CONFIG, Path(tempfile.mkdtemp()) / "config.json"
    try:
        save({"width": 500, "banner_backup": {"Slack": None}, "presets": {}})
        assert load()["width"] == 500 and load()["banner_backup"] == {"Slack": None}
        config.CONFIG.write_text('{"width": 5')
        assert load()["width"] == DEFAULTS["width"] and config.CONFIG.with_name("config.broken.json").exists()
    finally:
        config.CONFIG = real

    slack = parse_toast(b'<toast activationType="protocol" launch="slack://channel?id=C1"><header id="T" title="Design Team" '
                        b'arguments="x"/><visual><binding template="ToastGeneric"><text>Maya</text><text>  hi  </text>'
                        b'<text placement="attribution">via web</text></binding></visual><actions>'
                        b'<action content="Reply" arguments="r" hint-inputId="box"/><action content="Mark read" arguments="m" '
                        b'activationType="background"/><action content="Settings" arguments="s" placement="contextMenu"/>'
                        b'<action content="Snooze" arguments="snooze" activationType="system"/></actions></toast>')
    assert slack["texts"] == ["Maya", "hi"] and slack["subtitle"] == "Design Team"
    assert slack["launch"] == ("protocol", "slack://channel?id=C1")
    assert [a["label"] for a in slack["actions"]] == ["Mark read"], slack["actions"]
    legacy = parse_toast('<toast scenario="incomingCall"><visual><binding template="ToastImageAndText02">'
                         '<image id="1" src="https://evil.example/x.png"/><text id="1">Call</text></binding></visual></toast>')
    assert legacy["texts"] == ["Call"] and legacy["image"] == "" and legacy["scenario"] in STICKY
    assert parse_toast(b"<tile/>") is None and parse_toast(b"not xml") is None
    assert can_run(note("Slack", [], "A.Slack!Slack"), {"kind": "background"}) is False
    assert can_run(note("Chrome", [], "Chrome"), {"kind": "background"}) is True

    lut = refraction_profile(20, 30, 1.5)
    assert lut[0] == 0 and lut[-1] == 0 and abs(lut.max() - 1) < 1e-9
    dx, dy, rim = lens_map(160, 100, 20, 30)  # banner-like: the 30 px bezel leaves a flat middle
    assert np.allclose(dx, -dx[:, ::-1]) and np.allclose(dy, -dy[::-1, :]), "lens is mirror-symmetric"
    assert dx[50, 2] > 0 and dx[50, -3] < 0 and abs(dx[50, 80]) < 1e-6, "rim bends inward, flat middle"
    assert rim[50, 0] > rim[50, 20] and rim[50, 80] == 0
    points, settle = spring_curve()
    assert max(points) > 1.02 and points[-1] == 1 and 0.3 < settle < 1.5, "springs overshoot, then settle"
    assert clip_text("a  b\nc", 10) == "a b c" and clip_text("x" * 30, 10) == "x" * 9 + "…"

    dupes = Duplicates()
    first = note("Chrome", ["Same"], "Chrome")
    assert not dupes.seen(first, 100) and dupes.seen(dict(first), 101) and not dupes.seen(dict(first), 110)
    quiet_cfg = {**DEFAULTS, "focus_assist": False, "muted_apps": {"Muted": "x"}}
    assert is_quiet(quiet_cfg, note("x", [], "Muted")) and not is_quiet(quiet_cfg, note("y", [], "Other"))
    assert is_quiet({**quiet_cfg, "pause_until": time.time() + 60}, note("y", [], "Other"))

    # 4.1 fixes stay fixed
    from . import config, system
    from .optics import blur_image
    from .toasts import local_image
    from .ui.history import History
    real = system.get_banner, system.set_banner, system.save
    registry, writes = {"Slack": 1, "Chrome": None}, []
    system.get_banner, system.save = registry.get, lambda c: writes.append(("save", dict(c["banner_backup"])))
    system.set_banner = lambda a, v: (writes.append((a, v)), registry.__setitem__(a, v))
    try:
        cfg = {"banner_backup": {}}
        system.hide_banners(cfg, ["Slack", "Chrome", "slack", "Slack"])  # an app in both lists, in two spellings
        assert cfg["banner_backup"] == {"Slack": 1, "Chrome": None}, "each original read once, never overwritten"
        assert writes[0] == ("save", {"Slack": 1, "Chrome": None}), "originals saved before the first change"
        registry["Chrome"] = 1  # the change to Chrome was lost (say, a crash right after saving)
        system.hide_banners(cfg, ["Chrome"])
        assert registry["Chrome"] == 0 and cfg["banner_backup"]["Chrome"] is None, "redone, original kept"
    finally:
        system.get_banner, system.set_banner, system.save = real
    real_path = config.CONFIG
    config.CONFIG = Path(tempfile.mkdtemp()) / "config.json"
    try:
        for junk in ("null", "[1, 2]", '{"look_version": 2, "width": "wide", "enabled": 1, "presets": {"x": 5, "y": {"tint": "#000", "banner_backup": {}}}}'):
            config.CONFIG.write_text(junk)
            got = load()
            assert got["width"] == DEFAULTS["width"] and got["enabled"] is True, junk
        assert got["presets"] == {"y": {"tint": "#000"}}, "presets keep only look settings"
        config.CONFIG.write_text('{"look_version": 2, "pause_until": 1795000000.5, "max_visible": 3.0, "width": 380.6}')
        got = load()
        assert got["pause_until"] == 1795000000.5, "a pause survives a restart"
        assert got["max_visible"] == 3 and isinstance(got["max_visible"], int) and got["width"] == 381
    finally:
        config.CONFIG = real_path
    for link, ok in [("https://mail.google.com/", True), ("file:///C:/x.exe", False),
                     ("shell:startup", False), ("ms-msdt:/id x", False), (r"C:\x.exe", False), ("txtfile:x", False)]:
        assert system.safe_link(link) is ok, link
    for src in (r"\\server\share\a.png", "file://server/share/a.png", "ms-appx:///a.png", "https://x/a.png",
                r"\\?\C:\a.png"):
        assert local_image(src) == "", src
    outside = parse_toast('<toast><visual><binding template="ToastGeneric"><text>x</text></binding></visual><actions>'
                          '<action content="pause" arguments="x" activationType="media"/></actions></toast>')
    assert outside["actions"] == [], "only Windows' own button kinds come from outside"
    history = History()
    a, b = note("A", ["1"]), note("B", ["2"])
    history.add(a)
    history.mark_read()
    history.add(b)
    history.remove(b)
    assert history.unread == 0, "removing the only new item leaves nothing unread"
    gradient = QImage(64, 32, QImage.Format_RGB32)
    gradient.fill(QColor("#336699"))
    assert blur_image(gradient, 22).pixelColor(32, 16).name() == "#336699", "blurring a flat colour keeps it"

    app = QApplication.instance() or QApplication([])  # a real banner: catches a broken GPU / Qt bundle in the .exe

    prog = parse_toast(b'<toast><visual><binding template="ToastGeneric"><text>Copying</text>'
                       b'<progress title="report.pdf" value="{v}" status="{st}"/><image placement="hero" src="https://x/y.png"/>'
                       b'</binding></visual></toast>', {"v": "0.25", "st": "Downloading"})
    assert prog["progress"] == {"value": 0.25, "title": "report.pdf", "status": "Downloading", "label": "25%"}
    assert prog["hero"] == "" and prog["texts"] == ["Copying"], "web pictures are never fetched"
    busy = parse_toast('<toast><visual><binding template="ToastGeneric"><text>Installing</text>'
                       '<progress value="indeterminate" status="Wait"/></binding></visual></toast>')
    assert busy["progress"]["value"] is None and busy["progress"]["label"] == ""
    cover = QImage(60, 60, QImage.Format_ARGB32)
    cover.fill(QColor(0, 0, 0, 0))
    painter = QPainter(cover)
    painter.fillRect(8, 8, 44, 30, QColor("#e11d48"))
    painter.fillRect(8, 38, 44, 14, QColor("#1d4ed8"))
    painter.end()
    trimmed = trim_frame(cover)
    assert (trimmed.width(), trimmed.height()) == (44, 44), "the transparent frame around Spotify covers is cut"
    pal = palette(trimmed)
    assert QColor(pal["dominant"]).hue() in range(330, 360) and QColor(pal["second"]).hue() in range(200, 240), pal
    theme = media_theme(pal)
    assert contrast(QColor(theme["title_color"]), QColor(theme["tint"])) >= 4.5 and theme["glow"]
    assert palette(None) is None and media_theme(None) == {}
    playing = {"duration": 200.0, "position": 50.0, "stamp": 1000.0, "playing": True}
    assert Media.position(playing, 1010) == 60 and Media.position({**playing, "playing": False}, 1010) == 50
    assert Media.position(playing, 9999) == 200 and Media.position({**playing, "duration": 0}, 1010) == 0
    assert fmt_time(75) == "1:15" and fmt_time(3725) == "1:02:05"
    START_NAMES.update({"Chrome": "Google Chrome", "Spotify": "Spotify"})
    assert media_app("chrome.exe")[0] == "Chrome" and media_app("Spotify.exe") == ("Spotify", "Spotify")
    assert media_app("A.B_123!App")[0] == "A.B_123!App"
    for k in ("Chrome", "Spotify"):
        START_NAMES.pop(k, None)
    pop = Popups({**DEFAULTS, "banner_backup": {}, "presets": {}, "sound": ""})
    win = pop.show(note("Glass Notifications", ["Self-check", "This banner closes by itself."]))
    end = time.monotonic() + 1.2
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)
    assert win.isVisible() and win.glass is not None, "the banner shows with its glass"
    print("live glass:", "on" if pop.live else "unavailable on this PC, using snapshot glass")
    pop.close(win)
    print("ok")
