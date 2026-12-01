"""Updates from GitHub Releases (or a folder): check, download, verify, hand over to the installer."""
from .config import FROZEN, GITHUB_UPDATES, VERSION
from .system import claim_instance_lock, release_instance_lock
from .toasts import note
import hashlib
import json
import re
import logging
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from pathlib import Path
from PySide6.QtWidgets import QApplication


# --- Updates ------------------------------------------------------------------------------------
def version_tuple(v):
    return tuple(int(part) for part in v.split(".") if part.isdigit())



def bundled_update_source():
    """Update source baked into the installer by build.py --update-source."""
    path = Path(sys.executable).with_name("update_source.txt") if FROZEN else None
    try:
        return path.read_text().strip() if path else ""
    except OSError:
        return ""



MAX_MANIFEST, MAX_INSTALLER = 64_000, 300_000_000
INSTALLER_NAME = re.compile(r"GlassNotifications-Setup-\d+(\.\d+){1,3}\.exe")


def read_source(source, name, limit):
    """Bytes of file `name` from an update source: a web folder (https only) or a local or network folder."""
    if Path(name).name != name:
        raise ValueError(f"bad file name in update info: {name!r}")
    if source.startswith("http://"):
        raise ValueError("updates need an https:// address")
    if source.startswith("https://"):
        with urllib.request.urlopen(source.rstrip("/") + "/" + urllib.parse.quote(name), timeout=30) as r:
            if not r.geturl().startswith("https://"):  # a redirect that drops encryption
                raise ValueError("the update address redirected away from https")
            data = r.read(limit + 1)
    else:
        with open(Path(source) / name, "rb") as f:
            data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{name} is larger than an update can be")
    return data



def check_update(source):
    """The source's latest.json as a dict when it offers a newer version, else None."""
    info = json.loads(read_source(source, "latest.json", MAX_MANIFEST))
    if not (isinstance(info, dict) and isinstance(info.get("version"), str) and re.fullmatch(r"\d+(\.\d+){1,3}", info["version"])
            and isinstance(info.get("installer"), str) and INSTALLER_NAME.fullmatch(info["installer"])
            and isinstance(info.get("sha256"), str) and re.fullmatch(r"[0-9a-fA-F]{64}", info["sha256"])):
        raise ValueError("the update information is malformed")
    info["notes"] = str(info.get("notes") or "")[:200]
    return info if version_tuple(info["version"]) > version_tuple(VERSION) else None



def download_update(source, info):
    data = read_source(source, info["installer"], MAX_INSTALLER)
    if hashlib.sha256(data).hexdigest().lower() != info["sha256"].lower():
        raise ValueError("the update file is damaged or was changed (checksum mismatch)")
    folder = Path(tempfile.mkdtemp(prefix="glass-update-"))  # a fresh private folder: nothing can be swapped in
    path = folder / info["installer"]
    path.write_bytes(data)
    return path



class Updater:
    """Looks for a newer installer in the update folder and installs it on request."""

    def __init__(self, cfg, popups):
        self.cfg, self.popups = cfg, popups
        self.found, self.result, self.busy, self.announced = None, None, False, set()
        self.status, self.listeners = "Not checked yet", []

    def source(self):
        return self.cfg["update_source"].strip() or bundled_update_source() or GITHUB_UPDATES

    def set_status(self, text):
        self.status = text
        for fn in self.listeners:
            fn()

    def run(self, job, manual):
        self.busy = True

        def work():
            try:
                self.result = ("ok", job(), manual, job)
            except Exception as error:  # network down, folder missing, bad file: report, never crash
                logging.exception("update step failed")
                self.result = ("error", error, manual, job)
        threading.Thread(target=work, daemon=True).start()

    def check(self, manual=False):
        if self.busy:
            return
        if not self.source():
            self.set_status("No update folder set")
            return
        self.set_status("Checking…")
        source = self.source()
        self.run(lambda: check_update(source), manual)

    def install(self):
        if self.busy or not self.found:
            return
        if not FROZEN:
            self.set_status("Updates install into the installed app; this copy runs from source")
            return
        self.set_status(f"Downloading {self.found['version']}…")
        source, info = self.source(), self.found
        self.run(lambda: download_update(source, info), True)

    def poll(self):
        """Main thread: act on a finished check or download."""
        if not self.result:
            return
        kind, value, manual, job = self.result
        self.result, self.busy = None, False
        if kind == "error":
            if not isinstance(value, Path):
                self.found = None  # an offer from before isn't confirmed any more
            self.set_status(f"Couldn't update: {value}")
            if manual:
                self.popups.show(note("Glass Notifications", ["Couldn't check for updates", str(value)]), sound=False)
        elif isinstance(value, Path):  # download finished: hand over to the installer and get out of its way
            release_instance_lock()
            try:
                subprocess.Popen([str(value), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"])
            except OSError as error:  # blocked by antivirus, or the file vanished: keep running
                if not claim_instance_lock():
                    logging.warning("another copy started meanwhile; leaving it to that one")
                    QApplication.quit()
                    return
                logging.exception("can't start the installer")
                self.set_status(f"Couldn't start the update: {error}")
                return
            QApplication.quit()
        elif value is None:
            self.found = None
            self.set_status(f"You're up to date ({VERSION})")
            if manual:
                self.popups.show(note("Glass Notifications", ["You're up to date", f"Version {VERSION} is the latest."]), sound=False)
        else:
            self.found = value
            self.set_status(f"Version {value['version']} is available")
            if manual or value["version"] not in self.announced:
                self.announced.add(value["version"])
                notes = value.get("notes") or "Click to install. It takes a few seconds."
                self.popups.show(note("Glass Notifications", [f"Update {value['version']} is ready", notes]),
                                 action=self.install)
