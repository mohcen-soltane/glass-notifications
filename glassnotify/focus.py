"""Staying out of the way: click-shield rules, quiet rules, duplicate filter, relative times."""
from .system import focus_assist_on
import time


def pointer_state(shield, inside, pressed, rested_ms, arm_ms):
    """(armed, hovered, see_through) for a banner. Armed banners take clicks; unarmed ones let them through."""
    if not shield:
        return True, inside, False
    armed = inside and not pressed and rested_ms >= arm_ms
    return armed, armed, inside and not armed



def ago(t, now=None):
    s = (now or time.time()) - t
    if s < 60:
        return "now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return time.strftime("%d %b %H:%M", time.localtime(t))



def is_quiet(cfg, item):
    """Goes to the history panel only: Focus Assist, banners paused, or the app is muted."""
    return ((cfg["focus_assist"] and focus_assist_on()) or time.time() < cfg["pause_until"]
            or item["aumid"] in cfg["muted_apps"])



def tomorrow_morning():
    t = time.localtime(time.time() + 86400)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 8, 0, 0, 0, 0, -1))



class Duplicates:
    """Some apps (Chrome, Teams) post the same notification twice in a row."""

    def __init__(self, window=4.0):
        self.window, self.recent = window, {}

    def seen(self, item, now=None):
        now = now or time.monotonic()
        key = (item["aumid"], tuple(item["texts"]))
        self.recent = {k: t for k, t in self.recent.items() if now - t < self.window}
        if key in self.recent:
            return True
        self.recent[key] = now
        return False
