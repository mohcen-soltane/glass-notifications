"""Build the installer: python build.py  ->  dist/GlassNotifications-Setup-<version>.exe and dist/latest.json

python build.py --update-source "\\\\server\\share\\Glass Notifications" --notes "What's new"
    bakes the update folder into the app, so installed copies find updates without any setup.

To publish an update: raise VERSION in glassnotify/config.py, build, then copy latest.json and the Setup .exe into that folder.
Needs: pip install pyinstaller, and Inno Setup 6 (winget install JRSoftware.InnoSetup).
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
BUILD = HERE / "build"
DIST = HERE / "dist"


def iscc():
    for path in [Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
                 Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6" / "ISCC.exe",
                 Path(os.environ.get("ProgramFiles", "")) / "Inno Setup 6" / "ISCC.exe"]:
        if path.exists():
            return path
    sys.exit("Inno Setup 6 not found: winget install JRSoftware.InnoSetup")


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--update-source", default="", help="folder or web address installed copies check for updates")
    args.add_argument("--notes", default="", help="one line shown on the update banner")
    args = args.parse_args()

    from PySide6.QtWidgets import QApplication
    sys.path.insert(0, str(HERE))
    from glassnotify.config import VERSION
    from glassnotify.ui.common import app_icon

    app = QApplication([])  # noqa: F841  (needed to draw the icon)
    BUILD.mkdir(exist_ok=True)
    app_icon(256).pixmap(256).save(str(BUILD / "icon.ico"))

    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--name", "GlassNotifications",
                    "--icon", str(BUILD / "icon.ico"), "--collect-all", "winrt",
                    "--distpath", str(DIST), "--workpath", str(BUILD / "pyinstaller"), "--specpath", str(BUILD),
                    str(HERE / "notify.py")], check=True)
    app_dir = DIST / "GlassNotifications"
    # always shipped (empty = GitHub), so an upgrade never keeps an older copy's update address
    (app_dir / "update_source.txt").write_text(args.update_source or "", encoding="utf-8")
    (app_dir / "THIRD-PARTY-NOTICES.txt").write_bytes((HERE / "THIRD-PARTY-NOTICES.txt").read_bytes())
    subprocess.run([app_dir / "GlassNotifications.exe", "--test"], check=True)  # the frozen app must pass its self-check
    subprocess.run([iscc(), f"/DAppVersion={VERSION}", str(HERE / "installer.iss")], check=True)

    setup = DIST / f"GlassNotifications-Setup-{VERSION}.exe"
    info = {"version": VERSION, "installer": setup.name,
            "sha256": hashlib.sha256(setup.read_bytes()).hexdigest(), "notes": args.notes}
    (DIST / "latest.json").write_text(json.dumps(info, indent=2))
    print("Installer:", setup)
    print("Update info:", DIST / "latest.json")


if __name__ == "__main__":
    main()
