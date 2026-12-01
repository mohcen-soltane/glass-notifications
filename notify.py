"""Glass Notifications launcher (also the PyInstaller entry point).

python notify.py            open settings (closing it keeps running in the tray)
python notify.py --tray     start hidden in the tray (use pythonw to hide the console)
python notify.py --test     run the self-check
python notify.py --restore  put Windows banners back and remove the startup entry (used by the uninstaller)

Ctrl+Alt+N opens the notification history panel. The code lives in the glassnotify package.
"""
from glassnotify.app import run

if __name__ == "__main__":
    run()
