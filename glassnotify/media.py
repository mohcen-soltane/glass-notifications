"""Now playing: the media-session watcher, cover palettes and the colours themed from them."""
from .optics import mix
from .system import START_NAMES, icon_for
import asyncio
import colorsys
import logging
import queue
import threading
import time
from pathlib import Path
import numpy as np
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage


# --- Now playing --------------------------------------------------------------------------------
# Any player that shows up in Windows' volume flyout: Spotify, browsers (YouTube, Kick...), Apple Music, VLC...
GLYPH = {"prev": "", "play": "", "pause": "", "next": "", "shuffle": "",
         "repeat": "", "repeat_one": ""}



def trim_frame(img):
    """Cut the transparent frame some players (Spotify) put around cover art."""
    img = img.convertToFormat(QImage.Format_ARGB32)
    a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)[:, :img.width()]
    solid = a[..., 3] > 200
    rows, cols = np.where(solid.mean(1) > 0.5)[0], np.where(solid.mean(0) > 0.5)[0]
    if len(rows) < 8 or len(cols) < 8:
        return img
    return img.copy(QRect(cols[0], rows[0], cols[-1] - cols[0] + 1, rows[-1] - rows[0] + 1))



def palette(img):
    """Colours of a cover (or app icon): dominant, a second hue for gradients, the most vibrant, a dark one."""
    if img is None or img.isNull():
        return None
    small = img.scaled(40, 40, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_ARGB32)
    raw = np.frombuffer(small.constBits(), np.uint8).reshape(40, small.bytesPerLine() // 4, 4)[:, :40].reshape(-1, 4)
    raw = raw[raw[:, 3] > 128]  # ignore transparent corners of icons
    if len(raw) < 20:
        return None
    rgb = raw[:, 2::-1] / 255.0
    hi, lo = rgb.max(1), rgb.min(1)
    val, sat = hi, np.where(hi > 0, (hi - lo) / np.maximum(hi, 1e-6), 0)
    hue = np.array([colorsys.rgb_to_hsv(*p)[0] for p in rgb])
    key = (hue * 12).astype(int) % 12 * 9 + np.minimum(2, (sat * 3).astype(int)) * 3 + np.minimum(2, (val * 3).astype(int))
    buckets = []
    for k in np.unique(key):
        members = rgb[key == k]
        mean = members.mean(0)
        buckets.append((len(members) / len(rgb), mean, colorsys.rgb_to_hsv(*mean)))

    def best(score, among=buckets):
        return max(among, key=lambda b: score(b[0], b[2]))
    dominant = best(lambda share, hsv: share)
    vibrant = best(lambda share, hsv: share ** 0.5 * hsv[1] ** 1.5 * (1 - abs(hsv[2] - 0.75)))
    dark = best(lambda share, hsv: share ** 0.5 * (1 - hsv[2]) * (0.3 + hsv[1]))

    def hue_gap(a, b):
        d = abs(a[2][0] - b[2][0]) % 1
        return min(d, 1 - d)
    others = [b for b in buckets if hue_gap(b, dominant) > 0.1 and b[2][1] > 0.2 and b[0] > 0.03]
    second = best(lambda share, hsv: share * hsv[1], others) if others else vibrant
    as_hex = lambda b: QColor.fromRgbF(*b[1]).name()  # noqa: E731
    return {"dominant": as_hex(dominant), "second": as_hex(second), "vibrant": as_hex(vibrant), "dark": as_hex(dark)}



def media_theme(pal):
    """Banner/island colours that follow the song: tinted with the cover, rim and glow in its brightest colour."""
    if not pal:
        return {}
    dark = mix(QColor(pal["dominant"]), QColor(pal["dark"]), 0.6)
    vibrant = QColor(pal["vibrant"])
    if QColor(pal["vibrant"]).hsvSaturation() < 40:  # a grey cover: borrow a little life from the dominant colour
        vibrant = QColor(pal["dominant"]).lighter(130)
    light = mix(QColor("white"), vibrant, 0.18)
    return {"tint": mix(dark, QColor("black"), 0.25).name(), "tint_opacity": 58, "border_color": vibrant.lighter(140).name(),
            "border_opacity": 85, "accent": vibrant.name(), "title_color": "#ffffff", "text_color": light.name(),
            "app_color": mix(QColor("white"), vibrant, 0.35).name(), "glow": vibrant.name(), "glow2": pal["second"]}



def choose_session(sessions, current):
    """Which player to follow: one that's playing (Spotify first), else whatever Windows calls current."""
    playing = [s for s in sessions if s.get_playback_info().playback_status == 4]
    spotify = [s for s in playing if "spotify" in s.source_app_user_model_id.lower()]
    ids = lambda s: s.source_app_user_model_id  # noqa: E731
    if spotify:
        return spotify[0]
    if current and any(ids(s) == ids(current) for s in playing):
        return current
    return playing[0] if playing else current or (sessions[0] if sessions else None)



def media_app(source):
    """Best guess at the Start-menu app behind a media source ("Spotify.exe", "chrome.exe" or a Store app id)."""
    if "!" in source:
        return source, START_NAMES.get(source, source.split("!")[-1])
    names = START_NAMES.copy()  # the Start-menu scan may be filling it in on another thread
    stem = Path(source).stem.lower()
    exact = [a for a in names if a.lower() == stem or Path(a).stem.lower() == stem]
    loose = [a for a, n in names.items() if stem in a.lower() or stem in n.lower().replace(" ", "")]
    aumid = (exact or loose or [""])[0]
    return aumid, names.get(aumid) or stem.capitalize()



class Media:
    """Background watcher for what's playing. The main thread reads .state (a fresh dict on every change)
    and sends commands with .send("toggle" | "next" | "prev" | "shuffle" | "repeat" | ("seek", seconds))."""

    def __init__(self):
        self.state, self.commands, self.running = None, queue.Queue(), False

    def start(self):
        if not self.running:
            self.running = True
            threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        try:
            asyncio.run(self.loop())
        except Exception:
            logging.exception("now playing stopped")
        finally:
            self.running, self.state = False, None  # start() can bring it back

    def send(self, *command):
        self.commands.put(command)

    @staticmethod
    def position(state, now=None):
        """Seconds into the track: players only report now and then, so count on from their last report."""
        if not state or not state["duration"]:
            return 0.0
        pos = state["position"] + ((now or time.time()) - state["stamp"] if state["playing"] else 0)
        return max(0.0, min(state["duration"], pos))

    async def loop(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
        manager = None
        for wait in (1, 2, 5, 10, 30):  # the media service can be slow to come up at sign-in
            try:
                manager = await Manager.request_async()
                break
            except Exception:
                logging.warning("now playing not ready yet, trying again in %s s", wait)
                await asyncio.sleep(wait)
        if manager is None:
            logging.error("now playing unavailable")
            return
        meta, key, cover, retries, tick = {}, None, b"", 0, 0
        previous, album_changed = b"", False
        while True:
            try:
                while not self.commands.empty():
                    await self.run(manager, self.commands.get_nowait())
                session = choose_session(list(manager.get_sessions()), manager.get_current_session())
                if session is None:
                    self.state = None
                else:
                    source = session.source_app_user_model_id
                    if tick % 2 == 0 or meta.get("source") != source:
                        props = await session.try_get_media_properties_async()
                        meta = {"source": source, "title": props.title or "", "artist": props.artist or "",
                                "album": props.album_title or ""}
                        new_key = (source, meta["title"], meta["artist"], meta["album"])
                        if new_key != key:
                            album_changed = key is None or new_key[0] != key[0] or new_key[3] != key[3]
                            previous, retries = cover, 0
                            key, cover = new_key, await read_stream(props.thumbnail)
                        elif retries < 10 and (not cover or (album_changed and cover == previous)):
                            retries += 1  # Spotify can send the new title a moment before the new cover
                            cover = await read_stream(props.thumbnail)
                    info, timeline = session.get_playback_info(), session.get_timeline_properties()
                    c = info.controls
                    duration = timeline.end_time.total_seconds() - timeline.start_time.total_seconds()
                    aumid, app = media_app(source)
                    self.state = {**meta, "aumid": aumid, "app": app, "key": key, "cover": cover,
                                  "playing": info.playback_status == 4, "paused": info.playback_status == 5,
                                  "position": timeline.position.total_seconds(),
                                  "stamp": timeline.last_updated_time.timestamp(),
                                  "duration": duration if duration > 0 else 0.0,  # live streams report none
                                  "shuffle": info.is_shuffle_active,
                                  "repeat": None if info.auto_repeat_mode is None else int(info.auto_repeat_mode),
                                  "can": {"toggle": c.is_play_pause_toggle_enabled or c.is_play_enabled or c.is_pause_enabled,
                                          "next": c.is_next_enabled, "prev": c.is_previous_enabled,
                                          "seek": c.is_playback_position_enabled and duration > 0,
                                          "shuffle": c.is_shuffle_enabled, "repeat": c.is_repeat_enabled}}
            except Exception:  # a player closing mid-read; never stop watching
                logging.exception("now playing: read failed")
                self.state = None  # don't keep showing what can't be read any more
                await asyncio.sleep(2)
            tick += 1
            await asyncio.sleep(0.5)

    async def run(self, manager, command):
        name, *args = command
        source = args.pop() if args and isinstance(args[-1], dict) else None  # the player the button belonged to
        state = source or self.state
        if not state:
            return
        session = next((s for s in manager.get_sessions() if s.source_app_user_model_id == state["source"]), None)
        if session is None:
            return
        if name == "toggle":
            c = session.get_playback_info().controls
            if c.is_play_pause_toggle_enabled:
                await session.try_toggle_play_pause_async()
            elif session.get_playback_info().playback_status == 4 and c.is_pause_enabled:  # some players only
                await session.try_pause_async()                                            # support each on its own
            elif c.is_play_enabled:
                await session.try_play_async()
        elif name == "next":
            await session.try_skip_next_async()
        elif name == "prev":
            await session.try_skip_previous_async()
        elif name == "seek":
            await session.try_change_playback_position_async(int(args[0] * 10_000_000))
        elif name == "shuffle":
            await session.try_change_shuffle_active_async(not session.get_playback_info().is_shuffle_active)
        elif name == "repeat":
            from winrt.windows.media import MediaPlaybackAutoRepeatMode
            now = session.get_playback_info().auto_repeat_mode
            following = {0: 2, 2: 1, 1: 0}[int(now) if now is not None else 0]  # off, all, one
            await session.try_change_auto_repeat_mode_async(MediaPlaybackAutoRepeatMode(following))



async def read_stream(reference):
    if reference is None:
        return b""
    from winrt.windows.storage.streams import Buffer, InputStreamOptions
    stream = None
    try:
        stream = await reference.open_read_async()
        data, size = b"", min(stream.size, 8_000_000)  # covers are small; never read a huge stream into memory
        while len(data) < size:  # a read may return less than asked: keep going to the end
            chunk = await stream.read_async(Buffer(size - len(data)), size - len(data), InputStreamOptions.READ_AHEAD)
            if not chunk.length:
                break
            data += bytes(chunk)
        return data
    except Exception:
        return b""
    finally:
        if stream is not None:
            stream.close()



COVERS = {}



def cover_and_theme(state):
    """(cover QImage or None, theme dict) for a media state, cached per track. No cover (a live stream):
    the theme comes from the app's icon instead, so it still matches what's playing."""
    key = (state["key"], len(state["cover"]))  # the cover can arrive after the title
    if key not in COVERS:
        img = QImage.fromData(state["cover"]) if state["cover"] else QImage()
        img = trim_frame(img) if not img.isNull() else None
        pal = palette(img) or palette(icon_for(state["aumid"]) if state["aumid"] else None)
        if len(COVERS) > 30:
            COVERS.clear()
        COVERS[key] = (img, media_theme(pal))
    return COVERS[key]



def fmt_time(seconds):
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"
