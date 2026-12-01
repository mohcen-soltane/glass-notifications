# Glass Notifications

Liquid Glass notifications for Windows 10 and 11. Your notifications appear as glass banners on the monitor and corner you choose, they never steal your clicks, and a Dynamic Island follows whatever you're playing.

![Glass notification banners](docs/banners.png)

## Features

**Notifications**
- Any app that uses Windows notifications: Slack, Teams, Outlook, Gmail and other sites in Chrome or Edge, Discord, WhatsApp, and so on
- Any monitor, any corner; banners stack neatly
- Click a banner to jump to the exact chat, channel or email, just like Windows
- The app's own buttons (Archive, Mark as read, Accept, Decline…), sender pictures, pictures in messages and progress bars
- One banner per chat: "3 new" instead of three banners
- Calls, alarms and reminders stay on screen until you deal with them

**Stays out of your way**
- Clicks pass through a banner until you rest the mouse on it
- Banners wait while a full-screen app, game or presentation is open
- Follows Focus Assist. You can pause banners for an hour or until tomorrow, or mute an app
- A history panel (**Ctrl+Alt+N**) keeps everything you missed, with search
- Live glass is hidden from screenshots and screen sharing

**Now playing**

![Dynamic Island](docs/island.png)

- A **Dynamic Island**: a glass pill at the top of your screen that follows Spotify, YouTube in your browser, or any player that shows in Windows' media controls
- Rest the mouse on it to expand it: cover, progress you can drag, previous/play/next, shuffle and repeat
- The colours come from the album art, so it changes with every song
- An optional song-change banner with controls
- You can turn it off in Settings → Now playing

**Make it yours**
- Glass based on [quickLiquid](https://github.com/amarnath3003/quickLiquid)'s optics: edge refraction, rainbow edges, five materials from Clear to Ultra
- Blur, tint, shine, rim, fonts, sizes, sounds and presets, with a live preview

![Settings](docs/settings.png)

## Install

1. Download `GlassNotifications-Setup-x.y.z.exe` from [Releases](../../releases/latest).
2. Run it. If Windows says **"Windows protected your PC"**, click **More info → Run anyway**. That appears because the installer isn't code-signed.
3. Windows asks once to let the app read your notifications. Allow it.

After that, the app checks this repository for new releases and offers to update itself.

**Uninstalling** (Settings → Apps) puts every app's normal Windows banners back.

## Privacy

Everything happens on your PC. The app reads your notifications locally to redraw them, and the only thing it contacts online is this GitHub repository, to check for updates. The settings and an error log live in `%APPDATA%\Glass Notifications`.

To show its own banners, the app turns off Windows' banner for each app (the "Show notification banners" switch). It remembers your original settings and restores them when you quit, sign out or uninstall.

## Run from source

Needs Windows 10 2004 or newer and Python 3.14.

```
pip install -r requirements.txt
python notify.py              # settings window; keeps running in the tray
python notify.py --test       # self-check (logic, plus one real banner)
python tests/check_gui.py     # behaviour checks on real windows, with a simulated mouse
```

### Project layout

```
notify.py              launcher (and the PyInstaller entry point)
glassnotify/
  config.py            settings: defaults, the settings-page schema, presets, load/save
  system.py            Windows plumbing: banner switches, startup, app catalog, activation, icons
  toasts.py            reading notifications from Windows' notification database
  focus.py             click-shield, quiet and duplicate rules
  media.py             now playing: media sessions, cover palettes and themes
  optics.py            glass optics: blur, refraction, springs, screen capture (heavy work runs on a worker thread)
  updates.py           updates from GitHub Releases
  app.py               wires everything together: watcher, banners, island, tray, history
  selfcheck.py         what --test runs
  ui/                  banner.py, island.py, settings.py, history.py, common.py
tests/check_gui.py     behaviour checks on real windows
build.py, installer.iss  the installer
```

Each module only imports the ones above it in this list (`app` and `selfcheck` sit on top of everything), so there are no import cycles.

## Build and release

`python build.py` makes `dist/GlassNotifications-Setup-<version>.exe` and `dist/latest.json` (needs [Inno Setup 6](https://jrsoftware.org/isinfo.php)).

To publish a release, raise `VERSION` in `glassnotify/config.py` (say to 4.1.1), commit, then push the matching tag:

```
git tag v4.1.1
git push origin v4.1.1
```

GitHub Actions builds the installer, runs the self-check and publishes the release. Installed copies pick it up within 6 hours.

## Credits

Glass optics (refraction profile, lens map, dispersion, materials, springs) ported from [quickLiquid](https://github.com/amarnath3003/quickLiquid) by Amarnath, MIT. See [THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt).

## License

[MIT](LICENSE)
