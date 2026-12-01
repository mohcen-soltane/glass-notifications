"""The settings window and its live preview."""
from ..config import (
    COLOR_KEYS, DEFAULTS, FORM_KEYS, FROZEN, LOOK_KEYS, MATERIALS, MEDIA, REPO, SECTIONS, THEMES, VERSION, save,
)
from ..focus import ago
from ..optics import LENS, blur, rounded
from ..system import all_apps, get_startup, hide_banners, known_apps, play, restore_banners, set_startup
from ..toasts import access_status, note
from ..ui.banner import Glass
from ..ui.common import CONTROL_WIDTH, SHADOW, STYLE, Switch, app_icon, pick_screen, swatch
from ..updates import bundled_update_source
from pathlib import Path
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from shiboken6 import isValid
from PySide6.QtGui import QColor, QFont, QGuiApplication, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QColorDialog, QComboBox, QFileDialog, QFontComboBox, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton, QScrollArea, QSlider, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)


class Preview(QFrame):
    """Sample banner over a colourful wallpaper, so the glass has something to show through."""

    def __init__(self, cfg):
        super().__init__(objectName="preview")
        self.cfg, self.card, self.cache = cfg, None, {}
        self.sample_app = next((a for a in known_apps() if "slack" in a.lower()), "")  # real icon if Slack is installed
        self.setFixedHeight(230)
        self.setAccessibleName("Live preview of the notification banner. Move the mouse to see the light follow.")

    def wallpaper(self):
        key = (self.width(), self.height())
        if key not in self.cache:
            pix = QPixmap(self.size())
            p = QPainter(pix)
            p.setRenderHint(QPainter.Antialiasing)
            base = QLinearGradient(0, 0, self.width(), self.height())
            base.setColorAt(0, QColor("#1e1b4b"))
            base.setColorAt(1, QColor("#0c4a6e"))
            p.fillRect(pix.rect(), base)
            for fx, fy, fr, color in [(0.2, 0.3, 0.35, "#f472b6"), (0.55, 0.75, 0.3, "#22d3ee"),
                                      (0.8, 0.2, 0.28, "#a78bfa"), (0.4, 0.05, 0.2, "#fbbf24")]:
                cx, cy, rad = fx * self.width(), fy * self.height(), fr * self.width()
                blob = QRadialGradient(cx, cy, rad)
                blob.setColorAt(0, QColor(color))
                blob.setColorAt(1, QColor(0, 0, 0, 0))
                p.setPen(Qt.NoPen)
                p.setBrush(blob)
                p.drawEllipse(QPointF(cx, cy), rad, rad)
            p.setPen(QPen(QColor(255, 255, 255, 60), 3))  # stripes make the edge refraction visible
            for i in range(-self.height(), self.width(), 46):
                p.drawLine(i, self.height(), i + self.height(), 0)
            p.end()
            self.cache = {key: pix}
        return self.cache[key]

    def refresh(self):
        if self.card:
            self.card.deleteLater()
        self.card = Glass(self.cfg, note("Slack", ["Maya Chen", "Are we still on for the design review at 3?"],
                                         self.sample_app, subtitle="Design Team"), parent=self)
        x = max(SHADOW, (self.width() - self.card.width()) // 2)
        y = max(0, (self.height() - self.card.height()) // 2)
        self.card.move(x, y)
        s = SHADOW
        blurred = blur(self.wallpaper(), self.cfg["blur"])
        self.card.set_backdrop(blurred.copy(x + s - LENS, y + s - LENS,
                                            self.card.width() - 2 * s + 2 * LENS, self.card.height() - 2 * s + 2 * LENS))
        self.card.show()
        self.update()

    def resizeEvent(self, _):
        self.refresh()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setClipPath(rounded(QRectF(self.rect()), 10))
        p.drawPixmap(0, 0, self.wallpaper())
        p.setPen(QColor(255, 255, 255, 200))
        p.drawText(self.rect().adjusted(14, 10, -14, -10), Qt.AlignLeft | Qt.AlignTop, "Preview")



class Settings(QWidget):
    def __init__(self, cfg, popups, updater=None):
        super().__init__(objectName="root")
        self.cfg, self.popups, self.updater = cfg, popups, updater
        self.preview_timer = QTimer(self, singleShot=True, interval=60)  # sliders: redraw once you pause
        self.save_timer = QTimer(self, singleShot=True, interval=400, timeout=lambda: save(self.cfg))  # and save then
        self.setAttribute(Qt.WA_StyledBackground)
        self.setWindowTitle("Glass Notifications")
        self.setWindowIcon(app_icon())
        self.resize(960, 780)
        self.setMinimumSize(860, 640)
        self.setStyleSheet(STYLE)

        sidebar = QFrame(objectName="sidebar")
        sidebar.setFixedWidth(220)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 18, 14, 14)
        brand = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(app_icon().pixmap(28, 28))
        brand.addWidget(icon)
        brand.addWidget(QLabel("Glass Notifications", objectName="brand"), 1)
        side.addLayout(brand)
        side.addSpacing(16)
        self.nav = QListWidget(objectName="nav", cursor=Qt.PointingHandCursor)
        self.nav.addItems([title for title, _ in SECTIONS] + ["Apps", "Presets & reset", "Updates"])
        self.nav.setAccessibleName("Settings sections")
        side.addWidget(self.nav, 1)

        hero = QFrame(objectName="hero")
        hero_row = QHBoxLayout(hero)
        hero_row.setContentsMargins(18, 14, 18, 14)
        hero_text = QVBoxLayout()
        hero_text.addWidget(QLabel("Replace Windows notifications", objectName="heroTitle"))
        hero_text.addWidget(QLabel("Hide the normal banners and show glass ones instead", objectName="help"))
        self.status = QLabel(objectName="status")
        self.switch = Switch("Replace Windows notifications")
        self.switch.setChecked(cfg["enabled"])
        self.switch.toggled.connect(self.toggle)
        hero_row.addLayout(hero_text, 1)
        hero_row.addWidget(self.status)
        hero_row.addWidget(self.switch)
        self.show_status()

        self.preview = Preview(cfg)
        self.preview_timer.timeout.connect(self.preview.refresh)
        self.pages = QStackedWidget()
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.build_pages()
        self.nav.setCurrentRow(0)

        footer = QHBoxLayout()
        footer.addWidget(QLabel(f"Version {VERSION}  ·  Changes save automatically", objectName="help"), 1)
        footer.addWidget(QPushButton("Send test notification", objectName="primary", cursor=Qt.PointingHandCursor,
                                     clicked=lambda: self.send_test()))

        content = QVBoxLayout()
        content.setContentsMargins(24, 18, 24, 18)
        content.setSpacing(14)
        content.addWidget(hero)
        content.addWidget(self.preview)
        content.addWidget(self.pages, 1)
        content.addLayout(footer)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(sidebar)
        root.addLayout(content, 1)

    # --- pages
    def build_pages(self):
        while self.pages.count():
            old = self.pages.widget(0)
            self.pages.removeWidget(old)
            old.deleteLater()
        for title, rows in SECTIONS:
            self.pages.addWidget(self.page(title, [self.row(text, help, self.editor(key, kind))
                                                   for key, text, kind, help in rows]))
        self.pages.addWidget(self.apps_page())
        self.pages.addWidget(self.presets_page())
        self.pages.addWidget(self.updates_page())
        self.pages.setCurrentIndex(max(0, self.nav.currentRow()))

    def page(self, title, rows):
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 10, 0)
        col.setSpacing(6)
        col.addWidget(QLabel(title, objectName="pageTitle"))
        for row in rows:
            col.addWidget(row)
        col.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        return scroll

    def row(self, title, help, control):
        card = QFrame(objectName="card")
        card.setMinimumHeight(60)
        line = QHBoxLayout(card)
        line.setContentsMargins(16, 10, 16, 10)
        line.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(1)
        name = QLabel(title, objectName="rowTitle")
        name.setBuddy(control)
        text.addWidget(name)
        if help:
            hint = QLabel(help, objectName="help")
            hint.setWordWrap(True)
            text.addWidget(hint)
        line.addLayout(text, 1)
        control.setAccessibleName(title)
        line.addWidget(control, 0, Qt.AlignRight | Qt.AlignVCenter)
        return card

    def presets_page(self):
        presets_box = QWidget()
        box = QHBoxLayout(presets_box)
        box.setContentsMargins(0, 0, 0, 0)
        self.delete_button = QPushButton("Delete", objectName="danger", clicked=self.delete_preset)
        self.presets = QComboBox(placeholderText="Choose a preset")
        self.presets.setMinimumWidth(200)
        self.presets.currentTextChanged.connect(lambda name: self.delete_button.setEnabled(name in self.cfg["presets"]))
        self.presets.activated.connect(self.load_preset)  # user picks only, not our own refills
        box.addWidget(self.presets, 1)
        box.addWidget(QPushButton("Save as…", clicked=self.save_preset))
        box.addWidget(self.delete_button)
        self.fill_presets()
        rows = [
            self.row("Preset", "Built-in looks change only the glass and text. Your own presets keep every setting.", presets_box),
            self.row("Reset colours", "Tint, rim, badge and text colours back to default",
                     QPushButton("Reset colours", clicked=lambda: self.reset(COLOR_KEYS, "all colours"))),
            self.row("Reset everything", "Every setting on these pages back to default. Your presets are kept.",
                     QPushButton("Reset all", objectName="danger", clicked=lambda: self.reset(FORM_KEYS, "every setting"))),
        ]
        presets_box.setMinimumWidth(420)
        return self.page("Presets & reset", rows)

    def apps_page(self):
        """Every app seen sending notifications, with a mute switch, and help for apps that never show up."""
        rows = [self.row("Don't see an app?",
                         "Some apps draw their own pop-ups instead of using Windows notifications, so nothing can catch "
                         "them. Look in the app's notification settings for an option like \"Windows notifications\", "
                         "\"native notifications\" or \"system notifications\", turn it on, and the app appears here.",
                         QLabel(""))]
        seen = sorted(self.cfg["seen_apps"].items(), key=lambda kv: -kv[1].get("last", 0))
        for aumid, info in seen:
            switch = Switch(f"Show {info.get('name') or aumid}")
            switch.setChecked(aumid not in self.cfg["muted_apps"])
            switch.toggled.connect(lambda on, a=aumid, n=info.get("name", ""): self.set_muted(a, n, not on))
            plural = "s" if info.get("count", 0) != 1 else ""
            rows.append(self.row(info.get("name") or aumid,
                                 f"Working · {info.get('count', 0)} notification{plural} · last {ago(info.get('last', 0))}",
                                 switch))
        if not seen:
            rows.append(self.row("No apps yet", "Apps show up here after their first notification.", QLabel("")))
        return self.page("Apps", rows)

    def set_muted(self, aumid, name, muted):
        if muted:
            self.cfg["muted_apps"][aumid] = name
        else:
            self.cfg["muted_apps"].pop(aumid, None)
        save(self.cfg)

    def updates_page(self):
        status = QLabel(objectName="help")
        status.setWordWrap(True)
        status.setMinimumWidth(CONTROL_WIDTH)
        check = QPushButton("Check now", clicked=lambda: self.updater and self.updater.check(manual=True))
        install = QPushButton("Install update", objectName="primary", clicked=lambda: self.updater and self.updater.install())
        source = QLineEdit(self.cfg["update_source"], placeholderText=bundled_update_source() or f"github.com/{REPO}")
        source.setFixedWidth(CONTROL_WIDTH + 60)
        source.editingFinished.connect(lambda: self.set("update_source", source.text().strip()))
        auto = Switch()
        auto.setChecked(self.cfg["auto_update"])
        auto.toggled.connect(lambda v: self.set("auto_update", v))
        buttons = QWidget()
        line = QHBoxLayout(buttons)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(check)
        line.addWidget(install)

        def show_status():
            text = self.updater.status if self.updater else "Not available"
            status.setText(text)
            install.setEnabled(bool(self.updater and self.updater.found and FROZEN))
        show_status()
        if self.updater:
            self.updater.listeners.append(lambda: isValid(status) and show_status())  # skip pages rebuilt since
        where = (f"Empty: new releases from github.com/{REPO}. Or a folder or web address with latest.json and the installer"
                 if FROZEN else "Checking works from source too; installing needs the installed app.")
        rows = [
            self.row(f"Version {VERSION}", "", status),
            self.row("Update folder", where, source),
            self.row("Check automatically", "When the app starts and every 6 hours", auto),
            self.row("", "", buttons),
        ]
        return self.page("Updates", rows)

    def editor(self, key, kind):
        value = self.cfg.get(key)
        if kind == "material":
            w = QComboBox(placeholderText="Choose a material")
            w.addItems(list(MATERIALS))
            w.activated.connect(lambda i: self.apply(MATERIALS[w.itemText(i)]))
            w.setFixedWidth(CONTROL_WIDTH)
            return w
        if kind == "muted":
            w = QWidget()
            line = QHBoxLayout(w)
            line.setContentsMargins(0, 0, 0, 0)
            if not value:
                line.addWidget(QLabel("None", objectName="help"))
                return w
            box = QComboBox()
            for aumid, name in sorted(value.items(), key=lambda kv: kv[1].lower()):
                box.addItem(name or aumid, aumid)
            line.addWidget(box, 1)
            line.addWidget(QPushButton("Unmute", clicked=lambda: self.unmute(box.currentData())))
            w.setFixedWidth(CONTROL_WIDTH + 60)
            return w
        if kind == "startup":
            w = Switch()
            w.setChecked(get_startup())
            w.toggled.connect(set_startup)
            return w
        if kind == "monitor":
            w = QComboBox()
            w.addItems([f"{i + 1}: {s.name()}  {s.size().width()}×{s.size().height()}"
                        for i, s in enumerate(QGuiApplication.screens())])
            current = QGuiApplication.screens().index(pick_screen(self.cfg, key)) if QGuiApplication.screens() else 0
            w.setCurrentIndex(current)
            w.currentIndexChanged.connect(lambda v: (self.cfg.__setitem__(key + "_name", QGuiApplication.screens()[v].name()),
                                                     self.set(key, v)))
        elif kind == "color":
            w = QPushButton(cursor=Qt.PointingHandCursor)
            swatch(w, value)
            w.clicked.connect(lambda: self.pick_color(key, w))
        elif kind == "sound":
            w = QWidget()
            row = QHBoxLayout(w)
            row.setContentsMargins(0, 0, 0, 0)
            box = QComboBox()
            box.addItem("Off", "")
            for f in sorted(MEDIA.glob("*.wav")):
                box.addItem(f.stem, str(f))
            if box.findData(value) < 0:
                box.addItem(Path(value).stem, value)
            box.setCurrentIndex(box.findData(value))
            box.currentIndexChanged.connect(lambda i: (self.set(key, box.itemData(i)), play(box.itemData(i))))
            browse = QPushButton("Browse…", clicked=lambda: self.pick_sound(box))
            browse.setAccessibleName("Choose your own sound file")
            row.addWidget(box, 1)
            row.addWidget(browse)
            w.setFixedWidth(CONTROL_WIDTH + 60)
            return w
        elif kind == "font":
            w = QFontComboBox()
            w.setCurrentFont(QFont(value))
            w.currentFontChanged.connect(lambda f: self.set(key, f.family()))
        elif kind == "check":
            w = Switch()
            w.setChecked(value)
            w.toggled.connect(lambda v: self.set(key, v))
            return w
        elif kind[0] == "combo":
            w = QComboBox()
            w.addItems(kind[1])
            w.setCurrentText(value)
            w.currentTextChanged.connect(lambda v: self.set(key, v))
        elif kind[0] == "spin":
            w = QSpinBox()
            w.setRange(*kind[1:])
            w.setValue(value)
            w.valueChanged.connect(lambda v: self.set(key, v))
        else:  # slider with live number
            w = QWidget()
            row = QHBoxLayout(w)
            row.setContentsMargins(0, 0, 0, 0)
            slider = QSlider(Qt.Horizontal, cursor=Qt.PointingHandCursor)
            slider.setRange(*kind[1:])
            slider.setValue(value)
            number = QLabel(str(value))
            number.setFixedWidth(30)
            number.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            slider.valueChanged.connect(lambda v: (number.setText(str(v)), self.set(key, v)))
            row.addWidget(slider)
            row.addWidget(number)
        w.setFixedWidth(CONTROL_WIDTH)
        return w

    # --- actions
    def pick_color(self, key, button):
        color = QColorDialog.getColor(QColor(self.cfg[key]), self)
        if color.isValid():
            swatch(button, color.name())
            self.set(key, color.name())

    def pick_sound(self, box):
        path, _ = QFileDialog.getOpenFileName(self, "Choose a sound", str(MEDIA), "Sounds (*.wav)")
        if path:
            path = str(Path(path))
            if box.findData(path) < 0:
                box.addItem(Path(path).stem, path)
            box.setCurrentIndex(box.findData(path))

    def unmute(self, aumid):
        self.cfg["muted_apps"].pop(aumid, None)
        save(self.cfg)
        self.build_pages()

    def set(self, key, value):
        self.cfg[key] = value  # in effect at once; written to disk once you stop dragging
        self.save_timer.start()
        self.preview_timer.start()

    def apply(self, values):
        self.cfg.update(values)
        save(self.cfg)
        self.build_pages()
        self.preview.refresh()

    def reset(self, keys, what):
        if QMessageBox.question(self, "Reset", f"Reset {what} to default?") == QMessageBox.Yes:
            self.apply({k: DEFAULTS[k] for k in keys})

    def fill_presets(self, current=None):
        self.presets.clear()
        self.presets.addItems(list(THEMES))
        if self.cfg["presets"]:
            self.presets.insertSeparator(len(THEMES))
            self.presets.addItems(sorted(self.cfg["presets"]))
        self.presets.setCurrentIndex(self.presets.findText(current) if current else -1)
        self.delete_button.setEnabled(current in self.cfg["presets"])

    def load_preset(self, _index):
        name = self.presets.currentText()
        if name in self.cfg["presets"]:
            self.apply(self.cfg["presets"][name])
        elif name in THEMES:
            self.apply({k: DEFAULTS[k] for k in LOOK_KEYS} | THEMES[name])
        self.fill_presets(name)  # build_pages made a fresh combo; keep the choice visible

    def save_preset(self):
        current = self.presets.currentText()
        name, ok = QInputDialog.getText(self, "Save preset", "Name for your current settings:",
                                        text=current if current in self.cfg["presets"] else "")
        name = name.strip()
        if not ok or not name:
            return
        if name in THEMES:
            name += " (mine)"  # built-in looks stay untouched
        self.cfg["presets"][name] = {k: self.cfg[k] for k in FORM_KEYS}
        save(self.cfg)
        self.fill_presets(name)

    def delete_preset(self):
        name = self.presets.currentText()
        if name in self.cfg["presets"] and QMessageBox.question(self, "Delete", f"Delete preset “{name}”?") == QMessageBox.Yes:
            del self.cfg["presets"][name]
            save(self.cfg)
            self.fill_presets()

    def toggle(self, on):
        if on and access_status() != 1:
            QMessageBox.warning(self, "Glass Notifications", "Windows isn't letting the app read notifications, so it "
                                "can't replace them. Allow it in Windows Settings > Privacy > Notifications, then "
                                "restart the app.")
            self.switch.blockSignals(True)
            self.switch.setChecked(False)
            self.switch.blockSignals(False)
            on = False
        self.cfg["enabled"] = on
        hide_banners(self.cfg, all_apps()) if on else restore_banners(self.cfg)
        save(self.cfg)  # even when no app needed changing
        self.show_status()

    def show_status(self):
        self.status.setText("On" if self.cfg["enabled"] else "Off")  # state in words, not colour alone

    def send_test(self, sound=True):
        self.popups.show(note("Glass Notifications", ["Test notification", "This is how notifications will look on your screen."],
                              actions=[{"label": "Got it", "kind": "system", "args": "dismiss"}]), sound)

    def showEvent(self, event):
        self.build_pages()  # picks up what changed while hidden: new apps, island turned off from its menu...
        self.switch.setChecked(self.cfg["enabled"])
        super().showEvent(event)

    def hideEvent(self, event):
        if self.save_timer.isActive():
            self.save_timer.stop()
            save(self.cfg)
        super().hideEvent(event)

    def closeEvent(self, event):
        event.ignore()
        self.hide()
