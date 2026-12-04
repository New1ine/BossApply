"""BossApply desktop UI: PySide6 (LGPLv3). Backend is shared on Windows/Linux.
Run from project root: python gui.py
"""
import copy
import io
import os
from pathlib import Path
import queue
import re
import sys
import threading
import time

import qrcode
from PIL import Image

# PyInstaller's windowed executable has no standard streams.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from PySide6.QtCore import (
    QEasingCurve, QEvent, QPropertyAnimation, QRect, QRectF, Qt, QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QGuiApplication, QIcon, QImage, QKeySequence, QPainter, QPen,
    QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from .app_log import is_logging_enabled, log_file_path, log_info, set_logging_enabled
from .core import (
    CONTROLLER, normalize_config, normalize_delivery_target, read_config, write_config,
)
from .engine.adb_client import AdbClient
from .engine.job_filters import daily_to_monthly_k, monthly_k_to_daily
from .engine.ui_probe import component_status, install_probe, uninstall_probe
from .theme import (
    ACCENT, APP_ICON_PATH, APP_QSS, HEIGHT_CONTROL, HEIGHT_PRIMARY, MAX_KEYWORDS,
    SLATE_200, SLATE_400, SPACE_1, SPACE_2, SPACE_3, SPACE_4, SUCCESS,
    AdaptiveStackedWidget, ElidedLabel, FocusAwarePlainTextEdit, InfoField,
    KeywordRow, NoWheelComboBox, SegmentedControl, ToggleSwitch, make_button,
    make_card, make_divider, set_button_variant, set_widget_property,
)

DAILY_GOAL = 150
DRAWER_WIDTH = 460
QR_SIZE = 112
EXPECTATIONS_PLACEHOLDER = "例如：Python 后端开发，接受实习，不要销售和外包"
READER_LABELS = {"command": "ADB 命令", "component": "手机组件"}
READER_BY_LABEL = {v: k for k, v in READER_LABELS.items()}
PROBE_ACTIONS = {
    'probe_install': ("安装组件", "正在安装手机组件…", "已安装手机组件", install_probe),
    'probe_uninstall': ("卸载组件", "正在卸载手机组件…", "所选手机已卸载组件", uninstall_probe),
}


def _pil_to_qpixmap(pil_img: Image.Image) -> QPixmap:
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    qimg = QImage.fromData(buf.getvalue(), "PNG")
    return QPixmap.fromImage(qimg)


def _parse_photo_indices(text):
    tokens = [part for part in re.split(r'[\s,，、;；]+', text.strip()) if part]
    if not tokens:
        return [1]
    result = []
    for token in tokens:
        if not (token.isascii() and token.isdecimal()) or int(token) < 1:
            raise ValueError("照片序号必须是大于 0 的整数，多个请用逗号分隔")
        value = int(token)
        if value not in result:
            result.append(value)
    return result


class _DeviceDotCanvas(QWidget):
    """Status dot (green/gray) or spinning indicator while detecting devices."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(14, 14)
        self._state = "disconnected"  # "connected" | "disconnected" | "scanning"
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)

    def set_state(self, state: str):
        if state == self._state:
            return
        self._state = state
        if state == "scanning":
            self._angle = 0
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def _tick(self):
        self._angle = (self._angle + 30) % 360
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        if self._state == "scanning":
            rect = QRectF(2.5, 2.5, 9.0, 9.0)
            p.setPen(QPen(QColor(SLATE_200), 2.0))
            p.drawEllipse(rect)
            pen = QPen(QColor(ACCENT), 2.0)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawArc(rect, int(-self._angle * 16), -110 * 16)
        else:
            color = QColor(SUCCESS) if self._state == "connected" else QColor(SLATE_400)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawEllipse(QRectF(3.0, 3.0, 8.0, 8.0))


class DeviceStatusPill(QFrame):
    """Clickable top-bar capsule showing connected device or scanning status."""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DevicePill")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(HEIGHT_CONTROL)
        self.setToolTip("管理手机设备")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(SPACE_3, 0, SPACE_3, 0)
        layout.setSpacing(SPACE_2)

        self.dot = _DeviceDotCanvas(self)
        layout.addWidget(self.dot)

        self.label = QLabel("未连接", self)
        self.label.setProperty("role", "pill_text")
        self.label.setProperty("tone", "muted")
        self.label.setMaximumWidth(160)
        layout.addWidget(self.label)

    def set_status(self, state: str, text: str):
        self.dot.set_state(state)
        self.label.setText(text)
        set_widget_property(self.label, "tone", "normal" if state == "connected" else "muted")

    def text(self) -> str:
        return self.label.text()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _RingCanvas(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(20, 20)
        self._ratio: float | None = 0.0
        self._color = QColor(ACCENT)

    def set_progress(self, ratio: float | None, color: str):
        self._ratio = ratio
        self._color = QColor(color)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(2.5, 2.5, 15.0, 15.0)
        track_pen = QPen(QColor(SLATE_200), 2.5)
        track_pen.setCapStyle(Qt.RoundCap)
        painter.setPen(track_pen)
        painter.drawEllipse(rect)
        if self._ratio is not None and self._ratio > 0:
            fg_pen = QPen(self._color, 2.5)
            fg_pen.setCapStyle(Qt.RoundCap)
            painter.setPen(fg_pen)
            if self._ratio >= 1.0:
                painter.drawEllipse(rect)
            else:
                painter.drawArc(rect, 90 * 16, int(-360 * 16 * self._ratio))


class ProgressRing(QFrame):
    """Compact circular progress ring for daily delivery count (slate-100 pill)."""

    def __init__(self, parent=None, goal=DAILY_GOAL):
        super().__init__(parent)
        self.setObjectName("ProgressRing")
        self.goal = goal
        self._count = -1
        self.setFixedHeight(HEIGHT_CONTROL)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(SPACE_3, 0, SPACE_3, 0)
        layout.setSpacing(SPACE_2)
        self.ring = _RingCanvas(self)
        layout.addWidget(self.ring)
        self.label = QLabel("今日投递 0 / 150", self)
        self.label.setProperty("role", "ring_value")
        layout.addWidget(self.label)
        self.set_count(0)

    def set_count(self, count):
        if count == self._count:
            return
        self._count = count
        if count is None:
            self.ring.set_progress(None, SLATE_400)
            self.label.setText("今日投递 不可用")
            set_widget_property(self.label, "tone", "muted")
            return
        ratio = max(0.0, min(1.0, count / self.goal))
        reached = count >= self.goal
        color = SUCCESS if reached else ACCENT
        self.ring.set_progress(ratio, color)
        self.label.setText(f"今日投递 {count} / {self.goal}")
        tone = "success" if reached else ("accent" if count > 0 else "normal")
        set_widget_property(self.label, "tone", tone)

    def text(self) -> str:
        return self.label.text()


class CompactIndexChips(QWidget):
    """Single-row circular index chips with neutral '+' inline adder."""

    def __init__(self, on_change=None, parent=None):
        super().__init__(parent)
        self.on_change = on_change
        self._items: list[int] = []
        self._chip_buttons: list[QPushButton] = []
        self._adding = False

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(SPACE_1)

        self.add_toggle = QPushButton("+", self)
        self.add_toggle.setProperty("variant", "index_add")
        self.add_toggle.setCursor(Qt.PointingHandCursor)
        self.add_toggle.setFixedSize(24, 24)
        self.add_toggle.clicked.connect(self._open_add)

        self.add_box = QWidget(self)
        box_layout = QHBoxLayout(self.add_box)
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_layout.setSpacing(SPACE_1)
        self.add_entry = QLineEdit(self.add_box)
        self.add_entry.setPlaceholderText("序号")
        self.add_entry.setFixedSize(56, HEIGHT_CONTROL)
        self.add_entry.returnPressed.connect(self._commit_add)
        self.add_entry.installEventFilter(self)
        box_layout.addWidget(self.add_entry)
        self.add_ok = make_button("确定", "secondary", height=HEIGHT_CONTROL, on_click=self._commit_add)
        box_layout.addWidget(self.add_ok)
        self.add_box.hide()

        self._layout.addWidget(self.add_toggle)
        self._layout.addWidget(self.add_box)
        self._layout.addStretch(1)

    def eventFilter(self, obj, event):
        if obj is self.add_entry and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self._close_add()
            return True
        return super().eventFilter(obj, event)

    def set_values(self, indices, *, notify=False):
        clean = sorted({int(idx) for idx in indices if int(idx) >= 1})
        self._items = clean or [1]
        self._render()
        if notify and self.on_change is not None:
            self.on_change()

    def values(self):
        return list(self._items) or [1]

    def _render(self):
        for btn in self._chip_buttons:
            self._layout.removeWidget(btn)
            btn.deleteLater()
        self._chip_buttons = []
        for idx, val in enumerate(self._items):
            chip = QPushButton(str(val), self)
            chip.setProperty("variant", "index_chip")
            chip.setCursor(Qt.PointingHandCursor)
            chip.clicked.connect(lambda _=False, v=val: self._remove(v))
            self._layout.insertWidget(idx, chip)
            self._chip_buttons.append(chip)
        self.add_box.setVisible(self._adding)
        self.add_toggle.setVisible(not self._adding)

    def _remove(self, val):
        if val in self._items:
            self._items.remove(val)
            self._render()
            if self.on_change is not None:
                self.on_change()

    def _open_add(self):
        self._adding = True
        set_widget_property(self.add_entry, "invalid", "false")
        self.add_toggle.hide()
        self.add_box.show()
        self.add_entry.clear()
        self.add_entry.setFocus()

    def _close_add(self):
        self._adding = False
        set_widget_property(self.add_entry, "invalid", "false")
        self.add_box.hide()
        self.add_toggle.show()

    def _commit_add(self):
        raw = self.add_entry.text().strip()
        if not raw:
            self._close_add()
            return
        try:
            added = _parse_photo_indices(raw)
        except ValueError:
            set_widget_property(self.add_entry, "invalid", "true")
            return
        before = list(self._items)
        self._items = sorted(set(self._items) | set(added))
        self._close_add()
        if self._items != before:
            self._render()
            if self.on_change is not None:
                self.on_change()


class CodePinInput(QWidget):
    """6-digit OTP-style segmented code input for WiFi pairing code."""

    submitted = Signal()

    def __init__(self, digits=6, parent=None):
        super().__init__(parent)
        self.digits = digits
        self._boxes: list[QLineEdit] = []
        self._updating = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE_1)
        for i in range(digits):
            box = QLineEdit(self)
            box.setProperty("role", "pin")
            box.setFixedSize(26, HEIGHT_CONTROL)
            box.setAlignment(Qt.AlignCenter)
            box.textChanged.connect(lambda text, idx=i: self._on_write(idx, text))
            box.returnPressed.connect(self.submitted.emit)
            box.installEventFilter(self)
            layout.addWidget(box)
            self._boxes.append(box)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Backspace:
            if obj in self._boxes:
                idx = self._boxes.index(obj)
                if not obj.text() and idx > 0:
                    self._updating = True
                    try:
                        self._boxes[idx - 1].clear()
                    finally:
                        self._updating = False
                    self._boxes[idx - 1].setFocus()
                    return True
        return super().eventFilter(obj, event)

    def _on_write(self, idx, text):
        if self._updating:
            return
        raw = "".join(ch for ch in text if ch.isascii() and ch.isdigit())
        self._updating = True
        try:
            if not raw:
                self._boxes[idx].clear()
                return
            for offset, ch in enumerate(raw):
                pos = idx + offset
                if pos >= self.digits:
                    break
                self._boxes[pos].setText(ch)
            next_idx = min(idx + len(raw), self.digits - 1)
            if idx + len(raw) < self.digits:
                self._boxes[next_idx].setFocus()
        finally:
            self._updating = False

    def get(self) -> str:
        return "".join(b.text().strip() for b in self._boxes)

    def set(self, value: str):
        digits = "".join(ch for ch in str(value) if ch.isascii() and ch.isdigit())
        self._updating = True
        try:
            for i in range(self.digits):
                self._boxes[i].setText(digits[i] if i < len(digits) else "")
        finally:
            self._updating = False


class Desktop(QMainWindow):
    def __init__(self, cfg=None, *, auto_detect: bool = True):
        super().__init__()
        self.cfg = read_config() if cfg is None else normalize_config(cfg)
        self.setWindowTitle("BossApply")
        if Path(APP_ICON_PATH).is_file():
            self.setWindowIcon(QIcon(APP_ICON_PATH))

        self.events: queue.Queue = queue.Queue()
        self.device_choices: dict[str, tuple[str, int]] = {}
        self.device_source = None
        self.device_operation = None
        self.device_cancel = None
        self._silent_scan = False
        self.closing = False
        self._close_started_at = None
        self.SETUP_CLOSE_WAIT_SECONDS = 2.5
        self._loading = True
        self._qr_cancel = None
        self._component_status = None
        self._automatic_reader_device = None
        self._last_log_count = 0
        self._last_logs: list[str] = []
        self._last_result = "idle"
        self._last_controls = None
        self._last_resume_visible = False
        self._last_resume_notice = ''
        self._last_progress_count = None
        self._last_bar_value = None
        self._last_progress_label = None
        self.setup_panel = None
        self._setup_ready_key = None
        self._ollama_connected: bool | None = None
        self._installed_models: list[str] | None = None
        self._wifi_open = True
        self._logs_open = False
        self._drawer_open = False
        self._invalid_entries: set[QLineEdit] = set()
        self._adb_path_value = str(self.cfg['device']['path'])
        self._adb_port_value = self.cfg['device']['port']

        # Hidden analysis/setup fields synced when SetupPanel is not yet instantiated
        self._analysis_values = copy.deepcopy(self.cfg['analysis'])
        self._setup_values = copy.deepcopy(self.cfg['setup'])

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.timeout.connect(self._autosave)

        self._status_clear_timer = QTimer(self)
        self._status_clear_timer.setSingleShot(True)
        self._status_clear_timer.timeout.connect(self._clear_status)

        self._qr_refresh_timer = QTimer(self)
        self._qr_refresh_timer.setSingleShot(True)
        self._qr_refresh_timer.timeout.connect(self._maybe_start_qr)

        self._init_ui()
        self._load()
        self._loading = False
        self._apply_initial_geometry()
        self._bind_shortcuts()

        state = CONTROLLER.snapshot()
        self._update_controls(state)
        self._update_today_success(state['today_success'])

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start(250)

        if auto_detect:
            QTimer.singleShot(0, self._startup_detect)

    def _apply_initial_geometry(self):
        desired_w = 760
        inner = self.delivery_scroll.widget()
        inner.setFixedWidth(desired_w)
        self.layout().activate()
        task_h = self.task_card.sizeHint().height()
        inner.setMinimumWidth(0)
        inner.setMaximumWidth(16777215)
        log_peek = 44  # show "运行日志" card header peeking cleanly above bottom bar
        content_h = SPACE_4 + task_h + SPACE_3 + log_peek
        chrome_h = (
            self.topbar.sizeHint().height()
            + self.bottom_bar.sizeHint().height()
            + 4
        )
        desired_h = max(480, content_h + chrome_h - 36)

        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            width = max(640, min(desired_w, int(avail.width() * 0.94)))
            height = max(460, min(desired_h, avail.height() - 24))
            self.setMinimumSize(min(640, width), min(460, height))
            self.resize(width, height)
            x = avail.x() + max(0, (avail.width() - width) // 2)
            y = avail.y() + max(0, (avail.height() - height) // 2)
            self.move(x, y)
        else:
            self.setMinimumSize(640, 460)
            self.resize(desired_w, desired_h)

    def _bind_shortcuts(self):
        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(self.start)
        esc = QShortcut(QKeySequence("Escape"), self)
        esc.activated.connect(self._on_escape)

    def _on_escape(self):
        if self._drawer_open:
            self.close_settings_drawer()
            return
        if CONTROLLER.snapshot()['running']:
            self.stop()

    def _init_ui(self):
        root_widget = QWidget(self)
        self.setCentralWidget(root_widget)
        root_layout = QVBoxLayout(root_widget)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # --- Top Bar ---
        self.topbar = QFrame(root_widget)
        self.topbar.setObjectName("TopBar")
        self.topbar.setFixedHeight(56)
        top_layout = QHBoxLayout(self.topbar)
        top_layout.setContentsMargins(SPACE_4, 0, SPACE_4, 0)
        top_layout.setSpacing(SPACE_2)

        brand = QLabel("BossApply", self.topbar)
        brand.setProperty("role", "brand")
        top_layout.addWidget(brand)
        top_layout.addStretch(1)

        self.device_pill = DeviceStatusPill(self.topbar)
        self.device_pill.clicked.connect(lambda: self.open_settings_drawer(section="device"))
        top_layout.addWidget(self.device_pill)

        self.today_success = ProgressRing(self.topbar, goal=DAILY_GOAL)
        top_layout.addWidget(self.today_success)

        self.settings_btn = make_button("⚙", "icon", height=HEIGHT_CONTROL, width=HEIGHT_CONTROL,
                                        on_click=self.toggle_settings_drawer)
        self.settings_btn.setToolTip("设置")
        top_layout.addWidget(self.settings_btn)
        root_layout.addWidget(self.topbar)

        # --- Body Container (hosts main content + slide-out settings drawer overlay) ---
        self.body_container = QWidget(root_widget)
        body_layout = QVBoxLayout(self.body_container)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        self.delivery_scroll = self._make_scroll_page()
        self._build_delivery_page(self.delivery_scroll.widget().layout())
        body_layout.addWidget(self.delivery_scroll, 1)

        # --- Fixed Bottom Action Bar ---
        self.bottom_bar = QFrame(self.body_container)
        self.bottom_bar.setObjectName("BottomBar")
        bb_layout = QHBoxLayout(self.bottom_bar)
        bb_layout.setContentsMargins(SPACE_4, SPACE_3, SPACE_4, SPACE_3)
        bb_layout.setSpacing(SPACE_3)

        left_info = QVBoxLayout()
        left_info.setContentsMargins(0, 0, 0, 0)
        left_info.setSpacing(SPACE_1)

        info_top = QHBoxLayout()
        info_top.setContentsMargins(0, 0, 0, 0)
        info_top.setSpacing(SPACE_2)
        self.progress_label = QLabel("就绪", self.bottom_bar)
        self.progress_label.setProperty("role", "field")
        info_top.addWidget(self.progress_label)

        self.progress_count = QLabel("", self.bottom_bar)
        self.progress_count.setProperty("role", "muted")
        self.progress_count.hide()
        info_top.addWidget(self.progress_count)

        self.status = QLabel("", self.bottom_bar)
        self.status.setProperty("role", "status_msg")
        info_top.addWidget(self.status)
        info_top.addStretch(1)
        left_info.addLayout(info_top)

        self.bar = QProgressBar(self.bottom_bar)
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.hide()
        left_info.addWidget(self.bar)

        self.resume_notice = QLabel("", self.bottom_bar)
        self.resume_notice.setProperty("role", "muted")
        self.resume_notice.setWordWrap(True)
        self.resume_notice.hide()
        left_info.addWidget(self.resume_notice)
        bb_layout.addLayout(left_info, 1)

        self.restart_btn = make_button("重新开始", "ghost", height=HEIGHT_PRIMARY, on_click=self.start)
        self.restart_btn.hide()
        bb_layout.addWidget(self.restart_btn)

        self.action_btn = make_button("开始投递", "primary", height=HEIGHT_PRIMARY, width=116,
                                      on_click=self._on_primary_action)
        bb_layout.addWidget(self.action_btn)
        body_layout.addWidget(self.bottom_bar)

        root_layout.addWidget(self.body_container, 1)

        # --- Right Slide-Out Settings Drawer (overlay inside body_container) ---
        self._build_settings_drawer()
        self.body_container.installEventFilter(self)

    @staticmethod
    def _make_scroll_page() -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(SPACE_4, SPACE_4, SPACE_4, SPACE_3)
        layout.setSpacing(SPACE_3)
        scroll.setWidget(inner)
        return scroll

    def _build_delivery_page(self, content: QVBoxLayout):
        # Single unified "投递任务" card
        task_card = make_card()
        self.task_card = task_card
        tc = QVBoxLayout(task_card)
        tc.setContentsMargins(SPACE_4, SPACE_4, SPACE_4, SPACE_4)
        tc.setSpacing(SPACE_3)

        # Header: Mode segmented control on the left
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(SPACE_2)
        self.mode_menu = SegmentedControl(["普通投递", "AI 投递"], "普通投递", height=HEIGHT_CONTROL)
        self.mode_menu.changed.connect(self._mode_changed)
        header.addWidget(self.mode_menu)
        header.addStretch(1)
        tc.addLayout(header)

        # Shared profile-card info strip: 期望薪资（含允许面议）+ 目标份数
        info_strip = QHBoxLayout()
        info_strip.setContentsMargins(0, 0, 0, 0)
        info_strip.setSpacing(SPACE_3)

        self.allow_negotiable_salary = QCheckBox("允许面议", task_card)
        self.allow_negotiable_salary.toggled.connect(lambda _v: self._schedule_autosave())

        self.salary_field = InfoField(
            "期望薪资", unit="K", range_mode=True,
            validator=self._validate_salary_range, min_width=240,
            header_widget=self.allow_negotiable_salary, parent=task_card,
        )
        self.salary_field.committed.connect(self._schedule_autosave)
        info_strip.addWidget(self.salary_field)

        self.target_field = InfoField(
            "目标份数", unit="份", range_mode=False,
            validator=self._validate_target, min_width=156, parent=task_card,
        )
        self.target_field.committed.connect(self._schedule_autosave)
        info_strip.addWidget(self.target_field)

        info_strip.addStretch(1)
        tc.addLayout(info_strip)

        # Keywords shared by both modes + mode-switched stack (unified 4px row rhythm)
        kw_and_mode = QVBoxLayout()
        kw_and_mode.setContentsMargins(0, 0, 0, 0)
        kw_and_mode.setSpacing(SPACE_1)

        self.keyword_filters: dict[str, KeywordRow] = {}
        for kind, label in (("exclude", "排除岗位名"), ("require_exclude", "排除岗位要求")):
            row = KeywordRow(label, max_items=MAX_KEYWORDS, on_change=self._schedule_autosave, parent=task_card)
            kw_and_mode.addWidget(row)
            self.keyword_filters[kind] = row

        # Mode-switched content stack (Ordinary vs AI)
        self.mode_stack = AdaptiveStackedWidget(task_card)

        # Page 0: Ordinary mode include keywords
        self.ordinary_panel = QWidget(self.mode_stack)
        ord_layout = QVBoxLayout(self.ordinary_panel)
        ord_layout.setContentsMargins(0, 0, 0, 0)
        ord_layout.setSpacing(SPACE_1)
        for kind, label in (("include", "包含岗位名"), ("require_include", "包含岗位要求")):
            row = KeywordRow(label, max_items=MAX_KEYWORDS, on_change=self._schedule_autosave, parent=self.ordinary_panel)
            ord_layout.addWidget(row)
            self.keyword_filters[kind] = row
        self.mode_stack.addWidget(self.ordinary_panel)

        # Page 1: AI mode exclusive area
        self.ai_fields = QWidget(self.mode_stack)
        ai_layout = QVBoxLayout(self.ai_fields)
        ai_layout.setContentsMargins(0, SPACE_1, 0, 0)
        ai_layout.setSpacing(SPACE_3)

        # Model status pill (matches topbar DeviceStatusPill capsule)
        model_row = QHBoxLayout()
        model_row.setContentsMargins(0, 0, 0, 0)
        model_row.setSpacing(0)

        self.model_pill = QFrame(self.ai_fields)
        self.model_pill.setObjectName("DevicePill")
        self.model_pill.setFixedHeight(HEIGHT_CONTROL)
        self.model_pill.setCursor(Qt.PointingHandCursor)
        self.model_pill.setToolTip("管理 AI 模型")
        mp_layout = QHBoxLayout(self.model_pill)
        mp_layout.setContentsMargins(SPACE_3, 0, SPACE_3, 0)
        mp_layout.setSpacing(SPACE_2)

        self.model_dot = QLabel("●", self.model_pill)
        self.model_dot.setProperty("role", "status_dot")
        self.model_dot.setProperty("tone", "neutral")
        mp_layout.addWidget(self.model_dot)

        self.model_link = make_button("未检测到模型 · 去设置", "model_link", height=HEIGHT_CONTROL,
                                      on_click=self.open_ai_setup)
        mp_layout.addWidget(self.model_link)
        model_row.addWidget(self.model_pill)
        model_row.addStretch(1)
        ai_layout.addLayout(model_row)

        exp_box = QVBoxLayout()
        exp_box.setContentsMargins(0, 0, 0, 0)
        exp_box.setSpacing(SPACE_1)
        exp_lbl = QLabel("岗位预期", self.ai_fields)
        exp_lbl.setProperty("role", "muted")
        exp_box.addWidget(exp_lbl)

        self.expectations_box = FocusAwarePlainTextEdit(
            require_focus_for_wheel=True, enter_commits=True, parent=self.ai_fields,
        )
        self.expectations_box.setPlaceholderText(EXPECTATIONS_PLACEHOLDER)
        self.expectations_box.setFixedHeight(88)
        self.expectations_box.textChanged.connect(self._schedule_autosave)
        self.expectations_box.committed.connect(self._flush_autosave)
        self.expectations_box.ctrl_enter_pressed.connect(self.start)
        exp_box.addWidget(self.expectations_box)
        ai_layout.addLayout(exp_box)

        ai_bottom = QHBoxLayout()
        ai_bottom.setContentsMargins(0, 0, 0, 0)
        ai_bottom.setSpacing(SPACE_3)

        th_lbl = QLabel("通过分数", self.ai_fields)
        th_lbl.setProperty("role", "field")
        ai_bottom.addWidget(th_lbl)

        self.ai_threshold = QLineEdit(self.ai_fields)
        self.ai_threshold.setFixedSize(56, HEIGHT_CONTROL)
        self.ai_threshold.setAlignment(Qt.AlignCenter)
        self.ai_threshold.textChanged.connect(lambda _t: self._schedule_autosave())
        self.ai_threshold.returnPressed.connect(self._blur_and_save)
        ai_bottom.addWidget(self.ai_threshold)

        self.list_screen_cb = QCheckBox("列表粗筛", self.ai_fields)
        self.list_screen_cb.toggled.connect(self._on_list_screen_toggle)
        ai_bottom.addWidget(self.list_screen_cb)

        self.fast_apply_cb = QCheckBox("明显对口直接投递", self.ai_fields)
        self.fast_apply_cb.toggled.connect(lambda _v: self._schedule_autosave())
        ai_bottom.addWidget(self.fast_apply_cb)
        ai_bottom.addStretch(1)
        ai_layout.addLayout(ai_bottom)

        self.mode_stack.addWidget(self.ai_fields)
        kw_and_mode.addWidget(self.mode_stack)
        tc.addLayout(kw_and_mode)

        # Divider + Send section inside the same card
        tc.addWidget(make_divider())

        send_top = QHBoxLayout()
        send_top.setContentsMargins(0, 0, 0, 0)
        send_top.setSpacing(SPACE_2)
        s_title = QLabel("发送方式", task_card)
        s_title.setProperty("role", "title")
        send_top.addWidget(s_title)
        s_sub = QLabel("BOSS 默认招呼语", task_card)
        s_sub.setProperty("role", "muted")
        send_top.addWidget(s_sub)
        send_top.addStretch(1)
        img_lbl = QLabel("招呼后发送图片", task_card)
        img_lbl.setProperty("role", "field")
        send_top.addWidget(img_lbl)
        self.image_enabled = ToggleSwitch(task_card)
        self.image_enabled.toggled.connect(self._on_image_toggle)
        send_top.addWidget(self.image_enabled)
        tc.addLayout(send_top)

        self.image_area = QWidget(task_card)
        img_row = QHBoxLayout(self.image_area)
        img_row.setContentsMargins(0, 0, 0, 0)
        img_row.setSpacing(SPACE_2)
        alb_lbl = QLabel("相册", self.image_area)
        alb_lbl.setProperty("role", "field")
        img_row.addWidget(alb_lbl)
        self.album = QLineEdit(self.image_area)
        self.album.setFixedSize(132, HEIGHT_CONTROL)
        self.album.textChanged.connect(lambda _t: self._schedule_autosave())
        self.album.returnPressed.connect(self._blur_and_save)
        img_row.addWidget(self.album)
        idx_lbl = QLabel("照片序号", self.image_area)
        idx_lbl.setProperty("role", "field")
        img_row.addWidget(idx_lbl)
        self.photo_indices = CompactIndexChips(on_change=self._schedule_autosave, parent=self.image_area)
        img_row.addWidget(self.photo_indices, 1)
        self.original = QCheckBox("原图发送", self.image_area)
        self.original.toggled.connect(lambda _v: self._schedule_autosave())
        img_row.addWidget(self.original)
        self.image_area.hide()
        tc.addWidget(self.image_area)

        content.addWidget(task_card)

        # --- Card 2: 运行日志 ---
        log_card = make_card()
        self.log_card = log_card
        lc = QVBoxLayout(log_card)
        lc.setContentsMargins(SPACE_4, SPACE_3, SPACE_4, SPACE_3)
        lc.setSpacing(SPACE_2)
        log_title = QLabel("运行日志", log_card)
        log_title.setProperty("role", "title")
        lc.addWidget(log_title)
        self.logs = FocusAwarePlainTextEdit(require_focus_for_wheel=False, enter_commits=False, parent=log_card)
        self.logs.setObjectName("LogBox")
        self.logs.setReadOnly(True)
        self.logs.setPlaceholderText("暂无运行记录")
        self.logs.setFixedHeight(112)
        self.logs.ctrl_enter_pressed.connect(self.start)
        lc.addWidget(self.logs)
        content.addWidget(log_card)
        content.addStretch(1)

    def _build_settings_drawer(self):
        # Scrim covering body_container (slate-900 at 8% alpha)
        self.drawer_scrim = QFrame(self.body_container)
        self.drawer_scrim.setObjectName("DrawerScrim")
        self.drawer_scrim.installEventFilter(self)
        self.drawer_scrim.hide()

        # Right slide-out panel (460px wide, full body height)
        self.drawer_panel = QFrame(self.body_container)
        self.drawer_panel.setObjectName("DrawerPanel")
        self.drawer_panel.setAutoFillBackground(True)
        self.drawer_panel.setFixedWidth(DRAWER_WIDTH)
        self.drawer_panel.hide()

        self._drawer_anim = QPropertyAnimation(self.drawer_panel, b"geometry", self)
        self._drawer_anim.setDuration(180)
        self._drawer_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._drawer_anim.valueChanged.connect(self._on_drawer_anim_step)
        self._drawer_anim.finished.connect(self._on_drawer_anim_finished)

        dp_layout = QVBoxLayout(self.drawer_panel)
        dp_layout.setContentsMargins(0, 0, 0, 0)
        dp_layout.setSpacing(0)

        # Scrollable single-column body (no redundant header bar; toggle via topbar ⚙, scrim, or Esc)
        self.drawer_scroll = QScrollArea(self.drawer_panel)
        self.drawer_scroll.setWidgetResizable(True)
        self.drawer_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        dc = QVBoxLayout(inner)
        dc.setContentsMargins(SPACE_4, SPACE_4, SPACE_4, SPACE_4)
        dc.setSpacing(SPACE_4)
        self.drawer_scroll.setWidget(inner)
        dp_layout.addWidget(self.drawer_scroll, 1)

        # Inline error label for drawer actions (no QMessageBox)
        self.drawer_error = QLabel("", inner)
        self.drawer_error.setProperty("role", "error")
        self.drawer_error.setWordWrap(True)
        self.drawer_error.hide()
        dc.addWidget(self.drawer_error)

        # --- Section A: 手机设备 ---
        self.drawer_device_section = QWidget(inner)
        dev_sec = QVBoxLayout(self.drawer_device_section)
        dev_sec.setContentsMargins(0, 0, 0, 0)
        dev_sec.setSpacing(SPACE_3)

        dev_title = QLabel("手机设备", self.drawer_device_section)
        dev_title.setProperty("role", "title")
        dev_sec.addWidget(dev_title)

        dev_row = QHBoxLayout()
        dev_row.setContentsMargins(0, 0, 0, 0)
        dev_row.setSpacing(SPACE_2)
        self.device_menu = NoWheelComboBox(self.drawer_device_section)
        self.device_menu.setFixedHeight(HEIGHT_CONTROL)
        self.device_menu.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.device_menu.setMinimumContentsLength(10)
        self.device_menu.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.device_menu.addItem("请先检测或连接手机")
        self.device_menu.activated.connect(lambda _i: self._check_device_component())
        dev_row.addWidget(self.device_menu, 1)

        self.scan_btn = make_button("检测", "secondary", height=HEIGHT_CONTROL, on_click=self.detect)
        dev_row.addWidget(self.scan_btn)
        dev_sec.addLayout(dev_row)

        # WiFi wireless debugging sub-section
        wifi_top = QHBoxLayout()
        wifi_top.setContentsMargins(0, 0, 0, 0)
        wifi_top.setSpacing(SPACE_2)
        wt = QLabel("WiFi 无线调试", self.drawer_device_section)
        wt.setProperty("role", "section")
        wifi_top.addWidget(wt)
        self.wifi_dot = QLabel("●", self.drawer_device_section)
        self.wifi_dot.setProperty("role", "status_dot")
        self.wifi_dot.setProperty("tone", "neutral")
        wifi_top.addWidget(self.wifi_dot)
        self.wifi_status_label = QLabel("未连接", self.drawer_device_section)
        self.wifi_status_label.setProperty("role", "status_text")
        self.wifi_status_label.setProperty("tone", "neutral")
        wifi_top.addWidget(self.wifi_status_label)
        wifi_top.addStretch(1)
        self.wifi_toggle_btn = make_button("收起 ▾", "ghost", height=HEIGHT_CONTROL, on_click=self._toggle_wifi_panel)
        wifi_top.addWidget(self.wifi_toggle_btn)
        dev_sec.addLayout(wifi_top)

        self.wifi_body = QWidget(self.drawer_device_section)
        wb_layout = QHBoxLayout(self.wifi_body)
        wb_layout.setContentsMargins(0, 0, 0, 0)
        wb_layout.setSpacing(SPACE_3)

        qr_col = QFrame(self.wifi_body)
        qr_col.setObjectName("QrBox")
        qr_layout = QVBoxLayout(qr_col)
        qr_layout.setContentsMargins(SPACE_2, SPACE_2, SPACE_2, SPACE_2)
        qr_layout.setSpacing(SPACE_1)
        self.qr_image_label = QLabel("", qr_col)
        self.qr_image_label.setObjectName("QrImage")
        self.qr_image_label.setFixedSize(QR_SIZE, QR_SIZE)
        self.qr_image_label.setAlignment(Qt.AlignCenter)
        qr_layout.addWidget(self.qr_image_label, 0, Qt.AlignCenter)
        qr_cap = QLabel("扫码配对", qr_col)
        qr_cap.setProperty("role", "muted")
        qr_cap.setAlignment(Qt.AlignCenter)
        qr_layout.addWidget(qr_cap)
        wb_layout.addWidget(qr_col, 0, Qt.AlignTop)

        manual_col = QVBoxLayout()
        manual_col.setContentsMargins(0, 0, 0, 0)
        manual_col.setSpacing(SPACE_2)

        pa_lbl = QLabel("配对地址", self.wifi_body)
        pa_lbl.setProperty("role", "muted")
        manual_col.addWidget(pa_lbl)
        self.pair_address = QLineEdit(self.wifi_body)
        self.pair_address.setPlaceholderText("192.168.1.5:37215")
        self.pair_address.setFixedHeight(HEIGHT_CONTROL)
        manual_col.addWidget(self.pair_address)

        pc_lbl = QLabel("配对码", self.wifi_body)
        pc_lbl.setProperty("role", "muted")
        manual_col.addWidget(pc_lbl)
        pair_code_row = QHBoxLayout()
        pair_code_row.setContentsMargins(0, 0, 0, 0)
        pair_code_row.setSpacing(SPACE_2)
        self.pair_code = CodePinInput(digits=6, parent=self.wifi_body)
        self.pair_code.submitted.connect(self.pair_wifi)
        pair_code_row.addWidget(self.pair_code)
        self.pair_btn = make_button("配对", "primary", height=HEIGHT_CONTROL, width=56, on_click=self.pair_wifi)
        pair_code_row.addWidget(self.pair_btn)
        pair_code_row.addStretch(1)
        manual_col.addLayout(pair_code_row)

        wa_lbl = QLabel("连接地址", self.wifi_body)
        wa_lbl.setProperty("role", "muted")
        manual_col.addWidget(wa_lbl)
        wifi_conn_row = QHBoxLayout()
        wifi_conn_row.setContentsMargins(0, 0, 0, 0)
        wifi_conn_row.setSpacing(SPACE_2)
        self.wifi_address = QLineEdit(self.wifi_body)
        self.wifi_address.setPlaceholderText("192.168.1.5:41234")
        self.wifi_address.setFixedHeight(HEIGHT_CONTROL)
        self.wifi_address.returnPressed.connect(self.connect_wifi)
        wifi_conn_row.addWidget(self.wifi_address, 1)
        self.wifi_connect_btn = make_button("连接", "primary", height=HEIGHT_CONTROL, width=56, on_click=self.connect_wifi)
        wifi_conn_row.addWidget(self.wifi_connect_btn)
        manual_col.addLayout(wifi_conn_row)

        wb_layout.addLayout(manual_col, 1)
        dev_sec.addWidget(self.wifi_body)
        dc.addWidget(self.drawer_device_section)

        dc.addWidget(make_divider())

        # --- Section B: AI 模型 (lazy-mounted SetupPanel) ---
        self.setup_host = QWidget(inner)
        self.setup_host_layout = QVBoxLayout(self.setup_host)
        self.setup_host_layout.setContentsMargins(0, 0, 0, 0)
        self.setup_host_layout.setSpacing(0)
        dc.addWidget(self.setup_host)

        dc.addWidget(make_divider())

        # --- Section C: 连接 ---
        self.drawer_conn_section = QWidget(inner)
        conn_sec = QVBoxLayout(self.drawer_conn_section)
        conn_sec.setContentsMargins(0, 0, 0, 0)
        conn_sec.setSpacing(SPACE_3)

        cc_title = QLabel("连接", self.drawer_conn_section)
        cc_title.setProperty("role", "title")
        conn_sec.addWidget(cc_title)

        reader_row = QHBoxLayout()
        reader_row.setContentsMargins(0, 0, 0, 0)
        reader_row.setSpacing(SPACE_2)
        r_lbl = QLabel("读取方式", self.drawer_conn_section)
        r_lbl.setProperty("role", "field")
        reader_row.addWidget(r_lbl)
        self.reader_menu = SegmentedControl(["ADB 命令", "手机组件"], "ADB 命令", height=HEIGHT_CONTROL,
                                            parent=self.drawer_conn_section)
        self.reader_menu.changed.connect(self._on_reader_changed)
        reader_row.addWidget(self.reader_menu)
        reader_row.addStretch(1)
        conn_sec.addLayout(reader_row)

        # Component action row (only visible when "手机组件" selected & device connected)
        self.probe_row = QWidget(self.drawer_conn_section)
        pr_layout = QHBoxLayout(self.probe_row)
        pr_layout.setContentsMargins(0, 0, 0, 0)
        pr_layout.setSpacing(SPACE_2)
        self.probe_status_label = QLabel("", self.probe_row)
        self.probe_status_label.setProperty("role", "muted")
        pr_layout.addWidget(self.probe_status_label)
        pr_layout.addStretch(1)
        self.probe_action_btn = make_button("安装组件", "secondary", height=HEIGHT_CONTROL,
                                            on_click=self._on_probe_action_click)
        pr_layout.addWidget(self.probe_action_btn)
        self.probe_row.hide()
        conn_sec.addWidget(self.probe_row)

        # ADB path single row
        adb_row = QHBoxLayout()
        adb_row.setContentsMargins(0, 0, 0, 0)
        adb_row.setSpacing(SPACE_2)
        adb_lbl = QLabel("ADB", self.drawer_conn_section)
        adb_lbl.setProperty("role", "muted")
        adb_row.addWidget(adb_lbl)
        self.adb_path_label = ElidedLabel("", Qt.ElideMiddle, self.drawer_conn_section)
        self.adb_path_label.setProperty("role", "muted")
        adb_row.addWidget(self.adb_path_label, 1)
        self.adb_change_btn = make_button("更改…", "ghost", height=HEIGHT_CONTROL, on_click=self._choose_adb_path)
        adb_row.addWidget(self.adb_change_btn)
        self.adb_reset_btn = make_button("恢复自动", "ghost", height=HEIGHT_CONTROL, on_click=self._reset_adb_path)
        adb_row.addWidget(self.adb_reset_btn)
        conn_sec.addLayout(adb_row)

        # Diagnostic log row
        log_row = QHBoxLayout()
        log_row.setContentsMargins(0, 0, 0, 0)
        log_row.setSpacing(SPACE_2)
        self.diag_log_enabled = QCheckBox("记录诊断日志", self.drawer_conn_section)
        self.diag_log_enabled.setChecked(is_logging_enabled())
        self.diag_log_enabled.toggled.connect(self._on_diag_log_toggle)
        log_row.addWidget(self.diag_log_enabled)
        self.open_log_btn = make_button("打开日志", "ghost", height=HEIGHT_CONTROL, on_click=self._open_diag_log)
        log_row.addWidget(self.open_log_btn)
        log_row.addStretch(1)
        conn_sec.addLayout(log_row)

        dc.addWidget(self.drawer_conn_section)
        dc.addStretch(1)

    # --- Drawer Layout & Animation ---
    def _drawer_metrics(self) -> tuple[int, int, int]:
        w = self.body_container.width()
        h = self.body_container.height()
        drawer_w = min(DRAWER_WIDTH, max(320, w - 32))
        return w, h, drawer_w

    def _layout_drawer(self):
        self._drawer_anim.stop()
        w, h, drawer_w = self._drawer_metrics()
        self.drawer_scrim.setGeometry(0, 0, w, h)
        self.drawer_panel.setFixedWidth(drawer_w)
        self.drawer_panel.setFixedHeight(h)
        target_x = w - drawer_w if self._drawer_open else w
        self.drawer_panel.setGeometry(target_x, 0, drawer_w, h)
        if self._drawer_open:
            self.drawer_panel.update()
            self.drawer_scroll.viewport().update()
            self.body_container.update()

    def _on_drawer_anim_step(self, _value):
        self.drawer_panel.update()
        self.drawer_scroll.viewport().update()
        self.body_container.update()

    def eventFilter(self, obj, event):
        if self.closing or not hasattr(self, 'drawer_scrim'):
            return super().eventFilter(obj, event)
        if obj is self.body_container and event.type() == QEvent.Resize:
            self._layout_drawer()
        elif obj is self.drawer_scrim and event.type() == QEvent.MouseButtonRelease:
            self.close_settings_drawer()
            return True
        return super().eventFilter(obj, event)

    def toggle_settings_drawer(self):
        if self._drawer_open:
            self.close_settings_drawer()
        else:
            self.open_settings_drawer()

    def open_settings_drawer(self, *, section: str | None = None):
        self._clear_drawer_error()
        try:
            panel = self._ensure_setup_panel()
            if not (panel.worker and panel.worker.is_alive()):
                panel.sync_config(self._make_config())
        except (ValueError, RuntimeError) as exc:
            self._set_drawer_error(str(exc))

        was_open = self._drawer_open
        self._drawer_open = True
        set_widget_property(self.settings_btn, "active", "true")
        self._refresh_adb_path_display()
        self._update_probe_controls()

        w, h, drawer_w = self._drawer_metrics()
        self._drawer_anim.stop()
        self.drawer_scrim.setGeometry(0, 0, w, h)
        self.drawer_panel.setFixedWidth(drawer_w)
        self.drawer_panel.setFixedHeight(h)
        start_rect = self.drawer_panel.geometry() if was_open else QRect(w, 0, drawer_w, h)
        end_rect = QRect(w - drawer_w, 0, drawer_w, h)
        self.drawer_panel.setGeometry(end_rect if was_open else start_rect)
        if self.drawer_panel.layout() is not None:
            self.drawer_panel.layout().activate()

        self.drawer_scrim.show()
        self.drawer_scrim.raise_()
        self.drawer_panel.show()
        self.drawer_panel.raise_()

        if not was_open:
            self._drawer_anim.setStartValue(start_rect)
            self._drawer_anim.setEndValue(end_rect)
            self._drawer_anim.start()
        else:
            self.drawer_panel.update()
            self.drawer_scroll.viewport().update()
            self.body_container.update()

        if self.setup_panel is not None:
            self.setup_panel.ensure_checked()
        self._maybe_start_qr()

        if section == "device":
            self.drawer_scroll.ensureWidgetVisible(self.drawer_device_section)
        elif section == "ai":
            self.drawer_scroll.ensureWidgetVisible(self.setup_host)

    def close_settings_drawer(self):
        if not self._drawer_open:
            return
        self._drawer_open = False
        set_widget_property(self.settings_btn, "active", "false")
        self.cancel_qr_pairing()
        self._model_label()
        w, h, drawer_w = self._drawer_metrics()
        self._drawer_anim.stop()
        self._drawer_anim.setStartValue(self.drawer_panel.geometry())
        self._drawer_anim.setEndValue(QRect(w, 0, drawer_w, h))
        self._drawer_anim.start()

    def _on_drawer_anim_finished(self):
        if self._drawer_open:
            self._layout_drawer()
        else:
            self.drawer_panel.hide()
            self.drawer_scrim.hide()
            self.body_container.update()

    def _set_drawer_error(self, text: str):
        self.drawer_error.setText(text)
        self.drawer_error.setVisible(bool(text))

    def _clear_drawer_error(self):
        self.drawer_error.clear()
        self.drawer_error.hide()

    # --- SetupPanel Lifecycle ---
    def _ensure_setup_panel(self):
        if self.setup_panel is not None:
            return self.setup_panel
        from .setup.gui import SetupPanel
        from .analysis.desktop import AnalysisRuntime
        from .core import BASE_DIR
        cfg = self._make_config()
        if CONTROLLER.analysis_runtime is None:
            CONTROLLER.analysis_runtime = AnalysisRuntime()

        def apply(settings, ready_key):
            write_config(settings)
            self.cfg = settings
            self._analysis_values = copy.deepcopy(settings['analysis'])
            self._setup_values = copy.deepcopy(settings['setup'])
            self._setup_ready_key = ready_key
            self._model_label()

        self.setup_panel = SetupPanel(
            self.setup_host, cfg, BASE_DIR / 'setup-records',
            CONTROLLER.analysis_runtime, apply,
            on_model_display_change=self._sync_model_label_from_panel,
            on_change=self._schedule_autosave,
            on_service_status=self._on_service_status,
        )
        self.setup_panel.set_controls_enabled(not (self.closing or CONTROLLER.snapshot()['running']))
        self.setup_host_layout.addWidget(self.setup_panel)
        return self.setup_panel

    def _on_service_status(self, connected, installed_models):
        self._ollama_connected = connected
        self._installed_models = installed_models
        self._model_label()

    def _sync_model_label_from_panel(self):
        if self.setup_panel is not None:
            self._analysis_values['model'] = self.setup_panel.model_text()
        self._model_label()

    def open_ai_setup(self):
        if not self._ai_enabled() or self.closing or self.device_operation is not None or CONTROLLER.snapshot()['running']:
            return
        self.open_settings_drawer(section="ai")

    # --- ADB Path & Diagnostic Log ---
    def _refresh_adb_path_display(self):
        raw = self._adb_path_value.strip() or 'auto'
        if raw == 'auto':
            try:
                resolved = AdbClient._find_binary('auto')
                text = f"自动 · {resolved}"
                tip = resolved
            except RuntimeError:
                text = "自动 · 未找到"
                tip = "未找到 ADB，请安装 Platform-Tools 或点击“更改…”手动指定"
            self.adb_reset_btn.hide()
        else:
            text = raw
            tip = raw
            self.adb_reset_btn.show()
        self.adb_path_label.setText(text)
        self.adb_path_label.setToolTip(tip)

    def _choose_adb_path(self):
        filt = "ADB 可执行文件 (adb.exe);;所有文件 (*)" if sys.platform == "win32" else "所有文件 (*)"
        selected, _ = QFileDialog.getOpenFileName(self, "选择 ADB 可执行文件", "", filt)
        if not selected:
            return
        self._adb_path_value = selected
        self._refresh_adb_path_display()
        self._schedule_autosave()

    def _reset_adb_path(self):
        self._adb_path_value = 'auto'
        self._refresh_adb_path_display()
        self._schedule_autosave()

    def _set_wifi_expanded(self, expanded: bool):
        self._wifi_open = bool(expanded)
        self.wifi_body.setVisible(self._wifi_open)
        self.wifi_toggle_btn.setText("收起 ▾" if self._wifi_open else "展开 ▸")
        if self._wifi_open:
            self._maybe_start_qr()
        else:
            self.cancel_qr_pairing()

    def _toggle_wifi_panel(self):
        self._set_wifi_expanded(not self._wifi_open)

    def _toggle_logs(self):
        self._logs_open = not self._logs_open
        self.logs.setVisible(self._logs_open)
        self.log_toggle_btn.setText("运行日志 ▾" if self._logs_open else "运行日志 ▸")

    def _on_diag_log_toggle(self, enabled: bool):
        set_logging_enabled(enabled)
        if enabled:
            log_info("用户已启用诊断日志记录")

    def _open_diag_log(self):
        target = log_file_path()
        if not target.is_file():
            self._set_status("暂无诊断日志文件")
            return
        if sys.platform == 'win32':
            try:
                os.startfile(str(target))
            except OSError as exc:
                self._set_drawer_error(f"无法打开日志：{exc}")
        else:
            self._set_status(f"日志位置：{target}")

    def open_analysis_log(self):
        directory = CONTROLLER.snapshot().get('records_directory')
        if not directory:
            self._set_status("暂无分析记录")
            return
        target = Path(directory) / 'analysis.txt'
        if not target.is_file():
            self._set_status("暂无分析日志文件")
            return
        if sys.platform == 'win32':
            try:
                os.startfile(str(target))
            except OSError as exc:
                self._set_status(f"无法打开日志：{exc}", tone="danger")
        else:
            self._set_status(f"分析日志：{target}")

    # --- InfoField Validators ---
    @staticmethod
    def _validate_salary_range(low_text: str, high_text: str):
        low = None
        high = None
        if low_text:
            try:
                low = float(low_text)
            except ValueError:
                raise ValueError("请输入有效数字")
            if low <= 0:
                raise ValueError("薪资必须大于 0")
        if high_text:
            try:
                high = float(high_text)
            except ValueError:
                raise ValueError("请输入有效数字")
            if high <= 0:
                raise ValueError("薪资必须大于 0")
        if low is not None and high is not None and low > high:
            raise ValueError("最低薪资不能大于最高薪资")
        return low, high

    @staticmethod
    def _validate_target(text: str):
        raw = text.strip()
        if not raw or not (raw.isascii() and raw.isdecimal()):
            raise ValueError("请输入 1–150 的整数")
        val = int(raw)
        if not (1 <= val <= 150):
            raise ValueError("目标份数需在 1–150 之间")
        return val

    # --- Mode & Model Status ---
    def _ai_enabled(self) -> bool:
        return self.mode_menu.value() == "AI 投递"

    def _mode_changed(self, _value: str):
        self._ai_toggle()
        self._schedule_autosave()

    def _ai_toggle(self):
        enabled = self._ai_enabled()
        self.mode_stack.setCurrentIndex(1 if enabled else 0)
        for kind in ('include', 'require_include'):
            self.keyword_filters[kind].set_active(not enabled)
        self._model_label()

    def _on_list_screen_toggle(self, _checked=False):
        self._sync_fast_apply_state()
        self._schedule_autosave()

    def _sync_fast_apply_state(self):
        enabled = self.list_screen_cb.isChecked()
        if not enabled:
            self.fast_apply_cb.setChecked(False)
        self.fast_apply_cb.setEnabled(enabled)

    def _on_image_toggle(self, checked: bool):
        self.image_area.setVisible(checked)
        self._schedule_autosave()

    def _model_label(self):
        model = self.setup_panel.model_text() if self.setup_panel is not None else str(self._analysis_values.get('model', '')).strip()
        state = CONTROLLER.snapshot()
        running_ai = bool(state.get('running') and state.get('mode') in ('ai_delivery', 'analysis'))
        if not model:
            set_widget_property(self.model_dot, "tone", "neutral")
            self.model_link.setText("未检测到模型 · 去设置")
            set_widget_property(self.model_link, "tone", "muted")
            return
        from .setup.gui import display_model_name
        label = display_model_name(model)
        installed_missing = (
            self._installed_models is not None
            and model not in self._installed_models
            and not any(m == f"{model}:latest" for m in self._installed_models)
        )
        if running_ai:
            set_widget_property(self.model_dot, "tone", "success")
            self.model_link.setText(f"{label} · 使用中")
            set_widget_property(self.model_link, "tone", "normal")
        elif self._ollama_connected is False or installed_missing:
            set_widget_property(self.model_dot, "tone", "neutral")
            self.model_link.setText("未检测到模型 · 去设置")
            set_widget_property(self.model_link, "tone", "muted")
        else:
            set_widget_property(self.model_dot, "tone", "success")
            self.model_link.setText(f"{label} 已就绪")
            set_widget_property(self.model_link, "tone", "normal")

    # --- Status & Validation ---
    def _set_status(self, text: str, tone: str = "neutral", *, auto_clear: bool | None = None):
        self._status_clear_timer.stop()
        self.status.setText(text)
        set_widget_property(self.status, "tone", tone)
        if auto_clear is None:
            auto_clear = bool(text) and (
                text.startswith("✓") or text == "模型设置已保存" or tone == "success"
            )
        if auto_clear and not self.closing:
            self._status_clear_timer.start(3000)

    def _clear_status(self):
        if not self.closing:
            self.status.setText("")

    def _clear_invalid_borders(self):
        for entry in list(self._invalid_entries):
            set_widget_property(entry, "invalid", "false")
        self._invalid_entries.clear()

    def _mark_invalid_fields(self, err):
        self._clear_invalid_borders()
        msg = str(err)
        targets: list[QLineEdit] = []
        try:
            val = float(self.ai_threshold.text())
            if not (0 <= val <= 100):
                targets.append(self.ai_threshold)
        except ValueError:
            targets.append(self.ai_threshold)
        if not targets and any(word in msg for word in ('通过分数', '阈值', 'threshold')):
            targets.append(self.ai_threshold)
        for edit in targets:
            set_widget_property(edit, "invalid", "true")
            self._invalid_entries.add(edit)

    def _schedule_autosave(self):
        if self._loading or self.closing:
            return
        self._autosave_timer.start(400)

    def _flush_autosave(self):
        self._autosave_timer.stop()
        self._autosave()

    def _blur_and_save(self):
        focused = self.focusWidget()
        if focused is not None:
            focused.clearFocus()
        self._flush_autosave()

    def _autosave(self):
        if self._loading or self.closing:
            return
        try:
            cfg = self._make_config()
            self._clear_invalid_borders()
            if cfg == self.cfg:
                return
            write_config(cfg)
            self.cfg = cfg
            self._set_status("✓ 已自动保存", tone="success")
        except ValueError as err:
            self._mark_invalid_fields(err)
            self._set_status(f"未保存：{err}", tone="danger")
        except OSError as err:
            self._set_status(f"未保存：{err}", tone="danger")

    # --- Load / Export Config ---
    def _load(self):
        self._loading = True
        try:
            c = self.cfg
            reader = c['device']['ui_reader']
            self.reader_menu.set_value(READER_LABELS.get(reader, "ADB 命令"))
            self._adb_path_value = str(c['device']['path'])
            self._adb_port_value = c['device']['port']
            self._refresh_adb_path_display()

            self.target_field.set_value(c['run']['limit'])
            self.album.setText(str(c['image']['album']))

            min_m = c['filters'].get('min_monthly_salary_k')
            max_m = c['filters'].get('max_monthly_salary_k')
            min_d = c['filters'].get('min_daily_salary')
            max_d = c['filters'].get('max_daily_salary')
            if min_m is None and min_d is not None:
                min_m = daily_to_monthly_k(float(min_d))
            if max_m is None and max_d is not None:
                max_m = daily_to_monthly_k(float(max_d))
            self.salary_field.set_range(min_m, max_m)
            self.allow_negotiable_salary.setChecked(bool(c['filters']['allow_negotiable_salary']))

            self.image_enabled.setChecked(bool(c['actions']['image']))
            self.original.setChecked(bool(c['image']['original']))
            self.photo_indices.set_values(c['image']['indices'], notify=False)
            self.image_area.setVisible(bool(c['actions']['image']))

            for kind, kw_row in self.keyword_filters.items():
                kw_row.load_config_group(
                    bool(c['filters'][f'{kind}_enabled']),
                    c['filters'][f'{kind}_keywords'],
                )

            legacy_analysis = c['ai']['enabled'] and not c['ai']['auto_apply']
            ai_on = bool(c['ai']['enabled'] and not legacy_analysis)
            self.mode_menu.set_value("AI 投递" if ai_on else "普通投递")
            self._analysis_values = copy.deepcopy(c['analysis'])
            self._setup_values = copy.deepcopy(c['setup'])

            self.ai_threshold.setText(str(c['ai']['scoring']['pass_threshold']))
            self.list_screen_cb.setChecked(bool(c['ai'].get('list_screening', False)))
            self.fast_apply_cb.setChecked(bool(c['ai'].get('fast_apply_on_clear_match', False)))
            self._sync_fast_apply_state()
            self.expectations_box.setPlainText(c['ai']['expectations'])
            if self.setup_panel is not None:
                self.setup_panel.load_settings(c)
            self._ai_toggle()
            if legacy_analysis:
                self._set_status('旧“只分析”配置已切回普通投递；模型和岗位预期保留，可手动选择 AI 投递。')
        finally:
            self._loading = False

    def _current_reader(self) -> str:
        return READER_BY_LABEL.get(self.reader_menu.value(), 'command')

    def _on_reader_changed(self, _label: str):
        self._automatic_reader_device = None
        self._update_probe_controls()
        self._schedule_autosave()

    def _apply_detected_reader(self, mode: str):
        self._automatic_reader_device = self.device_choices.get(self.device_menu.currentText())
        if mode in READER_LABELS:
            self.reader_menu.set_value(READER_LABELS[mode])
            self._update_probe_controls()

    def _device_config(self):
        cfg = copy.deepcopy(self.cfg['device'])
        cfg['path'] = self._adb_path_value.strip() or 'auto'
        cfg['port'] = self._adb_port_value
        cfg['serial'] = 'auto'
        return normalize_config({'device': cfg})['device']

    @staticmethod
    def _device_source(cfg):
        return cfg['path'], cfg['port']

    def _selected_device(self, cfg):
        if self.device_source == self._device_source(cfg):
            return self.device_choices.get(self.device_menu.currentText())
        return None

    def _has_connected_device(self) -> bool:
        return self.device_menu.currentText() in self.device_choices

    def _make_config(self):
        cfg = copy.deepcopy(self.cfg)
        device = self._device_config()
        selection = self._selected_device(device)
        if selection is not None:
            device['serial'] = selection[0]
        elif self._device_source(device) == self._device_source(self.cfg['device']):
            device['serial'] = self.cfg['device']['serial']
        cfg['device'] = device
        cfg['device']['ui_reader'] = self._current_reader()
        cfg['run']['limit'] = normalize_delivery_target(self.target_field.value_text())
        cfg['actions']['image'] = bool(self.image_enabled.isChecked())
        cfg['actions']['quick_phrase'] = False
        if cfg['actions']['image']:
            cfg['image'].update(
                album=self.album.text().strip() or 'My Documents',
                indices=self.photo_indices.values(),
                original=bool(self.original.isChecked()),
            )

        for kind, kw_row in self.keyword_filters.items():
            enabled, keywords = kw_row.export_config_group()
            cfg['filters'][f'{kind}_enabled'] = enabled
            cfg['filters'][f'{kind}_keywords'] = keywords

        low_s, high_s = self.salary_field.range_texts()
        min_m = float(low_s) if low_s else None
        max_m = float(high_s) if high_s else None
        cfg['filters']['min_monthly_salary_k'] = min_m
        cfg['filters']['max_monthly_salary_k'] = max_m
        cfg['filters']['min_daily_salary'] = monthly_k_to_daily(min_m) if min_m is not None else None
        cfg['filters']['max_daily_salary'] = monthly_k_to_daily(max_m) if max_m is not None else None
        cfg['filters']['allow_negotiable_salary'] = bool(self.allow_negotiable_salary.isChecked())

        ai_on = self._ai_enabled()
        cfg['ai']['enabled'] = ai_on
        cfg['ai']['auto_apply'] = ai_on
        cfg['ai']['expectations'] = self.expectations_box.toPlainText().strip()
        cfg['ai']['list_screening'] = bool(self.list_screen_cb.isChecked())
        cfg['ai']['fast_apply_on_clear_match'] = bool(self.list_screen_cb.isChecked() and self.fast_apply_cb.isChecked())
        try:
            cfg['ai']['scoring']['pass_threshold'] = float(self.ai_threshold.text())
        except ValueError as err:
            raise ValueError("通过分数必须是数字") from err
        if self.setup_panel is not None:
            self.setup_panel.export_settings(cfg)
        else:
            cfg['analysis'].update(copy.deepcopy(self._analysis_values))
            cfg['setup'].update(copy.deepcopy(self._setup_values))
        return normalize_config(cfg)

    def _commit_inline_editors(self):
        if self.salary_field.is_editing():
            if not self.salary_field.commit_edit():
                raise ValueError("薪资输入无效")
        if self.target_field.is_editing():
            if not self.target_field.commit_edit():
                raise ValueError("目标份数输入无效")
        ai_on = self._ai_enabled()
        for kind, kw_row in self.keyword_filters.items():
            if not (ai_on and kind in ('include', 'require_include')):
                kw_row.commit_entry()

    def save(self, quiet=False):
        try:
            self._commit_inline_editors()
            cfg = self._make_config()
            self._clear_invalid_borders()
            write_config(cfg)
            self.cfg = cfg
            self._loading = True
            try:
                self.target_field.set_value(cfg['run']['limit'])
                if cfg['actions']['image']:
                    self.photo_indices.set_values(cfg['image']['indices'], notify=False)
            finally:
                self._loading = False
            if not quiet:
                self._set_status("✓ 设置已保存", tone="success")
            return True
        except (ValueError, OSError) as err:
            self._mark_invalid_fields(err)
            self._set_status(f"未保存：{err}", tone="danger")
            return False

    # --- Controls & Device Jobs ---
    def _update_today_success(self, count):
        self.today_success.set_count(count)

    def _update_device_pill(self):
        if self.device_operation == 'scan':
            self.device_pill.set_status("scanning", "检测中…")
            return
        if self._has_connected_device():
            raw = self.device_menu.currentText()
            short = raw.split("  (ADB", 1)[0].strip()
            self.device_pill.set_status("connected", short)
        else:
            self.device_pill.set_status("disconnected", "未连接")

    def _update_probe_controls(self):
        connected = self._has_connected_device()
        show_probe = connected and self._current_reader() == 'component'
        self.probe_row.setVisible(show_probe)
        if not show_probe:
            return
        if self._component_status == 'latest':
            self.probe_status_label.setText("已安装最新版")
            self.probe_action_btn.setText("卸载组件")
            set_button_variant(self.probe_action_btn, "danger_text")
        elif self._component_status == 'outdated':
            self.probe_status_label.setText("需要更新")
            self.probe_action_btn.setText("更新组件")
            set_button_variant(self.probe_action_btn, "primary")
        else:
            self.probe_status_label.setText("未安装")
            self.probe_action_btn.setText("安装组件")
            set_button_variant(self.probe_action_btn, "secondary")

    def _on_probe_action_click(self):
        kind = 'probe_uninstall' if self._component_status == 'latest' else 'probe_install'
        self._run_probe_action(kind)

    def _on_primary_action(self):
        state = CONTROLLER.snapshot()
        if state['running']:
            self.stop()
        elif state['can_resume']:
            self.resume()
        else:
            self.start()

    def _update_controls(self, state):
        busy = self.closing or self.device_operation is not None or state['running']
        task_busy = self.closing or state['running']
        can_resume = not busy and state['can_resume']
        connected = self._has_connected_device()
        controls = (busy, task_busy, self.device_operation, state['running'],
                    state['stopping'], can_resume, connected, self._component_status,
                    state.get('mode'))
        if controls == self._last_controls:
            return
        self._last_controls = controls

        self._update_device_pill()
        self.scan_btn.setEnabled(not busy)
        self.scan_btn.setText("检测中…" if self.device_operation == 'scan' else "检测")
        for control in (self.device_menu, self.pair_btn, self.wifi_connect_btn):
            control.setEnabled(not busy)

        self.mode_menu.setEnabled(not task_busy)
        self.salary_field.set_active(not task_busy)
        self.target_field.set_active(not task_busy)
        self.allow_negotiable_salary.setEnabled(not task_busy)
        for kind, kw_row in self.keyword_filters.items():
            if self._ai_enabled() and kind in ('include', 'require_include'):
                kw_row.set_active(False)
            else:
                kw_row.set_active(not task_busy)
        self.expectations_box.setReadOnly(task_busy)
        self.expectations_box.setEnabled(not task_busy)
        self.ai_threshold.setEnabled(not task_busy)
        self.list_screen_cb.setEnabled(not task_busy)
        if task_busy:
            self.fast_apply_cb.setEnabled(False)
        else:
            self._sync_fast_apply_state()
        self.image_enabled.setEnabled(not task_busy)
        self.album.setEnabled(not task_busy)
        self.photo_indices.setEnabled(not task_busy)
        self.original.setEnabled(not task_busy)
        if self.setup_panel is not None:
            self.setup_panel.set_controls_enabled(not task_busy)
        self._model_label()

        # Single adaptive primary action button + optional "重新开始"
        if state['running']:
            self.action_btn.setText("停止中…" if state['stopping'] else "停止")
            set_button_variant(self.action_btn, "secondary")
            self.action_btn.setEnabled(not state['stopping'])
            self.restart_btn.hide()
        elif can_resume:
            analysis = state.get('mode') == 'analysis'
            self.action_btn.setText("继续只分析" if analysis else "继续投递")
            set_button_variant(self.action_btn, "primary")
            self.action_btn.setEnabled(True)
            self.restart_btn.setEnabled(not busy)
            self.restart_btn.show()
        else:
            self.action_btn.setText("开始投递")
            set_button_variant(self.action_btn, "primary")
            self.action_btn.setEnabled(not busy)
            self.restart_btn.hide()

        self._update_probe_controls()
        self.probe_action_btn.setEnabled(not busy and connected)
        updating_reader = self.device_operation in ('probe_check', *PROBE_ACTIONS)
        self.reader_menu.setEnabled(not updating_reader and not task_busy)
        self.adb_change_btn.setEnabled(not busy)
        self.adb_reset_btn.setEnabled(not busy)

    def _start_device_job(self, kind, cfg, status, job, *, silent: bool = False):
        state = CONTROLLER.snapshot()
        if self.closing or self.device_operation is not None or state['running']:
            return False
        self.cancel_qr_pairing()
        cancelled = threading.Event()
        source = self._device_source(cfg)
        self.device_cancel = cancelled
        self.device_operation = kind
        self._silent_scan = bool(silent)
        self._update_controls(state)
        if not silent:
            self._set_status(status)

        def run():
            try:
                adb = AdbClient(cfg, stopped=cancelled)
                result = job(adb, cancelled)
            except Exception as err:
                self.events.put((kind, source, None, err))
            else:
                self.events.put((kind, source, result, None))

        try:
            threading.Thread(target=run, daemon=True).start()
        except RuntimeError as err:
            self.events.put((kind, source, None, err))
            return False
        return True

    def _startup_detect(self):
        if self.closing or self.device_operation is not None:
            return
        self.detect(silent=True)
        if self._ai_enabled():
            try:
                panel = self._ensure_setup_panel()
                panel.startup_auto_connect()
            except (ValueError, RuntimeError):
                pass

    def detect(self, *, silent: bool = False):
        self._clear_drawer_error()
        try:
            device_cfg = self._device_config()
        except ValueError as err:
            if not silent:
                self._set_drawer_error(str(err))
            return
        preferred = self._selected_device(device_cfg)

        def job(adb, _cancelled):
            devices = {
                f"{dev.get('model') or 'Android'} · {dev['serial']}  (ADB {port})": (dev['serial'], port)
                for port, dev in adb.discover_devices()
            }
            if not devices:
                raise RuntimeError(AdbClient.MISSING_DEVICE_MESSAGE)
            return devices, preferred

        self._start_device_job('scan', device_cfg, "正在检测设备…", job, silent=silent)

    def _check_device_component(self):
        try:
            cfg = self._device_config()
        except ValueError:
            return False
        selection = self._selected_device(cfg)
        if selection is None:
            return False
        cfg['serial'], cfg['port'] = selection

        def job(adb, _cancelled):
            adb.connect()
            return component_status(adb)

        return self._start_device_job('probe_check', cfg, "正在检测手机组件…", job)

    def _run_probe_action(self, kind):
        if self.closing or self.device_operation is not None or CONTROLLER.snapshot()['running']:
            return
        self._clear_drawer_error()
        _, status, _, action = PROBE_ACTIONS[kind]
        try:
            cfg = self._device_config()
        except ValueError as err:
            self._set_drawer_error(str(err))
            return
        selection = self._selected_device(cfg)
        if selection is None:
            self._set_drawer_error("请先检测并选择手机设备")
            return
        cfg['serial'], cfg['port'] = selection

        def job(adb, _cancelled):
            adb.connect()
            action(adb)

        self._start_device_job(kind, cfg, status, job)

    def _maybe_start_qr(self):
        if self.closing or not self._drawer_open or not self._wifi_open:
            return
        if self._qr_cancel is None and self.device_operation is None and not CONTROLLER.snapshot()['running']:
            self.start_qr_pairing(silent_error=True)

    def start_qr_pairing(self, *, silent_error=False):
        self.cancel_qr_pairing()
        if self.closing or self.device_operation is not None or CONTROLLER.snapshot()['running']:
            return
        try:
            cfg = self._device_config()
            name, password, payload = AdbClient.qr_credentials()
        except (ValueError, OSError) as err:
            if not silent_error:
                self._set_drawer_error(str(err))
            return

        cancelled = threading.Event()
        source = self._device_source(cfg)
        self._qr_cancel = cancelled

        def run():
            try:
                qr = qrcode.QRCode(box_size=8, border=2)
                qr.add_data(payload)
                qr.make(fit=True)
                image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
                if not cancelled.is_set():
                    self.events.put(('qr_image', source, (cancelled, image), None))
                adb = AdbClient(cfg, stopped=cancelled)
                endpoint = adb.pair_wifi_qr(name, password, cancelled)
                result = self._paired_result(adb, endpoint)
            except Exception as err:
                self.events.put(('qr', source, cancelled, err))
            else:
                self.events.put(('qr', source, (cancelled, result), None))

        try:
            threading.Thread(target=run, daemon=True).start()
        except RuntimeError:
            self._qr_cancel = None

    def cancel_qr_pairing(self):
        self._qr_refresh_timer.stop()
        if self._qr_cancel is not None:
            self._qr_cancel.set()
            self._qr_cancel = None

    @staticmethod
    def _paired_result(adb, endpoint):
        try:
            serial = adb.connect_paired_wifi(endpoint)
        except RuntimeError as err:
            return None, adb.port, str(err)
        return serial, adb.port, ''

    def pair_wifi(self):
        self._clear_drawer_error()
        try:
            cfg = self._device_config()
            address = self.pair_address.text().strip()
            code = self.pair_code.get().strip()
            AdbClient._wifi_endpoint(address)
            if len(code) != 6 or not code.isascii() or not code.isdigit():
                raise ValueError("配对码应为手机显示的 6 位数字")
        except ValueError as err:
            self._set_drawer_error(str(err))
            return

        def job(adb, _cancelled):
            adb.pair_wifi(address, code)
            return self._paired_result(adb, adb.paired_endpoint)

        if self._start_device_job('pair', cfg, "正在 WiFi 配对…", job):
            self.pair_code.set('')

    def connect_wifi(self):
        self._clear_drawer_error()
        try:
            cfg = self._device_config()
            address = self.wifi_address.text().strip()
            AdbClient._wifi_endpoint(address)
        except ValueError as err:
            self._set_drawer_error(str(err))
            return

        def job(adb, _cancelled):
            serial = adb.connect_wifi(address)
            return serial, adb.port, ''

        self._start_device_job('connect', cfg, "正在连接 WiFi 手机…", job)

    # --- Task Actions ---
    def start(self):
        if self.closing or self.device_operation is not None or CONTROLLER.snapshot()['running']:
            return
        try:
            selection = self._selected_device(self._device_config())
        except ValueError as err:
            self._set_status(f"配置无效：{err}", tone="danger")
            return
        if selection is None:
            self._set_status("请先连接并选择手机设备", tone="danger")
            self.open_settings_drawer(section="device")
            return
        if not self.save(quiet=True):
            return
        run_cfg = copy.deepcopy(self.cfg)
        if run_cfg['ai']['enabled'] and not run_cfg['analysis'].get('model', '').strip():
            self._set_status('请先在设置中选择 AI 模型', tone="danger")
            self.open_ai_setup()
            return
        if run_cfg['ai']['enabled'] and self._ollama_connected is False:
            try:
                from .setup.service import service_scope, start_existing_local_service
                if service_scope(run_cfg['analysis']['base_url'], run_cfg['setup'].get('service_location', 'auto')) == 'local':
                    self._set_status('正在启动本机 Ollama…')
                    QApplication.processEvents()
                    names = start_existing_local_service(run_cfg)
                    self._ollama_connected = True
                    self._installed_models = names
                    self._model_label()
            except (ValueError, OSError):
                pass
        run_cfg['device']['serial'], run_cfg['device']['port'] = selection
        try:
            started = CONTROLLER.start(run_cfg)
        except (ValueError, RuntimeError) as err:
            self._set_status(f"无法启动投递：{err}", tone="danger")
            return
        if started:
            self._set_status("")
            self._last_log_count = 0
            self._last_logs = []
            self._last_result = 'running'
            self.logs.clear()
            self._update_controls(CONTROLLER.snapshot())

    def resume(self):
        if self.closing or self.device_operation is not None:
            return
        try:
            current_cfg = self._make_config()
            resume_updates = {
                'device': {'ui_reader': current_cfg['device']['ui_reader']},
                'filters': current_cfg['filters'],
            }
            resumed = CONTROLLER.resume(resume_updates, reader_device=self._automatic_reader_device)
        except (ValueError, RuntimeError) as err:
            self._set_status(f"无法继续投递：{err}", tone="danger")
            return
        if resumed:
            self._set_status("")
            self._last_result = 'running'
            self._update_controls(CONTROLLER.snapshot())

    def stop(self):
        CONTROLLER.halt()
        self._update_controls(CONTROLLER.snapshot())

    def _show_devices(self, source, devices, selected):
        self.device_source = source
        self.device_choices = devices
        prompt = "请选择设备" if devices else "请先检测或连接手机"
        self.device_menu.blockSignals(True)
        try:
            self.device_menu.clear()
            self.device_menu.addItems(list(devices) or [prompt])
            self.device_menu.setCurrentText(selected or prompt)
        finally:
            self.device_menu.blockSignals(False)
        if devices:
            set_widget_property(self.wifi_dot, "tone", "success")
            self.wifi_status_label.setText("已连接")
            set_widget_property(self.wifi_status_label, "tone", "success")
            if self._wifi_open:
                self._set_wifi_expanded(False)
        else:
            set_widget_property(self.wifi_dot, "tone", "neutral")
            self.wifi_status_label.setText("未连接")
            set_widget_property(self.wifi_status_label, "tone", "neutral")
            self._component_status = None
        self._update_device_pill()
        self._update_probe_controls()
        self._last_controls = None

    def _handle_device_result(self, kind, source, result, error):
        if kind == 'qr_image':
            token, image = result
            if self.closing or token.is_set() or self._qr_cancel is not token:
                return
            pix = _pil_to_qpixmap(image).scaled(QR_SIZE, QR_SIZE, Qt.KeepAspectRatio, Qt.FastTransformation)
            self.qr_image_label.setPixmap(pix)
            return
        if kind == 'qr':
            if error is not None:
                token = result
                cancelled = token.is_set()
            else:
                token, result = result
                cancelled = token.is_set()
            if self._qr_cancel is token:
                self._qr_cancel = None
            if self.closing or cancelled:
                return
            if error is not None:
                if self._drawer_open and self._wifi_open:
                    self._qr_refresh_timer.start(1500)
                return
        else:
            cancelled = self.device_cancel.is_set() if self.device_cancel else False
            self.device_cancel = None
            self.device_operation = None
            if self.closing:
                return
        if kind == 'probe_check':
            if error is not None:
                self._component_status = None
                self._apply_detected_reader('command')
                self._update_probe_controls()
                self._set_status("无法检测手机组件，使用 ADB 命令")
            else:
                self._component_status = result if result in ('missing', 'outdated', 'latest') else ('latest' if result else 'missing')
                usable = self._component_status == 'latest'
                self._apply_detected_reader('component' if usable else 'command')
                self._update_probe_controls()
                self._set_status("已启用手机组件" if usable else "使用 ADB 命令", tone="success")
            self._last_controls = None
            return
        if kind in PROBE_ACTIONS:
            title, _, status, _ = PROBE_ACTIONS[kind]
            if error is None:
                installed = kind == 'probe_install'
                self._component_status = 'latest' if installed else 'missing'
                self._apply_detected_reader('component' if installed else 'command')
                self._update_probe_controls()
                self._set_status(status, tone="success")
                self._last_controls = None
            else:
                self._set_drawer_error(f"{title}失败：{error}")
                self._set_status(f"{title}失败", tone="danger")
            return
        if cancelled:
            return
        silent = self._silent_scan
        self._silent_scan = False
        if error is not None:
            if kind == 'scan':
                self._show_devices(None, {}, None)
            if not silent:
                title = {'scan': "ADB 检测", 'qr': "扫码配对", 'pair': "WiFi 配对", 'connect': "WiFi 连接"}[kind]
                self._set_drawer_error(f"{title}失败：{error}")
                self._set_status(f"{title}失败", tone="danger")
            return
        if kind == 'scan':
            devices, preferred = result
            selected = next((name for name, device in devices.items() if device == preferred), None)
            if selected is None:
                saved = [name for name, (serial, _) in devices.items()
                         if serial == self.cfg['device']['serial']]
                if len(saved) == 1:
                    selected = saved[0]
                elif len(devices) == 1:
                    selected = next(iter(devices))
            self._show_devices(source, devices, selected)
            if selected is None or not self._check_device_component():
                if not silent:
                    self._set_status(f"已检测到 {len(devices)} 台设备", tone="success")
            return

        serial, port, warning = result
        if serial is None:
            self._set_status("已配对，请用连接地址手动连接")
            if warning:
                self._set_drawer_error(warning)
            return
        devices = dict(self.device_choices) if self.device_source == source else {}
        device = (serial, port)
        name = next((name for name, choice in devices.items() if choice == device),
                    f"Android · {serial}  (ADB {port})")
        devices[name] = device
        self._show_devices(source, devices, name)
        if not self._check_device_component():
            self._set_status(f"WiFi 已连接 · {serial}", tone="success")

    def _update_logs(self, state):
        log_count = state['log_count']
        if log_count == self._last_log_count:
            return
        logs = state['logs']
        scrollbar = self.logs.verticalScrollBar()
        following = scrollbar.value() >= scrollbar.maximum() - 2
        self.logs.setPlainText("\n".join(logs))
        if following:
            scrollbar.setValue(scrollbar.maximum())
        self._last_log_count = log_count
        self._last_logs = logs

    def _poll(self):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            self._handle_device_result(*event)
            if self.closing:
                break
        state = CONTROLLER.snapshot()
        setup_busy = (self.setup_panel is not None and self.setup_panel.worker is not None
                      and self.setup_panel.worker.is_alive())
        setup_wait_expired = (
            self._close_started_at is not None
            and (time.monotonic() - self._close_started_at) >= self.SETUP_CLOSE_WAIT_SECONDS
        )
        if self.closing and not state['running'] and self.device_operation is None and (not setup_busy or setup_wait_expired):
            if self.setup_panel is not None:
                self.setup_panel.shutdown()
            self._poll_timer.stop()
            self.close()
            return
        self._update_controls(state)
        self._update_today_success(state['today_success'])

        active_progress = bool(state['running'] or state['can_resume'])
        self.bar.setVisible(active_progress)
        self.progress_count.setVisible(active_progress)

        if state['can_resume']:
            mode = {'delivery': '普通投递', 'ai_delivery': 'AI 投递', 'analysis': '只分析'}.get(state['mode'], '投递')
            threshold = (state.get('resume_settings') or {}).get('pass_threshold')
            original = mode + (f'，阈值 {threshold:g}' if threshold is not None else '')
            notice = f'暂停任务：{original}，继续沿用原设置；修改后点“重新开始”。'
            if notice != self._last_resume_notice:
                self.resume_notice.setText(notice)
                self._last_resume_notice = notice
            if not self._last_resume_visible:
                self.resume_notice.show()
                self._last_resume_visible = True
        elif self._last_resume_visible:
            self.resume_notice.hide()
            self._last_resume_visible = False

        analysis = state.get('mode') == 'analysis'
        n, limit = state['checked'] if analysis else state['done'], state['limit']
        counts = state.get('analysis_counts', {})
        if analysis:
            text = (f"已检查 {n}/{limit} · 通过 {counts.get('pass', 0)} · 跳过 {counts.get('skip', 0)} · "
                    f"待定 {counts.get('review', 0)} · 失败 {counts.get('failure', 0)}")
        elif state.get('mode') == 'ai_delivery':
            text = (f"{n} / {limit} · 已检查 {state['checked']} · "
                    f"跳过 {counts.get('skip', 0)} · 失败 {counts.get('failure', 0)}")
        else:
            text = f"{n} / {limit}"
        if text != self._last_progress_count:
            self.progress_count.setText(text)
            self._last_progress_count = text

        bar_val = int(round((n / limit if limit else 0) * 1000))
        if bar_val != self._last_bar_value:
            self.bar.setValue(bar_val)
            self._last_bar_value = bar_val

        if state['stopping']:
            progress_text = "正在停止…"
        elif state['running']:
            progress_text = "正在只分析…" if analysis else "正在投递…"
        else:
            progress_text = {'complete': '任务完成', 'stopped': '已停止', 'error': '执行中断'}.get(state['result'], '就绪')
            if state['can_resume']:
                progress_text += "，可继续"
            if self._last_result == 'running' and state['result'] in ('complete', 'stopped', 'error'):
                self._set_status("")
                if self.setup_panel is not None and self._ai_enabled():
                    self.setup_panel.ensure_checked()
        if progress_text != self._last_progress_label:
            self.progress_label.setText(progress_text)
            self._last_progress_label = progress_text
        self._last_result = state['result']
        self._update_logs(state)

    def closeEvent(self, event):
        state = CONTROLLER.snapshot()
        setup_busy = (self.setup_panel is not None and self.setup_panel.worker is not None
                      and self.setup_panel.worker.is_alive())
        if not self.closing:
            self.closing = True
            self._close_started_at = time.monotonic()
            self.cancel_qr_pairing()
            self._autosave_timer.stop()
            self._status_clear_timer.stop()
            if self.setup_panel is not None:
                self.setup_panel.cancel()
            CONTROLLER.halt()
            changing_probe = self.device_operation in PROBE_ACTIONS
            if self.device_cancel is not None and not changing_probe:
                self.device_cancel.set()
            if state['running'] or self.device_operation is not None or setup_busy:
                self._update_controls(state)
                self._set_status("等待组件操作完成后关闭…" if changing_probe else "正在停止操作并关闭…")
                event.ignore()
                return
        # Second close request (or post-timeout close from _poll):
        # never let a daemon setup worker deadlock window close.
        if state['running'] or self.device_operation is not None:
            event.ignore()
            return
        if self.setup_panel is not None:
            self.setup_panel.shutdown()
        try:
            from .setup.service import stop_managed_local_service
            stop_managed_local_service()
        except Exception:
            pass
        self._poll_timer.stop()
        event.accept()


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BossApply.Desktop")
        except (AttributeError, OSError):
            pass
    app = QApplication.instance() or QApplication(sys.argv)
    if Path(APP_ICON_PATH).is_file():
        app.setWindowIcon(QIcon(APP_ICON_PATH))
    app.setStyleSheet(APP_QSS)
    try:
        cfg = read_config()
    except (OSError, ValueError) as err:
        sys.stderr.write(f"无法读取设置：{err}\n")
        return
    window = Desktop(cfg)
    window.show()
    app.exec()


if __name__ == '__main__':
    main()
