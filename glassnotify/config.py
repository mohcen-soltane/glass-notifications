"""Settings: defaults, the settings-page schema, presets and materials, loading and saving config.json."""
import json
import logging
import os
import sys
from pathlib import Path


VERSION = "4.1.1"



REPO = "mohcen-soltane/glass-notifications"



GITHUB_UPDATES = f"https://github.com/{REPO}/releases/latest/download"  # latest.json + installer of the newest release



FROZEN = getattr(sys, "frozen", False)  # running as the installed .exe



# installed: per-user settings folder; from source: next to this file
ROOT = Path(__file__).resolve().parents[1]  # the project folder (holds notify.py, the launcher)



DATA = Path(os.environ["APPDATA"]) / "Glass Notifications" if FROZEN else ROOT



CONFIG = DATA / "config.json"



LOG = DATA / "glass-notifications.log"



MEDIA = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Media"



POSITIONS = ["top-left", "top-right", "bottom-left", "bottom-right"]



DEFAULTS = {
    "enabled": True,
    "monitor": 0,
    "monitor_name": "",
    "position": "bottom-right",
    "width": 360,
    "margin": 16,
    "gap": 10,
    "padding": 14,
    "max_visible": 4,
    "duration_seconds": 5,
    "sound": str(MEDIA / "Windows Notify System Generic.wav"),  # "" = silent
    "blur": 22,
    "tint": "#ffffff",
    "tint_opacity": 12,
    "shine": 40,
    "corner_radius": 24,
    "border_color": "#ffffff",
    "border_opacity": 75,
    "border_width": 1,
    "auto_contrast": True,
    "refraction": 60,
    "saturation": 160,
    "chroma": 18,
    "light_follow": True,
    "click_opens": True,
    "click_shield": True,
    "arm_ms": 350,
    "hold_fullscreen": True,
    "focus_assist": True,
    "live_glass": True,
    "update_source": "",
    "auto_update": True,
    "pause_until": 0,
    "island": True,
    "island_monitor": 0,
    "island_monitor_name": "",
    "island_position": "top",
    "island_paused": True,
    "island_peek": True,
    "media_banner": False,
    "media_theme": True,
    "look_version": 2,
    "accent": "#3b82f6",
    "font": "Segoe UI",
    "show_app_name": False,
    "app_color": "#d8d8e2",
    "app_size": 9,
    "title_color": "#ffffff",
    "title_size": 11,
    "text_color": "#f2f2f7",
    "text_size": 10,
}



def load():
    try:
        saved = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    except (OSError, ValueError):
        logging.exception("config.json unreadable, starting from defaults")
        try:
            CONFIG.replace(CONFIG.with_name("config.broken.json"))  # kept: it may hold the banner backup
        except OSError:
            pass
        saved = {}
    if not isinstance(saved, dict):  # valid JSON, but not settings (null, a list...)
        logging.warning("config.json isn't a settings object, starting from defaults")
        saved = {}
    extra = {"banner_backup": {}, "presets": {}, "muted_apps": {}, "seen_apps": {}}
    cfg = {**DEFAULTS, **extra}
    for key, value in saved.items():  # keep only known settings of the expected kind; anything odd stays default
        if key in extra and isinstance(value, dict):
            cfg[key] = value
        elif key in DEFAULTS and valid(DEFAULTS[key], value):
            cfg[key] = clean(key, value)
    cfg["presets"] = {name: {k: clean(k, v) for k, v in preset.items() if k in FORM_KEYS and valid(DEFAULTS[k], v)}
                      for name, preset in cfg["presets"].items() if isinstance(preset, dict)}
    version = saved.get("look_version", 1)
    if saved and isinstance(version, int) and version < DEFAULTS["look_version"]:
        # first start after the Liquid Glass redesign: keep the old look as a preset, switch to the new one
        name = next(n for n in ("My previous look", *(f"My previous look {i}" for i in range(2, 99)))
                    if n not in cfg["presets"])
        cfg["presets"][name] = {k: cfg[k] for k in FORM_KEYS}
        cfg.update({k: DEFAULTS[k] for k in LOOK_KEYS + ["look_version"]})
        save(cfg)
    return cfg


def valid(default, value):
    """value has the same kind as the default (numbers may be int or float, but never True/False)."""
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) < 1e13
    return isinstance(value, type(default))


def clean(key, value):
    """Whole-number settings (sizes, counts) stay whole; pause_until is a time and keeps its fraction."""
    if isinstance(DEFAULTS.get(key), int) and not isinstance(DEFAULTS[key], bool) and key != "pause_until":
        return int(round(value))
    return value



def save(cfg):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    os.replace(tmp, CONFIG)  # atomic: a crash mid-save can't leave half a file behind



MATERIALS = {  # quickLiquid's material presets, mapped to this app's settings
    "Clear": {"blur": 3, "tint_opacity": 3, "refraction": 87, "saturation": 155, "chroma": 30},
    "Thin": {"blur": 10, "tint_opacity": 5, "refraction": 60, "saturation": 150, "chroma": 22},
    "Regular": {"blur": 22, "tint_opacity": 9, "refraction": 53, "saturation": 170, "chroma": 18},
    "Thick": {"blur": 35, "tint_opacity": 13, "refraction": 40, "saturation": 180, "chroma": 12},
    "Ultra": {"blur": 48, "tint_opacity": 17, "refraction": 33, "saturation": 185, "chroma": 8},
}



SECTIONS = [
    ("Placement", [
        ("monitor", "Monitor", "monitor", "Where your notifications appear"),
        ("position", "Corner", ("combo", POSITIONS), "Which corner of that monitor"),
        ("width", "Banner width", ("spin", 200, 900), "In pixels"),
        ("margin", "Distance from edge", ("spin", 0, 300), "Space between the banner and the screen edge"),
        ("gap", "Gap between banners", ("spin", 0, 80), "Space between stacked banners"),
    ]),
    ("Focus", [
        ("click_shield", "Clicks pass through banners", "check",
         "A banner can't catch a click until you rest the mouse on it. Passing over it just fades it back"),
        ("arm_ms", "Rest time before a banner reacts", ("spin", 100, 2000), "In milliseconds"),
        ("hold_fullscreen", "Wait during full screen", "check",
         "Holds banners while a full-screen app, game or presentation is open, or the PC is locked"),
        ("focus_assist", "Follow Focus Assist", "check",
         "While Focus Assist is on, notifications go quietly to the history panel (Ctrl+Alt+N)"),
    ]),
    ("Glass", [
        ("material", "Material", "material", "Starting points from quickLiquid, from clear lensing to soft frost"),
        ("blur", "Blur", ("slider", 0, 80), "How frosted the glass looks"),
        ("tint", "Tint colour", "color", "Colour mixed into the glass"),
        ("tint_opacity", "Tint strength", ("slider", 0, 100), "How strongly the tint colours the glass"),
        ("shine", "Shine", ("slider", 0, 100), "Glossy light along the top edge"),
        ("corner_radius", "Corner roundness", ("slider", 0, 60), ""),
        ("border_color", "Rim colour", "color", "The light-catching edge"),
        ("border_opacity", "Rim strength", ("slider", 0, 100), ""),
        ("border_width", "Rim width", ("spin", 0, 8), ""),
        ("refraction", "Edge refraction", ("slider", 0, 100), "How much the edges bend what's behind, like thick glass"),
        ("chroma", "Rainbow edges", ("slider", 0, 100), "Colours split slightly where the glass bends, like a prism"),
        ("saturation", "Colour boost", ("slider", 100, 200), "How vivid the colours behind the glass look"),
        ("light_follow", "Light follows the mouse", "check", "The rim highlight turns toward your cursor"),
        ("auto_contrast", "Keep text readable", "check", "Darkens or lightens the glass when text would be hard to read"),
        ("live_glass", "Live glass", "check",
         "The glass updates as things move behind it. Banners are then also hidden from screenshots and screen sharing"),
    ]),
    ("Text", [
        ("font", "Font", "font", ""),
        ("padding", "Inner padding", ("spin", 0, 60), "Space between the edge and the text"),
        ("show_app_name", "Show app name", "check", "Badge and name of the app at the top"),
        ("accent", "Badge colour", "color", "Circle behind the app's initial"),
        ("app_color", "App name colour", "color", ""),
        ("app_size", "App name size", ("spin", 6, 40), ""),
        ("title_color", "Title colour", "color", ""),
        ("title_size", "Title size", ("spin", 6, 40), ""),
        ("text_color", "Message colour", "color", ""),
        ("text_size", "Message size", ("spin", 6, 40), ""),
    ]),
    ("Now playing", [
        ("island", "Dynamic Island", "check",
         "A glass pill that follows whatever is playing: Spotify, YouTube, any player in Windows' media controls"),
        ("island_monitor", "Island monitor", "monitor", ""),
        ("island_position", "Island position", ("combo", ["top", "bottom"]), "Centre of the top or bottom edge"),
        ("island_peek", "Expand on song change", "check", "Opens for a few seconds to show the new song"),
        ("island_paused", "Stay while paused", "check", "Keeps the island for 5 minutes after you pause"),
        ("media_banner", "Song-change banner", "check", "A banner with controls when the song changes"),
        ("media_theme", "Colours from the cover", "check", "The island and song banners take the colours of the album art"),
    ]),
    ("Behaviour", [
        ("duration_seconds", "Seconds on screen", ("spin", 1, 120), "Banners stay while your mouse is over them"),
        ("max_visible", "Banners at once", ("spin", 1, 10), "The oldest closes when a new one arrives"),
        ("sound", "Sound", "sound", "Plays when a notification arrives (.wav files)"),
        ("click_opens", "Open app on click", "check", "Clicking a banner opens the chat, email or page it came from"),
        ("muted_apps", "Muted apps", "muted", "Their notifications only go to the history panel. Right-click a banner to mute an app"),
        ("startup", "Start with Windows", "startup", "Runs quietly in the tray when you sign in"),
    ]),
]



FORM_KEYS = [key for _, rows in SECTIONS for key, *_ in rows if key in DEFAULTS]  # "startup" lives in the registry



COLOR_KEYS = [key for _, rows in SECTIONS for key, _, kind, _ in rows if kind == "color"]



LOOK_KEYS = [key for title, rows in SECTIONS if title in ("Glass", "Text") for key, *_ in rows if key in DEFAULTS]



THEMES = {  # built-in looks: changes on top of the default look, placement and sound stay as they are
    "Liquid Glass": {},
    "Liquid Glass (light)": {"tint_opacity": 45, "title_color": "#000000", "text_color": "#1c1c1e",
                             "app_color": "#3c3c43", "border_opacity": 90, "shine": 55},
    "Dark glass": {"tint": "#0b0d14", "tint_opacity": 55, "shine": 12, "border_opacity": 35},
    "Frosted blue": {"tint": "#4c8dff", "tint_opacity": 30, "border_color": "#bcd4ff", "shine": 35},
    "Crystal clear": {"blur": 8, "tint_opacity": 4, "shine": 20, "border_opacity": 85},
    "Sunset": {"tint": "#ff7a59", "tint_opacity": 35, "border_color": "#ffd2a8", "accent": "#fb923c", "shine": 25},
}
