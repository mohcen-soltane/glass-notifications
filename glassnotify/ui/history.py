"""The notification history panel (Ctrl+Alt+N)."""
from ..focus import ago
from ..ui.common import Avatar, STYLE, T, pick_screen
import time
from string import Template
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)


class History:
    """Recent notifications for the history panel (kept while the app runs)."""
    LIMIT = 200

    def __init__(self):
        self.items, self.new, self.listeners = [], set(), []  # new: ids of the items not seen yet
        self.watching = lambda: False  # the panel is open: arrivals count as seen

    @property
    def unread(self):
        return len(self.new)

    def changed(self):
        for fn in self.listeners:
            fn()

    def add(self, item, unread=True):
        item.setdefault("time", time.time())
        self.items.insert(0, item)
        for gone in self.items[self.LIMIT:]:
            self.new.discard(id(gone))
        del self.items[self.LIMIT:]
        if unread and not self.watching():
            self.new.add(id(item))
        self.changed()

    def replace(self, old, item):
        """A newer version of the same notification (same tag): Windows keeps only the latest, so do we."""
        if old in self.items:
            self.items[self.items.index(old)] = item
            if id(old) in self.new:
                self.new.discard(id(old))
                self.new.add(id(item))
            self.changed()
        else:
            self.add(item)

    def remove(self, item):
        if item in self.items:
            self.items.remove(item)
            self.new.discard(id(item))
            self.changed()

    def clear(self):
        self.items.clear()
        self.new.clear()
        self.changed()

    def mark_read(self):
        if self.new:
            self.new.clear()
            self.changed()



class Row(QFrame):
    """One notification in the history panel: click or press Enter to open it."""

    def __init__(self, item, on_open, on_remove):
        super().__init__(objectName="card")
        self.item, self.on_open = item, on_open
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        texts = item["texts"] or [item["app"]]
        self.setAccessibleName(f"{item['app']}, {ago(item['time'])}: " + ". ".join(texts))
        line = QHBoxLayout(self)
        line.setContentsMargins(12, 10, 8, 10)
        line.setSpacing(12)
        line.addWidget(Avatar(item, T["primary_hover"], 32), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        for text, name in [(f"{item['app'] or 'Notification'}  ·  {ago(item['time'])}", "help"), (texts[0], "rowTitle"),
                           *((t, "") for t in texts[1:])]:
            label = QLabel(text, objectName=name)
            label.setTextFormat(Qt.PlainText)  # notification text is never interpreted as HTML
            label.setWordWrap(name != "help")
            col.addWidget(label)
        line.addLayout(col, 1)
        remove = QToolButton(text="✕", cursor=Qt.PointingHandCursor, clicked=lambda: on_remove(item))
        remove.setAccessibleName("Remove from history")
        remove.setObjectName("rowRemove")
        line.addWidget(remove, 0, Qt.AlignTop)

    def mousePressEvent(self, event):
        self.pressed = event.button() == Qt.LeftButton

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and getattr(self, "pressed", False) and self.rect().contains(event.position().toPoint()):
            self.on_open(self.item)
        self.pressed = False

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.on_open(self.item)
        else:
            super().keyPressEvent(event)



PANEL_STYLE = Template("""
#root { border: 1px solid $border; }
QToolButton#rowRemove, QToolButton#panelClose { background: transparent; border: none; border-radius: 6px;
    min-width: 28px; min-height: 28px; color: $muted; }
QToolButton#rowRemove:hover, QToolButton#panelClose:hover { background: $card_hover; color: $text_strong; }
QToolButton#rowRemove:focus, QToolButton#panelClose:focus { border: 2px solid $focus; }
QFrame#card:focus { border: 2px solid $focus; }
QLabel#empty { color: $muted; font-size: 11pt; padding: 40px 0; }
""").substitute(T)



class HistoryPanel(QWidget):
    """Side panel with recent notifications, like Action Center: tray icon or Ctrl+Alt+N."""
    WIDTH = 400

    def __init__(self, cfg, history, open_item):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setObjectName("root")
        self.cfg, self.history, self.open_item = cfg, history, open_item
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(STYLE + PANEL_STYLE)
        self.setWindowTitle("Notifications")
        self.hidden_at = 0.0

        head = QHBoxLayout()
        head.addWidget(QLabel("Notifications", objectName="pageTitle"), 1)
        self.clear_button = QPushButton("Clear all", clicked=history.clear)
        head.addWidget(self.clear_button)
        close = QToolButton(text="✕", objectName="panelClose", cursor=Qt.PointingHandCursor, clicked=self.hide)
        close.setAccessibleName("Close notifications panel")
        head.addWidget(close)
        self.search = QLineEdit(placeholderText="Search notifications", clearButtonEnabled=True)
        self.search.setAccessibleName("Search notifications")
        self.search.textChanged.connect(self.refresh)
        self.list = QWidget()
        self.rows = QVBoxLayout(self.list)
        self.rows.setContentsMargins(0, 0, 6, 0)
        self.rows.setSpacing(6)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.list)
        col = QVBoxLayout(self)
        col.setContentsMargins(16, 12, 12, 14)
        col.setSpacing(10)
        col.addLayout(head)
        col.addWidget(self.search)
        col.addWidget(scroll, 1)
        col.addWidget(QLabel("Ctrl+Alt+N opens this panel  ·  Esc closes it", objectName="help"))
        history.listeners.append(lambda: self.isVisible() and self.refresh())

    def toggle(self):
        # the tray click that closes the panel would reopen it right away (focus leaves first, then the click arrives)
        if self.isVisible() or time.monotonic() - self.hidden_at < 0.3:
            self.hide()
        else:
            self.open()

    def open(self):
        g, m = pick_screen(self.cfg).availableGeometry(), 12
        x = g.left() + m if "left" in self.cfg["position"] else g.right() + 1 - m - self.WIDTH
        self.setGeometry(x, g.top() + m, self.WIDTH, g.height() - 2 * m)
        self.history.mark_read()
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()

    def refresh(self):
        while self.rows.count():
            old = self.rows.takeAt(0).widget()
            if old:
                old.deleteLater()
        words = self.search.text().lower().split()
        shown = [i for i in self.history.items
                 if all(w in " ".join([i["app"], *i["texts"]]).lower() for w in words)]
        for item in shown:
            self.rows.addWidget(Row(item, self.opened, self.history.remove))
        if not shown:
            empty = "No matches" if words else "You're all caught up"
            self.rows.addWidget(QLabel(empty, objectName="empty", alignment=Qt.AlignCenter))
        self.rows.addStretch()
        self.clear_button.setEnabled(bool(self.history.items))

    def opened(self, item):
        self.hide()
        self.open_item(item)

    def hideEvent(self, event):
        self.hidden_at = time.monotonic()
        super().hideEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.ActivationChange and not self.isActiveWindow() and self.isVisible():
            self.hide()  # a flyout: clicking anywhere else closes it
        super().changeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)
