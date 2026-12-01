"""Updates from GitHub Releases (or a folder): check, download, verify, hand over to the installer."""
from .config import FROZEN, GITHUB_UPDATES, VERSION
from .system import release_instance_lock
from .toasts import note
import hashlib
import json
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



def read_source(source, name):
    """Bytes of file `name` from an update source: a web folder (http/https) or a local or network folder."""
    if Path(name).name != name:
        raise ValueError(f"bad file name in update info: {name!r}")
    if source.startswith(("http://", "https://")):
        with urllib.request.urlopen(source.rstrip("/") + "/" + urllib.parse.quote(name), timeout=30) as r:
            return r.read()
    return (Path(source) / name).read_bytes()



def check_update(source):
    """The source's latest.json as a dict when it offers a newer version, else None."""
    info = json.loads(read_source(source, "latest.json"))
    return info if version_tuple(info["version"]) > version_tuple(VERSION) else None



def download_update(source, info):
    data = read_source(source, info["installer"])
    if hashlib.sha256(data).hexdigest().lower() != info["sha256"].lower():
        raise ValueError("the update file is damaged or was changed (checksum mismatch)")
    path = Path(tempfile.gettempdir()) / info["installer"]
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
            self.set_status(f"Couldn't update: {value}")
            if manual:
                self.popups.show(note("Glass Notifications", ["Couldn't check for updates", str(value)]), sound=False)
        elif isinstance(value, Path):  # download finished: hand over to the installer and get out of its way
            release_instance_lock()
            subprocess.Popen([str(value), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"])
            QApplication.quit()
        elif value is None:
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
